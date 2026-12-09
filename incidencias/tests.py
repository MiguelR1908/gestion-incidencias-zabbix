from django.contrib.auth.models import User
from django.test import TestCase, SimpleTestCase
from django.template import Context, Template
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta
from unittest.mock import patch
from importlib import import_module
from types import SimpleNamespace
from django.apps import apps
from django.db import connection

from .models import ComponenteRed, Incidencia, Nodo, Ubicacion
from .forms import ComponenteRedForm, IncidenciaManualForm
from .services.sincronizacion_hosts import obtener_nodo_pendiente
from .models import AlertaZabbix, AccionHistorial, HistorialIncidencia
from .services.evaluacion_alertas import evaluar_alerta_para_incidencia
from .services.sincronizacion_alertas import registrar_recuperacion_alerta, sincronizar_alertas_zabbix
from .zabbix_api import ZabbixClient, ZabbixAPIError
from .services.listado_noc import anotar_estado_noc, formatear_duracion


class RecuperacionZabbixTests(TestCase):
    def setUp(self):
        ubicacion = Ubicacion.objects.create(nombre="Prueba")
        nodo = Nodo.objects.create(codigo="N1", nombre="Nodo", ubicacion=ubicacion)
        self.componente = ComponenteRed.objects.create(
            nodo=nodo, codigo="R1", nombre="Router", tipo="ROUTER", host_id_zabbix="10",
        )
        self.inicial = self.crear_alerta("100")
        resultado = evaluar_alerta_para_incidencia(self.inicial)
        self.ticket = resultado["incidencia"]
        self.assertIsNotNone(self.ticket)

    def crear_alerta(self, event_id, trigger_id="20"):
        return AlertaZabbix.objects.create(
            componente_red=self.componente, event_id=event_id,
            trigger_id=trigger_id, host_id="10", nombre_alerta="Sin conexión",
            severidad="ALTA", fecha_evento=timezone.now() - timedelta(hours=2),
        )

    def recuperacion(self, alerta, recovery_id="200"):
        return {"eventid": alerta.event_id, "r_eventid": recovery_id,
                "r_clock": str(int((timezone.now() - timedelta(minutes=1)).timestamp()))}

    def fila_noc(self, ahora=None):
        return anotar_estado_noc(Incidencia.objects.filter(pk=self.ticket.pk), ahora=ahora).get()

    def login_operador(self):
        usuario = User.objects.create_user(username="noc", is_superuser=True)
        self.client.force_login(usuario)
        return usuario

    def test_noc_problem_usa_inicio_real_y_no_creacion_ticket(self):
        ahora = timezone.now()
        fila = self.fila_noc(ahora)
        self.assertEqual(fila.zabbix_estado, "PROBLEM")
        self.assertEqual(fila.tiempo_afectacion, ahora - self.inicial.fecha_evento)
        self.assertEqual(fila.ultima_actividad, self.inicial.fecha_evento)
        self.assertIsNone(fila.zabbix_recuperacion)
        self.assertIsNone(fila.fecha_cierre)
        self.assertFalse(fila.zabbix_reincidente)
        historial = self.ticket.historial.get(accion="CREACION")
        self.assertEqual(historial.fecha_evento, self.inicial.fecha_evento)
        self.assertGreater(historial.creado_en, historial.fecha_evento)

    def test_noc_resolved_duracion_fija_y_transicion_monitoreo(self):
        evento = self.recuperacion(self.inicial)
        registrar_recuperacion_alerta(evento)
        fila = self.fila_noc(timezone.now() + timedelta(days=2))
        self.assertEqual(fila.tiempo_afectacion, fila.zabbix_recuperacion - self.inicial.fecha_evento)
        self.assertEqual(fila.ultima_actividad, fila.zabbix_recuperacion)
        self.assertIsNone(fila.fecha_cierre)
        self.assertIsNone(fila.fecha_resolucion)
        self.assertEqual(fila.estado, "DETECTADA")
        historial = self.ticket.historial.get(accion=AccionHistorial.RECUPERACION_ALERTA)
        self.assertIsNone(historial.estado_anterior)
        self.assertIsNone(historial.estado_nuevo)
        self.assertEqual((historial.valor_anterior, historial.valor_nuevo), ("PROBLEM", "RESOLVED"))
        self.assertIn(formatear_duracion(fila.tiempo_afectacion), historial.descripcion)
        self.login_operador()
        respuesta = self.client.get(reverse("incidencias:incidencia_detalle", args=[self.ticket.pk]))
        self.assertContains(respuesta, "Estado de monitoreo Zabbix")
        self.assertContains(respuesta, "Procesado en Django:")

    def test_noc_flapping_mide_solo_ultimo_episodio(self):
        registrar_recuperacion_alerta(self.recuperacion(self.inicial))
        ahora = timezone.now().replace(microsecond=0)
        alerta = self.crear_alerta("101")
        alerta.fecha_evento = ahora - timedelta(seconds=30)
        alerta.save()
        evaluar_alerta_para_incidencia(alerta)
        fila = self.fila_noc(ahora)
        self.assertTrue(fila.zabbix_reincidente)
        self.assertEqual(fila.zabbix_event_id, "101")
        self.assertEqual(fila.zabbix_estado, "PROBLEM")
        self.assertEqual(fila.tiempo_afectacion, timedelta(seconds=30))
        self.assertIsNone(fila.zabbix_recuperacion)
        self.assertEqual(fila.ultima_actividad, alerta.fecha_evento)
        registrar_recuperacion_alerta({
            "eventid": "101", "r_eventid": "201", "r_clock": str(int((ahora - timedelta(seconds=5)).timestamp())),
        })
        fila = self.fila_noc(ahora)
        self.assertEqual(fila.zabbix_estado, "RESOLVED")
        self.assertEqual(fila.tiempo_afectacion, timedelta(seconds=25))
        self.assertEqual(AlertaZabbix.objects.filter(incidencia_seguimiento=self.ticket).count(), 2)
        self.assertEqual(self.ticket.historial.filter(accion=AccionHistorial.RECUPERACION_ALERTA).count(), 2)
        self.login_operador()
        respuesta = self.client.get(reverse("incidencias:incidencias"), {"operativa": "reincidentes"})
        self.assertContains(respuesta, "noc-badge--flapping")
        self.assertContains(respuesta, "RESOLVED")
        self.assertContains(respuesta, "Reincidencia histórica")
        self.assertNotContains(respuesta, "Flapping reciente")

    @patch("incidencias.services.sincronizacion_alertas.crear_cliente_zabbix")
    def test_noc_sincronizaciones_repetidas_no_alteran_fechas_ni_duplican(self, crear_cliente):
        cliente = crear_cliente.return_value
        cliente.obtener_problemas_activos.return_value = [{
            "eventid": "100", "objectid": "20", "name": "Sin conexión", "severity": "4",
            "clock": str(int(self.inicial.fecha_evento.timestamp())), "hosts": [{"hostid": "10"}],
        }]
        cliente.obtener_recuperaciones.return_value = []
        self.assertTrue(sincronizar_alertas_zabbix(None)["ok"])
        actividad = self.fila_noc().ultima_actividad
        deteccion = Incidencia.objects.get(pk=self.ticket.pk).fecha_deteccion
        self.assertTrue(sincronizar_alertas_zabbix(None)["ok"])
        self.assertEqual(self.fila_noc().ultima_actividad, actividad)
        cliente.obtener_recuperaciones.return_value = [self.recuperacion(self.inicial)]
        self.assertTrue(sincronizar_alertas_zabbix(None)["ok"])
        actividad = self.fila_noc().ultima_actividad
        total = self.ticket.historial.count()
        self.assertTrue(sincronizar_alertas_zabbix(None)["ok"])
        fila = self.fila_noc()
        self.assertEqual(fila.zabbix_estado, "RESOLVED")
        self.assertEqual(fila.ultima_actividad, actividad)
        self.assertEqual(fila.fecha_deteccion, deteccion)
        self.assertIsNone(fila.fecha_cierre)
        self.assertEqual(self.ticket.historial.count(), total)

    def test_noc_filtros_operativos_y_cierre_administrativo(self):
        usuario = self.login_operador()
        url = reverse("incidencias:incidencias")
        self.assertEqual(self.client.get(url, {"operativa": "activas"}).context["total_general"], 1)
        self.assertEqual(self.client.get(url, {"operativa": "recuperadas"}).context["total_general"], 0)
        registrar_recuperacion_alerta(self.recuperacion(self.inicial))
        self.assertEqual(self.client.get(url, {"operativa": "activas"}).context["total_general"], 0)
        self.assertEqual(self.client.get(url, {"operativa": "recuperadas"}).context["total_general"], 1)
        Incidencia.objects.filter(pk=self.ticket.pk).update(tecnico_asignado=usuario)
        self.assertEqual(self.client.get(url, {"operativa": "asignadas"}).context["total_general"], 1)
        cierre = timezone.now()
        Incidencia.objects.filter(pk=self.ticket.pk).update(
            estado="CERRADA", fecha_resolucion=cierre, fecha_cierre=cierre, solucion="Validado por NOC",
        )
        self.assertEqual(self.client.get(url, {"operativa": "recuperadas"}).context["total_general"], 0)
        self.assertEqual(self.client.get(url, {"operativa": "cerradas"}).context["total_general"], 1)
        self.assertEqual(self.fila_noc().fecha_cierre, cierre)

    def test_noc_orden_por_actividad_y_duracion(self):
        self.login_operador()
        alerta = self.crear_alerta("102", trigger_id="99")
        alerta.fecha_evento = timezone.now() - timedelta(hours=1)
        alerta.save()
        otro = evaluar_alerta_para_incidencia(alerta)["incidencia"]
        url = reverse("incidencias:incidencias")
        for orden, esperado in [
            ("actividad_desc", otro.pk), ("actividad_asc", self.ticket.pk),
            ("duracion_desc", self.ticket.pk), ("duracion_asc", otro.pk),
        ]:
            with self.subTest(orden=orden):
                respuesta = self.client.get(url, {"ordenar": orden})
                self.assertEqual(list(respuesta.context["incidencias"])[0].pk, esperado)

    def test_noc_datos_desconocidos_y_duracion_no_inventada(self):
        manual = Incidencia.objects.create(
            titulo="Reporte manual", descripcion="Sin monitoreo", origen="MANUAL",
            nodo_afectado=self.componente.nodo, tipo_afectacion="NODO_COMPLETO",
            severidad="ALTA", fecha_deteccion=timezone.now(),
        )
        fila = anotar_estado_noc(Incidencia.objects.filter(pk=manual.pk)).get()
        self.assertIsNone(fila.zabbix_estado)
        self.assertIsNone(fila.tiempo_afectacion)
        self.assertEqual(formatear_duracion(fila.tiempo_afectacion), "Sin información")
        self.login_operador()
        self.assertContains(self.client.get(reverse("incidencias:incidencias")), "noc-badge--unknown")

    def test_migracion_bitacora_anterior_conserva_recepcion_y_fechas_ticket(self):
        alerta = self.crear_alerta("101")
        alerta.fecha_evento = timezone.now() - timedelta(minutes=10)
        alerta.save()
        evaluar_alerta_para_incidencia(alerta)
        registrar_recuperacion_alerta(self.recuperacion(alerta))
        self.ticket.historial.exclude(accion="NOTIFICACION").update(
            fecha_evento=timezone.now(), campo_modificado=None, valor_anterior=None, valor_nuevo=None,
        )
        recuperacion = self.ticket.historial.get(accion=AccionHistorial.RECUPERACION_ALERTA)
        HistorialIncidencia.objects.filter(pk=recuperacion.pk).update(
            estado_anterior="DETECTADA", estado_nuevo="DETECTADA",
        )
        recibido = recuperacion.creado_en
        migracion = import_module("incidencias.migrations.0007_normalizar_historial_monitoreo")
        migracion.normalizar_historial(apps, SimpleNamespace(connection=connection))
        recuperacion.refresh_from_db()
        alerta.refresh_from_db()
        self.assertEqual(recuperacion.fecha_evento, alerta.fecha_recuperacion)
        self.assertEqual(recuperacion.creado_en, recibido)
        self.assertEqual(recuperacion.valor_nuevo, "RESOLVED")
        self.assertIsNone(recuperacion.estado_anterior)
        self.assertEqual(self.ticket.historial.get(accion="CREACION").fecha_evento, self.inicial.fecha_evento)
        self.assertEqual(self.ticket.historial.get(accion="REINCIDENCIA_ALERTA").fecha_evento, alerta.fecha_evento)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.fecha_deteccion, self.inicial.fecha_evento)
        self.assertIsNone(self.ticket.fecha_resolucion)
        self.assertIsNone(self.ticket.fecha_cierre)

    @patch("incidencias.services.sincronizacion_alertas.crear_cliente_zabbix")
    def test_sin_clock_no_inventa_fecha_zabbix(self, crear_cliente):
        cliente = crear_cliente.return_value
        cliente.obtener_problemas_activos.return_value = [{
            "eventid": "999", "objectid": "20", "name": "Sin fecha", "hosts": [{"hostid": "10"}],
        }]
        cliente.obtener_recuperaciones.return_value = []
        resultado = sincronizar_alertas_zabbix(None)
        self.assertFalse(resultado["ok"])
        self.assertFalse(AlertaZabbix.objects.filter(event_id="999").exists())

    def test_filtros_noc_respetan_bandeja_tecnico(self):
        from .models import PerfilUsuario
        tecnico = User.objects.create_user(username="tecnico_noc")
        PerfilUsuario.objects.create(user=tecnico, rol="TECNICO")
        self.client.force_login(tecnico)
        url = reverse("incidencias:incidencias")
        self.assertEqual(self.client.get(url, {"operativa": "activas"}).context["total_general"], 0)
        Incidencia.objects.filter(pk=self.ticket.pk).update(tecnico_asignado=tecnico)
        self.assertEqual(self.client.get(url, {"operativa": "activas"}).context["total_general"], 1)

    def test_listado_compacto_paginado_y_filtros_persistentes(self):
        self.login_operador()
        Incidencia.objects.bulk_create([
            Incidencia(titulo=f"Manual {i}", descripcion="Reporte", origen="MANUAL",
                       nodo_afectado=self.componente.nodo, tipo_afectacion="NODO_COMPLETO",
                       severidad="ALTA", codigo=f"TEST-{i}", fecha_deteccion=timezone.now())
            for i in range(30)
        ])
        url = reverse("incidencias:incidencias")
        respuesta = self.client.get(url, {"q": "Manual", "ordenar": "actividad_desc"})
        self.assertEqual(respuesta.context["total_general"], 30)
        self.assertEqual(len(respuesta.context["incidencias"]), 25)
        self.assertContains(respuesta, 'page=2')
        self.assertContains(respuesta, 'q=Manual')
        self.assertContains(respuesta, '<th scope="col">', count=5)
        segunda = self.client.get(url, {"q": "Manual", "page": 2, "ordenar": "actividad_desc"})
        self.assertEqual(len(segunda.context["incidencias"]), 5)
        primera_ids = {fila.pk for fila in respuesta.context["incidencias"]}
        self.assertFalse(primera_ids.intersection(fila.pk for fila in segunda.context["incidencias"]))
        self.assertEqual(self.client.get(url, {"q": "Manual", "page": "error"}).context["page_obj"].number, 1)

    def test_contadores_ignoran_filtro_rapido_y_respetan_busqueda(self):
        self.login_operador()
        url = reverse("incidencias:incidencias")
        respuesta = self.client.get(url, {"operativa": "recuperadas"})
        contadores = {c["valor"]: c["total"] for c in respuesta.context["contadores_noc"]}
        self.assertEqual(contadores["activas"], 1)
        self.assertEqual(respuesta.context["total_general"], 0)
        respuesta = self.client.get(url, {"q": "inexistente"})
        self.assertTrue(all(c["total"] == 0 for c in respuesta.context["contadores_noc"]))

    def test_panel_y_pagina_completa_son_consultas_sin_mutaciones(self):
        self.login_operador()
        antes = Incidencia.objects.filter(pk=self.ticket.pk).values().get()
        historial_antes = self.ticket.historial.count()
        url = reverse("incidencias:incidencia_detalle", args=[self.ticket.pk])
        respuesta = self.client.get(url, {"panel": "1"})
        self.assertTemplateUsed(respuesta, "incidencias/incidencias/panel.html")
        for texto in ("Abrir página completa", "Técnico", "Prioridad", "Detección", "Recuperación Zabbix", "Cierre NOC", "SLA", "Historial"):
            self.assertContains(respuesta, texto)
        self.assertTemplateUsed(self.client.get(url), "incidencias/incidencias/detalle.html")
        self.assertEqual(Incidencia.objects.filter(pk=self.ticket.pk).values().get(), antes)
        self.assertEqual(self.ticket.historial.count(), historial_antes)

    def test_notificaciones_ocultas_por_defecto_y_filtro_sin_borrar_historial(self):
        self.login_operador()
        registro = HistorialIncidencia.objects.create(
            incidencia=self.ticket, accion=AccionHistorial.NOTIFICACION,
            descripcion="Notificación de prueba conservada en BD",
        )
        url = reverse("incidencias:incidencia_detalle", args=[self.ticket.pk])
        total = self.ticket.historial.count()
        for panel in (False, True):
            for mostrar in (False, True):
                with self.subTest(panel=panel, mostrar=mostrar):
                    parametros = {"panel": "1"} if panel else {}
                    if mostrar:
                        parametros["mostrar_notificaciones"] = "1"
                    respuesta = self.client.get(url, parametros)
                    self.assertContains(respuesta, "Mostrar notificaciones")
                    self.assertEqual(respuesta.context["mostrar_notificaciones"], mostrar)
                    self.assertEqual(respuesta.context["historial"].filter(pk=registro.pk).exists(), mostrar)
                    self.assertTrue(respuesta.context["historial"].filter(accion="CREACION").exists())
                    self.assertEqual(self.ticket.historial.count(), total)
                    if mostrar:
                        self.assertContains(respuesta, registro.descripcion)
                    else:
                        self.assertNotContains(respuesta, registro.descripcion)

    def test_panel_respeta_permisos_y_oculta_asignacion_a_tecnico(self):
        from .models import PerfilUsuario
        tecnico = User.objects.create_user(username="tech_panel")
        PerfilUsuario.objects.create(user=tecnico, rol="TECNICO")
        self.client.force_login(tecnico)
        url = reverse("incidencias:incidencia_detalle", args=[self.ticket.pk])
        self.assertEqual(self.client.get(url, {"panel": "1"}).status_code, 403)
        lista = self.client.get(reverse("incidencias:incidencias"))
        self.assertFalse(lista.context["puede_asignar_incidencia"])

    def test_recuperacion_original_sin_duplicados_ni_cambio_estado(self):
        evento = self.recuperacion(self.inicial)
        self.assertTrue(registrar_recuperacion_alerta(evento))
        self.assertFalse(registrar_recuperacion_alerta(evento))
        self.inicial.refresh_from_db()
        self.ticket.refresh_from_db()
        self.assertEqual(self.inicial.estado_zabbix, "RESOLVED")
        self.assertEqual(self.inicial.recovery_event_id, "200")
        self.assertEqual(self.ticket.estado, "DETECTADA")
        historial = self.ticket.historial.get(accion=AccionHistorial.RECUPERACION_ALERTA)
        self.assertEqual(historial.fecha_evento, self.inicial.fecha_recuperacion)
        self.assertIn("Event ID: 100.", historial.descripcion)

    def test_ciclos_flapping_conservan_ticket_y_recuperaciones(self):
        registrar_recuperacion_alerta(self.recuperacion(self.inicial))
        for event_id in ("101", "102"):
            alerta = self.crear_alerta(event_id)
            resultado = evaluar_alerta_para_incidencia(alerta)
            self.assertEqual(resultado["estado"], "REINCIDENCIA_REGISTRADA")
            self.assertEqual(resultado["incidencia"], self.ticket)
            evaluar_alerta_para_incidencia(alerta)
            registrar_recuperacion_alerta(self.recuperacion(alerta, "2" + event_id))
        self.assertEqual(Incidencia.objects.count(), 1)
        self.assertEqual(self.ticket.historial.filter(accion=AccionHistorial.REINCIDENCIA_ALERTA).count(), 2)
        self.assertEqual(self.ticket.historial.filter(accion=AccionHistorial.RECUPERACION_ALERTA).count(), 3)

    def test_sin_ticket_no_agrega_historial_a_otro_trigger(self):
        alerta = self.crear_alerta("103", trigger_id="99")
        registrar_recuperacion_alerta(self.recuperacion(alerta))
        self.assertFalse(self.ticket.historial.filter(accion=AccionHistorial.RECUPERACION_ALERTA).exists())

    def test_error_historial_revierte_recuperacion(self):
        with patch.object(HistorialIncidencia.objects, "create", side_effect=RuntimeError("Fallo")):
            with self.assertRaises(RuntimeError):
                registrar_recuperacion_alerta(self.recuperacion(self.inicial))
        self.inicial.refresh_from_db()
        self.assertEqual(self.inicial.estado_zabbix, "PROBLEM")

    def test_vincula_reincidencias_anteriores_para_recuperarlas(self):
        alerta = self.crear_alerta("101")
        HistorialIncidencia.objects.create(
            incidencia=self.ticket, accion=AccionHistorial.REINCIDENCIA_ALERTA,
            descripcion="Reincidencia. Nuevo Event ID: 101. Alerta: 'Sin conexión'.",
        )
        AlertaZabbix.objects.update(incidencia_seguimiento=None)
        migracion = import_module("incidencias.migrations.0006_alertazabbix_incidencia_seguimiento_and_more")
        migracion.vincular_alertas_existentes(apps, SimpleNamespace(connection=connection))
        self.inicial.refresh_from_db()
        alerta.refresh_from_db()
        self.assertEqual(self.inicial.incidencia_seguimiento, self.ticket)
        self.assertEqual(alerta.incidencia_seguimiento, self.ticket)
        registrar_recuperacion_alerta(self.recuperacion(alerta))
        self.assertTrue(self.ticket.historial.filter(accion=AccionHistorial.RECUPERACION_ALERTA).exists())

    def test_recuperacion_se_conserva_con_componente_inactivo(self):
        ComponenteRed.objects.filter(pk=self.componente.pk).update(activo=False)
        registrar_recuperacion_alerta(self.recuperacion(self.inicial))
        self.assertTrue(self.ticket.historial.filter(accion=AccionHistorial.RECUPERACION_ALERTA).exists())

    @patch("incidencias.services.sincronizacion_alertas.crear_cliente_zabbix")
    def test_sincronizacion_consulta_recuperaciones_aunque_no_haya_problemas(self, crear_cliente):
        cliente = crear_cliente.return_value
        cliente.obtener_problemas_activos.return_value = []
        cliente.obtener_recuperaciones.return_value = [self.recuperacion(self.inicial)]
        resultado = sincronizar_alertas_zabbix(None)
        self.assertTrue(resultado["ok"])
        self.assertEqual(resultado["recuperadas"], 1)
        cliente.obtener_recuperaciones.assert_called_once_with(["100"])

    def test_cliente_confirma_evento_y_hora_de_recuperacion(self):
        cliente = ZabbixClient("http://zabbix", token_api="prueba", usar_token=True)
        with patch.object(cliente, "_request", side_effect=[
            [{"eventid": "100", "r_eventid": "200"}, {"eventid": "101", "r_eventid": "0"}],
            [{"eventid": "200", "clock": "1234567890"}],
        ]) as request:
            self.assertEqual(cliente.obtener_recuperaciones(["100", "101"]), [
                {"eventid": "100", "r_eventid": "200", "r_clock": "1234567890"},
            ])
            self.assertEqual(request.call_args_list[0].args[0], "event.get")
        with patch.object(cliente, "_request", side_effect=[[{"eventid": "100", "r_eventid": "200"}], []]):
            with self.assertRaises(ZabbixAPIError):
                cliente.obtener_recuperaciones(["100"])


class FormatoRecuperacionTests(SimpleTestCase):
    def test_creacion_muestra_problema_de_alerta_original(self):
        evento = SimpleNamespace(accion="CREACION", descripcion=(
            "Incidencia creada automáticamente desde una alerta de Zabbix. "
            "Severidad: Alta. Tiempo activa: 323.4 minutos. Tiempo mínimo requerido: 3 minutos. "
            "Componente asociado: ZBX-10684."
        ))
        incidencia = SimpleNamespace(alerta_zabbix=SimpleNamespace(nombre_alerta="Router sin conexión"))
        html = Template("{% load noc %}{% evento_zabbix evento incidencia %}").render(
            Context({"evento": evento, "incidencia": incidencia})
        )
        self.assertIn("Problema detectado:", html)
        self.assertIn("Router sin conexión", html)
        self.assertLess(html.index("Problema detectado:"), html.index("Severidad:"))

    def render_evento(self, accion, descripcion):
        return Template("{% load noc %}{% evento_zabbix evento %}").render(
            Context({"evento": SimpleNamespace(accion=accion, descripcion=descripcion)})
        )

    def test_creacion_antigua_y_actual_separan_datos_etiquetados(self):
        for identificadores in ("", "PROBLEM. Event ID: 100. Trigger ID: 20. "):
            html = self.render_evento("CREACION", (
                "Incidencia creada automáticamente desde una alerta de Zabbix. " + identificadores +
                "Severidad: Baja. Tiempo activa: 331.1 minutos. Tiempo mínimo requerido: 10 minutos. "
                "Componente asociado: ZBX-10684."
            ))
            for dato in ("Severidad:", "Baja", "331.1 minutos", "Tiempo mínimo requerido:", "10 minutos", "ZBX-10684"):
                self.assertIn(dato, html)
            self.assertIn('<dl class="zabbix-event-facts">', html)
            if identificadores:
                self.assertIn("Evento del problema:", html)

    def test_reincidencia_separa_alerta_trigger_y_evento(self):
        html = self.render_evento("REINCIDENCIA_ALERTA", (
            "Reincidencia de la misma falla detectada por Zabbix. Trigger ID: 25259. "
            "Nuevo Event ID: 10479. Alerta: 'Router <script>reiniciado</script>'."
        ))
        for dato in ("Alerta:", "Trigger ID:", "25259", "Nuevo evento del problema:", "10479"):
            self.assertIn(dato, html)
        self.assertNotIn("<script>", html)

    def test_creacion_manual_conserva_texto_original(self):
        html = self.render_evento("CREACION", "Incidencia registrada manualmente.")
        self.assertIn("Incidencia registrada manualmente.", html)
        self.assertNotIn('zabbix-event-facts', html)

    def renderizar(self, descripcion):
        return Template("{% load noc %}{% recuperacion_zabbix evento %}").render(
            Context({"evento": SimpleNamespace(descripcion=descripcion)})
        )

    def test_formatea_recuperacion_guardada_sin_cambiar_mensaje(self):
        descripcion = (
            "Zabbix registró RESOLVED: recuperación de la alerta 'Router reiniciado'. "
            "Trigger ID: 25259. Event ID: 10479. Recovery Event ID: 10481. "
            "Duración de la afectación: 00 h 09 min 03 s. "
            "El estado administrativo del ticket se mantiene sin cambios."
        )
        html = self.renderizar(descripcion)
        for valor in ("Alerta recuperada", "Router reiniciado", "00 h 09 min 03 s", "25259", "10479", "10481"):
            self.assertIn(valor, html)
        self.assertIn('class="zabbix-recovery-identifiers"', html)
        self.assertNotIn(descripcion, html)

    def test_mensajes_anteriores_sin_duracion(self):
        html = self.renderizar(
            "Zabbix registró RESOLVED: recuperación de la alerta 'Router'. "
            "Trigger ID: 20. Event ID: 100. Recovery Event ID: 200."
        )
        self.assertIn("Alerta recuperada", html)
        self.assertNotIn("Duración de la afectación", html)

    def test_texto_desconocido_se_conserva_y_se_escapa(self):
        html = self.renderizar("Texto anterior <script>alert(1)</script>")
        self.assertIn("Texto anterior", html)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)


class AccionesDetalleTests(TestCase):
    def setUp(self):
        from .models import AsignacionIncidencia, PerfilUsuario
        self.Asignacion = AsignacionIncidencia
        self.operador = User.objects.create_user(username="operador_acciones", is_superuser=True)
        self.anterior = User.objects.create_user(username="tecnico_anterior")
        self.nuevo = User.objects.create_user(username="tecnico_nuevo")
        PerfilUsuario.objects.create(user=self.anterior, rol="TECNICO")
        PerfilUsuario.objects.create(user=self.nuevo, rol="TECNICO")
        ubicacion = Ubicacion.objects.create(nombre="Sede")
        nodo = Nodo.objects.create(codigo="N-ACC", nombre="Nodo acciones", ubicacion=ubicacion)
        self.ticket = Incidencia.objects.create(
            titulo="Falla de prueba", descripcion="Sin servicio", nodo_afectado=nodo,
            origen="MANUAL", tipo_afectacion="NODO_COMPLETO", severidad="ALTA",
            fecha_deteccion=timezone.now() - timedelta(hours=2),
            fecha_registro=timezone.now() - timedelta(minutes=90),
        )
        self.inicial = self.Asignacion.objects.create(
            incidencia=self.ticket, tecnico=self.anterior, asignado_por=self.operador,
            fecha_asignacion=timezone.now() - timedelta(hours=1),
        )
        self.url = reverse("incidencias:incidencia_detalle", args=[self.ticket.pk])
        self.client.force_login(self.operador)

    def test_reasignar_cambia_responsable_y_conserva_fechas_iniciales(self):
        fecha = self.ticket.fecha_asignacion
        respuesta = self.client.post(self.url, {
            "tipo_registro": "ESCALAMIENTO", "nuevo_tecnico": self.nuevo.pk, "detalle": "Atención especializada",
        })
        self.assertRedirects(respuesta, self.url)
        self.ticket.refresh_from_db()
        self.inicial.refresh_from_db()
        self.assertEqual(self.ticket.tecnico_asignado, self.nuevo)
        self.assertFalse(self.inicial.activo)
        self.assertEqual(self.Asignacion.objects.filter(incidencia=self.ticket, activo=True).get().tecnico, self.nuevo)
        self.assertEqual(self.ticket.fecha_asignacion, fecha)
        self.assertEqual(self.ticket.estado, "EN_ATENCION")
        registro = self.ticket.historial.get(accion="REASIGNACION")
        self.assertEqual(registro.valor_anterior, self.anterior.username)
        self.assertEqual(registro.valor_nuevo, self.nuevo.username)
        self.assertIn("Atención especializada", registro.descripcion)
        self.client.force_login(self.anterior)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.post(self.url, {"tipo_registro": "SEGUIMIENTO", "detalle": "No autorizado"}).status_code, 403)

    def test_guardar_asignacion_inactiva_no_revierte_responsable(self):
        self.Asignacion.objects.create(incidencia=self.ticket, tecnico=self.nuevo, asignado_por=self.operador)
        self.inicial.refresh_from_db()
        total = self.ticket.historial.count()
        self.inicial.save()
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.tecnico_asignado, self.nuevo)
        self.assertEqual(self.ticket.historial.count(), total)

    def test_reasignacion_usa_responsable_actual_aunque_instancia_este_desactualizada(self):
        desactualizada = Incidencia.objects.get(pk=self.ticket.pk)
        self.Asignacion.objects.create(incidencia=self.ticket, tecnico=self.nuevo, asignado_por=self.operador)
        tercero = User.objects.create_user(username="tercer_tecnico")
        self.Asignacion.objects.create(incidencia=desactualizada, tecnico=tercero, asignado_por=self.operador)
        registro = self.ticket.historial.filter(accion="REASIGNACION").order_by("-pk").first()
        self.assertEqual(registro.valor_anterior, self.nuevo.username)
        self.assertEqual(registro.valor_nuevo, tercero.username)
        self.assertEqual(self.ticket.asignaciones.filter(activo=True).get().tecnico, tercero)

    def test_escalamiento_exige_otro_responsable(self):
        for valor in ("", self.anterior.pk):
            respuesta = self.client.post(self.url, {
                "tipo_registro": "ESCALAMIENTO", "nuevo_tecnico": valor, "detalle": "Reasignar",
            })
            self.assertEqual(respuesta.status_code, 200)
            self.assertIn("nuevo_tecnico", respuesta.context["form_avance"].errors)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.tecnico_asignado, self.anterior)
        self.assertEqual(self.ticket.asignaciones.count(), 1)

    def test_error_de_historial_revierte_toda_reasignacion(self):
        with patch.object(HistorialIncidencia.objects, "create", side_effect=RuntimeError("Fallo")):
            with self.assertRaises(RuntimeError):
                self.Asignacion.objects.create(incidencia=self.ticket, tecnico=self.nuevo, asignado_por=self.operador)
        self.ticket.refresh_from_db()
        self.inicial.refresh_from_db()
        self.assertEqual(self.ticket.tecnico_asignado, self.anterior)
        self.assertTrue(self.inicial.activo)
        self.assertEqual(self.ticket.asignaciones.count(), 1)

    def test_comentarios_ignoran_campos_ajenos_al_tipo(self):
        for tipo in ("SEGUIMIENTO", "DIAGNOSTICO", "SOLUCION", "OBSERVACION"):
            with self.subTest(tipo=tipo):
                respuesta = self.client.post(self.url, {
                    "tipo_registro": tipo, "detalle": "Validación técnica",
                    "nuevo_tecnico": "no-valido", "fecha_cierre": "no-valida",
                })
                self.assertRedirects(respuesta, self.url)
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.fecha_cierre)
        self.assertEqual(self.ticket.tecnico_asignado, self.anterior)

    def test_cierre_exige_fecha_y_comentario_y_no_reasigna(self):
        respuesta = self.client.post(self.url, {"tipo_registro": "CIERRE"})
        self.assertEqual(respuesta.status_code, 200)
        self.assertTrue(respuesta.context["form_avance"].errors)
        self.assertContains(respuesta, 'data-action-errors="true"')
        fecha = timezone.localtime(timezone.now() - timedelta(minutes=1)).replace(second=0, microsecond=0)
        respuesta = self.client.post(self.url, {
            "tipo_registro": "CIERRE", "detalle": "Servicio estable, validado por NOC",
            "fecha_cierre": fecha.strftime("%Y-%m-%dT%H:%M"), "nuevo_tecnico": "ignorado",
        })
        self.assertRedirects(respuesta, self.url)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.estado, "CERRADA")
        self.assertEqual(self.ticket.fecha_cierre, fecha)
        self.assertEqual(self.ticket.tecnico_asignado, self.anterior)
        self.assertFalse(self.ticket.asignaciones.filter(activo=True).exists())
        self.assertEqual(self.ticket.historial.filter(accion="CIERRE").count(), 1)

    def test_tecnico_no_disponible_no_deja_cambios_parciales(self):
        self.nuevo.perfil_incidencias.disponible = False
        self.nuevo.perfil_incidencias.save()
        respuesta = self.client.post(self.url, {
            "tipo_registro": "ESCALAMIENTO", "nuevo_tecnico": self.nuevo.pk, "detalle": "Escalar",
        })
        self.assertEqual(respuesta.status_code, 200)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.tecnico_asignado, self.anterior)
        self.assertEqual(self.ticket.asignaciones.filter(activo=True).count(), 1)


class IncidenciaManualTests(TestCase):
    def setUp(self):
        self.usuario = User.objects.create_user(username="operador", is_superuser=True)
        self.client.force_login(self.usuario)
        ubicacion = Ubicacion.objects.create(nombre="Prueba")
        self.nodo = Nodo.objects.create(codigo="PRUEBA", nombre="Nodo prueba", ubicacion=ubicacion)
        self.url = reverse("incidencias:incidencia_crear")
        self.datos = {
            "titulo": "Corte de energía", "descripcion": "Nodo sin energía",
            "nodo_afectado": self.nodo.pk, "tipo_afectacion": "NODO_COMPLETO",
            "severidad": "ALTA", "prioridad": "ALTA",
            "fecha_deteccion": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        }

    def test_pagina_y_boton(self):
        self.assertContains(self.client.get(self.url), "Crear incidencia manual")
        self.assertContains(self.client.get(reverse("incidencias:incidencias")), self.url)

    def test_crea_con_historial_y_usuario_sin_alerta(self):
        respuesta = self.client.post(self.url, self.datos)
        incidencia = Incidencia.objects.get()
        self.assertRedirects(respuesta, reverse("incidencias:incidencia_detalle", args=[incidencia.pk]))
        self.assertEqual(incidencia.origen, "MANUAL")
        self.assertEqual(incidencia.registrado_por, self.usuario)
        self.assertIsNone(incidencia.alerta_zabbix)
        self.assertTrue(incidencia.historial.filter(accion="CREACION", usuario=self.usuario).exists())

    def test_ultima_actividad_usa_bitacora_y_conserva_deteccion(self):
        self.client.post(self.url, self.datos)
        incidencia = Incidencia.objects.get()
        deteccion = incidencia.fecha_deteccion
        incidencia.historial.all().delete()
        url_lista = reverse("incidencias:incidencias")

        respuesta = self.client.get(url_lista)
        self.assertContains(respuesta, "Última actividad")
        self.assertEqual(respuesta.context["incidencias"].get().ultima_actividad, deteccion)

        # Una recuperación histórica recibida después no debe desplazar
        # una actuación operativa que ocurrió más tarde.
        avance = deteccion + timedelta(minutes=30)
        HistorialIncidencia.objects.create(
            incidencia=incidencia, accion=AccionHistorial.ATENCION, fecha_evento=avance,
        )
        HistorialIncidencia.objects.create(
            incidencia=incidencia, accion=AccionHistorial.RECUPERACION_ALERTA,
            fecha_evento=deteccion + timedelta(minutes=20),
        )
        HistorialIncidencia.objects.create(
            incidencia=incidencia, accion=AccionHistorial.NOTIFICACION,
            fecha_evento=avance + timedelta(minutes=5),
        )
        Incidencia.objects.filter(pk=incidencia.pk).update(actualizado_en=avance + timedelta(hours=1))
        fila = self.client.get(url_lista).context["incidencias"].get()
        self.assertEqual(fila.ultima_actividad, avance)
        self.assertEqual(fila.fecha_deteccion, deteccion)

        recuperacion = avance + timedelta(minutes=10)
        HistorialIncidencia.objects.create(
            incidencia=incidencia, accion=AccionHistorial.RECUPERACION_ALERTA,
            fecha_evento=recuperacion,
        )
        respuesta = self.client.get(url_lista)
        self.assertEqual(respuesta.context["incidencias"].get().ultima_actividad, recuperacion)
        self.assertContains(respuesta, timezone.localtime(recuperacion).strftime("%H:%M:%S"))

    def test_componente_obligatorio_y_fecha_futura(self):
        datos = {**self.datos, "tipo_afectacion": "COMPONENTE"}
        self.assertContains(self.client.post(self.url, datos), "deben tener componente principal")
        datos = {**self.datos, "fecha_deteccion": "2099-01-01T12:00"}
        self.assertContains(self.client.post(self.url, datos), "no puede estar en el futuro")
        self.assertFalse(Incidencia.objects.exists())

    def test_sin_permiso_no_puede_crear(self):
        usuario = User.objects.create_user(username="sin_permiso")
        self.client.force_login(usuario)
        self.assertEqual(self.client.post(self.url, self.datos).status_code, 302)
        self.assertFalse(Incidencia.objects.exists())

    def test_componentes_filtrados_y_rechazo_de_otro_nodo(self):
        otro_nodo = Nodo.objects.create(codigo="OTRO", nombre="Otro", ubicacion=self.nodo.ubicacion)
        propio = ComponenteRed.objects.create(nodo=self.nodo, codigo="R1", nombre="Router 1", tipo="ROUTER", es_monitoreado_zabbix=False)
        ajeno = ComponenteRed.objects.create(nodo=otro_nodo, codigo="R2", nombre="Router 2", tipo="ROUTER", es_monitoreado_zabbix=False)
        datos = {**self.datos, "tipo_afectacion": "COMPONENTE", "componente_principal": propio.pk}
        form = IncidenciaManualForm(datos)
        self.assertEqual(list(form.fields["componente_principal"].queryset), [propio])
        self.assertTrue(form.is_valid(), form.errors)
        form = IncidenciaManualForm({**datos, "componente_principal": ajeno.pk})
        self.assertFalse(form.is_valid())
        self.assertIn("componente_principal", form.errors)
        self.assertFalse(IncidenciaManualForm().fields["componente_principal"].queryset.exists())

    def test_nodo_temporal_oculto_y_componentes_accesibles(self):
        pendiente = obtener_nodo_pendiente()
        componente = ComponenteRed.objects.create(
            nodo=pendiente, codigo="ZBX-TEST", nombre="Equipo sin clasificar",
            tipo="OTRO", es_monitoreado_zabbix=False,
        )
        self.assertNotContains(self.client.get(reverse("incidencias:nodos_lista")), "ZBX-PENDIENTE")
        self.assertNotContains(self.client.get(reverse("incidencias:ubicaciones_lista")), pendiente.ubicacion.nombre)
        inventario = self.client.get(reverse("incidencias:infraestructura_inventario"))
        self.assertNotContains(inventario, "ZBX-PENDIENTE")
        self.assertEqual(inventario.context["total_nodos"], 1)
        self.assertEqual(inventario.context["componentes_pendientes"], 1)
        lista = self.client.get(reverse("incidencias:componentes_lista"), {"pendientes": "1"})
        self.assertContains(lista, "Equipo sin clasificar")
        self.assertContains(lista, "Sin nodo asignado")
        self.assertNotContains(lista, "ZBX-PENDIENTE")
        form = ComponenteRedForm(instance=componente)
        self.assertIsNone(form.initial["nodo"])
        self.assertNotIn(pendiente, form.fields["nodo"].queryset)
        self.assertNotIn(pendiente, IncidenciaManualForm().fields["nodo_afectado"].queryset)
        self.assertEqual(obtener_nodo_pendiente().pk, pendiente.pk)
