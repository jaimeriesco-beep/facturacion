"""Archivos de remuneraciones: liquidación en PDF, archivo de Previred, Libro de Remuneraciones Electrónico
(Dirección del Trabajo) y libro de remuneraciones en Excel."""
import io
from decimal import Decimal

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from .models_remu import AFPS, LRE_ITEM, SALUDES, Trabajador, periodo_texto
from .remuneraciones import limites_mes
from .utils import formatear_clp, formatear_rut, redondear

VERDE = colors.Color(0.07, 0.29, 0.19)
GRIS = colors.Color(0.4, 0.4, 0.4)
ANCHO, ALTO = letter
MARGEN = 15 * mm


# ------------------------------------------------------------------ montos en palabras

_UNIDADES = ["", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce",
             "trece", "catorce", "quince", "dieciséis", "diecisiete", "dieciocho", "diecinueve", "veinte",
             "veintiuno", "veintidós", "veintitrés", "veinticuatro", "veinticinco", "veintiséis", "veintisiete",
             "veintiocho", "veintinueve"]
_DECENAS = ["", "", "", "treinta", "cuarenta", "cincuenta", "sesenta", "setenta", "ochenta", "noventa"]
_CENTENAS = ["", "ciento", "doscientos", "trescientos", "cuatrocientos", "quinientos", "seiscientos",
             "setecientos", "ochocientos", "novecientos"]


def _hasta_mil(n):
    if n == 0:
        return ""
    if n == 100:
        return "cien"
    c, r = divmod(n, 100)
    partes = [_CENTENAS[c]] if c else []
    if r < 30:
        partes.append(_UNIDADES[r])
    else:
        d, u = divmod(r, 10)
        partes.append(_DECENAS[d] + (f" y {_UNIDADES[u]}" if u else ""))
    return " ".join(p for p in partes if p)


def en_palabras(n):
    """Monto en palabras: 1.250.300 -> «un millón doscientos cincuenta mil trescientos»."""
    if n == 0:
        return "cero"
    if n < 0:
        return "menos " + en_palabras(-n)
    millones, resto = divmod(n, 1_000_000)
    miles, unidades = divmod(resto, 1000)
    partes = []
    if millones:
        partes.append("un millón" if millones == 1 else f"{en_palabras(millones)} millones")
    if miles:
        partes.append("mil" if miles == 1 else f"{_hasta_mil(miles)} mil")
    if unidades:
        partes.append(_hasta_mil(unidades))
    texto = " ".join(partes)
    return texto.replace("veintiuno mil", "veintiún mil").replace("uno mil", "un mil") \
        .replace("veintiuno millones", "veintiún millones").replace("uno millones", "un millones")


# ------------------------------------------------------------------ PDF de la liquidación

def _lineas(liq):
    """(haberes imponibles, haberes no imponibles, descuentos), cada uno [(texto, monto)]."""
    c, t = liq.calculo, liq.trabajador
    dias = c["dias"]
    dias_txt = f"{dias:g}"
    imponibles = [(f"Sueldo base ({dias_txt} días)", c["sueldo"])]
    if c["horas_extra"]:
        imponibles.append((f"Horas extra ({float(liq.horas_extra):g} h)".replace(".", ","), c["horas_extra"]))
    imponibles += [(nombre, monto) for nombre, monto, _ in c["bonos"]]
    if c["gratificacion"]:
        imponibles.append(("Gratificación legal (art. 50)", c["gratificacion"]))
    no_imponibles = []
    if c["colacion"]:
        no_imponibles.append(("Colación", c["colacion"]))
    if c["movilizacion"]:
        no_imponibles.append(("Movilización", c["movilizacion"]))
    if c["asignacion"]:
        no_imponibles.append((f"Asignación familiar (tramo {c['tramo']}, {t.cargas} carga{'s' if t.cargas != 1 else ''})",
                              c["asignacion"]))
    no_imponibles += [(nombre, monto) for nombre, monto in c["no_imponibles"]]
    descuentos = []
    if c["afp"]:
        descuentos.append((f"AFP {t.nombre_afp} ({c['tasa_afp'].replace('.', ',')} %)", c["afp"]))
    descuentos.append((f"Salud {t.nombre_salud} (7 %)", c["salud_legal"]))
    if c["salud_adicional"]:
        descuentos.append(("Adicional plan de isapre", c["salud_adicional"]))
    if c["afc_trabajador"]:
        descuentos.append(("Seguro de cesantía (0,6 %)", c["afc_trabajador"]))
    descuentos.append(("Impuesto único", c["impuesto"]))
    descuentos += [(nombre, monto) for nombre, monto, _ in c["otros"]]
    return imponibles, no_imponibles, descuentos


def pdf_liquidaciones(liquidaciones):
    salida = io.BytesIO()
    c = canvas.Canvas(salida, pagesize=letter)
    for liq in liquidaciones:
        _pagina(c, liq)
        c.showPage()
    c.save()
    return salida.getvalue()


def _pagina(c, liq):
    t, soc, k = liq.trabajador, liq.proceso.sociedad, liq.calculo
    y = ALTO - MARGEN
    if soc.logo:
        try:
            img = ImageReader(io.BytesIO(bytes(soc.logo)))
            w, h = img.getSize()
            alto = 14 * mm
            c.drawImage(img, MARGEN, y - alto, width=alto * w / h, height=alto, mask="auto")
        except Exception:  # noqa: BLE001 - un logo dañado no impide la liquidación
            pass
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 10)
    c.drawRightString(ANCHO - MARGEN, y - 4 * mm, soc.razon_social)
    c.setFont("Helvetica", 8.5)
    c.drawRightString(ANCHO - MARGEN, y - 8.5 * mm, f"RUT {soc.rut_formateado}")
    if soc.direccion:
        c.drawRightString(ANCHO - MARGEN, y - 12.5 * mm, f"{soc.direccion}{', ' + soc.comuna if soc.comuna else ''}")
    y -= 24 * mm
    c.setFillColor(VERDE)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(MARGEN, y, "LIQUIDACIÓN DE SUELDO")
    c.setFont("Helvetica", 11)
    c.drawRightString(ANCHO - MARGEN, y, periodo_texto(liq.proceso.periodo).capitalize())
    c.setFillColor(colors.black)
    y -= 4 * mm
    c.setStrokeColor(VERDE)
    c.setLineWidth(1)
    c.line(MARGEN, y, ANCHO - MARGEN, y)

    # Datos del trabajador
    y -= 7 * mm
    datos = [
        ("Trabajador", t.nombre), ("RUT", t.rut_formateado),
        ("Cargo", t.cargo), ("Fecha de ingreso", t.fecha_ingreso.strftime("%d/%m/%Y")),
        ("Contrato", t.get_tipo_contrato_display()), ("Días trabajados", f"{k['dias']:g}"),
        ("AFP", t.nombre_afp), ("Salud", t.nombre_salud),
    ]
    c.setFont("Helvetica", 8.5)
    mitad = (ANCHO - 2 * MARGEN) / 2
    for i, (rotulo, valor) in enumerate(datos):
        x = MARGEN + (i % 2) * mitad
        yy = y - (i // 2) * 5 * mm
        c.setFillColor(GRIS)
        c.drawString(x, yy, rotulo)
        c.setFillColor(colors.black)
        c.drawString(x + 32 * mm, yy, str(valor)[:48])
    y -= 22 * mm

    imponibles, no_imponibles, descuentos = _lineas(liq)
    col_izq, col_der = MARGEN, MARGEN + mitad + 4 * mm
    ancho_col = mitad - 4 * mm

    def titulo(x, yy, texto):
        c.setFillColor(VERDE)
        c.setFont("Helvetica-Bold", 9.5)
        c.drawString(x, yy, texto)
        c.setStrokeColor(colors.Color(0.8, 0.8, 0.8))
        c.setLineWidth(0.5)
        c.line(x, yy - 1.8 * mm, x + ancho_col, yy - 1.8 * mm)
        c.setFillColor(colors.black)
        return yy - 6 * mm

    def filas(x, yy, lista, negrita=False):
        c.setFont("Helvetica-Bold" if negrita else "Helvetica", 8.5)
        for texto, monto in lista:
            c.drawString(x, yy, texto[:52])
            c.drawRightString(x + ancho_col, yy, formatear_clp(monto))
            yy -= 4.8 * mm
        return yy

    yi = titulo(col_izq, y, "HABERES")
    yi = filas(col_izq, yi, imponibles)
    yi = filas(col_izq, yi, [("Total imponible", k["imponible"])], negrita=True) - 2 * mm
    if no_imponibles:
        yi = filas(col_izq, yi, no_imponibles)
    yd = titulo(col_der, y, "DESCUENTOS")
    yd = filas(col_der, yd, descuentos)
    y = min(yi, yd) - 3 * mm

    c.setStrokeColor(VERDE)
    c.setLineWidth(1)
    c.line(MARGEN, y, ANCHO - MARGEN, y)
    y -= 6 * mm
    filas(col_izq, y, [("TOTAL HABERES", k["total_haberes"])], negrita=True)
    filas(col_der, y, [("TOTAL DESCUENTOS", k["total_descuentos"])], negrita=True)
    y -= 11 * mm
    c.setFillColor(colors.Color(0.93, 0.96, 0.94))
    c.rect(MARGEN, y - 4 * mm, ANCHO - 2 * MARGEN, 12 * mm, stroke=0, fill=1)
    c.setFillColor(VERDE)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(MARGEN + 4 * mm, y, "ALCANCE LÍQUIDO")
    c.drawRightString(ANCHO - MARGEN - 4 * mm, y, formatear_clp(k["liquido"]))
    c.setFillColor(colors.black)
    y -= 10 * mm
    c.setFont("Helvetica-Oblique", 8.5)
    c.drawString(MARGEN, y, f"Son: {en_palabras(k['liquido'])} pesos.".capitalize())

    # Bases y aportes del empleador (informativo)
    y -= 10 * mm
    c.setFont("Helvetica", 7.5)
    c.setFillColor(GRIS)
    info = [f"Renta imponible: {formatear_clp(k['imponible'])} · Base de cotización: {formatear_clp(k['base_prev'])}"
            f" · Renta tributable: {formatear_clp(k['tributable'])} · UF {k['uf'].replace('.', ',')}"
            f" · UTM {formatear_clp(k['utm']).replace('$', '').strip()}",
            "Aportes del empleador (no se descuentan al trabajador): "
            f"SIS {formatear_clp(k['sis'])} · Expectativa de vida {formatear_clp(k['expectativa_vida'])} · "
            f"Rentabilidad protegida {formatear_clp(k['rentabilidad_protegida'])} · "
            f"Cuenta individual {formatear_clp(k['capitalizacion'])} · "
            f"Seguro de cesantía {formatear_clp(k['afc_empleador'])} · Accidentes {formatear_clp(k['accidentes'])}"]
    for linea in info:
        while linea:
            corte = linea if c.stringWidth(linea, "Helvetica", 7.5) <= ANCHO - 2 * MARGEN else \
                linea[:linea.rfind(" ", 0, 150)]
            c.drawString(MARGEN, y, corte)
            linea = linea[len(corte):].strip()
            y -= 3.8 * mm
    c.setFillColor(colors.black)

    # Firma
    y = max(y - 22 * mm, MARGEN + 20 * mm)
    c.setStrokeColor(colors.black)
    c.setLineWidth(0.5)
    c.line(ANCHO - MARGEN - 70 * mm, y, ANCHO - MARGEN, y)
    c.setFont("Helvetica", 8)
    c.drawCentredString(ANCHO - MARGEN - 35 * mm, y - 4 * mm, "Recibí conforme")
    c.drawCentredString(ANCHO - MARGEN - 35 * mm, y - 8 * mm, f"{t.nombre} · {t.rut_formateado}")
    c.setFont("Helvetica", 7)
    c.setFillColor(GRIS)
    c.drawString(MARGEN, MARGEN, "Certifico que he recibido de mi empleador, a mi entera satisfacción, el alcance líquido "
                                 "indicado y no tengo cargo ni cobro posterior que hacer.")


# ------------------------------------------------------------------ Previred (formato largo variable, «;»)

def _ddmmaaaa(fecha):
    return fecha.strftime("%d-%m-%Y") if fecha else ""


def _movimiento(liq):
    """(código, desde, hasta) de la tabla 7 de Previred."""
    t = liq.trabajador
    inicio, fin = limites_mes(liq.proceso.periodo)
    if t.fecha_finiquito and inicio <= t.fecha_finiquito <= fin:
        return "2", "", _ddmmaaaa(t.fecha_finiquito)
    if inicio <= t.fecha_ingreso <= fin:
        return ("1" if t.tipo_contrato == Trabajador.INDEFINIDO else "7"), _ddmmaaaa(t.fecha_ingreso), ""
    if liq.dias_licencia:
        return "3", _ddmmaaaa(liq.licencia_desde), _ddmmaaaa(liq.licencia_hasta)
    if liq.dias_ausencia:
        return "4", _ddmmaaaa(liq.licencia_desde), _ddmmaaaa(liq.licencia_hasta)
    return "0", "", ""


def linea_previred(liq):
    t, k, soc = liq.trabajador, liq.calculo, liq.proceso.sociedad
    numero, dv = t.rut.split("-")
    anio, mes = liq.proceso.periodo.split("-")
    cotiza_afp = t.afp in AFPS and not t.pensionado
    fonasa = t.salud == "fonasa"
    ccaf = soc.remu_ccaf
    parte_ccaf = redondear(Decimal(k["base_prev"]) * Decimal("4.2") / 100) if (ccaf and fonasa) else 0
    mov, desde, hasta = _movimiento(liq)
    plan_uf = t.es_isapre and t.isapre_plan_en_uf and t.isapre_plan
    c = [""] * 106                                         # índice 1..105, como en el instructivo
    c[1], c[2] = numero, dv.upper()
    c[3], c[4], c[5] = t.apellido_paterno[:30], t.apellido_materno[:30], t.nombres[:30]
    c[6] = t.sexo
    c[7] = "0" if t.nacionalidad.strip().lower() in ("chilena", "chileno", "chile") else "1"
    c[8], c[9], c[10] = "01", f"{mes}{anio}", "0"
    c[11] = "AFP" if cotiza_afp else "SIP"
    c[12] = "0" if not t.pensionado else "2"
    c[13] = str(int(k["dias"]))
    c[14], c[15], c[16], c[17] = "00", mov, desde, hasta
    c[18] = k["tramo"] if t.cargas else "D"
    c[19], c[20], c[21] = str(t.cargas_simples), str(t.cargas_maternales), str(t.cargas_invalidas)
    c[22], c[23], c[24], c[25] = str(k["asignacion"]), "0", "0", "N"
    c[26] = AFPS[t.afp][0] if cotiza_afp else "00"
    c[27] = str(k["base_prev"] if cotiza_afp else 0)
    c[28] = str(k["afp"] + k["capitalizacion"])            # el 0,1 % del empleador va junto a la cotización
    c[29] = str(k["sis"])
    for i in (30, 31, 33, 34, 38, 39, 43, 44, 48, 49, 59, 60, 61, 63, 65, 66, 68, 69, 72, 73, 74, 82, 85, 86, 87,
              88, 89, 91, 99, 103):
        c[i] = "0"
    c[32] = "00,00"
    c[40], c[42], c[45], c[47], c[50], c[55], c[58] = "0", "0", "0", "0", "0", "0", "00"
    c[62], c[67] = "0000", "0000"
    isl = soc.remu_mutual == 0
    c[64] = str(k["base_prev"]) if (fonasa or isl) else "0"
    c[70] = str(k["salud_legal"] - parte_ccaf) if fonasa else "0"
    c[71] = str(k["accidentes"]) if isl else "0"
    c[75] = SALUDES[t.salud][0]
    c[76] = t.isapre_fun if t.es_isapre else ""
    c[77] = str(k["base_prev"]) if t.es_isapre else "0"
    c[78] = ("2" if plan_uf else "1") if t.es_isapre else "0"
    c[79] = str(k["plan_isapre"]) if t.es_isapre else "0"
    c[80] = str(k["salud_legal"]) if t.es_isapre else "0"
    c[81] = str(k["salud_adicional"]) if t.es_isapre else "0"
    c[83] = f"{ccaf:02d}"
    c[84] = str(k["base_prev"]) if ccaf else "0"
    c[90] = str(parte_ccaf)
    c[92] = str(k.get("rima", 0)) if liq.dias_licencia else "0"
    c[93] = "2" if t.jornada_parcial else "1"
    c[94], c[95] = str(k["expectativa_vida"]), str(k["rentabilidad_protegida"])
    c[96] = f"{soc.remu_mutual:02d}"
    c[97] = str(k["base_prev"]) if not isl else "0"
    c[98] = str(k["accidentes"]) if not isl else "0"
    cotiza_afc = not t.pensionado
    c[100] = str(k["base_afc"]) if cotiza_afc else "0"
    c[101], c[102] = str(k["afc_trabajador"]), str(k["afc_empleador"])
    c[105] = (t.area or "")[:20]
    return ";".join(c[1:])


def archivo_previred(proceso):
    lineas = [linea_previred(liq) for liq in proceso.liquidaciones.select_related("trabajador", "proceso__sociedad")]
    return ("\r\n".join(lineas) + "\r\n").encode("cp1252", errors="replace")


# ------------------------------------------------------------------ Libro de Remuneraciones Electrónico (DT)

COLUMNAS_LRE = [
    (1101, "Rut trabajador"), (1102, "Fecha inicio contrato"), (1103, "Fecha de término de contrato"),
    (1104, "Causal de término del contrato"), (1105, "Región de prestación de los servicios"),
    (1106, "Comuna de prestación de los servicios"), (1170, "Tipo de impuesto a la renta"),
    (1146, "Técnico extranjero exención de cotizaciones previsionales (ley 18.156)"),
    (1107, "Código tipo de jornada"), (1108, "Persona con discapacidad/pensionado por invalidez"),
    (1109, "Pensionado por vejez"), (1141, "AFP"), (1142, "IPS (ExINP)"), (1143, "FONASA / ISAPRE"),
    (1151, "AFC"), (1110, "CCAF"), (1152, "Org. administrador ley 16.744"),
    (1111, "Número cargas familiares legales autorizadas"), (1112, "Número de cargas familiares maternales"),
    (1113, "Número de cargas familiares invalidez"), (1114, "Tramo asignación familiar"),
    *[(1170 + i, f"Rut organización sindical {i}") for i in range(1, 11)],
    (1115, "Número días trabajados en el mes"), (1116, "Número días de licencia médica en el mes"),
    (1117, "Número días de vacaciones en el mes"), (1118, "Subsidio trabajador joven"),
    (1154, "Puesto trabajo pesado"), (1155, "Ahorro previsional voluntario individual"),
    (1157, "Ahorro previsional voluntario colectivo"), (1131, "Indemnización a todo evento (Art. 164)"),
    (1132, "Tasa indemnización a todo evento (Art. 164)"),
    (2101, "Sueldo"), (2102, "Sobresueldo"), (2103, "Comisiones (mensual)"), (2104, "Semana corrida mensual (Art. 45)"),
    (2105, "Participación (mensual)"), (2106, "Gratificación (mensual)"), (2107, "Recargo 30% día domingo (Art. 38)"),
    (2108, "Remuneración variable pagada en vacaciones (Art. 71)"),
    (2109, "Remuneración variable pagada en clausura (Art. 38 DFL 2)"), (2110, "Aguinaldo"),
    (2111, "Bonos u otras remuneraciones fijas mensuales"), (2112, "Tratos (mensual)"),
    (2113, "Bonos u otras remuneraciones variables mensuales o superiores a un mes"),
    (2114, "Ejercicio opción no pactada en contrato (Art. 17 N°8 LIR)"),
    (2115, "Beneficios en especie constitutivos de remuneración"),
    (2116, "Remuneraciones bimestrales (devengo en dos meses)"),
    (2117, "Remuneraciones trimestrales (devengo en tres meses)"),
    (2118, "Remuneraciones cuatrimestral (devengo en cuatro meses)"),
    (2119, "Remuneraciones semestrales (devengo en seis meses)"),
    (2120, "Remuneraciones anuales (devengo en doce meses)"), (2121, "Participación anual (devengo en doce meses)"),
    (2122, "Gratificación anual (devengo en doce meses)"), (2123, "Otras remuneraciones superiores a un mes"),
    (2124, "Pago por horas de trabajo sindical"), (2161, "Sueldo empresarial"),
    (2201, "Subsidio por incapacidad laboral por licencia médica - total mensual"),
    (2202, "Beca de estudio (Art. 17 N°18 LIR)"), (2203, "Gratificaciones de zona (Art. 17 N°27)"),
    (2204, "Otros ingresos no constitutivos de renta (Art. 17 N°29 LIR)"),
    (2301, "Colación total mensual (Art. 41)"), (2302, "Movilización total mensual (Art. 41)"),
    (2303, "Viáticos total mensual (Art. 41)"), (2304, "Asignación de pérdida de caja total mensual (Art. 41)"),
    (2305, "Asignación de desgaste herramienta total mensual (Art. 41)"),
    (2311, "Asignación familiar legal total mensual (Art. 41)"), (2306, "Gastos por causa del trabajo (Art. 41)"),
    (2307, "Gastos por cambio de residencia (Art. 53)"), (2308, "Sala cuna (Art. 203)"),
    (2309, "Asignación trabajo a distancia o teletrabajo"), (2347, "Depósito convenido hasta UF 900"),
    (2310, "Alojamiento por razones de trabajo (Art. 17 N°14 LIR)"),
    (2312, "Asignación de traslación (Art. 17 N°15 LIR)"), (2313, "Indemnización por feriado legal"),
    (2314, "Indemnización años de servicio"), (2315, "Indemnización sustitutiva del aviso previo"),
    (2316, "Indemnización fuero maternal (Art. 163 bis)"), (2331, "Indemnización a todo evento (Art. 164)"),
    (2417, "Indemnizaciones voluntarias tributables"), (2418, "Indemnizaciones contractuales tributables"),
    (3141, "Cotización obligatoria previsional (AFP o IPS)"), (3143, "Cotización obligatoria salud 7%"),
    (3144, "Cotización voluntaria para salud"), (3151, "Cotización AFC - trabajador"),
    (3146, "Cotizaciones técnico extranjero para seguridad social fuera de Chile"),
    (3147, "Descuento depósito convenido hasta UF 900 anual"),
    (3155, "Cotización ahorro previsional voluntario individual modalidad A"),
    (3156, "Cotización ahorro previsional voluntario individual modalidad B hasta UF 50"),
    (3157, "Cotización ahorro previsional voluntario colectivo modalidad A"),
    (3158, "Cotización ahorro previsional voluntario colectivo modalidad B hasta UF 50"),
    (3161, "Impuesto retenido por remuneraciones"), (3162, "Impuesto retenido por indemnizaciones"),
    (3163, "Mayor retención de impuestos solicitada por el trabajador"),
    (3164, "Impuesto retenido por reliquidación remuneraciones devengadas en otros períodos"),
    (3165, "Diferencia de impuesto por reliquidación remuneraciones devengadas en este período"),
    (3166, "Retención préstamo clase media 2020 (Ley 21.252)"), (3167, "Rebaja zona extrema DL 889"),
    *[(3170 + i, f"Cuota sindical {i}") for i in range(1, 11)],
    (3110, "Crédito social CCAF"), (3181, "Cuota vivienda o educación (Art. 58)"),
    (3182, "Crédito cooperativas de ahorro (Art 54. Ley Coop.)"),
    (3183, "Otros descuentos autorizados y solicitados por el trabajador"),
    (3154, "Cotización adicional trabajo pesado - trabajador"), (3184, "Donaciones culturales y de reconstrucción"),
    (3185, "Otros descuentos (Art. 58)"), (3186, "Pensiones de alimentos"), (3187, "Descuento mujer casada (Art. 59)"),
    (3188, "Descuentos por anticipos y préstamos"),
    (4151, "Aporte AFC - empleador"),
    (4152, "Aporte empleador seguro accidentes del trabajo y Ley SANNA (Ley 16.744)"),
    (4131, "Aporte empleador indemnización a todo evento (Art. 164)"),
    (4154, "Aporte adicional trabajo pesado - empleador"),
    (4155, "Aporte empleador seguro invalidez y sobrevivencia"),
    (4157, "Aporte empleador ahorro previsional voluntario colectivo"),
    (5201, "Total haberes"), (5210, "Total haberes imponibles y tributables"),
    (5220, "Total haberes imponibles no tributables"), (5230, "Total haberes no imponibles y no tributables"),
    (5240, "Total haberes no imponibles y tributables"), (5301, "Total descuentos"),
    (5361, "Total descuentos impuestos a las remuneraciones"), (5362, "Total descuentos impuestos por indemnizaciones"),
    (5341, "Total descuentos por cotizaciones del trabajador"), (5302, "Total otros descuentos"),
    (5410, "Total aportes empleador"), (5501, "Total líquido"), (5502, "Total indemnizaciones"),
    (5564, "Total indemnizaciones tributables"), (5565, "Total indemnizaciones no tributables"),
]
# Columnas obligatorias: se informan con 0 si no hay monto (las opcionales quedan vacías).
OBLIGATORIAS_LRE = {1101, 1102, 1105, 1106, 1170, 1146, 1107, 1108, 1109, 1141, 1142, 1143, 1151, 1110, 1152, 1115,
                    1118, 1155, 1157, 1131, 2101, 3141, 3143, 3161, 4152, 4155, 5201, 5210, 5220, 5230, 5240, 5301,
                    5361, 5341, 5302, 5410, 5501, 5564}


def _num(valor):
    v = float(valor)
    return str(int(v)) if v == int(v) else f"{v:g}".replace(".", ",")


def fila_lre(liq):
    t, k, soc = liq.trabajador, liq.calculo, liq.proceso.sociedad
    cotiza_afp = t.afp in AFPS and not t.pensionado
    v = {
        1101: t.rut.upper(), 1102: t.fecha_ingreso.strftime("%d/%m/%Y"),
        1105: t.region_servicios, 1106: t.comuna_servicios, 1170: 1, 1146: 0,
        1107: 201 if t.jornada_parcial else 101, 1108: 0, 1109: 1 if t.pensionado else 0,
        1141: AFPS[t.afp][1] if cotiza_afp else 100, 1142: 0, 1143: SALUDES[t.salud][1],
        1151: 0 if t.pensionado else 1, 1110: soc.remu_ccaf, 1152: soc.remu_mutual,
        1115: _num(k["dias"]), 1118: 0, 1155: 0, 1157: 0, 1131: 0,
        2101: k["sueldo"], 2106: k["gratificacion"], 2301: k["colacion"], 2302: k["movilizacion"],
        2311: k["asignacion"],
        3141: k["afp"], 3143: k["salud_legal"], 3144: k["salud_adicional"], 3151: k["afc_trabajador"],
        3161: k["impuesto"],
        4151: k["afc_empleador"], 4152: k["accidentes"],
        # Mientras la DT no cree códigos propios, los aportes de la reforma de pensiones se informan junto al SIS.
        4155: k["sis"] + k["expectativa_vida"] + k["rentabilidad_protegida"] + k["capitalizacion"],
    }
    if t.fecha_finiquito and t.fecha_finiquito <= limites_mes(liq.proceso.periodo)[1]:
        v[1103] = t.fecha_finiquito.strftime("%d/%m/%Y")
        v[1104] = t.causal_termino
    if t.cargas:
        v[1111], v[1112], v[1113], v[1114] = t.cargas_simples, t.cargas_maternales, t.cargas_invalidas, k["tramo"]
    if liq.dias_licencia:
        v[1116] = _num(liq.dias_licencia)
    if liq.dias_vacaciones:
        v[1117] = _num(liq.dias_vacaciones)
    if k["horas_extra"]:
        v[2102] = k["horas_extra"]
    for nombre, monto, tipo in k["bonos"]:
        codigo = int(LRE_ITEM.get(tipo, "2111"))
        v[codigo] = v.get(codigo, 0) + monto
    no_imp_otros = sum(m for _, m in k["no_imponibles"])
    if no_imp_otros:
        v[2306] = no_imp_otros
    for nombre, monto, tipo in k["otros"]:
        codigo = int(LRE_ITEM.get(tipo, "3183"))
        v[codigo] = v.get(codigo, 0) + monto
    no_imponibles = k["colacion"] + k["movilizacion"] + k["asignacion"] + no_imp_otros
    v.update({5201: k["total_haberes"], 5210: k["imponible"], 5220: 0, 5230: no_imponibles, 5240: 0,
              5301: k["total_descuentos"], 5361: k["impuesto"], 5341: k["legales"], 5302: k["otros_descuentos"],
              5410: k["aportes"], 5501: k["liquido"], 5564: 0})
    fila = []
    for codigo, _ in COLUMNAS_LRE:
        valor = v.get(codigo)
        if valor in (None, "") or (valor == 0 and codigo not in OBLIGATORIAS_LRE):
            fila.append("")
        else:
            fila.append(str(valor))
    return fila


def archivo_lre(proceso):
    encabezado = [f"{nombre}({codigo})" for codigo, nombre in COLUMNAS_LRE]
    filas = [";".join(encabezado)]
    for liq in proceso.liquidaciones.select_related("trabajador", "proceso__sociedad"):
        filas.append(";".join(fila_lre(liq)))
    return ("\r\n".join(filas) + "\r\n").encode("cp1252", errors="replace")


def nombre_lre(proceso):
    rut = proceso.sociedad.rut.split("-")[0]
    return f"{rut}_{proceso.periodo.replace('-', '')}.csv"


# ------------------------------------------------------------------ Libro de remuneraciones (Excel)

ENCABEZADOS_LIBRO = ["RUT", "Nombre", "Cargo", "Días", "Sueldo base", "Horas extra", "Bonos imponibles",
                     "Gratificación", "Total imponible", "Colación", "Movilización", "Asignación familiar",
                     "Otros no imponibles", "Total haberes", "AFP", "Salud", "Seguro cesantía", "Impuesto único",
                     "Otros descuentos", "Total descuentos", "Líquido", "SIS", "Expectativa de vida",
                     "Rentabilidad protegida", "Cuenta individual 0,1 %", "Cesantía empleador", "Accidentes",
                     "Costo empresa"]


def filas_libro(proceso):
    filas = []
    for liq in proceso.liquidaciones.select_related("trabajador"):
        t, k = liq.trabajador, liq.calculo
        filas.append([formatear_rut(t.rut), t.nombre, t.cargo, k["dias"], k["sueldo"], k["horas_extra"],
                      sum(m for _, m, _ in k["bonos"]), k["gratificacion"], k["imponible"], k["colacion"],
                      k["movilizacion"], k["asignacion"], sum(m for _, m in k["no_imponibles"]), k["total_haberes"],
                      k["afp"], k["salud"], k["afc_trabajador"], k["impuesto"], k["otros_descuentos"],
                      k["total_descuentos"], k["liquido"], k["sis"], k["expectativa_vida"],
                      k["rentabilidad_protegida"], k["capitalizacion"], k["afc_empleador"], k["accidentes"],
                      k["costo_empresa"]])
    if filas:
        filas.append(["", "TOTAL", "", ""] + [sum(f[i] for f in filas) for i in range(4, len(ENCABEZADOS_LIBRO))])
    return filas
