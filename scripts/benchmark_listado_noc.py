"""Carga sintética aislada. Nunca usa la base configurada para crear tablas/datos.

python scripts/benchmark_listado_noc.py --fase antes --motor mysql
python scripts/benchmark_listado_noc.py --fase despues --motor mysql
"""
import argparse
import ast
from datetime import datetime, timedelta, timezone as dt_timezone
import hashlib
import json
import os
import re
from pathlib import Path
import statistics
import subprocess
import sys
import time
import types
import uuid

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
parser = argparse.ArgumentParser()
parser.add_argument("--fase", choices=["antes", "despues"], required=True)
parser.add_argument("--motor", choices=["mysql", "sqlite"], default="sqlite")
parser.add_argument("--repeticiones", type=int, default=3)
parser.add_argument("--indice-experimental", action="store_true")
parser.add_argument("--multiplicador", type=int, default=1)
parser.add_argument("--commit-base", default="721df0d")
parser.add_argument("--serie", default="")
args = parser.parse_args()
if not re.fullmatch(r"[0-9a-f]{7,40}", args.commit_base) or not re.fullmatch(r"[a-z0-9_]*", args.serie):
    parser.error("Commit hexadecimal y serie alfanumérica requeridos")
if args.multiplicador < 1 or args.repeticiones < 1:
    parser.error("El multiplicador y las repeticiones deben ser positivos")
TOTAL_INCIDENCIAS, TOTAL_ALERTAS, TOTAL_HISTORIAL = (267 * args.multiplicador, 52000 * args.multiplicador, 26000 * args.multiplicador)
os.environ["DJANGO_SETTINGS_MODULE"] = "gestion_incidencias.settings"
os.environ["DEBUG"] = "False"
from django.conf import settings

database_name = "noc_perf_502_" + uuid.uuid4().hex[:12]
if args.motor == "sqlite":
    settings.DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
else:
    db = settings.DATABASES["default"].copy()
    if db.get("HOST", "localhost") not in ("localhost", "127.0.0.1", "::1"):
        raise SystemExit("Se rechaza un servidor no local. Este script no se ejecuta en producción.")
    # NAME vacío conecta al servidor local sin abrir la base de la aplicación.
    import MySQLdb
    admin_connection = MySQLdb.connect(host=db.get("HOST") or "localhost", port=int(db.get("PORT") or 3306), user=db["USER"], passwd=db["PASSWORD"], charset="utf8mb4")
    with admin_connection.cursor() as cursor:
        cursor.execute("SELECT VERSION()")
        server_version = cursor.fetchone()[0]
        cursor.execute(f"CREATE DATABASE `{database_name}` CHARACTER SET utf8mb4")
    admin_connection.close()
    db.update(NAME=database_name, OPTIONS={**db.get("OPTIONS", {}), "charset": "utf8mb4"})
    settings.DATABASES = {"default": db}

import django
django.setup()
from django.core.management import call_command
from django.core.paginator import Paginator
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import include, path
from incidencias import views
from incidencias.models import AlertaZabbix, HistorialIncidencia, Incidencia, Nodo, Ubicacion, ComponenteRed, SLAIncidencia

assert args.motor == "sqlite" or connection.settings_dict["NAME"].startswith("noc_perf_502_")
out = ROOT / "artifacts/noc_perf" / args.motor / args.serie
out.mkdir(parents=True, exist_ok=True)
call_command("migrate", verbosity=0, interactive=False)
if args.indice_experimental:
    from django.db.models import Index
    with connection.schema_editor() as editor:
        editor.add_index(AlertaZabbix, Index(fields=["incidencia_seguimiento", "fecha_evento", "id"], name="alerta_noc_ultimo_idx"))
if args.motor == "mysql":
    with connection.cursor() as cursor:
        if "MariaDB" in server_version:
            cursor.execute("SET SESSION max_statement_time=5")
        else:
            cursor.execute("SET SESSION MAX_EXECUTION_TIME=5000")
        cursor.execute("SHOW INDEX FROM incidencias_alertazabbix")
        indexes_alertas = cursor.fetchall()
        cursor.execute("SHOW INDEX FROM incidencias_historialincidencia")
        indexes_historial = cursor.fetchall()
else:
    server_version = connection.Database.sqlite_version
    indexes_alertas = indexes_historial = []

now = datetime(2026, 12, 9, 12, tzinfo=dt_timezone.utc)
# La serie de prioridad incluye ciclos recientes relativos a la hora de prueba.
if args.serie == "prioridad_noc":
    from django.utils import timezone
    now = timezone.now()
user = User.objects.create_user(username="operador_benchmark", is_superuser=True, is_staff=True)
location = Ubicacion.objects.create(nombre="Ubicación sintética")
node = Nodo.objects.create(codigo="NOC-PERF", nombre="Nodo sintético", ubicacion=location)
component = ComponenteRed.objects.create(codigo="ROUTER-PERF", nombre="Router sintético", nodo=node, tipo="ROUTER", host_id_zabbix="500")
Incidencia.objects.bulk_create([
    Incidencia(codigo=f"PERF-{i:04}", titulo=f"Incidencia sintética {i}", descripcion="Datos de prueba", origen="ZABBIX" if i % 4 != 3 else "MANUAL", estado="CERRADA" if i % 4 == 3 else "EN_ATENCION" if i % 4 else "DETECTADA",
               severidad="ALTA" if i % 2 else "BAJA", prioridad="ALTA", nodo_afectado=node, componente_principal=component,
               tecnico_asignado=user if i % 4 else None, fecha_deteccion=now-timedelta(days=2), fecha_registro=now-timedelta(days=2),
               fecha_resolucion=now-timedelta(days=1) if i % 4 == 3 else None, fecha_cierre=now-timedelta(days=1) if i % 4 == 3 else None,
               solucion="Validación sintética" if i % 4 == 3 else None)
    for i in range(TOTAL_INCIDENCIAS)
])
tickets = list(Incidencia.objects.order_by("pk"))
# Muchos episodios por ticket y alertas sin ticket: ambos casos presentes.
alerts = []
for i in range(TOTAL_ALERTAS):
    ticket = tickets[i % TOTAL_INCIDENCIAS]
    linked = i < TOTAL_HISTORIAL
    start = now - timedelta(minutes=60000*args.multiplicador-i)
    resolved = (i % 4) != 0
    if args.serie == "prioridad_noc" and i >= TOTAL_ALERTAS - TOTAL_INCIDENCIAS * 2:
        linked = True
        start = now - timedelta(minutes=20 if i < TOTAL_ALERTAS - TOTAL_INCIDENCIAS else 10)
        resolved = i < TOTAL_ALERTAS - TOTAL_INCIDENCIAS or bool(i % 2)
    alerts.append(AlertaZabbix(componente_red=component, incidencia_seguimiento=ticket if linked else None,
        event_id=str(100000+i), trigger_id=str(2000+i % TOTAL_INCIDENCIAS), host_id="500", nombre_alerta="Alerta sintética", severidad="ALTA",
        estado_zabbix="RESOLVED" if resolved else "PROBLEM", fecha_evento=start,
        fecha_recuperacion=start+timedelta(minutes=3) if resolved else None,
        recovery_event_id=str(900000+i) if resolved else None, procesada=linked))
AlertaZabbix.objects.bulk_create(alerts, batch_size=500)
original_ids = dict(AlertaZabbix.objects.filter(event_id__in=[a.event_id for a in alerts[:TOTAL_INCIDENCIAS]]).values_list("event_id", "pk"))
slas = {sla.severidad: sla for sla in SLAIncidencia.objects.all()}
for ticket, alert in zip(tickets, alerts[:TOTAL_INCIDENCIAS]):
    ticket.alerta_zabbix_id = original_ids[alert.event_id]
    if args.serie == "prioridad_noc":
        ticket.sla = slas[ticket.severidad]
Incidencia.objects.bulk_update(tickets, ["alerta_zabbix", "sla"], batch_size=250)
# Una relación antigua únicamente por OneToOne, sin seguimiento migrado.
AlertaZabbix.objects.filter(event_id=alerts[0].event_id).update(incidencia_seguimiento=None)
histories = [HistorialIncidencia(incidencia=tickets[i % TOTAL_INCIDENCIAS], accion=("REINCIDENCIA_ALERTA" if i % 11 == 0 else "NOTIFICACION" if i % 5 == 0 else "COMENTARIO"), descripcion="Historial sintético de rendimiento", fecha_evento=now-timedelta(minutes=30000*args.multiplicador-i)) for i in range(TOTAL_HISTORIAL)]
HistorialIncidencia.objects.bulk_create(histories, batch_size=500)
print(f"Base aislada: {database_name}; motor={server_version}; incidencias={TOTAL_INCIDENCIAS} alertas={TOTAL_ALERTAS} historial={TOTAL_HISTORIAL}", flush=True)

if args.fase == "antes":
    source = subprocess.check_output(["git", "show", f"{args.commit_base}:incidencias/services/listado_noc.py"], cwd=ROOT).decode("utf-8")
    baseline = {"__name__": "incidencias.services.baseline", "__package__": "incidencias.services"}
    exec(compile(source, f"baseline_{args.commit_base}_listado.py", "exec"), baseline)
    old_views = ast.parse(subprocess.check_output(["git", "show", f"{args.commit_base}:incidencias/views.py"], cwd=ROOT).decode("utf-8"))
    func = next(n for n in old_views.body if isinstance(n, ast.FunctionDef) and n.name == "incidencias_page")
    namespace = views.__dict__.copy()
    namespace["Paginator"] = Paginator
    for name in ("anotar_estado_noc", "filtrar_estado_noc", "ordenar_estado_noc", "paginar_listado_noc", "FILTROS_NOC", "ORDENES_NOC"):
        if name in baseline:
            namespace[name] = baseline[name]
    exec(compile(ast.fix_missing_locations(ast.Module(body=[func], type_ignores=[])), f"baseline_{args.commit_base}_views.py", "exec"), namespace)
    target = namespace["incidencias_page"]
else:
    target = views.incidencias_page
urlconf = types.ModuleType("noc_perf_urls")
urlconf.urlpatterns = [path("incidencias/", target), path("", include("incidencias.urls"))]
client = Client()
client.force_login(user)

def fingerprint():
    h = hashlib.sha256()
    for model in (Incidencia, AlertaZabbix, HistorialIncidencia):
        for row in model.objects.order_by("pk").values_list().iterator(chunk_size=1000):
            h.update(repr(row).encode())
    return h.hexdigest()

original_fingerprint = fingerprint()
cases = {}
plans = {}
for params in ({}, {"operativa": "activas"}, {"operativa": "recuperadas"}, {"operativa": "reincidentes"}, {"ordenar": "duracion_desc"}, {"page": "2"}, {"q": "0000"}, {"estado": "CANCELADA"}, {"ordenar":"actividad_desc"}):
    key = "&".join(f"{k}={v}" for k,v in params.items()) or "listado"
    measurements = []
    sqls = []
    for repeat in range(args.repeticiones):
        started = time.perf_counter()
        error = None
        registradas = []
        def registrar(execute, sql, params, many, context):
            if sql.lstrip().upper().startswith("SELECT"):
                registradas.append((sql, params))
            return execute(sql, params, many, context)
        with override_settings(ROOT_URLCONF=urlconf), CaptureQueriesContext(connection) as captured, connection.execute_wrapper(registrar):
            try:
                response = client.get("/incidencias/", params)
                status = response.status_code
            except Exception as exc:
                status = None
                error = f"{type(exc).__name__}: {exc}"
        measurements.append({"segundos": round(time.perf_counter()-started,6), "consultas": len(captured), "estado_http": status, "error": error})
        if not sqls:
            sqls = registradas
        if error:
            break
    cases[key] = {"mediciones": measurements, "mediana_segundos": statistics.median(m["segundos"] for m in measurements)}
    plans[key] = []
    for sql, parametros in sqls:
        try:
            with connection.cursor() as cursor:
                cursor.execute("EXPLAIN " + sql, parametros)
                columns = [col[0] for col in cursor.description]
                plan = [dict(zip(columns,row)) for row in cursor.fetchall()]
        except Exception as exc:
            plan = [{"error": str(exc)}]
        plans[key].append({"sql": sql, "parametros": parametros, "explain": plan})
    print(key, cases[key], flush=True)
if args.fase == "antes" and args.commit_base == "721df0d":
    principal = baseline["ordenar_estado_noc"](baseline["anotar_estado_noc"](Incidencia.objects.all(), ahora=now), "actividad_desc")[:25]
    sql, parametros = principal.query.sql_with_params()
    with connection.cursor() as cursor:
        cursor.execute("EXPLAIN " + sql, parametros)
        columns = [col[0] for col in cursor.description]
        plans["principal_compilada_sin_ejecutar"] = {"sql": sql, "parametros": parametros, "explain": [dict(zip(columns,row)) for row in cursor.fetchall()]}
result = {"fase": args.fase, "indice_experimental": args.indice_experimental, "commit_base": args.commit_base, "serie": args.serie, "motor": server_version, "base_sintetica": database_name,
          "volumen": {"incidencias": TOTAL_INCIDENCIAS, "alertas": TOTAL_ALERTAS, "historial": TOTAL_HISTORIAL}, "limite_select_ms": 5000 if args.motor == "mysql" else None,
          "casos": cases, "integridad_conservada": fingerprint() == original_fingerprint,
          "indices_alertas": indexes_alertas, "indices_historial": indexes_historial}
nombre = args.fase + ("_indice" if args.indice_experimental else "") + (f"_x{args.multiplicador}" if args.multiplicador != 1 else "")
(out / f"{nombre}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
(out / f"{nombre}_explain.json").write_text(json.dumps(plans, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
print("Resultados:", out, "; integridad:", result["integridad_conservada"], flush=True)
# La base sintética se conserva para EXPLAIN adicional; no se borra ninguna base.
connection.close()
if not result["integridad_conservada"] or (args.fase == "despues" and any(
    medicion["estado_http"] != 200 or medicion["error"]
    for caso in cases.values() for medicion in caso["mediciones"]
)):
    raise SystemExit("Falló la validación; revisar los resultados guardados")
