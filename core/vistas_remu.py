"""Pantallas de Remuneraciones: trabajadores, liquidaciones del mes, parámetros y archivos."""
import re
from datetime import date
from decimal import Decimal

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.mail import EmailMessage
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import remu_archivos as archivos
from . import remuneraciones as remu
from .forms import Fecha
from .models import Sociedad, hoy
from .models_remu import (AFPS, COMUNAS_RM, TIPOS_ITEM, ItemFijo, ItemLiquidacion, Liquidacion,
                          ParametrosRemuneraciones, ProcesoRemuneraciones, Trabajador, parametros_de, periodo_texto)
from .utils import formatear_clp, formatear_rut, normalizar_rut
from .views import _descarga, con_sociedad
from .vistas_inventario import _excel


def _periodo_valido(texto):
    return bool(re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", texto or ""))


def _mes_anterior():
    h = hoy()
    return f"{h.year - (h.month == 1)}-{(h.month - 2) % 12 + 1:02d}"


# ------------------------------------------------------------------ Trabajadores

class TrabajadorForm(forms.ModelForm):
    SECCIONES = [
        ("Datos personales", ["rut", "nombres", "apellido_paterno", "apellido_materno", "sexo", "fecha_nacimiento",
                              "nacionalidad", "direccion", "comuna", "email", "telefono"]),
        ("Contrato", ["cargo", "area", "fecha_ingreso", "tipo_contrato", "fecha_termino_contrato", "horas_semanales",
                      "jornada_parcial", "region_servicios", "comuna_servicios"]),
        ("Remuneración", ["sueldo_base", "gratificacion", "colacion", "movilizacion"]),
        ("Previsión y salud", ["afp", "salud", "isapre_plan", "isapre_plan_en_uf", "isapre_fun", "pensionado"]),
        ("Cargas familiares", ["cargas_simples", "cargas_maternales", "cargas_invalidas", "tramo_asignacion"]),
        ("Pago del sueldo", ["banco", "tipo_cuenta", "numero_cuenta"]),
        ("Término del contrato", ["fecha_finiquito", "causal_termino"]),
        ("Notas", ["notas"]),
    ]

    class Meta:
        model = Trabajador
        exclude = ["sociedad", "creado"]
        widgets = {"fecha_nacimiento": Fecha(), "fecha_ingreso": Fecha(), "fecha_termino_contrato": Fecha(),
                   "fecha_finiquito": Fecha(), "notas": forms.Textarea(attrs={"rows": 3}),
                   "comuna_servicios": forms.TextInput(attrs={"list": "comunas-dt", "inputmode": "numeric"})}

    def __init__(self, *args, sociedad=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.sociedad = sociedad
        self.fields["rut"].widget.attrs.update({"data-rut": "", "placeholder": "12.345.678-9"})
        if self.initial.get("rut"):
            self.initial["rut"] = formatear_rut(self.initial["rut"])
        self.fields["isapre_plan"].required = False
        self.fields["isapre_plan"].localize = True
        self.fields["isapre_plan"].widget = forms.TextInput(attrs={"inputmode": "decimal"})
        self.fields["horas_semanales"].widget = forms.TextInput(attrs={"inputmode": "decimal"})
        self.fields["horas_semanales"].localize = True

    def secciones(self):
        return [(titulo, [self[c] for c in campos]) for titulo, campos in self.SECCIONES]

    def clean_rut(self):
        try:
            rut = normalizar_rut(self.cleaned_data["rut"])
        except forms.ValidationError as e:
            raise forms.ValidationError(e.messages)
        otros = Trabajador.objects.filter(sociedad=self.sociedad, rut=rut).exclude(pk=self.instance.pk)
        if otros.exists():
            raise forms.ValidationError("Ya hay un trabajador con ese RUT en esta sociedad.")
        return rut

    def clean_isapre_plan(self):
        return self.cleaned_data.get("isapre_plan") or Decimal(0)

    def clean_comuna_servicios(self):
        codigo = re.sub(r"\D", "", self.cleaned_data.get("comuna_servicios", ""))
        if not 4 <= len(codigo) <= 5:
            raise forms.ValidationError("Escribe el código de la comuna (p. ej. 13128 para Renca).")
        return codigo

    def clean(self):
        d = super().clean()
        if d.get("tipo_contrato") == Trabajador.PLAZO_FIJO and not d.get("fecha_termino_contrato"):
            self.add_error("fecha_termino_contrato", "Indica hasta cuándo es el plazo fijo.")
        if d.get("fecha_finiquito") and d.get("fecha_ingreso") and d["fecha_finiquito"] < d["fecha_ingreso"]:
            self.add_error("fecha_finiquito", "No puede ser anterior al ingreso.")
        if d.get("fecha_finiquito") and not d.get("causal_termino"):
            self.add_error("causal_termino", "Indica la causal (se informa en el Libro de Remuneraciones).")
        if d.get("salud") and d["salud"] != "fonasa" and not d.get("isapre_plan"):
            self.add_error("isapre_plan", "Indica el valor del plan pactado con la isapre.")
        return d


@con_sociedad
def trabajadores(request):
    soc = request.sociedad
    estado = request.GET.get("estado", "activos")
    q = request.GET.get("q", "").strip()
    lista = soc.trabajadores.all()
    if estado == "activos":
        lista = lista.filter(Q(fecha_finiquito__isnull=True) | Q(fecha_finiquito__gte=hoy()))
    elif estado == "finiquitados":
        lista = lista.filter(fecha_finiquito__lt=hoy())
    if q:
        limpio = re.sub(r"[.\s]", "", q).lower()
        lista = lista.filter(Q(nombres__icontains=q) | Q(apellido_paterno__icontains=q) |
                             Q(apellido_materno__icontains=q) | Q(cargo__icontains=q) | Q(rut__icontains=limpio))
    lista = list(lista)
    activos = [t for t in lista if t.activo]
    return render(request, "core/remu/trabajadores.html", {
        "trabajadores": lista, "estado": estado, "q": q,
        "masa": sum(t.sueldo_base for t in activos), "n_activos": len(activos)})


def _comunas():
    return sorted(COMUNAS_RM.items(), key=lambda x: x[1])


@con_sociedad
def trabajador_form(request, pk=None):
    soc = request.sociedad
    t = get_object_or_404(Trabajador, pk=pk, sociedad=soc) if pk else Trabajador(sociedad=soc)
    form = TrabajadorForm(request.POST or None, instance=t, sociedad=soc)
    if request.method == "POST" and form.is_valid():
        t = form.save(commit=False)
        t.sociedad = soc
        t.save()
        messages.success(request, f"{t.nombre} guardado.")
        return redirect("remu_trabajador", pk=t.pk)
    return render(request, "core/remu/trabajador_form.html", {"form": form, "t": t, "comunas": _comunas()})


class ItemFijoForm(forms.ModelForm):
    tipo = forms.ChoiceField(choices=[(k, v) for k, v, _ in TIPOS_ITEM])
    hasta = forms.CharField(label="Hasta el mes", required=False, widget=forms.TextInput(attrs={"type": "month"}))

    class Meta:
        model = ItemFijo
        fields = ["tipo", "nombre", "monto", "hasta"]

    def clean_hasta(self):
        h = self.cleaned_data.get("hasta", "")
        if h and not _periodo_valido(h):
            raise forms.ValidationError("Mes no válido.")
        return h


@con_sociedad
def trabajador(request, pk):
    soc = request.sociedad
    t = get_object_or_404(Trabajador, pk=pk, sociedad=soc)
    form = ItemFijoForm(request.POST or None)
    if request.method == "POST":
        if request.POST.get("borrar_item"):
            ItemFijo.objects.filter(pk=request.POST["borrar_item"], trabajador=t).delete()
            messages.success(request, "Quitado. Las liquidaciones ya calculadas no cambian.")
            return redirect("remu_trabajador", pk=pk)
        if form.is_valid():
            item = form.save(commit=False)
            item.trabajador = t
            item.save()
            messages.success(request, f"«{item.nombre}» se agregará a las próximas liquidaciones.")
            return redirect("remu_trabajador", pk=pk)
    liqs = t.liquidaciones.select_related("proceso").order_by("-proceso__periodo")[:24]
    return render(request, "core/remu/trabajador.html", {
        "t": t, "form": form, "items": t.items_fijos.all(), "liquidaciones": liqs,
        "comuna_servicios": COMUNAS_RM.get(t.comuna_servicios, t.comuna_servicios),
        "nombres_item": {k: v for k, v, _ in TIPOS_ITEM}})


# ------------------------------------------------------------------ Liquidaciones del mes

@con_sociedad
def liquidaciones(request):
    soc = request.sociedad
    if request.method == "POST":
        periodo = request.POST.get("periodo", "")
        if not _periodo_valido(periodo):
            messages.error(request, "Elige el mes.")
            return redirect("remu_liquidaciones")
        if not soc.trabajadores.exists():
            messages.error(request, "Primero ingresa a los trabajadores.")
            return redirect("remu_trabajador_nuevo")
        try:
            fecha_pago = date.fromisoformat(request.POST.get("fecha_pago") or "")
        except ValueError:
            fecha_pago = None
        try:
            proceso, creadas = remu.abrir_proceso(soc, periodo, fecha_pago)
        except remu.ErrorRemuneraciones as e:
            messages.error(request, str(e))
            return redirect("remu_liquidaciones")
        messages.success(request, f"{creadas} liquidaci{'ones' if creadas != 1 else 'ón'} calculada"
                                  f"{'s' if creadas != 1 else ''} para {proceso.periodo_texto.lower()}.")
        return redirect("remu_proceso", periodo=periodo)
    procesos = soc.procesos_remuneraciones.annotate(
        n=Count("liquidaciones"), liquido=Sum("liquidaciones__liquido"),
        costo=Sum("liquidaciones__costo_empresa"))
    sugerido = _mes_anterior() if hoy().day < 20 else f"{hoy():%Y-%m}"
    return render(request, "core/remu/liquidaciones.html", {
        "procesos": procesos, "sugerido": sugerido, "n_trabajadores": soc.trabajadores.count()})


def _proceso(request, periodo):
    if not _periodo_valido(periodo):
        from django.http import Http404
        raise Http404
    return get_object_or_404(ProcesoRemuneraciones, sociedad=request.sociedad, periodo=periodo)


@con_sociedad
def proceso(request, periodo):
    p = _proceso(request, periodo)
    if request.method == "POST":
        accion = request.POST.get("accion")
        try:
            if accion == "recalcular" and not p.cerrado:
                remu.abrir_proceso(p.sociedad, p.periodo)
                remu.recalcular(p)
                messages.success(request, "Liquidaciones recalculadas con los datos actuales de cada trabajador.")
            elif accion == "cerrar":
                remu.cerrar(p)
                messages.success(request, "Mes cerrado. Los sueldos y el pago de Previred quedaron en Compras para "
                                          "pagarlos y conciliarlos; el impuesto único quedó en la estimación del F29.")
            elif accion == "reabrir":
                remu.reabrir(p)
                messages.success(request, "Mes reabierto. Se quitaron de Compras los sueldos y el pago de Previred.")
            elif accion == "fecha_pago" and not p.cerrado:
                p.fecha_pago = date.fromisoformat(request.POST.get("fecha_pago"))
                p.save(update_fields=["fecha_pago"])
                messages.success(request, "Fecha de pago guardada.")
            elif accion == "enviar":
                return _enviar(request, p, p.liquidaciones.select_related("trabajador"))
        except (remu.ErrorRemuneraciones, ValueError, TypeError) as e:
            messages.error(request, str(e) or "Revisa los datos.")
        return redirect("remu_proceso", periodo=periodo)
    liqs = list(p.liquidaciones.select_related("trabajador"))
    for l in liqs:
        l.no_imponible = l.total_haberes - l.imponible
    par = parametros_de(p.periodo, crear=False)
    faltan = [t for t in p.sociedad.trabajadores.all() if t.trabaja_en(p.periodo)
              and t.pk not in {l.trabajador_id for l in liqs}]
    return render(request, "core/remu/proceso.html", {
        "p": p, "liquidaciones": liqs, "tot": remu.totales(p), "par": par, "faltan": faltan,
        "avisos": [(l, a) for l in liqs for a in l.calculo.get("avisos", [])],
        "sin_correo": [l.trabajador for l in liqs if not l.trabajador.email],
        "correo_configurado": settings.CORREO_CONFIGURADO})


class LiquidacionForm(forms.ModelForm):
    class Meta:
        model = Liquidacion
        fields = ["dias_licencia", "dias_ausencia", "licencia_desde", "licencia_hasta", "dias_vacaciones",
                  "horas_extra"]
        widgets = {"licencia_desde": Fecha(), "licencia_hasta": Fecha()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for c in ("dias_licencia", "dias_ausencia", "dias_vacaciones", "horas_extra"):
            self.fields[c].localize = True
            self.fields[c].widget = forms.TextInput(attrs={"inputmode": "decimal"})

    def clean(self):
        d = super().clean()
        if (d.get("dias_licencia") or d.get("dias_ausencia")) and not d.get("licencia_desde"):
            self.add_error("licencia_desde", "Previred pide la fecha de inicio de la licencia o permiso.")
        if (d.get("dias_licencia") or 0) + (d.get("dias_ausencia") or 0) > 30:
            self.add_error("dias_licencia", "Licencia y ausencias no pueden sumar más de 30 días.")
        return d


class ItemLiquidacionForm(forms.ModelForm):
    tipo = forms.ChoiceField(choices=[(k, v) for k, v, _ in TIPOS_ITEM])

    class Meta:
        model = ItemLiquidacion
        fields = ["tipo", "nombre", "monto"]


@con_sociedad
def liquidacion(request, pk):
    liq = get_object_or_404(Liquidacion.objects.select_related("trabajador", "proceso__sociedad"), pk=pk,
                            proceso__sociedad=request.sociedad)
    p = liq.proceso
    form = LiquidacionForm(request.POST if request.POST.get("accion") == "dias" else None, instance=liq)
    item_form = ItemLiquidacionForm(request.POST if request.POST.get("accion") == "item" else None)
    if request.method == "POST":
        accion = request.POST.get("accion")
        if accion == "enviar":
            return _enviar(request, p, [liq], volver=("remu_liquidacion", pk))
        if p.cerrado:
            messages.error(request, "El mes está cerrado. Reábrelo para cambiar la liquidación.")
            return redirect("remu_liquidacion", pk=pk)
        if accion == "dias" and form.is_valid():
            form.save()
            remu.calcular(liq)
            messages.success(request, "Liquidación recalculada.")
            return redirect("remu_liquidacion", pk=pk)
        if accion == "item" and item_form.is_valid():
            item = item_form.save(commit=False)
            item.liquidacion = liq
            item.save()
            remu.calcular(liq)
            messages.success(request, f"«{item.nombre}» agregado y liquidación recalculada.")
            return redirect("remu_liquidacion", pk=pk)
        if accion == "quitar":
            liq.items.filter(pk=request.POST.get("item")).delete()
            remu.calcular(liq)
            messages.success(request, "Quitado y liquidación recalculada.")
            return redirect("remu_liquidacion", pk=pk)
        if accion == "recalcular":
            remu.calcular(liq)
            messages.success(request, "Liquidación recalculada con los datos actuales del trabajador.")
            return redirect("remu_liquidacion", pk=pk)
    imponibles, no_imponibles, descuentos = archivos._lineas(liq)
    return render(request, "core/remu/liquidacion.html", {
        "liq": liq, "p": p, "t": liq.trabajador, "c": liq.calculo, "form": form, "item_form": item_form,
        "imponibles": imponibles, "no_imponibles": no_imponibles, "descuentos": descuentos,
        "items": liq.items.all(), "nombres_item": {k: v for k, v, _ in TIPOS_ITEM},
        "correo_configurado": settings.CORREO_CONFIGURADO})


def _nombre_pdf(liq):
    return f"Liquidacion_{liq.proceso.periodo}_{liq.trabajador.rut}.pdf"


@con_sociedad
def liquidacion_pdf(request, pk):
    liq = get_object_or_404(Liquidacion.objects.select_related("trabajador", "proceso__sociedad"), pk=pk,
                            proceso__sociedad=request.sociedad)
    return _descarga(archivos.pdf_liquidaciones([liq]), "application/pdf", _nombre_pdf(liq),
                     adjunto=request.GET.get("ver") != "1")


def _enviar(request, p, liqs, volver=None):
    if not settings.CORREO_CONFIGURADO:
        messages.error(request, "El envío de correos no está configurado.")
        return redirect(*(volver or ("remu_proceso", p.periodo)))
    soc = p.sociedad
    enviadas, sin_correo, fallidas = 0, [], []
    for liq in liqs:
        t = liq.trabajador
        if not t.email:
            sin_correo.append(t.nombre)
            continue
        correo = EmailMessage(
            f"Liquidación de sueldo {p.periodo_texto.lower()} · {soc.razon_social}",
            f"Hola {t.nombres.split()[0]}:\n\nTe adjuntamos tu liquidación de sueldo de {p.periodo_texto.lower()}.\n"
            f"Alcance líquido: {formatear_clp(liq.liquido)}.\n\nSaludos,\n{soc.razon_social}",
            from_email=f"{soc.razon_social} <{settings.DEFAULT_FROM_EMAIL}>", to=[t.email],
            reply_to=[soc.email] if soc.email else None)
        correo.attach(_nombre_pdf(liq), archivos.pdf_liquidaciones([liq]), "application/pdf")
        try:
            correo.send()
        except Exception:  # noqa: BLE001 - se informa y se sigue con los demás
            fallidas.append(t.nombre)
            continue
        liq.enviada_en = timezone.now()
        liq.save(update_fields=["enviada_en"])
        enviadas += 1
    if enviadas:
        messages.success(request, f"{enviadas} liquidaci{'ones' if enviadas != 1 else 'ón'} enviada"
                                  f"{'s' if enviadas != 1 else ''} por correo.")
    if sin_correo:
        messages.error(request, "Sin correo registrado: " + ", ".join(sin_correo) + ".")
    if fallidas:
        messages.error(request, "No se pudo enviar a: " + ", ".join(fallidas) + ". Intenta de nuevo más tarde.")
    return redirect(*(volver or ("remu_proceso", p.periodo)))


@con_sociedad
def proceso_archivo(request, periodo, que):
    p = _proceso(request, periodo)
    rut = p.sociedad.rut.split("-")[0]
    if que == "previred":
        return _descarga(archivos.archivo_previred(p), "text/plain; charset=windows-1252",
                         f"Previred_{rut}_{p.periodo.replace('-', '')}.txt")
    if que == "lre":
        return _descarga(archivos.archivo_lre(p), "text/csv; charset=windows-1252", archivos.nombre_lre(p))
    if que == "libro":
        return _excel(f"Libro_remuneraciones_{p.periodo}", archivos.ENCABEZADOS_LIBRO, archivos.filas_libro(p))
    if que == "pdf":
        liqs = p.liquidaciones.select_related("trabajador", "proceso__sociedad")
        return _descarga(archivos.pdf_liquidaciones(liqs), "application/pdf",
                         f"Liquidaciones_{p.periodo}.pdf")
    from django.http import Http404
    raise Http404


# ------------------------------------------------------------------ Parámetros

class ParametrosForm(forms.ModelForm):
    class Meta:
        model = ParametrosRemuneraciones
        fields = ["uf", "utm", "imm", "tope_afp_uf", "tope_afc_uf", "sis", "capitalizacion_empleador",
                  "rentabilidad_protegida", "expectativa_vida", "afc_indefinido_trabajador",
                  "afc_indefinido_empleador", "afc_plazo_fijo_empleador", "afc_11_anios_empleador", "revisado"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for nombre, campo in self.fields.items():
            if isinstance(campo, forms.DecimalField):
                campo.localize = True
                campo.widget = forms.TextInput(attrs={"inputmode": "decimal"})
        inst = self.instance
        for clave, (_, _, nombre) in AFPS.items():
            self.fields[f"afp_{clave}"] = forms.DecimalField(
                label=f"AFP {nombre} (%)", max_digits=5, decimal_places=2, localize=True,
                initial=Decimal(str(inst.tasas_afp.get(clave, "0"))),
                widget=forms.TextInput(attrs={"inputmode": "decimal"}))
        tramos = inst.asignacion_familiar or [[0, 0]] * 3
        for i, letra in enumerate("ABC"):
            self.fields[f"tramo_{letra}_hasta"] = forms.IntegerField(
                label=f"Tramo {letra}: renta hasta", min_value=0, initial=tramos[i][0])
            self.fields[f"tramo_{letra}_monto"] = forms.IntegerField(
                label=f"Tramo {letra}: monto por carga", min_value=0, initial=tramos[i][1])

    def save(self, commit=True):
        p = super().save(commit=False)
        p.tasas_afp = {k: str(self.cleaned_data[f"afp_{k}"]) for k in AFPS}
        p.asignacion_familiar = [[self.cleaned_data[f"tramo_{l}_hasta"], self.cleaned_data[f"tramo_{l}_monto"]]
                                 for l in "ABC"]
        if commit:
            p.save()
        return p

    def grupos(self):
        g = [("Valores del mes", ["uf", "utm", "imm", "tope_afp_uf", "tope_afc_uf"]),
             ("Tasa AFP del trabajador (10 % + comisión)", [f"afp_{k}" for k in AFPS]),
             ("Aportes del empleador (reforma de pensiones)", ["sis", "capitalizacion_empleador",
                                                               "rentabilidad_protegida", "expectativa_vida"]),
             ("Seguro de cesantía", ["afc_indefinido_trabajador", "afc_indefinido_empleador",
                                     "afc_plazo_fijo_empleador", "afc_11_anios_empleador"]),
             ("Asignación familiar", [f"tramo_{l}_{c}" for l in "ABC" for c in ("hasta", "monto")]),
             ("", ["revisado"])]
        return [(titulo, [self[c] for c in campos]) for titulo, campos in g]


class EmpresaRemuForm(forms.ModelForm):
    class Meta:
        model = Sociedad
        fields = ["remu_mutual", "remu_tasa_accidentes", "remu_ccaf"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["remu_tasa_accidentes"].localize = True
        self.fields["remu_tasa_accidentes"].widget = forms.TextInput(attrs={"inputmode": "decimal"})


@con_sociedad
def parametros(request):
    periodo = request.GET.get("periodo") or request.POST.get("periodo") or _mes_anterior()
    if not _periodo_valido(periodo):
        periodo = _mes_anterior()
    par = parametros_de(periodo)
    form = ParametrosForm(request.POST if request.POST.get("accion") == "parametros" else None, instance=par)
    empresa = EmpresaRemuForm(request.POST if request.POST.get("accion") == "empresa" else None,
                              instance=request.sociedad)
    if request.method == "POST":
        if request.POST.get("accion") == "parametros" and form.is_valid():
            form.save()
            n = 0
            for p in ProcesoRemuneraciones.objects.filter(periodo=periodo, cerrado=False):
                remu.recalcular(p)
                n += 1
            messages.success(request, f"Parámetros de {periodo_texto(periodo).lower()} guardados"
                                      + (". Se recalcularon las liquidaciones abiertas de ese mes." if n else "."))
            return redirect(f"{request.path}?periodo={periodo}")
        if request.POST.get("accion") == "empresa" and empresa.is_valid():
            empresa.save()
            messages.success(request, "Datos de la empresa guardados.")
            return redirect(f"{request.path}?periodo={periodo}")
    return render(request, "core/remu/parametros.html", {
        "form": form, "empresa": empresa, "periodo": periodo, "periodo_texto": periodo_texto(periodo),
        "par": par, "meses": ParametrosRemuneraciones.objects.values_list("periodo", flat=True)[:24]})
