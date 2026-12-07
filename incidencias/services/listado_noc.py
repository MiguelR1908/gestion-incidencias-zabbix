"""Proyección operativa sin alterar fechas ni estados administrativos."""
from django.db.models import (
    Case, DurationField, Exists, ExpressionWrapper, F, OuterRef, Q,
    Subquery, Value, When,
)
from django.db.models.functions import Coalesce, Greatest
from django.utils import timezone

from ..models import AccionHistorial, AlertaZabbix, HistorialIncidencia


FILTROS_NOC = (
    ("", "Todas"), ("activas", "Activas"),
    ("recuperadas", "Recuperadas pendientes de cierre"),
    ("reincidentes", "Reincidentes"), ("asignadas", "Asignadas"),
    ("cerradas", "Cerradas"),
)
ORDENES_NOC = (
    ("actividad_desc", "Última actividad: recientes primero"),
    ("actividad_asc", "Última actividad: antiguas primero"),
    ("duracion_desc", "Afectación: mayor duración"),
    ("duracion_asc", "Afectación: menor duración"),
)


def anotar_estado_noc(queryset, ahora=None):
    ahora = ahora or timezone.now()
    episodios = AlertaZabbix.objects.filter(
        Q(incidencia_seguimiento_id=OuterRef("pk")) | Q(pk=OuterRef("alerta_zabbix_id")),
    ).order_by("-fecha_evento", "-pk")
    historial = HistorialIncidencia.objects.filter(incidencia_id=OuterRef("pk"))
    actividad = historial.exclude(accion=AccionHistorial.NOTIFICACION).exclude(
        Q(accion=AccionHistorial.CREACION) & Q(incidencia__origen="ZABBIX"),
    ).order_by("-fecha_evento")
    queryset = queryset.annotate(
        zabbix_event_id=Subquery(episodios.values("event_id")[:1]),
        zabbix_estado=Subquery(episodios.values("estado_zabbix")[:1]),
        zabbix_inicio=Subquery(episodios.values("fecha_evento")[:1]),
        zabbix_recuperacion=Subquery(episodios.values("fecha_recuperacion")[:1]),
        zabbix_reincidente=Exists(historial.filter(accion=AccionHistorial.REINCIDENCIA_ALERTA)),
        actividad_historial=Subquery(actividad.values("fecha_evento")[:1]),
    )
    return queryset.annotate(
        ultima_actividad=Greatest(
            Coalesce("actividad_historial", "fecha_deteccion"),
            Coalesce("zabbix_recuperacion", "zabbix_inicio", "fecha_deteccion"),
        ),
        tiempo_afectacion=Case(
            When(zabbix_estado="PROBLEM", then=ExpressionWrapper(
                Value(ahora) - F("zabbix_inicio"), output_field=DurationField(),
            )),
            When(zabbix_estado="RESOLVED", then=ExpressionWrapper(
                F("zabbix_recuperacion") - F("zabbix_inicio"), output_field=DurationField(),
            )),
            default=Value(None), output_field=DurationField(),
        ),
    )


def filtrar_estado_noc(queryset, filtro):
    if filtro == "activas":
        return queryset.filter(zabbix_estado="PROBLEM").exclude(estado__in=["CERRADA", "CANCELADA"])
    if filtro == "recuperadas":
        return queryset.filter(zabbix_estado="RESOLVED").exclude(estado__in=["CERRADA", "CANCELADA"])
    if filtro == "reincidentes":
        return queryset.filter(zabbix_reincidente=True)
    if filtro == "asignadas":
        return queryset.filter(tecnico_asignado__isnull=False).exclude(estado__in=["CERRADA", "CANCELADA"])
    if filtro == "cerradas":
        return queryset.filter(estado="CERRADA", fecha_cierre__isnull=False)
    return queryset


def ordenar_estado_noc(queryset, orden):
    campo = "tiempo_afectacion" if orden.startswith("duracion_") else "ultima_actividad"
    expresion = F(campo).asc(nulls_last=True) if orden.endswith("_asc") else F(campo).desc(nulls_last=True)
    return queryset.order_by(expresion, "-pk")


def formatear_duracion(duracion):
    if duracion is None or duracion.total_seconds() < 0:
        return "Sin información"
    segundos = int(duracion.total_seconds())
    dias, resto = divmod(segundos, 86400)
    horas, resto = divmod(resto, 3600)
    minutos, segundos = divmod(resto, 60)
    return (f"{dias} d " if dias else "") + f"{horas:02d} h {minutos:02d} min {segundos:02d} s"
