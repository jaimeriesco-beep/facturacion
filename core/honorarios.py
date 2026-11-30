"""Boletas de honorarios electrónicas recibidas, desde el SII.

En sii.cl → Servicios online → Boletas de honorarios electrónicas → Receptor de boletas →
«Consultar boletas recibidas» → Informe mensual (o anual), se puede usar «Ver informe como
planilla electrónica» (Excel) o imprimir el informe como PDF. Ambos traen por boleta: N°,
estado (VIG/ANU), fecha, RUT y nombre del emisor, sociedad profesional, monto bruto, retenido
y pagado (líquido). Se aceptan esos formatos y también CSV.
"""
import csv
import html
import io
import re
from datetime import timedelta
from html.parser import HTMLParser

from django.core.exceptions import ValidationError
from django.db import transaction

from .compras import ErrorRCV, _clave, _decodificar, _fecha, _monto
from .models import BOLETA_HONORARIOS, Compra, Proveedor, categorias_de
from .utils import normalizar_rut

COLUMNAS = {
    "folio": ["n", "no", "nro", "numero", "n boleta", "numero boleta", "folio"],
    "estado": ["estado"],
    "fecha": ["fecha", "fecha boleta", "fecha emision"],
    "rut": ["rut", "rut emisor"],
    "nombre": ["nombre o razon social", "nombre", "razon social", "nombre emisor"],
    "bruto": ["brutos", "bruto", "monto bruto", "honorario bruto"],
    # «Retención de terceros» es la que retiene quien recibe la boleta (la empresa, que la paga en su
    # F29). La «retención contribuyente» la declara y paga quien emitió la boleta, como PPM: para la
    # empresa no es retención y le paga el bruto completo.
    "retenido": ["retenido", "retencion de terceros", "retencion receptor", "retencion", "monto retenido"],
    "pagado": ["pagado", "total liquido", "liquido", "monto liquido", "a pagar"],
}
OBLIGATORIAS = ["folio", "fecha", "rut", "bruto"]


class _Tablas(HTMLParser):
    """Filas de las tablas de un HTML (el «Excel» del SII suele ser una tabla HTML)."""

    def __init__(self):
        super().__init__()
        self.filas, self._fila, self._celda = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._fila = []
        elif tag in ("td", "th") and self._fila is not None:
            self._celda = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._fila is not None and self._celda is not None:
            self._fila.append(" ".join("".join(self._celda).split()))
            self._celda = None
        elif tag == "tr" and self._fila is not None:
            self.filas.append(self._fila)
            self._fila = None

    def handle_data(self, data):
        if self._celda is not None:
            self._celda.append(data)


def _filas(contenido):
    if contenido[:2] == b"PK":
        from .banco import _filas_excel
        return _filas_excel(contenido)[1]
    if contenido[:4] == b"\xd0\xcf\x11\xe0":
        from .banco import ErrorCartola, _filas_xls
        try:
            return _filas_xls(contenido)
        except ErrorCartola as e:
            raise ErrorRCV(str(e))
    if contenido[:5] == b"%PDF-":
        return None
    texto = _decodificar(contenido)
    if re.search(r"<t[rd][\s>]", texto, re.I):
        lector = _Tablas()
        lector.feed(texto)
        return [[html.unescape(c) for c in f] for f in lector.filas]
    lineas = [l for l in texto.splitlines() if l.strip()]
    if not lineas:
        raise ErrorRCV("El archivo está vacío.")
    muestra = "\n".join(lineas[:5])
    separador = max(("\t", ";", ","), key=muestra.count)
    return list(csv.reader(io.StringIO("\n".join(lineas)), delimiter=separador))


_RE_PDF = re.compile(
    r"(?:^|\s)(\d{1,10})\s+(VIG\w*|ANU\w*|NUL\w*)\s+(\d{2}/\d{2}/\d{4})\s+([\d.]{7,11}-[\dkK])\s+(.+?)\s+"
    r"(SI|NO)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)", re.I)


def _leer_pdf(contenido):
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(contenido)) as pdf:
            texto = "\n".join((p.extract_text() or "") for p in pdf.pages)
    except Exception:
        raise ErrorRCV("No pude abrir el PDF.")
    texto = texto.replace("−", "-").replace("–", "-")
    if re.search(r"BOLETA DE HONORARIOS", texto) and re.search(r"N\s*°\s*\d+", texto) and not _RE_PDF.search(texto):
        return [_boleta_individual(texto)]
    filas = []
    for n, linea in enumerate(texto.splitlines(), start=1):
        if m := _RE_PDF.search(linea):
            folio, estado, fecha, rut, nombre, _, bruto, retenido, pagado = m.groups()
            filas.append({"folio": folio, "estado": estado, "fecha": fecha, "rut": rut, "nombre": nombre,
                          "bruto": bruto, "retenido": retenido, "pagado": pagado, "_linea": n})
    if not filas:
        raise ErrorRCV("El PDF no parece un informe de boletas de honorarios recibidas del SII.")
    return filas


MESES_SII = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
             "octubre", "noviembre", "diciembre"]


class InformeAnual(Exception):
    """El archivo es el informe ANUAL (totales por mes, sin el detalle de cada boleta)."""

    def __init__(self, anio, meses, rut=None):
        super().__init__("informe anual")
        self.anio, self.meses, self.rut = anio, meses, rut


def _informe_anual(filas):
    """Si son los totales por mes del informe anual, los devuelve; si no, None."""
    texto = " ".join(_clave(str(c)) for f in filas[:4] for c in f)
    if "periodos" not in texto or "honorario bruto" not in texto:
        return None
    anio = rut = None
    if m := re.search(r"ano (20\d\d)", texto):
        anio = int(m.group(1))
    if m := re.search(r"rut (\d{7,8}) ?([\dk])", texto):
        rut = f"{m.group(1)}-{m.group(2).upper()}"
    # La fila de encabezado tiene «Emisiones» agrupando Vigentes/Anuladas: los datos traen una celda más.
    meses = []
    for f in filas:
        nombre = _clave(str(f[0])) if f else ""
        if nombre in MESES_SII and len(f) >= 7:
            valores = [_monto(str(x)) if str(x).strip() else 0 for x in f[1:7]]
            vigentes, anuladas, bruto, terceros, del_emisor, _ = valores
            meses.append({"mes": MESES_SII.index(nombre) + 1, "vigentes": vigentes, "anuladas": anuladas,
                          "bruto": bruto, "retencion": terceros, "retencion_emisor": del_emisor,
                          "liquido": bruto - terceros})
    return (anio, meses, rut) if meses else None


MESES_LARGOS = {m: i for i, m in enumerate(["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
                                             "septiembre", "octubre", "noviembre", "diciembre"], start=1)}


def _boleta_individual(texto):
    """Una boleta de honorarios en PDF, tal como se descarga del SII (con el nombre del emisor)."""
    lineas = [l.strip() for l in texto.splitlines() if l.strip()]
    i = next(i for i, l in enumerate(lineas) if "BOLETA DE HONORARIOS" in l)
    nombre = re.sub(r"\s*ELECTR[OÓ]NICA\s*$", "", lineas[i + 1] if i + 1 < len(lineas) else "", flags=re.I).strip()
    folio = re.search(r"N\s*°\s*(\d+)", texto).group(1)
    rut = re.search(r"RUT:\s*([\d.]+\s*-\s*[\dkK])", texto)
    receptor = re.search(r"Se[ñn]or\(es\):.*?Rut:\s*([\d.]+\s*-\s*[\dkK])", texto, re.S)
    fecha = re.search(r"Fecha:\s*(\d{1,2}) de (\w+) de (\d{4})", texto)
    bruto = re.search(r"Total Honorarios\s*:?\s*\$?\s*:?\s*([\d.]+)", texto)
    retenido = re.search(r"Impto\.?\s*Retenido\s*:?\s*\$?\s*:?\s*([\d.]+)", texto, re.I)
    if not (rut and fecha and bruto):
        raise ErrorRCV("No pude leer el RUT, la fecha o el monto de la boleta.")
    mes = MESES_LARGOS.get(fecha.group(2).lower())
    if not mes:
        raise ErrorRCV(f"Fecha no válida en la boleta: {fecha.group(0)}.")
    return {"folio": folio, "estado": "VIG", "fecha": f"{int(fecha.group(1)):02d}/{mes:02d}/{fecha.group(3)}",
            "rut": rut.group(1).replace(" ", ""), "nombre": nombre, "bruto": bruto.group(1),
            # Si el emisor declara él mismo el PPM, la empresa no retiene y paga el bruto completo.
            "retenido": retenido.group(1) if retenido else "0", "pagado": "",
            "receptor": receptor.group(1).replace(" ", "") if receptor else "", "_linea": 1}


def leer(contenido):
    """Boletas del archivo como diccionarios con las claves de COLUMNAS."""
    filas = _filas(contenido)
    if filas is None:
        return _leer_pdf(contenido)
    if anual := _informe_anual(filas):
        raise InformeAnual(*anual)
    for i, fila in enumerate(filas):
        encabezado = [_clave(str(c)) for c in fila]
        if "rut" in encabezado and any(n in encabezado for n in COLUMNAS["bruto"]):
            break
    else:
        raise ErrorRCV("El archivo no parece un informe de boletas de honorarios recibidas del SII "
                       "(no encontré las columnas RUT y Brutos).")
    posicion = {}
    for campo, nombres in COLUMNAS.items():
        for n in nombres:
            if n in encabezado:
                posicion[campo] = encabezado.index(n)
                break
    faltan = [c for c in OBLIGATORIAS if c not in posicion]
    if faltan:
        raise ErrorRCV("Faltan columnas en el informe: " + ", ".join(faltan) + ".")
    resultado = []
    for numero, fila in enumerate(filas[i + 1:], start=i + 2):
        valor = {campo: (str(fila[p]).strip() if p < len(fila) else "") for campo, p in posicion.items()}
        if not re.sub(r"\D", "", valor["folio"]) or not valor["rut"].strip():
            continue                       # totales, líneas en blanco, notas al pie
        valor["_linea"] = numero
        resultado.append(valor)
    return resultado


@transaction.atomic
def importar(sociedad, contenido):
    """Crea o actualiza las boletas de honorarios recibidas. Devuelve un resumen."""
    categorias_de(sociedad)
    r = {"nuevas": 0, "actualizadas": 0, "sin_cambios": 0, "anuladas": 0, "proveedores_nuevos": 0,
         "bruto": 0, "retenido": 0, "errores": [], "periodos": set()}
    filas = leer(contenido)
    if contenido[:5] != b"%PDF-" and sociedad.rut:
        cabecera = _decodificar(contenido[:3000]) if contenido[:2] not in (b"PK", b"\xd0\xcf") else ""
        if m := re.search(r"Contribuyente:.{0,200}?RUT\s*:\s*(\d{7,8})-?([\dkK])", cabecera, re.S | re.I):
            rut = f"{m.group(1)}-{m.group(2).upper()}"
            if rut != sociedad.rut:
                raise ErrorRCV(f"El informe es de otro RUT ({rut}), no de {sociedad}. "
                               "Cambia de sociedad arriba antes de subirlo.")
    for f in filas:
        if f.get("receptor") and sociedad.rut:
            try:
                receptor = normalizar_rut(f["receptor"])
            except ValidationError:
                receptor = ""
            if receptor and receptor != sociedad.rut:
                raise ErrorRCV(f"La boleta está emitida a otro RUT ({receptor}), no a {sociedad}. "
                               "Cambia de sociedad arriba antes de subirla.")
    for f in filas:
        try:
            folio = int(re.sub(r"\D", "", f["folio"]))
            fecha = f["fecha"]
            fecha = fecha.date() if hasattr(fecha, "date") else _fecha(str(fecha))
            try:
                rut = normalizar_rut(f["rut"])
            except ValidationError:
                raise ValueError(f"RUT «{f['rut']}» no válido")
            bruto = _monto(str(f["bruto"]))
            retenido = _monto(str(f.get("retenido") or 0))
            pagado = bruto - retenido          # lo que se le paga a quien emitió la boleta
            if not folio or not fecha or not bruto:
                raise ValueError("falta el número, la fecha o el monto")
        except (ValueError, TypeError) as e:
            r["errores"].append(f"Línea {f['_linea']}: {e}.")
            continue
        anulada = (f.get("estado") or "").strip().upper()[:3] in ("ANU", "NUL")
        proveedor, creado = Proveedor.objects.get_or_create(
            sociedad=sociedad, rut=rut, defaults={"razon_social": (f.get("nombre") or rut)[:100]})
        r["proveedores_nuevos"] += creado
        nombre = (f.get("nombre") or "").strip()
        if not creado and len(nombre) > len(proveedor.razon_social) \
                and nombre.upper().startswith(proveedor.razon_social.upper()):
            proveedor.razon_social = nombre[:100]      # el informe del SII corta los nombres largos
            proveedor.save(update_fields=["razon_social"])
        campos = {"fecha_emision": fecha, "periodo": f"{fecha:%Y-%m}", "exento": bruto, "neto": 0, "iva": 0,
                  "retencion": retenido, "total": pagado, "estado_rcv": "anulada" if anulada else "registro"}
        compra = Compra.objects.filter(sociedad=sociedad, proveedor=proveedor, tipo=BOLETA_HONORARIOS,
                                       folio=folio).first()
        if compra is None:
            if anulada:
                r["anuladas"] += 1
                continue                   # anulada y nunca cargada: no hay nada que registrar
            Compra.objects.create(sociedad=sociedad, proveedor=proveedor, tipo=BOLETA_HONORARIOS, folio=folio,
                                  origen="bhe", categoria=proveedor.categoria or _categoria_honorarios(sociedad),
                                  fecha_vencimiento=fecha + timedelta(days=proveedor.dias_pago), **campos)
            r["nuevas"] += 1
        else:
            cambios = {k: v for k, v in campos.items() if getattr(compra, k) != v}
            if cambios:
                for k, v in cambios.items():
                    setattr(compra, k, v)
                compra.save(update_fields=list(cambios))
                r["anuladas" if anulada else "actualizadas"] += 1
            else:
                r["sin_cambios"] += 1
        if not anulada:
            r["bruto"] += bruto
            r["retenido"] += retenido
            r["periodos"].add(f"{fecha:%Y-%m}")
    r["periodos"] = sorted(r["periodos"])
    return r


def _categoria_honorarios(sociedad):
    return (sociedad.categorias_gasto.filter(nombre__icontains="honorario").first()
            or sociedad.categorias_gasto.filter(nombre="Servicios profesionales").first())


def comparar_anual(sociedad, anio, meses):
    """Compara los totales por mes del informe anual del SII con lo registrado en la app."""
    if anio is None:
        anio = max((c.fecha_emision.year for c in sociedad.compras.filter(tipo=BOLETA_HONORARIOS)), default=None)
    filas = []
    for m in meses:
        app = Compra.objects.filter(sociedad=sociedad, tipo=BOLETA_HONORARIOS, fecha_emision__year=anio,
                                    fecha_emision__month=m["mes"]).exclude(estado_rcv="anulada")
        n = app.count()
        bruto = sum(c.exento for c in app)
        retencion = sum(c.retencion for c in app)
        if not (m["vigentes"] or n):
            continue
        filas.append({**m, "nombre": f"{MESES_SII[m['mes'] - 1].capitalize()} {anio or ''}".strip(),
                      "app_n": n, "app_bruto": bruto, "app_retencion": retencion,
                      "cuadra": n == m["vigentes"] and bruto == m["bruto"] and retencion == m["retencion"],
                      "faltan": n < m["vigentes"]})
    return filas
