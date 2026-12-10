from datetime import timedelta

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.urls import reverse

from .models import (
    AlertaZabbix, AsignacionIncidencia, HistorialIncidencia, Incidencia,
    Nodo, Ubicacion, ComponenteRed, PerfilUsuario, SLAIncidencia,
)
from .services.listado_noc import cargar_clasificacion_noc, cargar_resumen_noc, paginar_listado_noc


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
                self.assertEqual(len(consultas), 9)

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
            with self.subTest(limite=limite), self.assertNumQueries(7):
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
        self.assertIn("MAX(", sqls[1])
        self.assertNotIn("ROW_NUMBER", " ".join(sqls))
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

    def ordenados(self, ids, **kwargs):
        pagina, _ = paginar_listado_noc(Incidencia.objects.filter(pk__in=ids), ahora=self.ahora, **kwargs)
        return [f.pk for f in pagina.object_list]

    def test_prioridad_predeterminada_persistente_no_cede_ante_actividad_frecuente(self):
        persistente, reciente = self.ids[0], self.ids[2]
        Incidencia.objects.filter(pk=persistente).update(prioridad="ALTA")
        Incidencia.objects.filter(pk=reciente).update(prioridad="BAJA", severidad="ALTA")
        for minuto in range(8):
            HistorialIncidencia.objects.create(incidencia_id=reciente, accion="REINCIDENCIA_ALERTA",
                                               fecha_evento=self.ahora-timedelta(minutes=minuto))
        self.assertEqual(self.ordenados([persistente, reciente]), [persistente, reciente])
        self.assertEqual(self.ordenados([persistente, reciente], orden="actividad_desc"), [reciente, persistente])
        self.client.force_login(self.usuario)
        for parametros in ({}, {"ordenar":"no_existe"}):
            respuesta = self.client.get(reverse("incidencias:incidencias"), parametros)
            self.assertEqual(respuesta.context["orden_noc"], "prioridad_noc")
            self.assertEqual(list(respuesta.context["incidencias"])[0].pk, persistente)
            self.assertContains(respuesta, 'value="prioridad_noc" selected')

    def test_igual_gravedad_prefiere_episodio_persistente_sin_bonus_historico(self):
        persistente, reciente = self.ids[0], self.ids[2]
        Incidencia.objects.filter(pk__in=[persistente, reciente]).update(prioridad="ALTA")
        self.assertEqual(self.ordenados([persistente, reciente]), [persistente, reciente])
        # Quitar el antecedente no modifica la prioridad.
        HistorialIncidencia.objects.filter(incidencia_id=reciente).delete()
        self.assertEqual(self.ordenados([persistente, reciente]), [persistente, reciente])

    def test_bandejas_manual_recuperada_cerrada_y_cancelada_conservadas(self):
        manual, activa, recuperada, cerrada, cancelada = (self.ids[i] for i in (5,0,1,4,6))
        Incidencia.objects.filter(pk=manual).update(severidad="CRITICA", prioridad="URGENTE")
        self.assertEqual(self.ordenados([manual,activa,recuperada,cerrada,cancelada]),
                         [manual,activa,recuperada,cerrada,cancelada])
        manual_noc = cargar_resumen_noc(Incidencia.objects.filter(pk=manual), self.ahora)[manual]
        self.assertIsNone(manual_noc["tiempo_afectacion"])
        self.assertIsNone(manual_noc["zabbix_estado"])
        self.assertEqual(self.ordenados([manual,activa,recuperada], filtro="recuperadas"), [recuperada])

    def test_sla_pendiente_pesa_antes_de_duracion_sin_escribir_cumplimiento(self):
        primero, segundo = self.ids[0], self.ids[7]
        sla = SLAIncidencia.objects.get(severidad="ALTA")
        SLAIncidencia.objects.filter(pk=sla.pk).update(tiempo_max_resolucion_min=200, tiempo_max_asignacion_min=200)
        Incidencia.objects.filter(pk__in=[primero,segundo]).update(
            sla=sla, tecnico_asignado=self.usuario, fecha_inicio_atencion=self.ahora,
            fecha_deteccion=self.ahora-timedelta(minutes=150), cumple_sla_resolucion=None,
        )
        Incidencia.objects.filter(pk=segundo).update(fecha_deteccion=self.ahora-timedelta(minutes=201))
        resumen = cargar_resumen_noc(Incidencia.objects.filter(pk__in=[primero,segundo]), self.ahora)
        self.assertEqual(resumen[primero]["noc_sla_estado"], "EN_PLAZO")
        self.assertEqual(resumen[segundo]["noc_sla_estado"], "VENCIDO")
        self.assertEqual(self.ordenados([primero,segundo]), [segundo,primero])
        Incidencia.objects.filter(pk=segundo).update(fecha_deteccion=self.ahora-timedelta(minutes=180))
        resumen = cargar_resumen_noc(Incidencia.objects.filter(pk=segundo), self.ahora)[segundo]
        self.assertEqual(resumen["noc_sla_estado"], "EN_RIESGO")
        with override_settings(NOC_SLA_RIESGO_PORCENTAJE=95):
            resumen = cargar_resumen_noc(Incidencia.objects.filter(pk=segundo), self.ahora)[segundo]
            self.assertEqual(resumen["noc_sla_estado"], "EN_PLAZO")
        self.assertIsNone(Incidencia.objects.get(pk=segundo).cumple_sla_resolucion)

    def test_sla_asignacion_inicio_y_resolucion_administrativa(self):
        pk = self.ids[1]  # Zabbix RESOLVED, NOC sigue pendiente.
        sla = SLAIncidencia.objects.get(severidad="ALTA")
        SLAIncidencia.objects.filter(pk=sla.pk).update(
            tiempo_max_resolucion_min=1000, tiempo_max_asignacion_min=10, tiempo_max_inicio_atencion_min=10)
        Incidencia.objects.filter(pk=pk).update(sla=sla, tecnico_asignado=None, fecha_registro=self.ahora-timedelta(minutes=11))
        def estado():
            return cargar_resumen_noc(Incidencia.objects.filter(pk=pk), self.ahora)[pk]["noc_sla_estado"]
        self.assertEqual(estado(), "VENCIDO")
        Incidencia.objects.filter(pk=pk).update(tecnico_asignado=self.usuario, fecha_asignacion=self.ahora-timedelta(minutes=11))
        self.assertEqual(estado(), "VENCIDO")
        Incidencia.objects.filter(pk=pk).update(fecha_inicio_atencion=self.ahora, fecha_resolucion=self.ahora)
        self.assertEqual(estado(), "SIN_PENDIENTES")

    def test_necesidad_asignacion_y_empates_estables_sin_usar_actividad(self):
        primero, segundo = self.ids[0], self.ids[7]
        Incidencia.objects.filter(pk__in=[primero,segundo]).update(sla=None)
        Incidencia.objects.filter(pk=segundo).update(tecnico_asignado=self.usuario)
        self.assertEqual(self.ordenados([primero,segundo]), [primero,segundo])
        Incidencia.objects.filter(pk=segundo).update(tecnico_asignado=None)
        HistorialIncidencia.objects.create(incidencia_id=segundo, accion="COMENTARIO", fecha_evento=self.ahora)
        self.assertEqual(self.ordenados([primero,segundo]), [primero,segundo])

    def test_flapping_reciente_se_basa_en_episodios_no_comentarios_ni_historia(self):
        pk = self.ids[0]
        scope = Incidencia.objects.filter(pk=pk)
        # Dos ciclos reales dentro de 30 min; no hace falta bitácora migrada.
        for i in range(2):
            inicio = self.ahora-timedelta(minutes=20-i*10)
            AlertaZabbix.objects.create(componente_red=self.componente, event_id=f"flap-{i}", host_id="100",
                nombre_alerta="Ciclo", incidencia_seguimiento_id=pk, fecha_evento=inicio,
                estado_zabbix="RESOLVED", fecha_recuperacion=inicio+timedelta(minutes=2))
        resumen = cargar_resumen_noc(scope, self.ahora)[pk]
        self.assertTrue(resumen["zabbix_flapping_reciente"])
        self.assertEqual(resumen["zabbix_cambios_recientes"], 4)
        self.assertFalse(resumen["zabbix_reincidente"])
        # Bitácoras repetidas no inflan la métrica.
        for i in range(5):
            HistorialIncidencia.objects.create(incidencia_id=pk, accion="REINCIDENCIA_ALERTA", fecha_evento=self.ahora)
        self.assertEqual(cargar_resumen_noc(scope,self.ahora)[pk]["zabbix_cambios_recientes"],4)
        self.client.force_login(self.usuario)
        self.assertContains(self.client.get(reverse("incidencias:incidencias")), "Flapping reciente")
        AlertaZabbix.objects.create(componente_red=self.componente, event_id="flap-activo", host_id="100",
            nombre_alerta="Nuevo PROBLEM", incidencia_seguimiento_id=pk,
            fecha_evento=self.ahora-timedelta(minutes=2))
        # Incluso con flapping reciente real, el PROBLEM persistente gana a igual gravedad.
        self.assertEqual(self.ordenados([pk,self.ids[7]]), [self.ids[7],pk])
        with override_settings(NOC_FLAPPING_VENTANA_MINUTOS=5):
            self.assertFalse(cargar_resumen_noc(scope,self.ahora)[pk]["zabbix_flapping_reciente"])
        with override_settings(NOC_FLAPPING_MIN_CAMBIOS=6):
            self.assertFalse(cargar_resumen_noc(scope,self.ahora)[pk]["zabbix_flapping_reciente"])
        with override_settings(NOC_FLAPPING_VENTANA_MINUTOS=0), self.assertNumQueries(6):
            self.assertFalse(cargar_resumen_noc(scope,self.ahora)[pk]["zabbix_flapping_reciente"])

    def test_reincidencias_historicas_y_problem_sin_recuperacion_no_son_flapping(self):
        pk = self.ids[2]
        for i in range(5):
            AlertaZabbix.objects.create(componente_red=self.componente, event_id=f"solo-problem-{i}", host_id="100",
                nombre_alerta="Sin transición", incidencia_seguimiento_id=pk,
                fecha_evento=self.ahora-timedelta(minutes=10-i))
        resumen = cargar_resumen_noc(Incidencia.objects.filter(pk=pk),self.ahora)[pk]
        self.assertTrue(resumen["zabbix_reincidente"])
        self.assertFalse(resumen["zabbix_flapping_reciente"])
        self.assertEqual(resumen["zabbix_cambios_recientes"],1)

    def test_flapping_original_antigua_sin_fk_y_vinculada_se_cuenta_una_vez(self):
        pk = self.ids[0]
        original = Incidencia.objects.get(pk=pk).alerta_zabbix_id
        AlertaZabbix.objects.filter(pk=original).update(
            fecha_evento=self.ahora-timedelta(minutes=20), estado_zabbix="RESOLVED",
            fecha_recuperacion=self.ahora-timedelta(minutes=18),
        )
        AlertaZabbix.objects.create(componente_red=self.componente, event_id="ciclo-legado", host_id="100",
            nombre_alerta="Ciclo", incidencia_seguimiento_id=pk, fecha_evento=self.ahora-timedelta(minutes=10),
            estado_zabbix="RESOLVED", fecha_recuperacion=self.ahora-timedelta(minutes=8))
        scope = Incidencia.objects.filter(pk=pk)
        for seguimiento in (None, pk):
            AlertaZabbix.objects.filter(pk=original).update(incidencia_seguimiento_id=seguimiento)
            resumen = cargar_resumen_noc(scope,self.ahora)[pk]
            self.assertEqual(resumen["zabbix_cambios_recientes"],4)
            self.assertTrue(resumen["zabbix_flapping_reciente"])

    def test_flapping_no_cuenta_fechas_futuras_o_recuperacion_anterior_al_problem(self):
        pk = self.ids[0]
        for i in range(2):
            AlertaZabbix.objects.create(componente_red=self.componente, event_id=f"futuro-{i}", host_id="100",
                nombre_alerta="Futuro", incidencia_seguimiento_id=pk, fecha_evento=self.ahora+timedelta(minutes=10+i),
                estado_zabbix="RESOLVED", fecha_recuperacion=self.ahora+timedelta(minutes=12+i))
        # Simula un dato legado sin pasar por la validación actual del modelo.
        AlertaZabbix.objects.bulk_create([AlertaZabbix(componente_red=self.componente, event_id="recuperacion-invalida", host_id="100",
            nombre_alerta="Dato inválido", incidencia_seguimiento_id=pk, fecha_evento=self.ahora-timedelta(minutes=2),
            estado_zabbix="RESOLVED", fecha_recuperacion=self.ahora-timedelta(minutes=4))])
        resumen = cargar_resumen_noc(Incidencia.objects.filter(pk=pk),self.ahora)[pk]
        self.assertEqual(resumen["zabbix_cambios_recientes"],1)
        self.assertFalse(resumen["zabbix_flapping_reciente"])

    def test_prioridad_respeta_bandejas_tecnico_historial_distinct_y_contadores(self):
        tecnico = User.objects.create_user(username="prioridad_tecnico")
        PerfilUsuario.objects.create(user=tecnico, rol="TECNICO")
        Incidencia.objects.filter(pk=self.ids[0]).update(tecnico_asignado=tecnico)
        # Participación histórica duplicada: la incidencia ya corresponde a otro técnico.
        AsignacionIncidencia.objects.bulk_create([
            AsignacionIncidencia(incidencia_id=self.ids[2], tecnico=tecnico, activo=False),
            AsignacionIncidencia(incidencia_id=self.ids[2], tecnico=tecnico, activo=False),
        ])
        self.client.force_login(tecnico)
        url = reverse("incidencias:incidencias")
        for vista, esperado in (("activas",self.ids[0]),("historial",self.ids[2])):
            respuesta = self.client.get(url,{"vista":vista})
            self.assertEqual(respuesta.status_code,200)
            self.assertEqual([f.pk for f in respuesta.context["incidencias"]],[esperado])
            self.assertEqual(respuesta.context["orden_noc"],"prioridad_noc")
            contadores = {c["valor"]:c["total"] for c in respuesta.context["contadores_noc"]}
            self.assertEqual(contadores["activas"],1)
            self.assertEqual(contadores["recuperadas"],0)
            self.assertFalse(respuesta.context["puede_asignar_incidencia"])

    def test_maximo_fecha_y_pk_no_confunde_backfill_con_ultimo_episodio(self):
        pk = self.ids[0]
        AlertaZabbix.objects.bulk_create([
            AlertaZabbix(event_id="reg-nuevo", componente_red=self.componente, host_id="100", nombre_alerta="Reciente",
                         incidencia_seguimiento_id=pk, fecha_evento=self.ahora-timedelta(minutes=40)),
            AlertaZabbix(event_id="reg-backfill", componente_red=self.componente, host_id="100", nombre_alerta="Importado después",
                         incidencia_seguimiento_id=pk, fecha_evento=self.ahora-timedelta(hours=8)),
        ])
        datos = cargar_resumen_noc(Incidencia.objects.filter(pk=pk), self.ahora)[pk]
        self.assertEqual(datos["zabbix_event_id"], "reg-nuevo")
        self.assertEqual(datos["tiempo_afectacion"], timedelta(minutes=40))

    def test_muchos_empates_no_cargan_todos_los_episodios_ni_sus_payloads(self):
        pk = self.ids[0]
        AlertaZabbix.objects.bulk_create([AlertaZabbix(event_id=f"reg-empate-{i}", componente_red=self.componente,
            host_id="100", nombre_alerta="Empate", incidencia_seguimiento_id=pk,
            fecha_evento=self.ahora-timedelta(hours=1), datos_json={"texto":"x"*2048}) for i in range(450)])
        with CaptureQueriesContext(connection) as sql:
            datos = cargar_resumen_noc(Incidencia.objects.filter(pk=pk), self.ahora)[pk]
        self.assertEqual(datos["zabbix_event_id"], "reg-empate-449")
        self.assertEqual(len(sql),8)
        sentencias = [q["sql"].upper() for q in sql]
        self.assertFalse(any("DATOS_JSON" in s or "DESCRIPCION" in s for s in sentencias))
        lecturas_payload = [s for s in sentencias if ' AS "EVENT_ID"' in s or ' AS `EVENT_ID`' in s]
        self.assertEqual(len(lecturas_payload),3) # Dos rangos vacíos y una hidratación por PK.

    def test_monitor_comparte_clasificacion_exacta_sin_consultar_ultimo_o_sla(self):
        for ventana in (0,30):
            with self.subTest(ventana=ventana), override_settings(NOC_FLAPPING_VENTANA_MINUTOS=ventana):
                completo = cargar_resumen_noc(self.scope(), self.ahora)
                with CaptureQueriesContext(connection) as sql:
                    clasificacion = cargar_clasificacion_noc(self.scope(), self.ahora)
                for pk, campos in clasificacion.items():
                    self.assertEqual(campos, {c:completo[pk][c] for c in campos})
                texto = " ".join(q["sql"].upper() for q in sql)
                self.assertNotIn("ROW_NUMBER",texto)
                self.assertNotIn("SLAINCIDENCIA",texto)
                self.assertNotIn("MAX(",texto)

    def test_recuperacion_dentro_de_ventana_de_episodio_iniciado_antes(self):
        pk = self.ids[0]
        for event, inicio, fin in (("reg-rango-1",180,30),("reg-rango-2",20,18),("reg-rango-3",10,None)):
            AlertaZabbix.objects.create(event_id=event, componente_red=self.componente, host_id="100", nombre_alerta="Ventana",
                incidencia_seguimiento_id=pk, fecha_evento=self.ahora-timedelta(minutes=inicio),
                estado_zabbix="PROBLEM" if fin is None else "RESOLVED",
                fecha_recuperacion=None if fin is None else self.ahora-timedelta(minutes=fin))
        datos = cargar_resumen_noc(Incidencia.objects.filter(pk=pk),self.ahora)[pk]
        self.assertEqual(datos["zabbix_cambios_recientes"],4)
        self.assertTrue(datos["zabbix_flapping_reciente"])
        self.assertEqual(datos["tiempo_afectacion"],timedelta(minutes=10))

    def test_historial_respeta_comparaciones_de_la_base_incluso_en_datos_legados(self):
        pk = self.ids[5] # Manual sin Zabbix.
        HistorialIncidencia.objects.bulk_create([
            HistorialIncidencia(incidencia_id=pk,accion="notificacion",fecha_evento=self.ahora+timedelta(hours=1)),
            HistorialIncidencia(incidencia_id=pk,accion="reincidencia_alerta",fecha_evento=self.ahora-timedelta(minutes=3)),
            HistorialIncidencia(incidencia_id=pk,accion="SEGUIMIENTO",fecha_evento=self.ahora-timedelta(minutes=1)),
        ])
        # MariaDB/MySQL pueden usar colación CI; SQLite mantiene comparación binaria.
        ignora = HistorialIncidencia.objects.filter(incidencia_id=pk,accion="NOTIFICACION").exists()
        reincidente = HistorialIncidencia.objects.filter(incidencia_id=pk,accion="REINCIDENCIA_ALERTA").exists()
        datos = cargar_resumen_noc(Incidencia.objects.filter(pk=pk),self.ahora)[pk]
        self.assertEqual(datos["actividad_historial"],self.ahora-timedelta(minutes=1) if ignora else self.ahora+timedelta(hours=1))
        self.assertEqual(datos["zabbix_reincidente"],reincidente)

    def test_lotes_de_400_admiten_401_incidencias_sin_n_mas_uno(self):
        Incidencia.objects.bulk_create([Incidencia(codigo=f"REG-BATCH-{i:04}",titulo="Lote",descripcion="Prueba",
            origen="MANUAL",nodo_afectado=self.nodo,fecha_deteccion=self.ahora) for i in range(401)])
        lote=list(Incidencia.objects.filter(codigo__startswith="REG-BATCH-").order_by("pk"))
        AlertaZabbix.objects.bulk_create([AlertaZabbix(event_id=f"reg-batch-{i}",componente_red=self.componente,host_id="100",
            nombre_alerta="Lote",incidencia_seguimiento=t,fecha_evento=self.ahora-timedelta(minutes=2)) for i,t in enumerate(lote)])
        parametros=[]
        def registrar(execute,sql,params,many,context):
            parametros.append(len(params or ()))
            return execute(sql,params,many,context)
        with connection.execute_wrapper(registrar), self.assertNumQueries(14):
            pagina,_=paginar_listado_noc(Incidencia.objects.filter(pk__in=[t.pk for t in lote]),ahora=self.ahora)
            filas=list(pagina.object_list)
            for fila in filas: self.assertEqual(fila.nodo_afectado.codigo,self.nodo.codigo)
        self.assertEqual(len(filas),25)
        self.assertEqual(pagina.paginator.count,401)
        # La página conserva además el filtro original por los 401 PK.
        self.assertLessEqual(max(parametros),999)
