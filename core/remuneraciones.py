"""Cálculo de remuneraciones (Chile): liquidaciones de sueldo, cotizaciones y costo empresa.

Reglas usadas (vigentes a diciembre de 2026):
- Sueldo, gratificación, colación y movilización proporcionales a los días trabajados (mes de 30 días).
- Horas extra: valor hora = sueldo base / 30 × 28 / (4 × horas semanales), con recargo de 50 %.
- Gratificación del art. 50: 25 % de lo imponible, con tope mensual de 4,75 ingresos mínimos / 12.
- AFP (10 % + comisión), salud 7 % (o el plan de isapre si es mayor) y seguro de cesantía del trabajador
  (0,6 % solo indefinidos con menos de 11 años) sobre la renta imponible con tope (90 UF; 135,2 UF cesantía).
- Impuesto único de segunda categoría sobre lo imponible menos cotizaciones obligatorias (tabla en UTM).
- Aportes del empleador: SIS, 0,1 % a la cuenta individual, rentabilidad protegida y expectativa de vida
  (Ley 21.735), seguro de cesantía y seguro de accidentes. SIS y expectativa de vida también por los días
  de licencia, sobre la renta del último mes completo (RIMA).
"""
import calendar
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from .models_remu import (AFPS, DESCUENTOS, HABERES_IMPONIBLES, NOMBRE_ITEM, ItemLiquidacion, Liquidacion,
                          ProcesoRemuneraciones, Trabajador, parametros_de, tabla_impuesto)
from .utils import redondear

CIEN = Decimal(100)


class ErrorRemuneraciones(Exception):
    pass


def limites_mes(periodo):
    anio, mes = (int(x) for x in periodo.split("-"))
    return date(anio, mes, 1), date(anio, mes, calendar.monthrange(anio, mes)[1])


def dias_contrato(trabajador, periodo):
    """Días del mes con contrato vigente, en base 30 (mes completo = 30)."""
    inicio, fin = limites_mes(periodo)
    desde = max(inicio, trabajador.fecha_ingreso)
    hasta = min(fin, trabajador.fecha_finiquito) if trabajador.fecha_finiquito else fin
    if hasta < desde:
        return Decimal(0)
    if desde == inicio and hasta == fin:
        return Decimal(30)
    if hasta == fin:                     # entró a mitad de mes: 30 menos los días previos al ingreso
        return Decimal(max(0, 30 - (desde.day - 1)))
    return Decimal(min(30, (hasta - desde).days + 1))


def impuesto_unico(tributable, utm):
    if tributable <= 0:
        return 0
    for hasta, factor, rebaja in tabla_impuesto():
        if hasta is None or tributable <= hasta * utm:
            return max(0, redondear(Decimal(tributable) * factor - rebaja * utm))
    return 0


def _pct(base, tasa):
    return redondear(Decimal(base) * Decimal(str(tasa)) / CIEN)


def rima(trabajador, periodo, par):
    """Renta imponible del último mes completo (para los días de licencia)."""
    anterior = (Liquidacion.objects.filter(trabajador=trabajador, proceso__periodo__lt=periodo,
                                           dias_trabajados=30).order_by("-proceso__periodo").first())
    if anterior:
        return min(anterior.imponible, par.tope_afp)
    base = trabajador.sueldo_base
    if trabajador.gratificacion == "art50":
        base += min(redondear(base * Decimal("0.25")), par.tope_gratificacion)
    return min(base, par.tope_afp)


def calcular(liq, guardar=True):
    """Calcula la liquidación y guarda el detalle en liq.calculo."""
    t = liq.trabajador
    periodo = liq.proceso.periodo
    par = parametros_de(periodo)
    dias_base = dias_contrato(t, periodo)
    dias = max(Decimal(0), dias_base - liq.dias_licencia - liq.dias_ausencia)
    liq.dias_trabajados = dias
    f = dias / 30
    avisos = []
    items = list(liq.items.all()) if liq.pk else []

    sueldo = redondear(t.sueldo_base * f)
    valor_hora = Decimal(t.sueldo_base) / 30 * 28 / (4 * t.horas_semanales) if t.horas_semanales else 0
    horas_extra = redondear(valor_hora * Decimal("1.5") * liq.horas_extra)
    bonos = [(i.nombre, i.monto, i.tipo) for i in items if i.tipo in HABERES_IMPONIBLES]
    gratificacion = 0
    if t.gratificacion == "art50":
        base_grat = sueldo + horas_extra + sum(m for _, m, _ in bonos)
        gratificacion = min(redondear(base_grat * Decimal("0.25")), redondear(par.tope_gratificacion * f))
    imponible = sueldo + horas_extra + sum(m for _, m, _ in bonos) + gratificacion
    minimo = par.imm * f * (t.horas_semanales / 42 if t.jornada_parcial else 1)
    if dias and sueldo < minimo - 1:
        avisos.append("El sueldo base es menor que el ingreso mínimo proporcional "
                      f"(${redondear(minimo):,}).".replace(",", "."))

    tope_prev, tope_afc = par.tope_afp, par.tope_afc
    base_prev = min(imponible, tope_prev)
    base_afc = min(imponible, tope_afc)
    cotiza_afp = t.afp in AFPS and not t.pensionado
    tasa_afp = Decimal(str(par.tasas_afp.get(t.afp, "0"))) if cotiza_afp else Decimal(0)
    afp = _pct(base_prev, tasa_afp) if cotiza_afp else 0
    salud_legal = _pct(base_prev, 7)
    plan = 0
    if t.es_isapre and t.isapre_plan:
        plan = redondear(t.isapre_plan * (par.uf if t.isapre_plan_en_uf else 1))
        if dias < 30:
            plan = redondear(plan * f) if dias else 0
    salud = max(salud_legal, plan)
    salud_adicional = salud - salud_legal
    anios = t.anios_servicio(limites_mes(periodo)[1])
    indefinido = t.tipo_contrato == Trabajador.INDEFINIDO
    cotiza_afc = not t.pensionado
    afc_trabajador = _pct(base_afc, par.afc_indefinido_trabajador) if cotiza_afc and indefinido and anios < 11 else 0
    tributable = max(0, imponible - afp - salud_legal - afc_trabajador)
    impuesto = impuesto_unico(tributable, par.utm)

    # Asignación familiar (no imponible); la carga por invalidez recibe el doble.
    tramo = t.tramo_asignacion or par.tramo_asignacion(imponible)[0]
    monto_carga = par.monto_asignacion(tramo)
    asignacion = monto_carga * (t.cargas_simples + t.cargas_maternales + 2 * t.cargas_invalidas) \
        if (t.cargas and dias) else 0
    colacion = redondear(t.colacion * f)
    movilizacion = redondear(t.movilizacion * f)
    no_imponibles = [(i.nombre, i.monto) for i in items if i.tipo == "no_imponible"]
    otros = [(i.nombre, i.monto, i.tipo) for i in items if i.tipo in DESCUENTOS]

    total_haberes = imponible + colacion + movilizacion + asignacion + sum(m for _, m in no_imponibles)
    legales = afp + salud + afc_trabajador
    otros_descuentos = sum(m for _, m, _ in otros)
    total_descuentos = legales + impuesto + otros_descuentos
    liquido = total_haberes - total_descuentos
    if liquido < 0:
        avisos.append("Los descuentos superan los haberes: el líquido queda negativo.")

    # Aportes del empleador
    renta_anterior = rima(t, periodo, par) if liq.dias_licencia else 0
    base_licencia = redondear(renta_anterior * liq.dias_licencia / 30) if liq.dias_licencia else 0
    sis = _pct(base_prev, par.sis) + _pct(base_licencia, par.sis) if cotiza_afp else 0
    expectativa = _pct(base_prev, par.expectativa_vida) + _pct(base_licencia, par.expectativa_vida) \
        if cotiza_afp else 0
    capitalizacion = _pct(base_prev, par.capitalizacion_empleador) if cotiza_afp else 0
    rentabilidad = _pct(base_prev, par.rentabilidad_protegida) if cotiza_afp else 0
    if not cotiza_afc:
        tasa_afc_emp = Decimal(0)
    elif not indefinido:
        tasa_afc_emp = par.afc_plazo_fijo_empleador
    elif anios >= 11:
        tasa_afc_emp = par.afc_11_anios_empleador
    else:
        tasa_afc_emp = par.afc_indefinido_empleador
    afc_empleador = _pct(base_afc, tasa_afc_emp)
    accidentes = _pct(base_prev, liq.proceso.sociedad.remu_tasa_accidentes)
    aportes = sis + expectativa + capitalizacion + rentabilidad + afc_empleador + accidentes

    c = {
        "periodo": periodo, "dias_contrato": float(dias_base), "dias": float(dias), "uf": str(par.uf),
        "utm": par.utm, "imm": par.imm, "tope_afp": tope_prev, "tope_afc": tope_afc,
        "parametros_revisados": par.revisado,
        "sueldo": sueldo, "horas_extra": horas_extra, "valor_hora": float(round(valor_hora, 2)),
        "bonos": bonos, "gratificacion": gratificacion, "imponible": imponible,
        "colacion": colacion, "movilizacion": movilizacion, "asignacion": asignacion, "tramo": tramo,
        "no_imponibles": no_imponibles,
        "base_prev": base_prev, "base_afc": base_afc, "afp": afp, "tasa_afp": str(tasa_afp),
        "salud": salud, "salud_legal": salud_legal, "salud_adicional": salud_adicional, "plan_isapre": plan,
        "afc_trabajador": afc_trabajador, "tributable": tributable, "impuesto": impuesto, "otros": otros,
        "total_haberes": total_haberes, "legales": legales, "otros_descuentos": otros_descuentos,
        "total_descuentos": total_descuentos, "liquido": liquido,
        "sis": sis, "expectativa_vida": expectativa, "capitalizacion": capitalizacion,
        "rentabilidad_protegida": rentabilidad, "afc_empleador": afc_empleador, "tasa_afc_empleador": str(tasa_afc_emp),
        "accidentes": accidentes, "aportes": aportes, "base_licencia": base_licencia, "rima": renta_anterior,
        "costo_empresa": total_haberes + aportes, "anios_servicio": anios, "avisos": avisos,
        # Lo que se paga en Previred: cotizaciones del trabajador y del empleador, menos la asignación familiar.
        "previred": afp + salud + afc_trabajador + aportes - asignacion,
    }
    liq.calculo = c
    liq.imponible, liq.total_haberes, liq.total_descuentos = imponible, total_haberes, total_descuentos
    liq.impuesto, liq.liquido, liq.costo_empresa = impuesto, liquido, total_haberes + aportes
    if guardar:
        liq.save()
    return c


def _copiar_fijos(liq):
    for fijo in liq.trabajador.items_fijos.all():
        if fijo.hasta and fijo.hasta < liq.proceso.periodo:
            continue
        ItemLiquidacion.objects.create(liquidacion=liq, tipo=fijo.tipo, nombre=fijo.nombre, monto=fijo.monto,
                                       fijo=fijo)


@transaction.atomic
def abrir_proceso(sociedad, periodo, fecha_pago=None):
    """Crea (o completa) las liquidaciones del mes para los trabajadores con contrato vigente."""
    inicio, fin = limites_mes(periodo)
    proceso, _ = ProcesoRemuneraciones.objects.get_or_create(
        sociedad=sociedad, periodo=periodo, defaults={"fecha_pago": fecha_pago or fin})
    if proceso.cerrado:
        raise ErrorRemuneraciones("El mes está cerrado. Reábrelo para cambiarlo.")
    parametros_de(periodo)
    creadas = 0
    ya = set(proceso.liquidaciones.values_list("trabajador_id", flat=True))
    for t in sociedad.trabajadores.all():
        if t.pk in ya or not t.trabaja_en(periodo):
            continue
        liq = Liquidacion.objects.create(proceso=proceso, trabajador=t)
        _copiar_fijos(liq)
        calcular(liq)
        creadas += 1
    return proceso, creadas


def recalcular(proceso):
    for liq in proceso.liquidaciones.select_related("trabajador", "proceso__sociedad"):
        calcular(liq)


def totales(proceso):
    liqs = list(proceso.liquidaciones.select_related("trabajador"))
    claves = ("imponible", "total_haberes", "legales", "impuesto", "otros_descuentos", "total_descuentos",
              "liquido", "aportes", "costo_empresa", "previred", "asignacion", "afp", "salud", "afc_trabajador",
              "sis", "afc_empleador", "accidentes", "expectativa_vida", "rentabilidad_protegida", "capitalizacion")
    return {k: sum(int(l.calculo.get(k, 0)) for l in liqs) for k in claves} | {"n": len(liqs)}


# ----------------------------------------------------------------- cierre: pagos por conciliar

PREVIRED_PROVEEDOR = ("96929390-0", "Previred", "PREVIRED")


def _proveedor(sociedad, rut, nombre, alias=""):
    from .models import Proveedor
    p, creado = Proveedor.objects.get_or_create(sociedad=sociedad, rut=rut, defaults={"razon_social": nombre[:100]})
    if alias and not p.alias_banco:
        p.alias_banco = alias
        p.save(update_fields=["alias_banco"])
    return p


def _categoria(sociedad):
    from .models import CategoriaGasto
    cat, _ = CategoriaGasto.objects.get_or_create(sociedad=sociedad, nombre="Remuneraciones")
    return cat


@transaction.atomic
def cerrar(proceso):
    """Cierra el mes: deja en Compras el sueldo líquido de cada trabajador y el pago de Previred, para pagarlos y
    conciliarlos con el banco. El impuesto único queda para el F29 del mes."""
    from .models import PREVIRED, SUELDO, Compra
    if proceso.cerrado:
        return
    recalcular(proceso)
    anio, mes = (int(x) for x in proceso.periodo.split("-"))
    cat = _categoria(proceso.sociedad)
    folio_base = anio * 100 + mes
    vence_previred = date(anio + (mes == 12), mes % 12 + 1, 13)
    for liq in proceso.liquidaciones.select_related("trabajador"):
        t, c = liq.trabajador, liq.calculo
        prov = _proveedor(proceso.sociedad, t.rut, t.nombre)
        if not prov.banco and t.numero_cuenta:
            prov.banco = f"{t.banco} · {t.get_tipo_cuenta_display()} {t.numero_cuenta}".strip(" ·")
            prov.save(update_fields=["banco"])
        Compra.objects.update_or_create(
            sociedad=proceso.sociedad, proveedor=prov, tipo=SUELDO, folio=folio_base,
            defaults={"fecha_emision": min(proceso.fecha_pago, limites_mes(proceso.periodo)[1]),
                      "periodo": proceso.periodo, "estado_rcv": "manual", "origen": "remu",
                      "tipo_compra": f"Sueldo {proceso.periodo_texto.lower()}"[:40],
                      # Gasto: lo que gana el trabajador menos sus cotizaciones (que van en Previred).
                      "exento": c["total_haberes"] - c["legales"], "total": liq.liquido,
                      "fecha_vencimiento": proceso.fecha_pago, "categoria": cat,
                      "nota": f"Liquidación de {t.nombre}"[:200]})
    tot = totales(proceso)
    prov = _proveedor(proceso.sociedad, *PREVIRED_PROVEEDOR)
    Compra.objects.update_or_create(
        sociedad=proceso.sociedad, proveedor=prov, tipo=PREVIRED, folio=folio_base,
        defaults={"fecha_emision": limites_mes(proceso.periodo)[1], "periodo": proceso.periodo,
                  "estado_rcv": "manual", "origen": "remu",
                  "tipo_compra": f"Previred {proceso.periodo_texto.lower()}"[:40],
                  "exento": tot["previred"], "total": tot["previred"], "fecha_vencimiento": vence_previred,
                  "categoria": cat, "nota": "Cotizaciones del trabajador y del empleador, menos asignación familiar."})
    proceso.cerrado, proceso.cerrado_en = True, timezone.now()
    proceso.save(update_fields=["cerrado", "cerrado_en"])


@transaction.atomic
def reabrir(proceso):
    from .models import REMUNERACIONES, Compra
    compras = Compra.objects.filter(sociedad=proceso.sociedad, tipo__in=REMUNERACIONES,
                                    periodo=proceso.periodo, origen="remu")
    if compras.filter(pagos__isnull=False).exists():
        raise ErrorRemuneraciones("Hay sueldos o cotizaciones de este mes ya pagados o conciliados. "
                                  "Deshaz esos pagos antes de reabrir.")
    compras.delete()
    proceso.cerrado, proceso.cerrado_en = False, None
    proceso.save(update_fields=["cerrado", "cerrado_en"])


def impuesto_unico_mes(sociedad, anio, mes):
    """Impuesto único retenido en las remuneraciones del mes (va al F29 de ese período)."""
    from django.db.models import Sum
    return Liquidacion.objects.filter(proceso__sociedad=sociedad, proceso__periodo=f"{anio}-{mes:02d}") \
        .aggregate(s=Sum("impuesto"))["s"] or 0


def nombre_item(tipo):
    return NOMBRE_ITEM.get(tipo, tipo)
