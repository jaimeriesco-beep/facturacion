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
    "retenido": ["retenido", "retencion", "monto retenido"],
    "pagado": ["pagado", "liquido", "monto liquido", "a pagar"],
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
    filas = []
    for n, linea in enumerate(texto.splitlines(), start=1):
        if m := _RE_PDF.search(linea):
            folio, estado, fecha, rut, nombre, _, bruto, retenido, pagado = m.groups()
            filas.append({"folio": folio, "estado": estado, "fecha": fecha, "rut": rut, "nombre": nombre,
                          "bruto": bruto, "retenido": retenido, "pagado": pagado, "_linea": n})
    if not filas:
        raise ErrorRCV("El PDF no parece un informe de boletas de honorarios recibidas del SII.")
    return filas


def leer(contenido):
    """Boletas del archivo como diccionarios con las claves de COLUMNAS."""
    filas = _filas(contenido)
    if filas is None:
        return _leer_pdf(contenido)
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
    for f in leer(contenido):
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
            pagado = _monto(str(f.get("pagado") or 0)) or bruto - retenido
            if not folio or not fecha or not bruto:
                raise ValueError("falta el número, la fecha o el monto")
        except (ValueError, TypeError) as e:
            r["errores"].append(f"Línea {f['_linea']}: {e}.")
            continue
        anulada = (f.get("estado") or "").strip().upper()[:3] in ("ANU", "NUL")
        proveedor, creado = Proveedor.objects.get_or_create(
            sociedad=sociedad, rut=rut, defaults={"razon_social": (f.get("nombre") or rut)[:100]})
        r["proveedores_nuevos"] += creado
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
