"""Proyección operativa sin alterar fechas ni estados administrativos."""
from datetime import timedelta

from django.conf import settings
from django.core.paginator import Paginator
from django.db import connections
from django.db.models import (
    BooleanField, Case, CharField, DateTimeField, DurationField, F,
    IntegerField, Max, Q, Value, When,
)
from django.db.models.functions import Cast
from django.utils import timezone

from ..models import AccionHistorial, AlertaZabbix, HistorialIncidencia


FILTROS_NOC = (
    ("", "Todas"), ("activas", "Activas"),
    ("recuperadas", "Recuperadas pendientes de cierre"),
    ("reincidentes", "Reincidentes"), ("asignadas", "Asignadas"),
    ("cerradas", "Cerradas"),
)
ORDENES_NOC = (
    ("prioridad_noc", "Prioridad operativa NOC"),
    ("actividad_desc", "Última actividad: recientes primero"),
    ("actividad_asc", "Última actividad: antiguas primero"),
    ("duracion_desc", "Afectación: mayor duración"),
    ("duracion_asc", "Afectación: menor duración"),
)


TAMANO_LOTE = 400
CAMPOS_ALERTA = ("event_id", "estado_zabbix", "fecha_evento", "fecha_recuperacion")
CAMPOS_PROYECCION = {
    "zabbix_event_id": CharField(), "zabbix_estado": CharField(),
    "zabbix_inicio": DateTimeField(), "zabbix_recuperacion": DateTimeField(),
    "zabbix_reincidente": BooleanField(), "actividad_historial": DateTimeField(),
    "ultima_actividad": DateTimeField(), "tiempo_afectacion": DurationField(),
    "noc_sla_estado": CharField(), "zabbix_flapping_reciente": BooleanField(),
    "zabbix_cambios_recientes": IntegerField(),
}


def _sla_pendiente(fila, ahora):
    """Urgencia de plazos NOC pendientes, sin recalcular/escribir cumplimiento.

    Respeta los mismos orígenes temporales que Incidencia.evaluar_sla().
    RESOLVED no sustituye a fecha_resolucion administrativa.
    """
    pendientes = []
    etapas = (
        (fila["tecnico_asignado_id"] is None, "fecha_registro", "asignacion"),
        (fila["tecnico_asignado_id"] is not None and not fila["fecha_inicio_atencion"],
         "fecha_asignacion", "inicio_atencion"),
        (not fila["fecha_resolucion"], "fecha_deteccion", "resolucion"),
    )
    for pendiente, fecha, etapa in etapas:
        limite = fila[f"sla__tiempo_max_{etapa}_min"]
        if pendiente and fila[fecha] and limite:
            pendientes.append((ahora - fila[fecha]).total_seconds() / (limite * 60))
    if fila["estado"] in ("CERRADA", "CANCELADA"):
        return "SIN_PENDIENTES"
    if not pendientes:
        return "SIN_SLA" if not fila["sla_id"] else "SIN_PENDIENTES"
    riesgo = settings.NOC_SLA_RIESGO_PORCENTAJE / 100
    return "VENCIDO" if max(pendientes) > 1 else "EN_RIESGO" if max(pendientes) >= riesgo else "EN_PLAZO"


def _cambios_recientes(alertas, desde, ahora):
    """Cuenta eventos alternantes; duplicados/PROBLEM consecutivos no suman.

    Solo se leen fechas originales de episodios, nunca comentarios o el flag
    histórico. El primer marcador cuenta como entrada en ese estado. Se exigen
    dos episodios distintos para considerar flapping, además del umbral.
    """
    eventos = []
    for alerta in alertas.values():
        inicio, fin = alerta["fecha_evento"], alerta["fecha_recuperacion"]
        if desde <= inicio <= ahora:
            eventos.append((inicio, alerta["pk"], 0, "PROBLEM"))
        if alerta["estado_zabbix"] == "RESOLVED" and fin and inicio <= fin and desde <= fin <= ahora:
            eventos.append((fin, alerta["pk"], 1, "RESOLVED"))
    anterior, cambios = None, 0
    for _, _, _, estado in sorted(eventos):
        if estado != anterior:
            cambios += 1
            anterior = estado
    return cambios, len({e[1] for e in eventos}) >= 2


def _clave_prioridad(fila, ahora):
    # Manuales/sin monitoreo pendientes comparten la bandeja de trabajo activo.
    if fila["estado"] == "CANCELADA":
        operativo = 3
    elif fila["estado"] == "CERRADA":
        operativo = 2
    elif fila["zabbix_estado"] == "RESOLVED" or (not fila["zabbix_estado"] and fila["estado"] == "RESUELTA"):
        operativo = 1
    else:
        operativo = 0
    severidad = {"CRITICA": 0, "ALTA": 1, "MEDIA": 2, "BAJA": 3, "INFORMATIVA": 4}
    prioridad = {"URGENTE": 0, "ALTA": 1, "MEDIA": 2, "BAJA": 3}
    sla = {"VENCIDO": 0, "EN_RIESGO": 1}
    duracion = fila["tiempo_afectacion"]
    if duracion is None and fila["origen"] != "ZABBIX":
        # Solo para ordenar: no se presenta como duración técnica Zabbix.
        duracion = ahora - fila["fecha_deteccion"]
    return (
        operativo, severidad.get(fila["severidad"], 5), prioridad.get(fila["prioridad"], 4),
        sla.get(fila["noc_sla_estado"], 2), duracion is None,
        -max(duracion.total_seconds(), 0) if duracion is not None else 0,
        fila["tecnico_asignado_id"] is not None, fila["fecha_deteccion"], fila["pk"],
    )


def _lotes(valores):
    valores = list(valores)
    for inicio in range(0, len(valores), TAMANO_LOTE):
        yield valores[inicio:inicio + TAMANO_LOTE]


def _leer_alertas(filas, db, ahora, incluir_ultimo=True):
    """Máximo (fecha, PK) por rangos de índice; nunca MAX(PK) sin fecha.

    Dos agregados estrechos seleccionan IDs. Los episodios recientes se leen
    por inicio y recuperación por separado, sin OR entre esas fechas. Sus
    datos se reutilizan para el ganador; solo se hidratan PK que aún faltan.
    """
    episodios, recientes = {}, {}
    desde = ahora - timedelta(minutes=settings.NOC_FLAPPING_VENTANA_MINUTOS)
    for lote in _lotes(f["pk"] for f in filas):
        alertas = AlertaZabbix.objects.using(db)
        seguimiento = alertas.filter(incidencia_seguimiento_id__in=lote).order_by()
        fechas = list(seguimiento.values("incidencia_seguimiento_id").annotate(ultima=Max("fecha_evento"))) if incluir_ultimo else []
        ganadores = {}
        if fechas:
            pares = Q(pk__in=[])
            for fila in fechas:
                pares |= Q(incidencia_seguimiento_id=fila["incidencia_seguimiento_id"], fecha_evento=fila["ultima"])
            # No añadir otro IN aquí: cada par ya contiene el ID. Un lote usa
            # como máximo 800 parámetros, también en SQLite.
            ganadores = dict(alertas.filter(pares).order_by().values("incidencia_seguimiento_id").annotate(
                ultima_pk=Max("pk"),
            ).values_list("incidencia_seguimiento_id", "ultima_pk"))
        datos = {}
        if settings.NOC_FLAPPING_VENTANA_MINUTOS > 0:
            for fecha in ("fecha_evento", "fecha_recuperacion"):
                for alerta in seguimiento.filter(**{fecha + "__range": (desde, ahora)}).values(
                    "pk", "incidencia_seguimiento_id", *CAMPOS_ALERTA,
                ):
                    datos[alerta["pk"]] = alerta
                    recientes.setdefault(alerta["incidencia_seguimiento_id"], {})[alerta["pk"]] = alerta
        # Un mismo episodio iniciado y recuperado en la ventana solo ocupa una
        # entrada. Los ganadores recientes no se consultan otra vez por PK.
        for pks in _lotes(sorted(set(ganadores.values()) - datos.keys())):
            datos.update((a["pk"], a) for a in alertas.filter(pk__in=pks).order_by().values(
                "pk", "incidencia_seguimiento_id", *CAMPOS_ALERTA,
            ))
        for incidencia_id, pk in ganadores.items():
            alerta = datos.get(pk)
            if alerta and alerta["incidencia_seguimiento_id"] == incidencia_id:
                episodios[incidencia_id] = alerta
    return episodios, recientes


def _leer_historial(filas, db, solo_clasificacion=False):
    """Agregados cubiertos por (incidencia, acción, fecha), sin textos.

    Las exclusiones se aplican en SQL para respetar también la colación del
    servidor. MAX(fecha) por (incidencia, acción) permite saltar grupos del
    índice; la reincidencia se obtiene por existencia, no contando bitácoras.
    """
    historial = {}
    manuales = {f["pk"] for f in filas if f["origen"] != "ZABBIX"}
    for lote in _lotes(f["pk"] for f in filas):
        consulta = HistorialIncidencia.objects.using(db).filter(incidencia_id__in=lote).order_by()
        pks = consulta.filter(accion=AccionHistorial.REINCIDENCIA_ALERTA).values_list("incidencia_id", flat=True).distinct()
        for pk in pks:
            historial[pk] = {"ultima": None, "reincidente": True}
        if solo_clasificacion:
            continue
        actividad = ~Q(accion=AccionHistorial.NOTIFICACION) & (
            ~Q(accion=AccionHistorial.CREACION) | Q(incidencia_id__in=manuales.intersection(lote))
        )
        grupos = consulta.filter(actividad).values("incidencia_id", "accion").annotate(ultima=Max("fecha_evento"))
        for grupo in grupos:
            dato = historial.setdefault(grupo["incidencia_id"], {"ultima": None, "reincidente": False})
            fecha = grupo["ultima"]
            if fecha is not None and (dato["ultima"] is None or fecha > dato["ultima"]):
                dato["ultima"] = fecha
    return historial


def _campos_flapping(original, eventos, ahora):
    if settings.NOC_FLAPPING_VENTANA_MINUTOS <= 0:
        return {"zabbix_cambios_recientes": 0, "zabbix_flapping_reciente": False}
    eventos = dict(eventos)
    if original["pk"]:
        eventos[original["pk"]] = original
    desde = ahora - timedelta(minutes=settings.NOC_FLAPPING_VENTANA_MINUTOS)
    cambios, varios = _cambios_recientes(eventos, desde, ahora)
    return {"zabbix_cambios_recientes": cambios,
            "zabbix_flapping_reciente": varios and cambios >= settings.NOC_FLAPPING_MIN_CAMBIOS}


def cargar_clasificacion_noc(queryset, ahora=None):
    """Monitor Zabbix: comparte flags sin calcular episodios ganadores o SLA."""
    ahora = ahora or timezone.now()
    filas = list(queryset.order_by().values(
        "pk", "origen", "alerta_zabbix_id", *("alerta_zabbix__" + c for c in CAMPOS_ALERTA),
    ))
    if not filas:
        return {}
    _, recientes = _leer_alertas(filas, queryset.db, ahora, incluir_ultimo=False)
    historial = _leer_historial(filas, queryset.db, solo_clasificacion=True)
    resultado = {}
    for fila in filas:
        original = {c: fila["alerta_zabbix__" + c] for c in CAMPOS_ALERTA}
        original["pk"] = fila["alerta_zabbix_id"]
        resultado[fila["pk"]] = {
            "zabbix_reincidente": bool(historial.get(fila["pk"], {}).get("reincidente")),
            **_campos_flapping(original, recientes.get(fila["pk"], {}), ahora),
        }
    return resultado


def cargar_resumen_noc(queryset, ahora=None):
    """Lee resúmenes y metadatos de episodios dentro de una ventana acotada.

    Dos máximos indexados obtienen el episodio más reciente por seguimiento.
    La alerta original se lee por JOIN PK (compatibilidad anterior a 0006), sin
    OR entre índices. Se comparan ambos episodios por (fecha_evento, pk).
    El historial se reduce en SQL por grupos; contadores y orden usan este mismo
    resumen. Para flapping se leen episodios recientes por dos rangos de fecha,
    sin materializar todas las alertas ni cargar textos del historial.
    """
    ahora = ahora or timezone.now()
    filas = list(queryset.order_by().values(
        "pk", "estado", "origen", "tecnico_asignado_id", "fecha_cierre", "fecha_deteccion",
        "severidad", "prioridad", "fecha_registro", "fecha_asignacion", "fecha_inicio_atencion", "fecha_resolucion",
        "sla_id", "sla__tiempo_max_asignacion_min", "sla__tiempo_max_inicio_atencion_min", "sla__tiempo_max_resolucion_min",
        "alerta_zabbix_id",
        *("alerta_zabbix__" + campo for campo in CAMPOS_ALERTA),
    ))
    if not filas:
        return {}
    episodios, recientes = _leer_alertas(filas, queryset.db, ahora)
    historial = _leer_historial(filas, queryset.db)
    resumen = {}
    for fila in filas:
        original = {campo: fila["alerta_zabbix__" + campo] for campo in CAMPOS_ALERTA}
        original["pk"] = fila["alerta_zabbix_id"]
        candidatos = [a for a in (original, episodios.get(fila["pk"])) if a and a["pk"]]
        alerta = max(candidatos, key=lambda a: (a["fecha_evento"], a["pk"])) if candidatos else {}
        grupo = historial.get(fila["pk"], {})
        estado = alerta.get("estado_zabbix")
        inicio, recuperacion = alerta.get("fecha_evento"), alerta.get("fecha_recuperacion")
        duracion = None
        if estado == "PROBLEM" and inicio:
            duracion = ahora - inicio
        elif estado == "RESOLVED" and inicio and recuperacion:
            duracion = recuperacion - inicio
        fila.update(
            zabbix_event_id=alerta.get("event_id"), zabbix_estado=estado,
            zabbix_inicio=inicio, zabbix_recuperacion=recuperacion,
            zabbix_reincidente=bool(grupo.get("reincidente")), actividad_historial=grupo.get("ultima"),
            ultima_actividad=max(
                grupo.get("ultima") or fila["fecha_deteccion"],
                recuperacion or inicio or fila["fecha_deteccion"],
            ),
            tiempo_afectacion=duracion,
            noc_sla_estado=_sla_pendiente(fila, ahora),
            **_campos_flapping(original, recientes.get(fila["pk"], {}), ahora),
        )
        resumen[fila["pk"]] = fila
    return resumen


def _proyectar(queryset, resumen):
    # CASE únicamente para los 25 registros de la página (o uno en el detalle).
    # Mantiene el contrato QuerySet que emplean las plantillas y los clientes.
    anotaciones = {}
    for campo, tipo in CAMPOS_PROYECCION.items():
        expresion = Case(
            *(When(pk=pk, then=Value(datos[campo], output_field=tipo)) for pk, datos in resumen.items()),
            default=Value(False if isinstance(tipo, BooleanField) else None, output_field=tipo),
            output_field=tipo,
        )
        # MySQL infiere texto en CASE con parámetros datetime; declarar el tipo
        # real evita resultados str y conserva microsegundos en DATETIME(6).
        if isinstance(tipo, DateTimeField) and connections[queryset.db].vendor == "mysql":
            expresion = Cast(expresion, output_field=tipo)
        anotaciones[campo] = expresion
    return queryset.annotate(**anotaciones)


def anotar_estado_noc(queryset, ahora=None):
    """Compatibilidad de lectura para detalle. El listado usa paginar_listado_noc."""
    return _proyectar(queryset, cargar_resumen_noc(queryset, ahora))


def _coincide(fila, filtro):
    abierta = fila["estado"] not in ("CERRADA", "CANCELADA")
    return {
        "activas": abierta and fila["zabbix_estado"] == "PROBLEM",
        "recuperadas": abierta and fila["zabbix_estado"] == "RESOLVED",
        "reincidentes": fila["zabbix_reincidente"],
        "asignadas": abierta and fila["tecnico_asignado_id"] is not None,
        "cerradas": fila["estado"] == "CERRADA" and fila["fecha_cierre"] is not None,
    }.get(filtro, True)


def paginar_listado_noc(queryset, filtro="", orden="prioridad_noc", numero_pagina=None, ahora=None):
    ahora = ahora or timezone.now()
    resumen = cargar_resumen_noc(queryset, ahora)
    contadores = {f: 0 for f in ("activas", "recuperadas", "reincidentes", "cerradas")}
    seleccion = []
    for fila in resumen.values():
        for clave in contadores:
            contadores[clave] += _coincide(fila, clave)
        if _coincide(fila, filtro):
            seleccion.append(fila["pk"])
    if orden == "prioridad_noc":
        seleccion.sort(key=lambda pk: _clave_prioridad(resumen[pk], ahora))
    else:
        campo = "tiempo_afectacion" if orden.startswith("duracion_") else "ultima_actividad"
        # Los cuatro órdenes anteriores conservan empates por PK descendente.
        seleccion.sort(reverse=True)
        conocidos = [pk for pk in seleccion if resumen[pk][campo] is not None]
        desconocidos = [pk for pk in seleccion if resumen[pk][campo] is None]
        conocidos.sort(key=lambda pk: resumen[pk][campo], reverse=not orden.endswith("_asc"))
        seleccion = conocidos + desconocidos
    pagina = Paginator(seleccion, 25).get_page(numero_pagina)
    ids = list(pagina.object_list)
    datos_pagina = {pk: resumen[pk] for pk in ids}
    orden_pagina = Case(
        *(When(pk=pk, then=Value(i)) for i, pk in enumerate(ids)),
        default=Value(0), output_field=IntegerField(),
    )
    pagina.object_list = _proyectar(
        queryset.filter(pk__in=ids).select_related(None).select_related("nodo_afectado", "tecnico_asignado"), datos_pagina,
    ).order_by(orden_pagina)
    return pagina, [
        {"valor": valor, "etiqueta": etiqueta, "total": contadores[valor]}
        for valor, etiqueta in FILTROS_NOC if valor in contadores
    ]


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
