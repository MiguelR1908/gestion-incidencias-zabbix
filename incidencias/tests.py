from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import ComponenteRed, Incidencia, Nodo, Ubicacion
from .forms import ComponenteRedForm, IncidenciaManualForm
from .services.sincronizacion_hosts import obtener_nodo_pendiente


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
