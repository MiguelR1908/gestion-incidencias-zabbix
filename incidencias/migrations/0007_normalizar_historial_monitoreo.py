"""Usa fechas originales ya guardadas, conservando creado_en como recepción."""
import re
from django.db import migrations


def normalizar_historial(apps, schema_editor):
    alias = schema_editor.connection.alias
    Historial = apps.get_model("incidencias", "HistorialIncidencia")
    Alerta = apps.get_model("incidencias", "AlertaZabbix")
    registros = Historial.objects.using(alias).filter(
        accion__in=["CREACION", "REINCIDENCIA_ALERTA", "RECUPERACION_ALERTA"],
        incidencia__origen="ZABBIX",
    ).select_related("incidencia__alerta_zabbix")
    for registro in registros.iterator():
        alerta = None
        if registro.accion == "CREACION":
            alerta = registro.incidencia.alerta_zabbix
        else:
            patron = r"Nuevo Event ID: ([0-9]+)\." if registro.accion == "REINCIDENCIA_ALERTA" else r"(?<!Recovery )Event ID: ([0-9]+)\."
            match = re.search(patron, registro.descripcion or "")
            if match:
                alerta = Alerta.objects.using(alias).filter(
                    event_id=match.group(1), incidencia_seguimiento_id=registro.incidencia_id,
                ).first()
        if alerta is None:
            continue
        cambios = {"campo_modificado": "estado_zabbix", "valor_nuevo": "PROBLEM"}
        if registro.accion == "RECUPERACION_ALERTA":
            if alerta.fecha_recuperacion is None:
                continue
            cambios.update(
                fecha_evento=alerta.fecha_recuperacion, estado_anterior=None, estado_nuevo=None,
                valor_anterior="PROBLEM", valor_nuevo="RESOLVED",
            )
            descripcion = registro.descripcion or ""
            if "Duración de la afectación:" not in descripcion:
                segundos = int((alerta.fecha_recuperacion - alerta.fecha_evento).total_seconds())
                cambios["descripcion"] = descripcion + f" Duración de la afectación: {segundos} s."
        else:
            cambios["fecha_evento"] = alerta.fecha_evento
        Historial.objects.using(alias).filter(pk=registro.pk).update(**cambios)


class Migration(migrations.Migration):
    dependencies = [("incidencias", "0006_alertazabbix_incidencia_seguimiento_and_more")]
    operations = [migrations.RunPython(normalizar_historial, migrations.RunPython.noop)]
