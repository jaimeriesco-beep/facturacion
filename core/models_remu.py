"""Remuneraciones: trabajadores, parámetros previsionales del mes y liquidaciones de sueldo.

Los modelos se importan desde core.models (al final), para que Django los registre en la app «core».
"""
from datetime import date
from decimal import Decimal

from django.db import models

from .utils import MESES, formatear_rut, normalizar_rut

# ------------------------------------------------------------------ códigos (Previred y LRE)
# AFP: (código Previred, código LRE, nombre)
AFPS = {
    "capital": ("33", "31", "Capital"), "cuprum": ("03", "13", "Cuprum"), "habitat": ("05", "14", "Habitat"),
    "modelo": ("34", "103", "Modelo"), "planvital": ("29", "11", "PlanVital"), "provida": ("08", "6", "ProVida"),
    "uno": ("35", "19", "Uno"),
}
SIN_AFP = "ninguna"
OPCIONES_AFP = [(k, v[2]) for k, v in AFPS.items()] + [(SIN_AFP, "No cotiza en AFP (pensionado u otro)")]

# Salud: (código Previred, código LRE, nombre)
SALUDES = {
    "fonasa": ("07", "102", "Fonasa"), "banmedica": ("01", "3", "Banmédica"), "consalud": ("02", "9", "Consalud"),
    "vidatres": ("03", "12", "Vida Tres"), "colmena": ("04", "4", "Colmena"), "cruzblanca": ("05", "1", "Cruz Blanca"),
    "masvida": ("10", "43", "Nueva Masvida"), "fundacion": ("12", "40", "Fundación"),
    "cruzdelnorte": ("25", "38", "Cruz del Norte"), "esencial": ("28", "44", "Esencial"),
}
OPCIONES_SALUD = [(k, v[2]) for k, v in SALUDES.items()]

MUTUALES = [(0, "ISL (sin mutual)"), (1, "ACHS"), (2, "Mutual de Seguridad CChC"), (3, "IST")]
CCAFS = [(0, "Sin caja de compensación"), (1, "Los Andes"), (2, "La Araucana"), (3, "Los Héroes"),
         (4, "18 de Septiembre")]
REGIONES = [(13, "Metropolitana"), (1, "Tarapacá"), (2, "Antofagasta"), (3, "Atacama"), (4, "Coquimbo"),
            (5, "Valparaíso"), (6, "O'Higgins"), (7, "Maule"), (16, "Ñuble"), (8, "Biobío"), (9, "Araucanía"),
            (14, "Los Ríos"), (10, "Los Lagos"), (11, "Aysén"), (12, "Magallanes"), (15, "Arica y Parinacota")]
# Comunas de la Región Metropolitana (código de la tabla de la Dirección del Trabajo); se puede escribir otro.
COMUNAS_RM = {
    "13101": "Santiago", "13102": "Cerrillos", "13103": "Cerro Navia", "13104": "Conchalí", "13105": "El Bosque",
    "13106": "Estación Central", "13107": "Huechuraba", "13108": "Independencia", "13109": "La Cisterna",
    "13110": "La Florida", "13111": "La Granja", "13112": "La Pintana", "13113": "La Reina", "13114": "Las Condes",
    "13115": "Lo Barnechea", "13116": "Lo Espejo", "13117": "Lo Prado", "13118": "Macul", "13119": "Maipú",
    "13120": "Ñuñoa", "13121": "Pedro Aguirre Cerda", "13122": "Peñalolén", "13123": "Providencia",
    "13124": "Pudahuel", "13125": "Quilicura", "13126": "Quinta Normal", "13127": "Recoleta", "13128": "Renca",
    "13129": "San Joaquín", "13130": "San Miguel", "13131": "San Ramón", "13132": "Vitacura",
    "13201": "Puente Alto", "13202": "Pirque", "13203": "San José de Maipo", "13301": "Colina", "13302": "Lampa",
    "13303": "Tiltil", "13401": "San Bernardo", "13402": "Buin", "13403": "Calera de Tango", "13404": "Paine",
    "13501": "Melipilla", "13601": "Talagante", "13602": "El Monte", "13603": "Isla de Maipo",
    "13604": "Padre Hurtado", "13605": "Peñaflor",
}
CAUSALES = [
    ("", "—"), ("3", "Art. 159 N°1: mutuo acuerdo"), ("4", "Art. 159 N°2: renuncia"), ("5", "Art. 159 N°3: muerte"),
    ("6", "Art. 159 N°4: vencimiento del plazo"), ("7", "Art. 159 N°5: conclusión de la obra o servicio"),
    ("8", "Art. 159 N°6: caso fortuito o fuerza mayor"), ("18", "Art. 161: necesidades de la empresa"),
    ("19", "Art. 161: desahucio"), ("24", "Art. 160 N°1 a): falta de probidad"),
    ("13", "Art. 160 N°4: abandono del trabajo"), ("14", "Art. 160 N°5: actos que afecten la seguridad"),
    ("16", "Art. 160 N°7: incumplimiento grave"), ("11", "Art. 160 N°2: negociaciones prohibidas"),
    ("12", "Art. 160 N°3: no concurrencia"), ("15", "Art. 160 N°6: perjuicio material"),
]


def tabla_impuesto():
    """Impuesto único de segunda categoría, mensual (art. 43 LIR): (hasta en UTM, factor, rebaja en UTM)."""
    return [(Decimal("13.5"), Decimal("0"), Decimal("0")), (Decimal("30"), Decimal("0.04"), Decimal("0.54")),
            (Decimal("50"), Decimal("0.08"), Decimal("1.74")), (Decimal("70"), Decimal("0.135"), Decimal("4.49")),
            (Decimal("90"), Decimal("0.23"), Decimal("11.14")), (Decimal("120"), Decimal("0.304"), Decimal("17.8")),
            (Decimal("310"), Decimal("0.35"), Decimal("23.32")), (None, Decimal("0.4"), Decimal("38.82"))]


def periodo_texto(periodo):
    anio, mes = periodo.split("-")
    return f"{MESES[int(mes) - 1]} {anio}"


class ParametrosRemuneraciones(models.Model):
    """Indicadores previsionales de un mes (los que publica Previred), comunes a todas las sociedades."""
    periodo = models.CharField(max_length=7, unique=True)                 # AAAA-MM de las remuneraciones
    uf = models.DecimalField("UF (último día del mes)", max_digits=9, decimal_places=2)
    utm = models.PositiveIntegerField("UTM del mes")
    imm = models.PositiveIntegerField("Ingreso mínimo mensual")
    tope_afp_uf = models.DecimalField("Tope imponible AFP y salud (UF)", max_digits=6, decimal_places=2,
                                      default=Decimal("90"))
    tope_afc_uf = models.DecimalField("Tope imponible seguro de cesantía (UF)", max_digits=6, decimal_places=2,
                                      default=Decimal("135.2"))
    # Tasa AFP de cargo del trabajador (10 % + comisión), por AFP, en %.
    tasas_afp = models.JSONField("Tasas AFP del trabajador (%)", default=dict)
    sis = models.DecimalField("SIS (%)", max_digits=5, decimal_places=2, default=Decimal("1.79"))
    capitalizacion_empleador = models.DecimalField("Aporte empleador a la cuenta individual (%)", max_digits=5,
                                                   decimal_places=2, default=Decimal("0.1"))
    rentabilidad_protegida = models.DecimalField("Cotización con rentabilidad protegida (%)", max_digits=5,
                                                 decimal_places=2, default=Decimal("0.9"))
    expectativa_vida = models.DecimalField("Compensación por expectativa de vida (%)", max_digits=5,
                                           decimal_places=2, default=Decimal("0.71"))
    afc_indefinido_trabajador = models.DecimalField("Cesantía indefinido, trabajador (%)", max_digits=4,
                                                    decimal_places=2, default=Decimal("0.6"))
    afc_indefinido_empleador = models.DecimalField("Cesantía indefinido, empleador (%)", max_digits=4,
                                                   decimal_places=2, default=Decimal("2.4"))
    afc_plazo_fijo_empleador = models.DecimalField("Cesantía plazo fijo u obra, empleador (%)", max_digits=4,
                                                   decimal_places=2, default=Decimal("3"))
    afc_11_anios_empleador = models.DecimalField("Cesantía indefinido con 11 años o más, empleador (%)",
                                                 max_digits=4, decimal_places=2, default=Decimal("0.8"))
    # Asignación familiar: [[renta hasta, monto], ...]; la última fila es «sin derecho».
    asignacion_familiar = models.JSONField("Asignación familiar", default=list)
    revisado = models.BooleanField("Revisado contra Previred", default=False)

    class Meta:
        ordering = ["-periodo"]

    def __str__(self):
        return periodo_texto(self.periodo)

    @property
    def tope_afp(self):
        return int(self.tope_afp_uf * self.uf)

    @property
    def tope_afc(self):
        return int(self.tope_afc_uf * self.uf)

    @property
    def tope_gratificacion(self):
        """Gratificación del art. 50: tope mensual de 4,75 ingresos mínimos al año, sin decimales
        (con $553.553: $219.114, la cifra que publica la Dirección del Trabajo)."""
        return int(Decimal("4.75") * self.imm / 12)

    def tramo_asignacion(self, renta):
        for letra, (hasta, monto) in zip("ABC", self.asignacion_familiar[:3]):
            if renta <= hasta:
                return letra, monto
        return "D", 0

    def monto_asignacion(self, tramo):
        if tramo in "ABC" and tramo:
            return self.asignacion_familiar["ABC".index(tramo)][1]
        return 0


VALORES_NOVIEMBRE_2026 = {
    # Previred, indicadores de noviembre de 2026 (remuneraciones de noviembre, pagadas en diciembre).
    "uf": Decimal("41439.89"), "utm": 72440, "imm": 553553,
    "tasas_afp": {"capital": "11.44", "cuprum": "11.44", "habitat": "11.27", "planvital": "11.16",
                  "provida": "11.45", "modelo": "10.58", "uno": "10.46"},
    "asignacion_familiar": [[649039, 22601], [947990, 13870], [1478539, 4382]],
}


def parametros_de(periodo, crear=True):
    """Parámetros del mes; si no existen, copia los del último mes registrado y quedan «por revisar»."""
    p = ParametrosRemuneraciones.objects.filter(periodo=periodo).first()
    if p or not crear:
        return p
    anterior = ParametrosRemuneraciones.objects.filter(periodo__lt=periodo).first() \
        or ParametrosRemuneraciones.objects.order_by("periodo").first()
    if anterior:
        anterior.pk = None
        anterior.periodo, anterior.revisado = periodo, False
        anterior.save()
        return anterior
    p = ParametrosRemuneraciones(periodo=periodo, revisado=periodo == "2026-11", **VALORES_NOVIEMBRE_2026)
    if periodo >= "2026-12":
        p.utm = 72802                     # UTM de diciembre de 2026 (SII)
    p.save()
    return p


class Trabajador(models.Model):
    INDEFINIDO, PLAZO_FIJO, OBRA = "indefinido", "plazo_fijo", "obra"
    CONTRATOS = [(INDEFINIDO, "Indefinido"), (PLAZO_FIJO, "Plazo fijo"), (OBRA, "Por obra o faena")]
    GRATIFICACIONES = [("art50", "Art. 50: 25 % mensual con tope de 4,75 ingresos mínimos al año"),
                       ("ninguna", "Sin gratificación mensual (art. 47 o pactada aparte)")]

    sociedad = models.ForeignKey("core.Sociedad", on_delete=models.CASCADE, related_name="trabajadores")
    rut = models.CharField("RUT", max_length=12)
    nombres = models.CharField(max_length=60)
    apellido_paterno = models.CharField("Apellido paterno", max_length=40)
    apellido_materno = models.CharField("Apellido materno", max_length=40, blank=True)
    sexo = models.CharField(max_length=1, choices=[("F", "Femenino"), ("M", "Masculino")])
    fecha_nacimiento = models.DateField("Fecha de nacimiento", null=True, blank=True)
    nacionalidad = models.CharField(max_length=30, default="Chilena")
    direccion = models.CharField("Dirección", max_length=100, blank=True)
    comuna = models.CharField(max_length=40, blank=True)
    email = models.EmailField("Correo", blank=True, help_text="Aquí le llega su liquidación de sueldo.")
    telefono = models.CharField("Teléfono", max_length=20, blank=True)
    # Contrato
    cargo = models.CharField(max_length=60)
    area = models.CharField("Área o centro de costo", max_length=40, blank=True)
    fecha_ingreso = models.DateField("Fecha de ingreso")
    tipo_contrato = models.CharField("Tipo de contrato", max_length=10, choices=CONTRATOS, default=INDEFINIDO)
    fecha_termino_contrato = models.DateField("Término del plazo fijo", null=True, blank=True)
    horas_semanales = models.DecimalField("Horas semanales", max_digits=4, decimal_places=1, default=Decimal("42"),
                                          help_text="Jornada ordinaria: 42 horas desde el 26 de abril de 2026.")
    jornada_parcial = models.BooleanField("Jornada parcial (art. 40 bis)", default=False)
    sueldo_base = models.PositiveIntegerField("Sueldo base mensual")
    gratificacion = models.CharField("Gratificación", max_length=8, choices=GRATIFICACIONES, default="art50")
    colacion = models.PositiveIntegerField("Colación mensual", default=0)
    movilizacion = models.PositiveIntegerField("Movilización mensual", default=0)
    region_servicios = models.PositiveSmallIntegerField("Región donde trabaja", choices=REGIONES, default=13)
    comuna_servicios = models.CharField("Comuna donde trabaja (código)", max_length=5, default="13101",
                                        help_text="Código de la Dirección del Trabajo, p. ej. 13128 Renca.")
    # Previsión
    afp = models.CharField("AFP", max_length=10, choices=OPCIONES_AFP, default="habitat")
    salud = models.CharField("Salud", max_length=12, choices=OPCIONES_SALUD, default="fonasa")
    isapre_plan = models.DecimalField("Plan de isapre", max_digits=9, decimal_places=3, default=0,
                                      help_text="Valor del plan pactado. Vacío o 0: solo el 7 %.")
    isapre_plan_en_uf = models.BooleanField("El plan está en UF", default=True)
    isapre_fun = models.CharField("N° de FUN", max_length=16, blank=True)
    pensionado = models.BooleanField("Pensionado por vejez", default=False,
                                     help_text="No cotiza AFP ni seguro de cesantía; sí salud.")
    cargas_simples = models.PositiveSmallIntegerField("Cargas familiares", default=0)
    cargas_maternales = models.PositiveSmallIntegerField("Cargas maternales", default=0)
    cargas_invalidas = models.PositiveSmallIntegerField("Cargas por invalidez", default=0)
    tramo_asignacion = models.CharField(
        "Tramo de asignación familiar", max_length=1, blank=True,
        choices=[("", "Calcular según su renta"), ("A", "A"), ("B", "B"), ("C", "C"), ("D", "D (sin derecho)")])
    # Pago
    banco = models.CharField(max_length=40, blank=True)
    tipo_cuenta = models.CharField("Tipo de cuenta", max_length=20, blank=True,
                                   choices=[("", "—"), ("corriente", "Cuenta corriente"), ("vista", "Cuenta vista / RUT"),
                                            ("ahorro", "Cuenta de ahorro")])
    numero_cuenta = models.CharField("Número de cuenta", max_length=30, blank=True)
    # Término
    fecha_finiquito = models.DateField("Fecha de término", null=True, blank=True)
    causal_termino = models.CharField("Causal de término", max_length=3, blank=True, choices=CAUSALES)
    notas = models.TextField(blank=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["apellido_paterno", "apellido_materno", "nombres"]
        constraints = [models.UniqueConstraint(fields=["sociedad", "rut"], name="trabajador_rut_unico")]

    def __str__(self):
        return self.nombre

    def clean(self):
        super().clean()
        if self.rut:
            self.rut = normalizar_rut(self.rut)

    @property
    def nombre(self):
        return " ".join(p for p in (self.nombres, self.apellido_paterno, self.apellido_materno) if p)

    @property
    def rut_formateado(self):
        return formatear_rut(self.rut)

    @property
    def activo(self):
        return not self.fecha_finiquito or self.fecha_finiquito >= date.today()

    @property
    def nombre_afp(self):
        return AFPS[self.afp][2] if self.afp in AFPS else "Sin AFP"

    @property
    def nombre_salud(self):
        return SALUDES.get(self.salud, ("", "", self.salud))[2]

    @property
    def es_isapre(self):
        return self.salud != "fonasa"

    @property
    def cargas(self):
        return self.cargas_simples + self.cargas_maternales + self.cargas_invalidas

    def anios_servicio(self, al):
        return (al - self.fecha_ingreso).days // 365

    def trabaja_en(self, periodo):
        """¿Tiene contrato vigente algún día del mes?"""
        anio, mes = (int(x) for x in periodo.split("-"))
        import calendar
        inicio, fin = date(anio, mes, 1), date(anio, mes, calendar.monthrange(anio, mes)[1])
        return self.fecha_ingreso <= fin and (not self.fecha_finiquito or self.fecha_finiquito >= inicio)


class ItemFijo(models.Model):
    """Haber o descuento que se repite cada mes (bono fijo, préstamo en cuotas, aporte sindical...)."""
    trabajador = models.ForeignKey(Trabajador, on_delete=models.CASCADE, related_name="items_fijos")
    tipo = models.CharField(max_length=12)        # ver TIPOS_ITEM
    nombre = models.CharField(max_length=60)
    monto = models.PositiveIntegerField()
    hasta = models.CharField("Hasta el mes", max_length=7, blank=True, help_text="AAAA-MM; vacío: indefinido.")

    class Meta:
        ordering = ["tipo", "nombre"]


# (clave, nombre, código LRE por defecto)
TIPOS_ITEM = [
    ("imponible", "Bono u otro haber imponible", "2111"),
    ("variable", "Bono variable o comisión (imponible)", "2113"),
    ("no_imponible", "Haber no imponible (viático, desgaste, etc.)", "2306"),
    ("anticipo", "Descuento: anticipo o préstamo", "3188"),
    ("descuento", "Otro descuento autorizado", "3183"),
]
NOMBRE_ITEM = {k: v for k, v, _ in TIPOS_ITEM}
LRE_ITEM = {k: c for k, _, c in TIPOS_ITEM}
HABERES_IMPONIBLES = ("imponible", "variable")
DESCUENTOS = ("anticipo", "descuento")


class ProcesoRemuneraciones(models.Model):
    """Remuneraciones de un mes de una sociedad."""
    sociedad = models.ForeignKey("core.Sociedad", on_delete=models.CASCADE, related_name="procesos_remuneraciones")
    periodo = models.CharField(max_length=7)
    fecha_pago = models.DateField("Fecha de pago")
    cerrado = models.BooleanField(default=False)
    cerrado_en = models.DateTimeField(null=True, blank=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-periodo"]
        constraints = [models.UniqueConstraint(fields=["sociedad", "periodo"], name="proceso_remu_unico")]

    def __str__(self):
        return f"Remuneraciones de {periodo_texto(self.periodo).lower()}"

    @property
    def periodo_texto(self):
        return periodo_texto(self.periodo)


class Liquidacion(models.Model):
    proceso = models.ForeignKey(ProcesoRemuneraciones, on_delete=models.CASCADE, related_name="liquidaciones")
    trabajador = models.ForeignKey(Trabajador, on_delete=models.PROTECT, related_name="liquidaciones")
    dias_trabajados = models.DecimalField("Días trabajados", max_digits=4, decimal_places=1, default=30)
    dias_licencia = models.DecimalField("Días de licencia médica", max_digits=4, decimal_places=1, default=0)
    dias_ausencia = models.DecimalField("Días de ausencia o permiso sin goce", max_digits=4, decimal_places=1,
                                        default=0)
    dias_vacaciones = models.DecimalField("Días de vacaciones (informativo)", max_digits=4, decimal_places=1,
                                          default=0)
    horas_extra = models.DecimalField("Horas extra (50 %)", max_digits=5, decimal_places=1, default=0)
    licencia_desde = models.DateField("Licencia desde", null=True, blank=True,
                                      help_text="Previred pide las fechas de la licencia o del permiso.")
    licencia_hasta = models.DateField("Licencia hasta", null=True, blank=True)
    # Resultado del cálculo (se guarda para que la liquidación emitida no cambie si después cambian los datos)
    calculo = models.JSONField(default=dict)
    imponible = models.BigIntegerField(default=0)
    total_haberes = models.BigIntegerField(default=0)
    total_descuentos = models.BigIntegerField(default=0)
    impuesto = models.BigIntegerField(default=0)
    liquido = models.BigIntegerField(default=0)
    costo_empresa = models.BigIntegerField(default=0)
    enviada_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["trabajador__apellido_paterno", "trabajador__nombres"]
        constraints = [models.UniqueConstraint(fields=["proceso", "trabajador"], name="liquidacion_unica")]

    def __str__(self):
        return f"Liquidación {self.trabajador} · {self.proceso.periodo_texto}"


class ItemLiquidacion(models.Model):
    liquidacion = models.ForeignKey(Liquidacion, on_delete=models.CASCADE, related_name="items")
    tipo = models.CharField(max_length=12)
    nombre = models.CharField(max_length=60)
    monto = models.PositiveIntegerField()
    fijo = models.ForeignKey(ItemFijo, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["id"]
