"""Impuestos y pagos fiscales en Compras: F29, contribuciones, sobretasa, F22, patentes y otros.

Quedan como compras de la Tesorería (o del organismo que se indique), así se pagan, se concilian
con el banco y aparecen en «por pagar» igual que una factura. Las contribuciones, sobretasa,
patentes y permisos cuentan como gasto; el F29 y el F22 no (son IVA ya cobrado, pagos
provisionales, retenciones o impuesto a la renta).
"""
import re
from datetime import date

from django.db.models import Max, Sum

from .models import (BOLETA_HONORARIOS, CONTRIBUCIONES, F22, F29, FACTURAS, IMPUESTOS_GASTO, MESES,
                     NOTA_CREDITO, NOTA_DEBITO, OTRO_IMPUESTO, PATENTE, PERMISO, SOBRETASA, TESORERIA,
                     CategoriaGasto, Compra, Documento, Proveedor)

CUOTAS_CONTRIBUCIONES = {1: (4, 30), 2: (6, 30), 3: (9, 30), 4: (11, 30)}   # vencimientos habituales


def vencimiento_sugerido(tipo, anio, mes=None, cuota=None):
    if tipo == F29 and mes:                       # se declara y paga hasta el 20 del mes siguiente (por internet)
        return date(anio + (mes == 12), 1 if mes == 12 else mes + 1, 20)
    if tipo in (CONTRIBUCIONES, SOBRETASA) and cuota in CUOTAS_CONTRIBUCIONES:
        m, d = CUOTAS_CONTRIBUCIONES[cuota]
        return date(anio, m, d)
    if tipo == F22:
        return date(anio, 4, 30)
    if tipo == PERMISO:
        return date(anio, 3, 31)
    return None


def organismo(sociedad, rut=None, nombre=None):
    rut, nombre = (rut, nombre) if rut else TESORERIA[:2]
    proveedor, creado = Proveedor.objects.get_or_create(sociedad=sociedad, rut=rut, defaults={
        "razon_social": nombre, "dias_pago": 0, "alias_banco": TESORERIA[2] if rut == TESORERIA[0] else ""})
    return proveedor


def categoria(sociedad):
    return CategoriaGasto.objects.get_or_create(sociedad=sociedad, nombre="Impuestos y contribuciones")[0]


def _folio(sociedad, proveedor, tipo, propuesto):
    if propuesto and not Compra.objects.filter(sociedad=sociedad, proveedor=proveedor, tipo=tipo,
                                               folio=propuesto).exists():
        return propuesto
    ultimo = Compra.objects.filter(sociedad=sociedad, tipo=tipo).aggregate(m=Max("folio"))["m"] or 0
    return max(ultimo, propuesto or 0) + 1


def detalle_de(tipo, anio, mes=None, cuota=None, rol="", texto=""):
    if tipo == F29:
        return f"F29 {MESES[mes - 1]} {anio}"
    if tipo in (CONTRIBUCIONES, SOBRETASA):
        nombre = "Contribuciones" if tipo == CONTRIBUCIONES else "Sobretasa"
        return f"{nombre} rol {rol} · cuota {cuota}/{anio}" if rol else f"{nombre} cuota {cuota}/{anio}"
    if tipo == F22:
        return f"F22 renta {anio}"
    base = {PATENTE: "Patente", PERMISO: "Permiso circulación", OTRO_IMPUESTO: "Impuesto"}[tipo]
    return f"{base} {texto}".strip() if texto else f"{base} {anio}"


def existente(sociedad, tipo, detalle):
    return Compra.objects.filter(sociedad=sociedad, tipo=tipo, tipo_compra=detalle[:40]).first()


def registrar(sociedad, tipo, monto, anio, mes=None, cuota=None, rol="", texto="", vencimiento=None,
              rut_organismo=None, nombre_organismo=None, nota=""):
    """Crea el impuesto por pagar (o devuelve el que ya existía con el mismo detalle)."""
    detalle = detalle_de(tipo, anio, mes, cuota, rol, texto)[:40]
    if previo := existente(sociedad, tipo, detalle):
        return previo, False
    prov = organismo(sociedad, rut_organismo, nombre_organismo)
    vence = vencimiento or vencimiento_sugerido(tipo, anio, mes, cuota) or date(anio, mes or 12, 28)
    numero_rol = int(re.sub(r"\D", "", rol or "") or 0)
    propuesto = {F29: anio * 100 + (mes or 0), F22: anio,
                 CONTRIBUCIONES: numero_rol * 100000 + anio * 10 + (cuota or 0),
                 SOBRETASA: numero_rol * 100000 + anio * 10 + (cuota or 0)}.get(tipo)
    c = Compra.objects.create(
        sociedad=sociedad, proveedor=prov, tipo=tipo, folio=_folio(sociedad, prov, tipo, propuesto),
        fecha_emision=min(vence, date(anio, mes, 28)) if mes else vence,
        periodo=f"{anio}-{mes:02d}" if mes else f"{vence:%Y-%m}", estado_rcv="manual", origen="impuesto",
        tipo_compra=detalle, exento=monto if tipo in IMPUESTOS_GASTO else 0, total=monto,
        fecha_vencimiento=vence, categoria=categoria(sociedad), nota=nota[:200])
    return c, True


def estimacion_f29(sociedad, anio, mes):
    """Lo que la app sabe del F29 del mes: IVA débito, IVA crédito, retenciones de honorarios e impuesto único
    retenido en las liquidaciones de sueldo.
    Es una referencia: el PPM, remanentes y otros conceptos se completan en el SII."""
    ventas = Documento.objects.filter(sociedad=sociedad, estado=Documento.EMITIDO, es_prueba=False,
                                      fecha_emision__year=anio, fecha_emision__month=mes)
    debito = ((ventas.filter(tipo__in=FACTURAS + (NOTA_DEBITO,)).aggregate(s=Sum("iva"))["s"] or 0)
              - (ventas.filter(tipo=NOTA_CREDITO).aggregate(s=Sum("iva"))["s"] or 0))
    compras = Compra.objects.filter(sociedad=sociedad, periodo=f"{anio}-{mes:02d}").exclude(estado_rcv="anulada")
    credito = sum(c.signo * c.iva for c in compras)
    retenciones = sum(c.retencion for c in compras.filter(tipo=BOLETA_HONORARIOS))
    from .remuneraciones import impuesto_unico_mes
    unico = impuesto_unico_mes(sociedad, anio, mes)
    return {"debito": debito, "credito": credito, "iva": max(debito - credito, 0),
            "remanente": max(credito - debito, 0), "retenciones": retenciones, "impuesto_unico": unico,
            "total": max(debito - credito, 0) + retenciones + unico}
