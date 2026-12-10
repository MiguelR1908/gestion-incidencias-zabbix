"""Proyección de solo lectura del conjunto completo de problemas Zabbix."""
from datetime import datetime, timedelta
import unicodedata

from django.conf import settings
from django.core.paginator import Paginator
from django.utils import timezone

from ..models import AlertaZabbix, ComponenteRed, Incidencia
from .listado_noc import TAMANO_LOTE, cargar_clasificacion_noc, formatear_duracion


SEVERIDADES = (("5", "Crítica / Desastre"), ("4", "Alta"), ("3", "Promedio"),
               ("2", "Advertencia"), ("1", "Información"), ("0", "No clasificada"))
ORDENES = (("operativo", "Prioridad operativa"), ("severidad", "Severidad"),
           ("duracion", "Mayor tiempo activo"), ("fecha_desc", "Fecha: recientes primero"),
           ("fecha_asc", "Fecha: antiguos primero"))


def texto(valor):
    return str(valor).strip() if valor is not None else ""


def hosts_evento(problema):
    return [h for h in (problema.get("hosts") or []) if isinstance(h, dict)]


def normalizar(valor):
    return "".join(c for c in unicodedata.normalize("NFD", texto(valor).casefold())
                   if not unicodedata.combining(c))


def _lotes(ids):
    ids = sorted(ids)
    for inicio in range(0, len(ids), TAMANO_LOTE):
        yield ids[inicio:inicio + TAMANO_LOTE]


def cargar_componentes(host_ids):
    componentes = {}
    for lote in _lotes(host_ids):
        componentes.update((c.host_id_zabbix, c) for c in ComponenteRed.objects.filter(
            host_id_zabbix__in=lote,
        ).select_related("nodo__ubicacion").only(
            "id", "host_id_zabbix", "codigo", "nombre", "ip_gestion", "estado_operativo",
            "nodo_id", "nodo__codigo", "nodo__nombre", "nodo__ubicacion_id", "nodo__ubicacion__nombre",
        ).order_by())
    return componentes


def _fecha(clock):
    try:
        return datetime.fromtimestamp(int(clock), tz=timezone.get_current_timezone()) if int(clock) > 0 else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _minutos(valor):
    try:
        numero = int(valor)
        return numero if 0 <= numero <= 5256000 else None
    except (TypeError, ValueError):
        return None


def _duracion_legible(duracion):
    if duracion is None:
        return "Sin información"
    segundos = int(duracion.total_seconds())
    dias, resto = divmod(segundos, 86400)
    horas, resto = divmod(resto, 3600)
    minutos, segundos = divmod(resto, 60)
    if dias:
        return f"{dias} d {horas} h {minutos} min"
    if horas:
        return f"{horas} h {minutos} min"
    return f"{minutos} min {segundos} s" if minutos else f"{segundos} s"


def _equipo(host, componente, interfaces):
    host_id = texto(host.get("hostid"))
    ips = []
    dns = []
    for interfaz in host.get("interfaces") or interfaces.get(host_id, []):
        if not isinstance(interfaz, dict):
            continue
        if texto(interfaz.get("ip")) and texto(interfaz.get("useip", "1")) != "0":
            ips.append(texto(interfaz["ip"]))
        if texto(interfaz.get("dns")):
            dns.append(texto(interfaz["dns"]))
    gestion = componente.ip_gestion if componente else None
    return {
        "id": host_id, "nombre": texto(host.get("name")) or texto(host.get("host")),
        "tecnico": texto(host.get("host")), "componente": componente,
        "ips": [gestion] if gestion else list(dict.fromkeys(ips)),
        "ips_api": list(dict.fromkeys(ips)), "dns": list(dict.fromkeys(dns)),
        "ip_origen": "Inventario" if gestion else "Zabbix",
    }


def preparar_monitor(problemas, interfaces=None, parametros=None, ahora=None, componentes=None):
    """Agrupa SQL por IDs; filtra/ordena antes de paginar, sin mutar registros.

    Los contadores representan eventos únicos de la consulta completa, no
    hosts ni tickets ni solamente las 25 filas visibles.
    """
    parametros = parametros or {}
    ahora = ahora or timezone.now()
    unicos, omitidos, duplicados = {}, 0, 0
    for problema in problemas or []:
        if not isinstance(problema, dict) or not texto(problema.get("eventid")):
            omitidos += 1
            continue
        event_id = texto(problema["eventid"])
        if event_id in unicos:
            duplicados += 1
            # Un trigger multihost sigue siendo un solo problema.
            unicos[event_id]["hosts"].extend(hosts_evento(problema))
        else:
            unicos[event_id] = {**problema, "hosts": list(hosts_evento(problema))}
    host_ids = {texto(h.get("hostid")) for p in unicos.values() for h in p["hosts"]} - {""}
    if componentes is None:
        componentes = cargar_componentes(host_ids)
    alertas = {}
    for lote in _lotes(set(unicos)):
        alertas.update((a.event_id, a) for a in AlertaZabbix.objects.filter(
            event_id__in=lote,
        ).select_related("incidencia", "incidencia_seguimiento").only(
            "id", "event_id", "incidencia_seguimiento_id",
            "incidencia_seguimiento__id", "incidencia_seguimiento__codigo", "incidencia_seguimiento__estado",
            "incidencia__id", "incidencia__codigo", "incidencia__estado",
        ).order_by())
    relaciones, ids_tickets = {}, set()
    for event_id, alerta in alertas.items():
        tickets = {}
        for ticket in (alerta.incidencia_seguimiento, getattr(alerta, "incidencia", None)):
            if ticket:
                tickets[ticket.pk] = ticket
                ids_tickets.add(ticket.pk)
        relaciones[event_id] = list(tickets.values())
    resumen_noc = cargar_clasificacion_noc(Incidencia.objects.filter(pk__in=ids_tickets), ahora) if ids_tickets else {}
    mapa_interfaces = {texto(h.get("hostid")): h.get("interfaces") or []
                       for h in (interfaces or []) if isinstance(h, dict) and texto(h.get("hostid"))}
    filas, opciones_hosts, opciones_nodos = [], {}, {}
    larga_min = settings.NOC_ZABBIX_LARGA_DURACION_MINUTOS
    for event_id, problema in unicos.items():
        equipos, vistos = [], set()
        for host in problema["hosts"]:
            identidad = (texto(host.get("hostid")), texto(host.get("name")), texto(host.get("host")))
            if identidad in vistos:
                continue
            vistos.add(identidad)
            equipo = _equipo(host, componentes.get(identidad[0]), mapa_interfaces)
            equipos.append(equipo)
            if equipo["id"]:
                opciones_hosts[equipo["id"]] = equipo["nombre"] or f"Host ID {equipo['id']} (sin nombre)"
            if equipo["componente"]:
                nodo = equipo["componente"].nodo
                opciones_nodos[str(nodo.pk)] = f"{nodo.codigo} · {nodo.nombre}"
        fecha = _fecha(problema.get("clock"))
        duracion = ahora - fecha if fecha and fecha <= ahora else None
        severidad = texto(problema.get("severity"))
        nivel = int(severidad) if severidad in dict(SEVERIDADES) else -1
        tickets = relaciones.get(event_id, [])
        noc = resumen_noc.get(tickets[0].pk) if len(tickets) == 1 else None
        clasificacion = "sin_datos"
        if len(tickets) > 1:
            clasificacion = "conflicto"
        elif noc and settings.NOC_FLAPPING_VENTANA_MINUTOS > 0 and noc["zabbix_flapping_reciente"]:
            clasificacion = "reciente"
        elif noc and noc["zabbix_reincidente"]:
            clasificacion = "historica"
        elif noc and settings.NOC_FLAPPING_VENTANA_MINUTOS > 0:
            clasificacion = "sin_indicios"
        fila = {
            "eventid": event_id, "triggerid": texto(problema.get("objectid")),
            "problema": texto(problema.get("name")), "equipos": equipos,
            "fecha": fecha, "duracion": duracion, "duracion_texto": _duracion_legible(duracion),
            "duracion_exacta": formatear_duracion(duracion),
            "severidad": severidad, "nivel": nivel,
            "severidad_texto": dict(SEVERIDADES).get(severidad, "Sin información"),
            "tickets": tickets, "clasificacion": clasificacion, "noc": noc,
            "larga": duracion is not None and duracion >= timedelta(minutes=larga_min),
        }
        busqueda = [event_id, fila["triggerid"], fila["problema"], *(t.codigo for t in tickets)]
        for equipo in equipos:
            busqueda.extend([equipo["nombre"], equipo["tecnico"], equipo["id"],
                             *equipo["ips"], *equipo["ips_api"], *equipo["dns"]])
            c = equipo["componente"]
            if c:
                busqueda.extend([c.codigo, c.nombre, c.nodo.codigo, c.nodo.nombre, c.nodo.ubicacion.nombre])
        fila["busqueda"] = normalizar(" ".join(busqueda))
        filas.append(fila)
    indicadores = {
        "total": len(filas), "criticos_altos": sum(f["nivel"] >= 4 for f in filas),
        "sin_incidencia": sum(not f["tickets"] for f in filas),
        "flapping": sum(f["clasificacion"] == "reciente" for f in filas),
        "largas": sum(f["larga"] for f in filas),
    }
    filtros = {k: texto(parametros.get(k)) for k in (
        "q", "severidad", "host", "nodo", "incidencia", "flapping", "duracion_min", "ordenar",
    )}
    if filtros["ordenar"] not in dict(ORDENES):
        filtros["ordenar"] = "operativo"
    for campo, permitidos in (
        ("severidad", dict(SEVERIDADES)), ("incidencia", ("si", "no")),
        ("flapping", ("reciente", "historica", "sin_indicios", "sin_datos", "conflicto")),
    ):
        if filtros[campo] not in permitidos:
            filtros[campo] = ""
    minimo = _minutos(filtros["duracion_min"])
    filtros["duracion_min"] = str(minimo) if minimo is not None else ""
    # Al recuperarse el único problema de un host/nodo, conservar el filtro
    # visible aunque ya no exista entre las opciones de la nueva respuesta.
    if filtros["host"] and filtros["host"] not in opciones_hosts:
        opciones_hosts[filtros["host"]] = f"Host ID {filtros['host']} (sin eventos en esta consulta)"
    if filtros["nodo"] and filtros["nodo"] not in opciones_nodos:
        opciones_nodos[filtros["nodo"]] = f"Nodo ID {filtros['nodo']} (sin eventos en esta consulta)"
    filtradas = []
    for fila in filas:
        equipos = fila["equipos"]
        if normalizar(filtros["q"]) not in fila["busqueda"]:
            continue
        if filtros["severidad"] and fila["severidad"] != filtros["severidad"]:
            continue
        if filtros["host"] and not any(e["id"] == filtros["host"] for e in equipos):
            continue
        if filtros["nodo"] and not any(e["componente"] and str(e["componente"].nodo_id) == filtros["nodo"] for e in equipos):
            continue
        if (filtros["incidencia"] == "si" and not fila["tickets"]) or (filtros["incidencia"] == "no" and fila["tickets"]):
            continue
        if filtros["flapping"] and fila["clasificacion"] != filtros["flapping"]:
            continue
        if minimo is not None and (fila["duracion"] is None or fila["duracion"] < timedelta(minutes=minimo)):
            continue
        filtradas.append(fila)
    orden = filtros["ordenar"]
    if orden in ("operativo", "severidad"):
        clave = lambda f: (-f["nivel"], f["duracion"] is None, -(f["duracion"].total_seconds() if f["duracion"] else 0), f["eventid"])
    elif orden == "duracion":
        clave = lambda f: (f["duracion"] is None, -(f["duracion"].total_seconds() if f["duracion"] else 0), -f["nivel"], f["eventid"])
    else:
        signo = -1 if orden == "fecha_desc" else 1
        clave = lambda f: (f["fecha"] is None, signo * (f["fecha"].timestamp() if f["fecha"] else 0), f["eventid"])
    filtradas.sort(key=clave)
    pagina = Paginator(filtradas, 25).get_page(parametros.get("page"))
    return {
        "problemas": pagina.object_list, "page_obj": pagina, "indicadores": indicadores,
        "total_filtrado": len(filtradas), "filtros": filtros, "severidades": SEVERIDADES, "ordenes": ORDENES,
        "hosts_filtro": sorted(opciones_hosts.items(), key=lambda h: (normalizar(h[1]), h[0])),
        "nodos_filtro": sorted(opciones_nodos.items(), key=lambda n: normalizar(n[1])),
        "omitidos": omitidos, "duplicados": duplicados, "larga_min": larga_min,
        "flapping_habilitado": settings.NOC_FLAPPING_VENTANA_MINUTOS > 0,
        "consultado_en": ahora,
    }
