from datetime import timedelta

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.urls import reverse

from .models import AlertaZabbix, HistorialIncidencia, Incidencia, Nodo, Ubicacion, ComponenteRed
from .services.listado_noc import cargar_resumen_noc, paginar_listado_noc


class ListadoNocRendimientoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ahora = timezone.now()
        cls.usuario = User.objects.create_user(username="noc_perf_tests", is_superuser=True)
        ubicacion = Ubicacion.objects.create(nombre="Pruebas NOC")
        cls.nodo = Nodo.objects.create(codigo="N-PERF", nombre="Nodo", ubicacion=ubicacion)
        cls.componente = ComponenteRed.objects.create(codigo="R-PERF", nombre="Router", tipo="ROUTER", nodo=cls.nodo, host_id_zabbix="100")
        cls.ids = []
        for i in range(8):
            ticket = Incidencia.objects.create(
                titulo=f"Ticket {i}", descripcion="Prueba", nodo_afectado=cls.nodo,
                tipo_afectacion="NODO_COMPLETO", origen="MANUAL",
                fecha_deteccion=cls.ahora-timedelta(hours=4), severidad="ALTA",
            )
            cls.ids.append(ticket.pk)
            if i == 5:
                continue
            original = AlertaZabbix.objects.create(
                componente_red=cls.componente, event_id=str(1000+i), host_id="100", trigger_id=str(100+i),
                nombre_alerta="Falla", fecha_evento=cls.ahora-timedelta(hours=3),
                incidencia_seguimiento=ticket if i != 0 else None,
            )
            Incidencia.objects.filter(pk=ticket.pk).update(alerta_zabbix=original, origen="ZABBIX")
            if i in (1,3,4):
                AlertaZabbix.objects.filter(pk=original.pk).update(estado_zabbix="RESOLVED", fecha_recuperacion=cls.ahora-timedelta(hours=2))
            if i in (2,3):
                alerta = AlertaZabbix.objects.create(
                    componente_red=cls.componente, event_id=str(2000+i), host_id="100", trigger_id=str(100+i),
                    nombre_alerta="Falla reincidente", fecha_evento=cls.ahora-timedelta(minutes=30),
                    incidencia_seguimiento=ticket,
                )
                HistorialIncidencia.objects.create(incidencia=ticket, accion="REINCIDENCIA_ALERTA", fecha_evento=alerta.fecha_evento)
                if i == 3:
                    AlertaZabbix.objects.filter(pk=alerta.pk).update(estado_zabbix="RESOLVED", fecha_recuperacion=cls.ahora-timedelta(minutes=10))
            if i in (1,2,3,4,6):
                Incidencia.objects.filter(pk=ticket.pk).update(tecnico_asignado=cls.usuario, estado="EN_ATENCION")
            if i == 4:
                Incidencia.objects.filter(pk=ticket.pk).update(estado="CERRADA", fecha_cierre=cls.ahora)
            if i == 6:
                Incidencia.objects.filter(pk=ticket.pk).update(estado="CANCELADA")

    def scope(self):
        return Incidencia.objects.filter(pk__in=self.ids[:7])

    def test_contadores_y_filtros_comparten_estado_sin_consultas_por_contador(self):
        esperado = {"activas": {0,2}, "recuperadas": {1,3}, "reincidentes": {2,3}, "asignadas": {1,2,3}, "cerradas": {4}}
        for filtro, posiciones in esperado.items():
            with self.subTest(filtro=filtro), CaptureQueriesContext(connection) as consultas:
                pagina, contadores = paginar_listado_noc(self.scope(), filtro=filtro, ahora=self.ahora)
                filas = list(pagina.object_list)
                self.assertEqual({f.pk for f in filas}, {self.ids[i] for i in posiciones})
                self.assertEqual({c["valor"]: c["total"] for c in contadores}, {"activas":2,"recuperadas":2,"reincidentes":2,"cerradas":1})
                self.assertEqual(len(consultas), 4)

    def test_relacion_antigua_unicamente_por_alerta_original(self):
        fila = cargar_resumen_noc(Incidencia.objects.filter(pk=self.ids[0]), self.ahora)[self.ids[0]]
        self.assertEqual(fila["zabbix_event_id"], "1000")
        self.assertEqual(fila["zabbix_estado"], "PROBLEM")
        self.assertEqual(fila["tiempo_afectacion"], timedelta(hours=3))

    def test_empate_fecha_se_resuelve_por_pk_y_original_puede_ser_mas_reciente(self):
        ticket = Incidencia.objects.get(pk=self.ids[0])
        antigua = AlertaZabbix.objects.create(componente_red=self.componente, event_id="antigua", host_id="100", nombre_alerta="Antigua", incidencia_seguimiento=ticket, fecha_evento=self.ahora-timedelta(hours=5))
        fila = cargar_resumen_noc(Incidencia.objects.filter(pk=ticket.pk), self.ahora)[ticket.pk]
        self.assertEqual(fila["zabbix_event_id"], "1000")
        antigua.fecha_evento = self.ahora-timedelta(hours=3)
        antigua.save()
        fila = cargar_resumen_noc(Incidencia.objects.filter(pk=ticket.pk), self.ahora)[ticket.pk]
        self.assertEqual(fila["zabbix_event_id"], "antigua")

    def test_fecha_real_y_duracion_del_episodio_reincidente(self):
        resumen = cargar_resumen_noc(self.scope(), self.ahora)
        self.assertEqual(resumen[self.ids[2]]["tiempo_afectacion"], timedelta(minutes=30))
        self.assertEqual(resumen[self.ids[3]]["tiempo_afectacion"], timedelta(minutes=20))
        self.assertEqual(resumen[self.ids[3]]["zabbix_estado"], "RESOLVED")
        self.assertIsNone(resumen[self.ids[5]]["tiempo_afectacion"])

    def test_nulos_al_final_empates_pk_desc_y_paginacion(self):
        for orden in ("duracion_asc", "duracion_desc"):
            pagina, _ = paginar_listado_noc(self.scope(), orden=orden, ahora=self.ahora)
            filas = list(pagina.object_list)
            self.assertEqual(filas[-1].pk, self.ids[5])
            iguales = [f.pk for f in filas if f.tiempo_afectacion == timedelta(hours=3)]
            self.assertEqual(iguales, sorted(iguales, reverse=True))

    def test_actividad_no_cambia_con_notificaciones_y_excluye_creacion_zabbix(self):
        for i in (0,5):
            HistorialIncidencia.objects.create(incidencia_id=self.ids[i], accion="CREACION", fecha_evento=self.ahora)
            HistorialIncidencia.objects.create(incidencia_id=self.ids[i], accion="NOTIFICACION", fecha_evento=self.ahora+timedelta(hours=1))
        resumen = cargar_resumen_noc(self.scope(), self.ahora)
        self.assertEqual(resumen[self.ids[0]]["ultima_actividad"], self.ahora-timedelta(hours=3))
        self.assertEqual(resumen[self.ids[5]]["ultima_actividad"], self.ahora)

    def test_solo_se_leen_campos_de_la_pagina_sin_n_mas_uno(self):
        nuevos = [Incidencia(codigo=f"PERF-TEST-{i}", titulo="Lote", descripcion="Prueba", nodo_afectado=self.nodo,
                             fecha_deteccion=self.ahora, origen="MANUAL", tipo_afectacion="NODO_COMPLETO", estado="DETECTADA") for i in range(80)]
        Incidencia.objects.bulk_create(nuevos)
        lote = list(Incidencia.objects.filter(codigo__startswith="PERF-TEST-").order_by("pk"))
        AlertaZabbix.objects.bulk_create([AlertaZabbix(componente_red=self.componente, event_id=f"lote-{i}", host_id="100", nombre_alerta="Lote", incidencia_seguimiento=ticket, fecha_evento=self.ahora) for i,ticket in enumerate(lote)])
        for limite in (35,80):
            with self.subTest(limite=limite), self.assertNumQueries(3):
                pagina, _ = paginar_listado_noc(Incidencia.objects.filter(pk__in=[t.pk for t in lote[:limite]]), numero_pagina=2, ahora=self.ahora)
            with self.assertNumQueries(1):
                filas = list(pagina.object_list)
                self.assertLessEqual(len(filas),25)
                for fila in filas:
                    self.assertEqual(fila.nodo_afectado.codigo,"N-PERF")
                    self.assertEqual(fila.zabbix_estado,"PROBLEM")
            self.assertEqual(pagina.paginator.count, limite)

    def test_no_hay_subconsultas_dependientes_ni_or_alertas(self):
        with CaptureQueriesContext(connection) as consultas:
            pagina, _ = paginar_listado_noc(self.scope(), ahora=self.ahora)
            list(pagina.object_list)
        sqls = [q["sql"].upper() for q in consultas]
        self.assertIn("ROW_NUMBER() OVER", sqls[1])
        self.assertNotIn(" OR ", sqls[1])
        self.assertNotIn("OUTERREF", " ".join(sqls))
        self.assertEqual(sqls[0].count("SELECT"),1)
        self.assertEqual(sqls[-1].count("SELECT"),1)

    def test_lectura_no_modifica_bitacoras_estados_ni_fechas(self):
        modelos = (Incidencia,AlertaZabbix,HistorialIncidencia)
        antes = [list(m.objects.order_by("pk").values_list()) for m in modelos]
        pagina,_ = paginar_listado_noc(self.scope(), ahora=self.ahora)
        list(pagina.object_list)
        self.assertEqual([list(m.objects.order_by("pk").values_list()) for m in modelos],antes)

    def test_scope_vacio_y_pagina_invalida(self):
        with self.assertNumQueries(0):
            pagina, contadores = paginar_listado_noc(Incidencia.objects.none(), numero_pagina="invalida", ahora=self.ahora)
            self.assertEqual(list(pagina.object_list),[])
        self.assertEqual(pagina.number,1)
        self.assertTrue(all(c["total"] == 0 for c in contadores))

    def test_filtros_comunes_y_noc_en_la_vista(self):
        self.client.force_login(self.usuario)
        fecha = timezone.localtime(self.ahora-timedelta(hours=4)).date().isoformat()
        url = reverse("incidencias:incidencias")
        parametros = {"q":"Ticket 1", "estado":"EN_ATENCION", "severidad":"ALTA", "nodo":self.nodo.pk,
                      "fecha_desde":fecha, "fecha_hasta":fecha, "operativa":"recuperadas", "ordenar":"duracion_asc"}
        respuesta = self.client.get(url,parametros)
        self.assertEqual([f.pk for f in respuesta.context["incidencias"]],[self.ids[1]])
        self.assertEqual({c["valor"]:c["total"] for c in respuesta.context["contadores_noc"]},
                         {"activas":0,"recuperadas":1,"reincidentes":0,"cerradas":0})
        for cambio in ({"severidad":"BAJA"},{"fecha_desde":"2099-01-01","fecha_hasta":"2099-01-02"},{"q":"no existe"}):
            with self.subTest(cambio=cambio):
                respuesta = self.client.get(url,{**parametros,**cambio})
                self.assertEqual(respuesta.context["total_general"],0)
