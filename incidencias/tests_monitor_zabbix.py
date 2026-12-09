from copy import deepcopy
from datetime import timedelta
import json
import os
from pathlib import Path
import statistics
import time
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from .models import (
    AlertaZabbix, ComponenteRed, ConfiguracionZabbix, HistorialIncidencia,
    Incidencia, LogIntegracionZabbix, Nodo, PerfilUsuario, Ubicacion,
)
from .services.monitor_zabbix import preparar_monitor
from .zabbix_api import ZabbixClient, ZabbixAPIError


class MonitorZabbixTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ahora = timezone.now()
        cls.admin = User.objects.create_user(username="monitor_admin", is_superuser=True)
        cls.tecnico = User.objects.create_user(username="monitor_tecnico")
        PerfilUsuario.objects.create(user=cls.tecnico, rol="TECNICO")
        cls.config = ConfiguracionZabbix.objects.create(nombre="Monitor sintético", url_api="https://zabbix.example.test/api_jsonrpc.php", usar_token=True, token_api="solo-pruebas", conexion_exitosa=True)
        ubicacion = Ubicacion.objects.create(nombre="Sede de pruebas")
        cls.nodo = Nodo.objects.create(codigo="N-CENTRO", nombre="Nodo compartido", ubicacion=ubicacion)
        cls.c1 = ComponenteRed.objects.create(codigo="C-CORE", nombre="Componente de inventario", nodo=cls.nodo, tipo="ROUTER", host_id_zabbix="101", ip_gestion="192.0.2.10")
        cls.c2 = ComponenteRed.objects.create(codigo="C-EDGE", nombre="Otro componente", nodo=cls.nodo, tipo="SWITCH", host_id_zabbix="102")
        cls.ticket = Incidencia.objects.create(titulo="Falla de enlace", descripcion="Prueba aislada", origen="MANUAL", nodo_afectado=cls.nodo, tipo_afectacion="NODO_COMPLETO", severidad="ALTA", fecha_deteccion=cls.ahora-timedelta(hours=5))
        original = AlertaZabbix.objects.create(event_id="200", nombre_alerta="Original", componente_red=cls.c1, host_id="101", fecha_evento=cls.ahora-timedelta(hours=5))
        cls.original = original
        Incidencia.objects.filter(pk=cls.ticket.pk).update(origen="ZABBIX", alerta_zabbix=original)
        for i in range(2):
            inicio = cls.ahora-timedelta(minutes=20-i*10)
            AlertaZabbix.objects.create(event_id=str(201+i), nombre_alerta="Ciclo real", componente_red=cls.c1,
                host_id="101", incidencia_seguimiento=cls.ticket, fecha_evento=inicio,
                estado_zabbix="RESOLVED", fecha_recuperacion=inicio+timedelta(minutes=2))
        AlertaZabbix.objects.create(event_id="203", nombre_alerta="Reincidencia activa", componente_red=cls.c1, host_id="101",
            incidencia_seguimiento=cls.ticket, fecha_evento=cls.ahora-timedelta(minutes=2))
        HistorialIncidencia.objects.create(incidencia=cls.ticket, accion="REINCIDENCIA_ALERTA", fecha_evento=cls.ahora-timedelta(minutes=2))

    def problema(self, event="203", host="101", minutos=2, severidad="4", **extras):
        return {"eventid":event, "objectid":"300", "name":"Sin respuesta ICMP", "severity":severidad,
                "clock":str(int((self.ahora-timedelta(minutes=minutos)).timestamp())),
                "hosts":[{"hostid":host,"host":"core-tecnico","name":"CORE Huancayo"}], **extras}

    def consultar(self, problemas, params=None, interfaces=None):
        self.client.force_login(self.admin)
        with patch("incidencias.zabbix_api.ZabbixClient") as api:
            api.return_value.obtener_problemas_activos.return_value = problemas
            api.return_value.obtener_interfaces_hosts.return_value = interfaces or []
            respuesta = self.client.get(reverse("incidencias:zabbix_alertas_activas"),params or {})
        self.assertEqual(respuesta.status_code,200)
        return respuesta

    def test_host_visible_real_no_se_sustituye_por_nodo_o_componente(self):
        respuesta = self.consultar([self.problema()])
        self.assertContains(respuesta,"CORE Huancayo")
        self.assertContains(respuesta,'class="monitor-host">CORE Huancayo')
        self.assertContains(respuesta,"Sin respuesta ICMP")
        self.assertContains(respuesta,"Sede de pruebas")
        self.assertContains(respuesta,"192.0.2.10")
        self.assertContains(respuesta,"Nodo compartido")
        self.assertContains(respuesta,"Componente de inventario")
        self.assertContains(respuesta,'<th scope="col">',count=6)

    def test_multihost_mismo_nodo_y_fallback_nombre_y_datos_faltantes(self):
        p = self.problema(hosts=[{"hostid":"101","host":"core-tecnico","name":"CORE Huancayo"},
                               {"hostid":"102","host":"EDGE-HYO","name":""}])
        respuesta = self.consultar([p], interfaces=[{"hostid":"102","interfaces":[{"ip":"198.51.100.8","useip":"1"}]}])
        self.assertContains(respuesta,"CORE Huancayo")
        self.assertContains(respuesta,"EDGE-HYO")
        self.assertContains(respuesta,"198.51.100.8")
        self.assertEqual(respuesta.context["indicadores"]["total"],1)
        self.guardar_html("zabbix_monitor_multihost",respuesta)
        for filtro in ({"host":"102"},{"q":"EDGE-HYO"},{"q":"198.51.100.8"}):
            self.assertEqual(self.consultar([p],filtro,interfaces=[{"hostid":"102","interfaces":[{"ip":"198.51.100.8"}]}]).context["total_filtrado"],1)
        faltante = self.consultar([self.problema(hosts=[],name="",clock="no-fecha",severity=None)])
        self.assertContains(faltante,"Host no disponible en Zabbix")
        self.assertContains(faltante,"Descripción no disponible en Zabbix")
        self.assertContains(faltante,"Sin información")
        self.assertIsNone(faltante.context["problemas"][0]["duracion"])
        sin_identidad=preparar_monitor([self.problema(hosts=[{"name":"Sin Host ID"}])],
            interfaces=[{"interfaces":[{"ip":"203.0.113.77"}]}],ahora=self.ahora)
        self.assertEqual(sin_identidad["problemas"][0]["equipos"][0]["ips"],[])

    def test_vinculo_original_y_reincidencia_sin_dependencia_de_host_local(self):
        respuesta = self.consultar([self.problema("200",hosts=[]),self.problema("203",host="99999")])
        for p in respuesta.context["problemas"]:
            self.assertEqual([t.pk for t in p["tickets"]],[self.ticket.pk])
        self.assertContains(respuesta,reverse("incidencias:incidencia_detalle",args=[self.ticket.pk]),count=2)
        self.assertEqual(respuesta.context["indicadores"]["sin_incidencia"],0)

    def test_flapping_del_ticket_no_inferido_de_lista_activa_ni_duplica_eventos(self):
        p = self.problema()
        respuesta = self.consultar([p,deepcopy(p),self.problema("900")])
        self.assertEqual(respuesta.context["indicadores"]["total"],2)
        self.assertEqual(respuesta.context["indicadores"]["flapping"],1)
        self.assertEqual(respuesta.context["duplicados"],1)
        self.assertContains(respuesta,"Flapping reciente")
        # Otro evento con el mismo host/trigger no se enlaza por semejanza.
        fila = next(p for p in respuesta.context["problemas"] if p["eventid"]=="900")
        self.assertEqual(fila["clasificacion"],"sin_datos")
        self.assertEqual(fila["tickets"],[])
        historico = self.consultar([p],{"flapping":"historica"})
        self.assertEqual(historico.context["total_filtrado"],0)
        with override_settings(NOC_FLAPPING_VENTANA_MINUTOS=1):
            historico = self.consultar([p],{"flapping":"historica"})
            self.assertEqual(historico.context["total_filtrado"],1)

    def test_vinculos_contradictorios_no_atribuyen_flapping(self):
        otro = Incidencia.objects.create(titulo="Otro ticket",descripcion="Prueba",origen="MANUAL",nodo_afectado=self.nodo,tipo_afectacion="NODO_COMPLETO",fecha_deteccion=self.ahora)
        AlertaZabbix.objects.filter(pk=self.original.pk).update(incidencia_seguimiento=otro)
        respuesta = self.consultar([self.problema("200")])
        fila = respuesta.context["problemas"][0]
        self.assertEqual(len(fila["tickets"]),2)
        self.assertEqual(fila["clasificacion"],"conflicto")
        self.assertEqual(respuesta.context["indicadores"]["flapping"],0)

    def test_busqueda_filtros_y_prioridad_en_conjunto_completo(self):
        problemas=[self.problema(),self.problema("901",minutos=300,severidad="5"),
                   self.problema("902",minutos=600,severidad="5"),self.problema("903",minutos=1,severidad="2")]
        respuesta=self.consultar(problemas)
        self.assertEqual([p["eventid"] for p in respuesta.context["problemas"]],["902","901","203","903"])
        self.assertEqual(respuesta.context["indicadores"],{"total":4,"criticos_altos":3,"sin_incidencia":3,"flapping":1,"largas":2})
        for q in ("CORE Huancayo","sin respuesta","192.0.2.10","C-CORE","Nodo compartido","N-CENTRO","Sede de pruebas","203",self.ticket.codigo):
            with self.subTest(q=q):
                self.assertGreater(self.consultar(problemas,{"q":q}).context["total_filtrado"],0)
        casos=[({"incidencia":"si"},1),({"incidencia":"no"},3),({"severidad":"5"},2),
               ({"host":"101","nodo":str(self.nodo.pk)},4),({"duracion_min":"240"},2),
               ({"flapping":"reciente"},1),({"severidad":"5","incidencia":"si"},0)]
        for params, esperado in casos:
            with self.subTest(params=params):
                resp=self.consultar(problemas,params)
                self.assertEqual(resp.context["total_filtrado"],esperado)
                self.assertEqual(resp.context["indicadores"]["total"],4)
        for orden, primero in (("duracion","902"),("severidad","902"),("fecha_desc","903"),("fecha_asc","902")):
            self.assertEqual(self.consultar(problemas,{"ordenar":orden}).context["problemas"][0]["eventid"],primero)

    def test_paginacion_actualizacion_y_filtros_persisten(self):
        problemas=[self.problema(str(3000+i),minutos=60+i) for i in range(60)]
        primera=self.consultar(problemas,{"q":"CORE","severidad":"4","ordenar":"duracion"})
        segunda=self.consultar(problemas,{"q":"CORE","severidad":"4","ordenar":"duracion","page":"2"})
        self.assertEqual(len(primera.context["problemas"]),25)
        self.assertEqual(len(segunda.context["problemas"]),25)
        self.assertEqual(segunda.context["total_filtrado"],60)
        self.assertEqual(segunda.context["indicadores"]["total"],60)
        self.assertFalse({p["eventid"] for p in primera.context["problemas"]} & {p["eventid"] for p in segunda.context["problemas"]})
        self.assertContains(segunda,'q=CORE&amp;severidad=4&amp;ordenar=duracion&amp;page=2')
        self.assertEqual(self.consultar(problemas,{"page":"invalida","ordenar":"invalido"}).context["filtros"]["ordenar"],"operativo")
        sin_eventos=self.consultar(problemas,{"host":"9999","nodo":"9999"})
        self.assertEqual(sin_eventos.context["total_filtrado"],0)
        self.assertIn("9999",dict(sin_eventos.context["hosts_filtro"]))
        self.assertIn("9999",dict(sin_eventos.context["nodos_filtro"]))

    def test_permisos_no_invocan_api_y_get_no_escribe_ninguna_tabla(self):
        url=reverse("incidencias:zabbix_alertas_activas")
        with patch("incidencias.zabbix_api.ZabbixClient") as api:
            self.assertEqual(self.client.get(url).status_code,302)
            self.client.force_login(self.tecnico)
            self.assertEqual(self.client.get(url).status_code,302)
            api.assert_not_called()
        modelos=(Incidencia,AlertaZabbix,HistorialIncidencia,ComponenteRed,LogIntegracionZabbix)
        antes=[list(m.objects.order_by("pk").values_list()) for m in modelos]
        self.client.force_login(self.admin)
        with patch("incidencias.zabbix_api.ZabbixClient") as api, CaptureQueriesContext(connection) as sql:
            api.return_value.obtener_problemas_activos.return_value=[self.problema()]
            self.client.get(url)
            api.return_value.obtener_interfaces_hosts.assert_not_called() # IP inventariada.
        self.assertFalse(any(q["sql"].lstrip().upper().startswith(("INSERT","UPDATE","DELETE")) for q in sql))
        self.assertEqual(antes,[list(m.objects.order_by("pk").values_list()) for m in modelos])

    def test_errores_api_interfaces_y_configuracion_no_simulan_cero_fallas(self):
        self.client.force_login(self.admin)
        url=reverse("incidencias:zabbix_alertas_activas")
        with patch("incidencias.zabbix_api.ZabbixClient") as api:
            api.return_value.obtener_problemas_activos.side_effect=ZabbixAPIError("API no disponible")
            resp=self.client.get(url)
            self.assertContains(resp,"No se puede confirmar")
        with patch("incidencias.zabbix_api.ZabbixClient") as api:
            api.return_value.obtener_problemas_activos.return_value=[self.problema(host="102")]
            api.return_value.obtener_interfaces_hosts.side_effect=ZabbixAPIError("Interfaces inaccesibles")
            resp=self.client.get(url)
            self.assertEqual(resp.context["indicadores"]["total"],1)
            self.assertIsNotNone(resp.context["advertencia"])
        ConfiguracionZabbix.objects.filter(pk=self.config.pk).update(activo=False)
        self.assertContains(self.client.get(url),"No existe una configuración")
        self.assertEqual(LogIntegracionZabbix.objects.count(),0)

    def test_campos_faltantes_fechas_futuras_escape_y_eventos_sin_identidad(self):
        problemas=[self.problema("901",name="<script>malicioso</script>",clock=str(int((self.ahora+timedelta(hours=1)).timestamp()))),
                   {"name":"Sin Event ID"},self.problema("902",hosts=[{"hostid":"105"}])]
        respuesta=self.consultar(problemas)
        self.assertContains(respuesta,"&lt;script&gt;malicioso&lt;/script&gt;")
        self.assertNotContains(respuesta,"<script>malicioso</script>")
        self.assertEqual(respuesta.context["indicadores"]["total"],2)
        self.assertEqual(respuesta.context["omitidos"],1)
        self.assertIsNone(next(p for p in respuesta.context["problemas"] if p["eventid"]=="901")["duracion"])

    def test_500_alertas_sin_n_mas_uno_y_medicion_peticion_completa(self):
        comps=[ComponenteRed(codigo=f"MON-{i}",nombre=f"Equipo inventario {i}",nodo=self.nodo,tipo="ROUTER",
                            host_id_zabbix=str(10000+i),ip_gestion=f"10.5.{i//250}.{i%250+1}") for i in range(500)]
        ComponenteRed.objects.bulk_create(comps)
        comps=list(ComponenteRed.objects.filter(host_id_zabbix__in=[c.host_id_zabbix for c in comps]).order_by("host_id_zabbix"))
        Incidencia.objects.bulk_create([Incidencia(codigo=f"MON-TICKET-{i:04}",titulo=f"Ticket sintético {i}",
            descripcion="Carga del monitor",origen="MANUAL",nodo_afectado=self.nodo,tipo_afectacion="NODO_COMPLETO",
            fecha_deteccion=self.ahora-timedelta(hours=5)) for i in range(500)])
        tickets=list(Incidencia.objects.filter(codigo__startswith="MON-TICKET-").order_by("codigo"))
        AlertaZabbix.objects.bulk_create([AlertaZabbix(event_id=str(10000+i),nombre_alerta="Prueba 500",host_id=c.host_id_zabbix,
            componente_red=c,incidencia_seguimiento=tickets[i],fecha_evento=self.ahora-timedelta(minutes=i+1)) for i,c in enumerate(comps)])
        problemas=[self.problema(str(10000+i),host=c.host_id_zabbix,minutos=i+1,severidad=str(i%6),
                    hosts=[{"hostid":c.host_id_zabbix,"name":f"HOST REAL {i}","host":f"host-{i}"}],objectid=str(30000+i)) for i,c in enumerate(comps)]
        for cantidad, esperado in ((50,6),(500,11)):
            with self.subTest(cantidad=cantidad), self.assertNumQueries(esperado):
                contexto=preparar_monitor(problemas[:cantidad],ahora=self.ahora)
                for fila in contexto["problemas"]:
                    for equipo in fila["equipos"]:
                        str(equipo["componente"].nodo.ubicacion.nombre)
                    for ticket in fila["tickets"]:
                        ticket.get_estado_display()
                self.assertEqual(contexto["indicadores"]["total"],cantidad)
        self.client.force_login(self.admin)
        mediciones=[]
        with patch("incidencias.zabbix_api.ZabbixClient") as api:
            api.return_value.obtener_problemas_activos.return_value=problemas
            for _ in range(3):
                inicio=time.perf_counter()
                with CaptureQueriesContext(connection) as sql:
                    respuesta=self.client.get(reverse("incidencias:zabbix_alertas_activas"),{"page":"20"})
                sql_ultimo=list(sql.captured_queries)
                mediciones.append({"segundos":round(time.perf_counter()-inicio,6),"consultas":len(sql),"http":respuesta.status_code})
                self.assertEqual(respuesta.status_code,200)
                self.assertEqual(len(respuesta.context["problemas"]),25)
                self.assertEqual(respuesta.context["indicadores"]["total"],500)
                self.assertEqual(respuesta.context["total_filtrado"],500)
                self.assertFalse(any(q["sql"].lstrip().upper().startswith(("INSERT","UPDATE","DELETE")) for q in sql))
            api.return_value.obtener_interfaces_hosts.assert_not_called()
            if os.environ.get("FIBER_UI_AUDIT_DIR"):
                captura=self.client.get(reverse("incidencias:zabbix_alertas_activas"))
                self.guardar_html("zabbix_monitor_500",captura)
                focal=captura.content.decode().replace("</head>","<style>#zabbix-alertas-page>section:not(:last-child){display:none}</style></head>")
                from .tests_ui import PantallasUITests
                PantallasUITests()._snapshot("zabbix_monitor_tabla",focal)
        # Sin umbral de milisegundos frágil en CI: se comprueba el límite SQL.
        self.assertTrue(all(m["consultas"] <= 16 for m in mediciones),mediciones)
        destino=os.environ.get("FIBER_MONITOR_BENCH_DIR")
        if destino:
            carpeta=Path(destino); carpeta.mkdir(parents=True,exist_ok=True)
            planes=[]
            for consulta in sql_ultimo:
                sentencia=consulta["sql"]
                if "incidencias_" not in sentencia or not sentencia.lstrip().upper().startswith("SELECT"):
                    continue
                with connection.cursor() as cursor:
                    cursor.execute(("EXPLAIN QUERY PLAN " if connection.vendor == "sqlite" else "EXPLAIN ") + sentencia)
                    columnas=[c[0] for c in cursor.description]
                    plan=[dict(zip(columnas,fila)) for fila in cursor.fetchall()]
                planes.append({"sql":sentencia,"explain":plan})
            resultado={"motor":connection.vendor,"alertas_api":500,"filas_por_pagina":25,"mediciones":mediciones,
                       "mediana_segundos":statistics.median(m["segundos"] for m in mediciones),"planes":planes}
            (carpeta/f"{connection.vendor}.json").write_text(json.dumps(resultado,ensure_ascii=False,indent=2,default=str),encoding="utf-8")

    def guardar_html(self, nombre, respuesta):
        destino=os.environ.get("FIBER_UI_AUDIT_DIR")
        if destino:
            from .tests_ui import PantallasUITests
            PantallasUITests()._snapshot(nombre,respuesta.content.decode())


class MonitorZabbixAPITests(SimpleTestCase):
    def test_trigger_get_en_bloque_y_todos_los_hosts_se_conservan(self):
        cliente=ZabbixClient("https://zabbix.example.test",token_api="pruebas",usar_token=True)
        problemas=[{"eventid":str(i),"objectid":"55"} for i in range(500)]
        with patch.object(cliente,"_request",side_effect=[problemas,[{"triggerid":"55","hosts":[{"hostid":"1","name":"A"},{"hostid":"2","name":"B"}]}]]) as rpc:
            resultado=cliente.obtener_problemas_activos()
        self.assertEqual(rpc.call_count,2) # problem.get + un trigger.get masivo.
        self.assertEqual(rpc.call_args_list[1].args[0],"trigger.get")
        self.assertTrue(all(len(p["hosts"])==2 for p in resultado))

    def test_interfaces_deduplicadas_por_lotes_y_timeout_solo_para_monitor(self):
        cliente=ZabbixClient("https://zabbix.example.test",token_api="pruebas",usar_token=True)
        with patch.object(cliente,"_request",return_value=[]) as rpc:
            cliente.obtener_interfaces_hosts([str(i) for i in range(500)]+["1"])
        self.assertEqual(rpc.call_count,3)
        self.assertEqual(sum(len(c.args[1]["hostids"]) for c in rpc.call_args_list),500)
        self.assertTrue(all(c.kwargs["timeout"]==2 for c in rpc.call_args_list))
