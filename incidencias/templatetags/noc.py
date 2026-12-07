from django import template
import re
from ..services.listado_noc import formatear_duracion

register = template.Library()
register.filter("duracion_noc", formatear_duracion)


@register.inclusion_tag("incidencias/incidencias/recuperacion_zabbix.html")
def recuperacion_zabbix(evento):
    """Presenta el mensaje histórico sin modificarlo ni consultar la BD."""
    descripcion = evento.descripcion or ""
    patron = (
        r"Zabbix registró RESOLVED: recuperación de la alerta '(?P<alerta>.*?)'\. "
        r"Trigger ID: (?P<trigger>.*?)\. Event ID: (?P<problema>.*?)\. "
        r"Recovery Event ID: (?P<recuperacion>.*?)\."
        r"(?: Duración de la afectación: (?P<duracion>.*?)\.)?"
        r"(?: El estado administrativo del ticket se mantiene sin cambios\.)?"
    )
    coincidencia = re.fullmatch(patron, descripcion.strip(), flags=re.DOTALL)
    return {"datos": coincidencia.groupdict() if coincidencia else None, "descripcion": descripcion}


@register.inclusion_tag("incidencias/incidencias/evento_zabbix.html")
def evento_zabbix(evento, incidencia=None):
    descripcion = evento.descripcion or ""
    titulo, campos = "", []
    if evento.accion == "CREACION":
        patron = (
            r"Incidencia creada automáticamente desde una alerta de Zabbix\. "
            r"(?:PROBLEM\. Event ID: (?P<evento>.*?)\. Trigger ID: (?P<trigger>.*?)\. )?"
            r"Severidad: (?P<severidad>.*?)\. Tiempo activa: (?P<activo>.*?) minutos\. "
            r"Tiempo mínimo requerido: (?P<minimo>.*?) minutos\. Componente asociado: (?P<componente>.*?)\."
        )
        match = re.fullmatch(patron, descripcion.strip(), flags=re.DOTALL)
        if match:
            datos = match.groupdict()
            titulo = "Incidencia creada automáticamente desde Zabbix"
            campos = [("Severidad", datos["severidad"]),
                      ("Tiempo activo al crear la incidencia", datos["activo"] + " minutos"),
                      ("Tiempo mínimo requerido", datos["minimo"] + " minutos"),
                      ("Componente asociado", datos["componente"])]
            alerta_original = getattr(incidencia, "alerta_zabbix", None)
            problema = alerta_original.nombre_alerta if alerta_original else "Sin información de la alerta original"
            campos.insert(0, ("Problema detectado", problema))
            if datos["evento"]:
                campos.extend([("Evento del problema", datos["evento"]), ("Trigger ID", datos["trigger"])])
    elif evento.accion == "REINCIDENCIA_ALERTA":
        match = re.fullmatch(
            r"Reincidencia de la misma falla detectada por Zabbix\. Trigger ID: (.*?)\. "
            r"Nuevo Event ID: (.*?)\. Alerta: '(.*)'\.", descripcion.strip(), flags=re.DOTALL,
        )
        if match:
            titulo = "Reincidencia de la misma falla detectada por Zabbix"
            campos = [("Alerta", match[3]), ("Trigger ID", match[1]), ("Nuevo evento del problema", match[2])]
    return {"titulo": titulo, "campos": campos, "descripcion": descripcion}
