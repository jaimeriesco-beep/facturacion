"""Pruebas de remuneraciones. Montos calculados a mano con los indicadores de noviembre de 2026 (Previred)."""
from datetime import date
from decimal import Decimal

from django.urls import reverse

from .models import Compra, ItemFijo, Trabajador
from .tests import Base


def trabajador(soc, **extra):
    datos = dict(sociedad=soc, rut="11111111-1", nombres="Ana", apellido_paterno="Pérez", sexo="F",
                 cargo="Jardinera", fecha_ingreso=date(2024, 3, 1), sueldo_base=800000, afp="habitat",
                 colacion=50000, movilizacion=40000)
    datos.update(extra)
    return Trabajador.objects.create(**datos)


class CalculoTests(Base):
    def proceso(self, periodo="2026-11"):
        from .remuneraciones import abrir_proceso
        return abrir_proceso(self.soc, periodo)[0]

    def test_liquidacion_tipica_sin_impuesto(self):
        trabajador(self.soc)
        liq = self.proceso().liquidaciones.get()
        c = liq.calculo
        self.assertEqual((c["sueldo"], c["gratificacion"], c["imponible"]), (800000, 200000, 1000000))
        self.assertEqual((c["afp"], c["salud"], c["afc_trabajador"], c["impuesto"]), (112700, 70000, 6000, 0))
        self.assertEqual((liq.total_haberes, liq.total_descuentos, liq.liquido), (1090000, 188700, 901300))
        self.assertEqual((c["sis"], c["capitalizacion"], c["rentabilidad_protegida"], c["expectativa_vida"],
                          c["afc_empleador"], c["accidentes"]), (17900, 1000, 9000, 7100, 24000, 9300))
        self.assertEqual((c["aportes"], liq.costo_empresa, c["previred"]), (68300, 1158300, 257000))

    def test_impuesto_unico_tope_gratificacion_y_tabla_en_utm(self):
        trabajador(self.soc, sueldo_base=2000000, colacion=0, movilizacion=0)
        c = self.proceso().liquidaciones.get().calculo
        self.assertEqual((c["gratificacion"], c["imponible"]), (219114, 2219114))
        self.assertEqual((c["afp"], c["salud"], c["afc_trabajador"]), (250094, 155338, 13315))
        self.assertEqual(c["tributable"], 1800367)
        self.assertEqual(c["impuesto"], 32897)        # 1.800.367 × 4 % − 0,54 UTM (72.440)

    def test_topes_isapre_plazo_fijo_y_dias(self):
        from .remuneraciones import calcular
        t = trabajador(self.soc, sueldo_base=5000000, gratificacion="ninguna", colacion=0, movilizacion=0,
                       salud="colmena", isapre_plan=Decimal("6.5"), tipo_contrato="plazo_fijo")
        liq = self.proceso().liquidaciones.get()
        c = liq.calculo
        self.assertEqual(c["base_prev"], 3729590)              # 90 UF
        self.assertEqual(c["salud_legal"], 261071)
        self.assertEqual(c["plan_isapre"], 269359)             # 6,5 UF × 41.439,89
        self.assertEqual((c["salud"], c["salud_adicional"]), (269359, 8288))
        self.assertEqual((c["afc_trabajador"], c["afc_empleador"]), (0, 150000))   # plazo fijo: 3 % empleador
        liq.dias_licencia = 10
        calcular(liq)
        self.assertEqual((liq.dias_trabajados, liq.calculo["sueldo"]), (20, 3333333))
        self.assertGreater(liq.calculo["sis"], round(liq.calculo["base_prev"] * Decimal("0.0179")))  # + RIMA licencia
        t.fecha_ingreso = date(2026, 11, 16)
        t.save()
        liq.trabajador = t
        liq.dias_licencia = 0
        calcular(liq)
        self.assertEqual(liq.calculo["dias_contrato"], 15)

    def test_cargas_bonos_fijos_anticipo_y_minimo(self):
        t = trabajador(self.soc, sueldo_base=539000, cargas_simples=2, colacion=0, movilizacion=0)
        ItemFijo.objects.create(trabajador=t, tipo="imponible", nombre="Bono responsabilidad", monto=20000)
        ItemFijo.objects.create(trabajador=t, tipo="anticipo", nombre="Anticipo", monto=100000)
        c = self.proceso().liquidaciones.get().calculo
        self.assertEqual(c["gratificacion"], 139750)            # 25 % de 559.000
        self.assertEqual((c["tramo"], c["asignacion"]), ("B", 2 * 13870))   # imponible 698.750: tramo B
        self.assertEqual(c["otros_descuentos"], 100000)
        self.assertTrue(any("mínimo" in a for a in c["avisos"]))

    def test_cerrar_crea_pagos_y_f29(self):
        from .impuestos import estimacion_f29
        from .remuneraciones import cerrar, reabrir
        trabajador(self.soc)
        trabajador(self.soc, rut="22222222-2", nombres="Luis", sueldo_base=2000000, colacion=0, movilizacion=0)
        p = self.proceso()
        cerrar(p)
        sueldos = Compra.objects.filter(tipo=9201).order_by("total")
        self.assertEqual([c.total for c in sueldos], [901300, sueldos[1].total])
        self.assertEqual(sueldos[0].gasto, 1090000 - 188700)
        prev = Compra.objects.get(tipo=9202)
        self.assertEqual(prev.proveedor.rut, "96929390-0")
        self.assertEqual(prev.total, sum(l.calculo["previred"] for l in p.liquidaciones.all()))
        self.assertEqual(estimacion_f29(self.soc, 2026, 11)["impuesto_unico"], 32897)
        reabrir(p)
        self.assertFalse(Compra.objects.filter(tipo__in=(9201, 9202)).exists())


class PantallasTests(Base):
    def test_flujo_completo_desde_las_pantallas(self):
        from .models import Liquidacion
        r = self.client.post(reverse("remu_trabajador_nuevo"), {
            "rut": "11.111.111-1", "nombres": "Ana", "apellido_paterno": "Pérez", "sexo": "F", "nacionalidad": "Chilena",
            "cargo": "Jardinera", "fecha_ingreso": "2024-03-01", "tipo_contrato": "indefinido", "horas_semanales": "42",
            "region_servicios": "13", "comuna_servicios": "13128", "sueldo_base": "800000", "gratificacion": "art50",
            "colacion": "50000", "movilizacion": "40000", "afp": "habitat", "salud": "fonasa", "isapre_plan": "",
            "isapre_plan_en_uf": "on", "cargas_simples": "0", "cargas_maternales": "0", "cargas_invalidas": "0"})
        t = Trabajador.objects.get()
        self.assertRedirects(r, reverse("remu_trabajador", args=[t.pk]))
        self.assertEqual((t.rut, t.comuna_servicios), ("11111111-1", "13128"))
        # RUT repetido
        r = self.client.post(reverse("remu_trabajador_nuevo"), {"rut": "11111111-1"})
        self.assertContains(r, "Ya hay un trabajador con ese RUT")
        self.client.post(reverse("remu_trabajador", args=[t.pk]), {"tipo": "anticipo", "nombre": "Anticipo", "monto": "100000"})
        r = self.client.post(reverse("remu_liquidaciones"), {"periodo": "2026-11"})
        self.assertRedirects(r, reverse("remu_proceso", args=["2026-11"]))
        liq = Liquidacion.objects.get()
        self.assertEqual(liq.liquido, 901300 - 100000)
        r = self.client.post(reverse("remu_liquidacion", args=[liq.pk]), {"accion": "dias", "dias_licencia": "3",
                                                                        "dias_ausencia": "0", "dias_vacaciones": "0",
                                                                        "horas_extra": "0"})
        self.assertContains(r, "Previred pide la fecha")
        self.client.post(reverse("remu_liquidacion", args=[liq.pk]), {
            "accion": "dias", "dias_licencia": "3", "dias_ausencia": "0", "dias_vacaciones": "0", "horas_extra": "0",
            "licencia_desde": "2026-11-10", "licencia_hasta": "2026-11-12"})
        liq.refresh_from_db()
        self.assertEqual(liq.dias_trabajados, 27)
        self.client.post(reverse("remu_liquidacion", args=[liq.pk]), {"accion": "item", "tipo": "imponible",
                                                                    "nombre": "Bono", "monto": "10000"})
        self.assertEqual(liq.items.count(), 2)
        for pagina in (reverse("remu_proceso", args=["2026-11"]), reverse("remu_liquidacion", args=[liq.pk]),
                       reverse("remu_trabajadores"), reverse("remu_trabajador", args=[t.pk]),
                       reverse("remu_parametros"), reverse("remu_liquidaciones")):
            self.assertEqual(self.client.get(pagina).status_code, 200, pagina)
        pdf = self.client.get(reverse("remu_liquidacion_pdf", args=[liq.pk]))
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        prev = self.client.get(reverse("remu_archivo", args=["2026-11", "previred"])).content.decode("cp1252")
        campos = prev.strip().split(";")
        self.assertEqual((len(campos), campos[0], campos[14], campos[15]), (105, "11111111", "3", "10-11-2026"))
        lre = self.client.get(reverse("remu_archivo", args=["2026-11", "lre"]))
        self.assertIn("77552628_202611.csv", lre["Content-Disposition"])
        filas = lre.content.decode("cp1252").strip().split("\r\n")
        cab, val = filas[0].split(";"), filas[1].split(";")
        d = dict(zip(cab, val))
        num = lambda k: int(d[k] or 0)  # noqa: E731
        self.assertEqual(num("Total haberes(5201)"), num("Total haberes imponibles y tributables(5210)")
                         + num("Total haberes no imponibles y no tributables(5230)"))
        self.assertEqual(num("Total descuentos(5301)"), num("Total descuentos impuestos a las remuneraciones(5361)")
                         + num("Total descuentos por cotizaciones del trabajador(5341)") + num("Total otros descuentos(5302)"))
        self.assertEqual(num("Total líquido(5501)"), liq.liquido if False else Liquidacion.objects.get().liquido)
        self.assertEqual(num("Descuentos por anticipos y préstamos(3188)"), 100000)
        self.assertEqual(self.client.get(reverse("remu_archivo", args=["2026-11", "libro"])).status_code, 200)
        self.client.post(reverse("remu_proceso", args=["2026-11"]), {"accion": "cerrar"})
        self.assertEqual(Compra.objects.filter(tipo__in=(9201, 9202)).count(), 2)
        self.assertEqual(self.client.get(reverse("compras"), {"tipo": "remuneraciones"}).status_code, 200)
        self.assertEqual(self.client.get(reverse("compra", args=[Compra.objects.get(tipo=9201).pk])).status_code, 200)
        r = self.client.post(reverse("remu_liquidacion", args=[liq.pk]), {"accion": "item", "tipo": "imponible",
                                                                        "nombre": "X", "monto": "1"}, follow=True)
        self.assertContains(r, "El mes está cerrado")

    def test_parametros_se_editan_y_recalculan(self):
        from .remuneraciones import abrir_proceso
        trabajador(self.soc)
        p = abrir_proceso(self.soc, "2026-11")[0]
        r = self.client.get(reverse("remu_parametros"), {"periodo": "2026-11"})
        form = r.context["form"]
        datos = {k: (str(v).replace(".", ",") if v is not None else "") for k, v in
                 ((n, form[n].value()) for n in form.fields)}
        datos.update({"accion": "parametros", "periodo": "2026-11", "afp_habitat": "11,50", "revisado": "on"})
        self.client.post(reverse("remu_parametros"), datos)
        self.assertEqual(p.liquidaciones.get().calculo["afp"], 115000)

    def test_monto_en_palabras(self):
        from .remu_archivos import en_palabras
        self.assertEqual(en_palabras(901300), "novecientos un mil trescientos")
        self.assertEqual(en_palabras(1021000), "un millón veintiún mil")
        self.assertEqual(en_palabras(2500100), "dos millones quinientos mil cien")
