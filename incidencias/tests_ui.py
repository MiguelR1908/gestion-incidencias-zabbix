"""Cobertura de pantallas con datos sintéticos y sin conexiones a Zabbix."""
import os
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.template.loader import get_template
from django.template import TemplateDoesNotExist
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    AlertaZabbix, AsignacionIncidencia, ComponenteRed, ConfiguracionZabbix,
    Incidencia, Nodo, PerfilUsuario, SLAIncidencia, Ubicacion,
)
from .services.evaluacion_alertas import evaluar_alerta_para_incidencia
from .services.sincronizacion_alertas import registrar_recuperacion_alerta


class PantallasUITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.operador = User.objects.create_user(username="operador_demo", first_name="Operador", last_name="de pruebas NOC", is_superuser=True, is_staff=True)
        cls.tecnico = User.objects.create_user(username="tecnico_demo", first_name="Técnico", last_name="de guardia")
        PerfilUsuario.objects.create(user=cls.tecnico, rol="TECNICO")
        cls.ubicacion = Ubicacion.objects.create(nombre="Sede de prueba - Centro de operaciones regional")
        cls.nodo = Nodo.objects.create(codigo="NOC-DEMO", nombre="Nodo regional de prueba con descripción extensa", ubicacion=cls.ubicacion)
        cls.componente = ComponenteRed.objects.create(nodo=cls.nodo, codigo="ROUTER-DEMO", nombre="Router de distribución regional y enlace principal", tipo="ROUTER", host_id_zabbix="101")
        cls.configuracion = ConfiguracionZabbix.objects.create(nombre="Integración de prueba sin conexión externa", url_api="https://zabbix.example.test/api_jsonrpc.php", usar_token=True, token_api="token-sintetico", conexion_exitosa=True)
        cls.tickets = []
        for i in range(4):
            alerta = AlertaZabbix.objects.create(componente_red=cls.componente, event_id=str(1000 + i), host_id="101", trigger_id=str(2000 + i), nombre_alerta="Cisco IOS: Router de distribución sin conexión con el nodo regional", severidad="ALTA", fecha_evento=timezone.now() - timedelta(hours=2))
            ticket = evaluar_alerta_para_incidencia(alerta, cls.operador)["incidencia"]
            cls.tickets.append(ticket)
            if i:
                AsignacionIncidencia.objects.create(incidencia=ticket, tecnico=cls.tecnico, asignado_por=cls.operador, comentario="Validación operativa en ambiente de prueba.")
                registrar_recuperacion_alerta({"eventid": alerta.event_id, "r_eventid": str(3000+i), "r_clock": str(int((timezone.now()-timedelta(minutes=20)).timestamp()))}, cls.operador)
            if i == 2:
                nueva = AlertaZabbix.objects.create(componente_red=cls.componente, event_id="1099", host_id="101", trigger_id=alerta.trigger_id, nombre_alerta=alerta.nombre_alerta, severidad="ALTA", fecha_evento=timezone.now()-timedelta(minutes=10))
                evaluar_alerta_para_incidencia(nueva, cls.operador)
            if i == 3:
                ticket.refresh_from_db()
                ticket.solucion = "Servicio validado en datos de prueba."
                ticket.fecha_resolucion = timezone.now()
                ticket.fecha_cierre = timezone.now()
                ticket.estado = "CERRADA"
                ticket.save()

    def test_todas_las_plantillas_compilan(self):
        for raiz in (settings.BASE_DIR / "incidencias/templates", settings.BASE_DIR / "templates"):
            for archivo in raiz.rglob("*.html"):
                with self.subTest(plantilla=str(archivo)):
                    get_template(archivo.relative_to(raiz).as_posix())

    def test_pantallas_con_datos_de_prueba(self):
        self.client.force_login(self.operador)
        pantallas = [(nombre, ()) for nombre in (
            "dashboard", "incidencias", "incidencia_crear", "asignaciones", "notificaciones_lista",
            "infraestructura_inventario", "ubicaciones_lista", "ubicacion_crear", "nodos_lista", "nodo_crear",
            "componentes_lista", "componente_crear", "usuarios_lista", "usuario_crear", "sla_configuracion_lista",
            "configuracion_zabbix_lista", "configuracion_zabbix_crear", "zabbix_hosts_lista", "zabbix_alertas_activas",
            "alertas_sistema_lista", "reporte_incidencias", "reporte_nodos_componentes", "reporte_sla_tiempos", "reporte_tecnicos",
            "reporte_incidencias_pdf",
        )]
        pantallas.extend([
            ("incidencia_detalle", (self.tickets[2].pk,)), ("incidencia_asignar", (self.tickets[0].pk,)),
            ("incidencia_resolver", (self.tickets[1].pk,)), ("usuario_editar", (self.tecnico.pk,)),
            ("ubicacion_editar", (self.ubicacion.pk,)), ("nodo_editar", (self.nodo.pk,)),
            ("componente_editar", (self.componente.pk,)), ("configuracion_zabbix_editar", (self.configuracion.pk,)),
            ("sla_configuracion_editar", (SLAIncidencia.objects.first().pk,)),
            ("reporte_incidencia", (self.tickets[2].pk,)),
        ])
        host = {"hostid": "101", "host": "ROUTER-DEMO", "name": self.componente.nombre, "status": "0", "interfaces": [{"ip": "192.0.2.10"}]}
        problema = {"eventid": "1099", "objectid": "2002", "name": self.componente.nombre + ": Sin respuesta ICMP", "severity": "4", "clock": str(int(timezone.now().timestamp())), "hosts": [host], "acknowledged": "0", "tags": []}
        with patch("incidencias.zabbix_api.ZabbixClient.obtener_hosts", return_value=[host]), patch("incidencias.zabbix_api.ZabbixClient.obtener_problemas_activos", return_value=[problema]), patch("incidencias.zabbix_api.ZabbixClient.obtener_interfaces_hosts", return_value=[host]), patch("requests.post", side_effect=AssertionError("La auditoría no debe conectarse a servicios reales")):
            for nombre, args in pantallas:
                with self.subTest(pantalla=nombre):
                    try:
                        respuesta = self.client.get(reverse("incidencias:" + nombre, args=args), follow=True)
                    except TemplateDoesNotExist:
                        if os.environ.get("FIBER_UI_BASELINE") == "1":
                            print(f"BASELINE: plantilla ausente en {nombre}")
                            continue
                        raise
                    self.assertEqual(respuesta.status_code, 200)
                    if nombre == "reporte_incidencia" and os.environ.get("FIBER_UI_BASELINE") != "1":
                        self.assertContains(respuesta, self.tickets[2].codigo)
                        self.assertContains(respuesta, "Reporte individual de incidencia")
                    self._snapshot(nombre, respuesta.content.decode())
            for nombre, url in [("admin", "/admin/"), ("admin_incidencia", f"/admin/incidencias/incidencia/{self.tickets[2].pk}/change/")]:
                respuesta = self.client.get(url)
                self.assertEqual(respuesta.status_code, 200)
                self.assertContains(respuesta, "ui_admin.css")
                self._snapshot(nombre, respuesta.content.decode())
            panel = self.client.get(reverse("incidencias:incidencia_detalle", args=[self.tickets[2].pk]), {"panel": "1"})
            self.assertEqual(panel.status_code, 200)
            listado = self.client.get(reverse("incidencias:incidencias")).content.decode()
            self._snapshot("incidencia_panel", listado.replace('<dialog id="noc-drawer"', '<dialog open id="noc-drawer"').replace('<div id="noc-drawer-content" aria-live="polite"></div>', '<div id="noc-drawer-content" aria-live="polite">' + panel.content.decode() + '</div>'))
            detalle = self.client.get(reverse("incidencias:incidencia_detalle", args=[self.tickets[2].pk])).content.decode()
            for nombre, tipo, seccion in [("incidencia_bitacora", "SEGUIMIENTO", "bitacora"), ("accion_reasignacion", "ESCALAMIENTO", "accion"), ("accion_cierre", "CIERRE", "accion")]:
                # Vista focalizada de componentes: evita un fallo de pintura
                # de Chrome headless en Windows al capturar después de scroll.
                ocultar = "#accion" if seccion == "bitacora" else "#bitacora"
                estilo = "<style>.incident-detail-hero,.detail-key-data,#resumen,.incident-detail-footer," + ocultar + "{display:none!important}</style>"
                script = "<script>document.addEventListener('DOMContentLoaded',()=>{const tipo=document.getElementById('id_tipo_registro');if(tipo){tipo.value='" + tipo + "';tipo.dispatchEvent(new Event('change'))}});</script>"
                self._snapshot(nombre, detalle.replace("</head>", estilo + "</head>").replace("</body>", script + "</body>"))
        respuesta = self.client.get(reverse("incidencias:acceso_denegado"))
        self.assertEqual(respuesta.status_code, 403)
        self._snapshot("403", respuesta.content.decode())
        self.client.logout()
        for nombre, url, estado in [("login", reverse("incidencias:login"), 200), ("404", "/ruta-ui-inexistente/", 404)]:
            respuesta = self.client.get(url)
            self.assertEqual(respuesta.status_code, estado)
            self._snapshot(nombre, respuesta.content.decode())

    def _snapshot(self, nombre, html):
        destino = os.environ.get("FIBER_UI_AUDIT_DIR")
        if not destino:
            return
        from django.contrib.staticfiles import finders
        import re
        def recurso(match):
            encontrado = finders.find(match[1].split("?")[0])
            return Path(encontrado).as_uri() if encontrado else match[0]
        html = re.sub(r"/static/([^\"'<>]+)", recurso, html)
        carpeta = Path(destino)
        carpeta.mkdir(parents=True, exist_ok=True)
        (carpeta / (nombre + ".html")).write_text(html, encoding="utf-8")
