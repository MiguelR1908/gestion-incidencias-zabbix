"""Experimentos NOC solo en esquemas sintéticos nuevos, nunca en DB_NAME.

Compara lecturas equivalentes con índices incrementales y guarda EXPLAIN.
MariaDB requiere el marcador de la instancia portátil local de artifacts.
"""
import argparse
from datetime import timedelta
import hashlib
import importlib
import json
import os
import re
from pathlib import Path
import statistics
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
parser = argparse.ArgumentParser()
parser.add_argument("--motor", choices=("sqlite", "mysql", "mariadb"), required=True)
parser.add_argument("--repeticiones", type=int, default=3)
parser.add_argument("--multiplicador", type=int, default=1)
parser.add_argument("--payload", type=int, default=2048)
parser.add_argument("--alertas", type=int, default=52000)
parser.add_argument("--historiales", type=int, default=26000)
parser.add_argument("--perfil", choices=("uniforme", "concentrado"), default="uniforme")
parser.add_argument("--indices-aditivos", action="store_true", help="Solo agregar los tres índices candidatos, sin retirar ni revertir índices")
parser.add_argument("--continuar-aditivo", action="store_true", help="Continuar el esquema propio registrado, solo si aún no tiene índices candidatos")
parser.add_argument("--solo-pagina", action="store_true", help="Medir solo paginación completa; comprobar también igualdad del resumen")
parser.add_argument("--reusar", action="store_true", help="Reusar exclusivamente el esquema del experimento local")
parser.add_argument("--solo-listado", action="store_true", help="Medir servicio, página y HTTP sin microvariantes SQL")
args = parser.parse_args()
if args.repeticiones <= 0 or args.multiplicador <= 0 or args.payload < 0:
    raise SystemExit("Repeticiones y multiplicador deben ser positivos; payload no negativo")
if min(args.alertas,args.historiales) < 1000:
    raise SystemExit("El benchmark requiere al menos 1000 alertas y 1000 historiales")
if args.indices_aditivos and args.reusar:
    raise SystemExit("El ensayo aditivo requiere un esquema nuevo; no admite reuso ni reversión")
if args.continuar_aditivo and (not args.indices_aditivos or not args.solo_pagina):
    raise SystemExit("Continuar exige --indices-aditivos y --solo-pagina")
if args.solo_pagina:
    args.solo_listado = True
reutilizar_esquema = args.reusar or args.continuar_aditivo
os.environ["DJANGO_SETTINGS_MODULE"] = "gestion_incidencias.settings"
os.environ["DEBUG"] = "False"
from django.conf import settings

carpeta = ROOT / "artifacts/noc_perf/sql_273"
if (args.alertas,args.historiales,args.perfil,args.indices_aditivos) != (52000,26000,"uniforme",False):
    carpeta = carpeta / f"a{args.alertas}_h{args.historiales}" / args.perfil / ("aditivos" if args.indices_aditivos else "matriz")
archivo_origen = carpeta / args.motor / f"x{args.multiplicador}" / "comparativa.json"
origen = json.loads(archivo_origen.read_text(encoding="utf-8")) if reutilizar_esquema else None
if args.continuar_aditivo and (origen.get("perfil") != args.perfil or origen.get("payload_bytes") != args.payload or origen.get("volumen") != {
    "incidencias":273*args.multiplicador,"alertas":args.alertas*args.multiplicador,"historial":args.historiales*args.multiplicador,
}):
    raise SystemExit("El esquema registrado no corresponde al perfil/volumen solicitado")
nombre = origen["schema_sintetico"] if reutilizar_esquema else "noc_sql_" + uuid.uuid4().hex[:12]
if not re.fullmatch(r"noc_sql_[0-9a-f]{12}", nombre):
    raise SystemExit("Nombre de esquema sintético no válido")
if reutilizar_esquema and args.motor == "sqlite":
    raise SystemExit("SQLite en memoria no se puede reusar")
if args.motor == "sqlite":
    settings.DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
else:
    db = settings.DATABASES["default"].copy()
    if args.motor == "mariadb":
        marcador = json.loads((ROOT / "artifacts/noc_perf/mariadb106/instancia.json").read_text(encoding="utf-8-sig"))
        if not Path(marcador["datadir"]).resolve().is_relative_to(ROOT / "artifacts/noc_perf/mariadb106"):
            raise SystemExit("El marcador no pertenece a la instancia portátil propia")
        db.update(HOST="127.0.0.1", PORT=str(marcador["port"]), USER="root", PASSWORD="")
    if db.get("HOST") not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("Solo se permite un servidor local; nunca ejecutar en producción")
    import MySQLdb
    admin = MySQLdb.connect(host=db["HOST"], port=int(db.get("PORT") or 3306), user=db["USER"], passwd=db["PASSWORD"], charset="utf8mb4")
    with admin.cursor() as cursor:
        cursor.execute("SELECT VERSION()")
        version = cursor.fetchone()[0]
        if args.motor == "mariadb" and not version.startswith("10.6."):
            raise SystemExit("Se requiere MariaDB 10.6 en la instancia aislada")
        if args.motor == "mariadb":
            cursor.execute("SELECT @@datadir")
            if Path(cursor.fetchone()[0]).resolve() != Path(marcador["datadir"]).resolve():
                raise SystemExit("El directorio de datos no corresponde a la instancia propia")
        if not reutilizar_esquema:
            cursor.execute(f"CREATE DATABASE `{nombre}` CHARACTER SET utf8mb4")
    admin.close()
    db.update(NAME=nombre)
    settings.DATABASES = {"default": db}
import django
django.setup()
from django.contrib.auth.models import User
from django.db import connection
from django.db.models import Case, Count, F, Index, IntegerField, Max, Q, Value, When, Window
from django.db.models.functions import RowNumber
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from django.utils import timezone
from unittest.mock import patch
from incidencias import views
from incidencias.models import AlertaZabbix, HistorialIncidencia, Incidencia, ComponenteRed, Nodo, Ubicacion, SLAIncidencia
from incidencias.services import listado_noc as actual

# Las migraciones de índices posteriores se ensayan explícitamente más abajo.
if not reutilizar_esquema:
    executor = MigrationExecutor(connection)
    targets = [n for n in executor.loader.graph.leaf_nodes() if n[0] != "incidencias"]
    executor.migrate(targets + [("incidencias", "0007_normalizar_historial_monitoreo")])
    if args.motor == "sqlite":
        version = connection.Database.sqlite_version
    n, na, nh = 273 * args.multiplicador, args.alertas * args.multiplicador, args.historiales * args.multiplicador
    ahora = timezone.now().replace(microsecond=0)
    usuario = User.objects.create_user(username="sql_noc_sintetico", is_superuser=True, is_staff=True)
    u = Ubicacion.objects.create(nombre="Prueba SQL aislada")
    nodo = Nodo.objects.create(codigo="SQL-NOC", nombre="Nodo sintético", ubicacion=u)
    c = ComponenteRed.objects.create(codigo="SQL-ROUTER", nombre="Router sintético", nodo=nodo, tipo="ROUTER", host_id_zabbix="700")
    slas = {s.severidad: s for s in SLAIncidencia.objects.all()}
    Incidencia.objects.bulk_create([Incidencia(codigo=f"SQL-{i:05}", titulo=f"Ticket sintético {i}", descripcion="Prueba SQL", nodo_afectado=nodo,
        origen="MANUAL" if i % 7 == 0 else "ZABBIX", severidad="ALTA" if i % 2 else "BAJA", prioridad="ALTA",
        sla=slas["ALTA" if i % 2 else "BAJA"], fecha_deteccion=ahora-timedelta(days=3), fecha_registro=ahora-timedelta(days=3),
        estado="CERRADA" if i % 11 == 0 else "DETECTADA", tecnico_asignado=usuario if i % 3 else None,
        fecha_resolucion=ahora-timedelta(days=1) if i % 11 == 0 else None,
        fecha_cierre=ahora-timedelta(days=1) if i % 11 == 0 else None) for i in range(n)])
    tickets = list(Incidencia.objects.order_by("pk"))
    for inicio in range(0, na, 500):
        datos = []
        for i in range(inicio, min(inicio + 500, na)):
            indice = (i//10) % max(1,n//5) if args.perfil == "concentrado" and i >= n and i%10 < 8 else i%n
            ticket = tickets[indice]
            fecha = ahora-timedelta(minutes=100000*args.multiplicador-i//2)
            reciente = i >= na - 3 * n
            if reciente:
                fecha = ahora-timedelta(minutes=25 - (i-(na-3*n))//n*8)
            if args.perfil == "concentrado":
                # Solo un tercio tiene ciclos recientes; los restantes conservan
                # episodios persistentes o recuperados fuera de la ventana.
                ciclos = n//3
                reciente = i >= na-3*ciclos
                fecha = ahora-timedelta(minutes=100000*args.multiplicador-i//2)
                if reciente:
                    ticket = tickets[3*((i-(na-3*ciclos))%ciclos)]
                    fecha = ahora-timedelta(minutes=25-(i-(na-3*ciclos))//ciclos*8)
            recuperada = i % 4 != 0
            datos.append(AlertaZabbix(event_id=str(100000+i), trigger_id=str(700+i%n), host_id="700", componente_red=c,
                incidencia_seguimiento=ticket if (i < na*3//4 or reciente) else None,
                fecha_evento=fecha, fecha_recuperacion=fecha+timedelta(minutes=2) if recuperada else None,
                estado_zabbix="RESOLVED" if recuperada else "PROBLEM", nombre_alerta="Alerta SQL sintética",
                datos_json={"carga": "x" * args.payload}))
        AlertaZabbix.objects.bulk_create(datos, batch_size=500)
    originales = list(AlertaZabbix.objects.order_by("pk").values_list("pk", flat=True)[:n])
    for t, pk in zip(tickets, originales):
        if t.origen == "ZABBIX":
            t.alerta_zabbix_id = pk
    Incidencia.objects.bulk_update(tickets, ["alerta_zabbix"], batch_size=250)
    AlertaZabbix.objects.filter(incidencia_seguimiento_id__in=[t.pk for t in tickets if t.origen == "MANUAL"]+[tickets[1].pk]).update(incidencia_seguimiento=None)
    for inicio in range(0, nh, 500):
        HistorialIncidencia.objects.bulk_create([HistorialIncidencia(incidencia=tickets[(i//10)%max(1,n//5) if args.perfil == "concentrado" and i%10<8 else i%n],
            accion="NOTIFICACION" if i%10 < 7 else "REINCIDENCIA_ALERTA" if i%10 == 7 else "CREACION" if i%10 == 8 else "SEGUIMIENTO",
            fecha_evento=ahora-timedelta(minutes=nh-i), descripcion="h" * args.payload) for i in range(inicio,min(inicio+500,nh))], batch_size=500)
    print(f"Motor {version}; esquema aislado {nombre}; {n}/{na}/{nh}; payload={args.payload}", flush=True)
else:
    tickets = list(Incidencia.objects.order_by("pk"))
    n, na, nh = len(tickets), AlertaZabbix.objects.count(), HistorialIncidencia.objects.count()
    ahora = tickets[0].fecha_deteccion + timedelta(days=3)
    usuario = User.objects.get(username="sql_noc_sintetico")
    print(f"Reutilizando {nombre} ({version})", flush=True)
    if args.continuar_aditivo:
        if (n,na,nh) != (273*args.multiplicador,args.alertas*args.multiplicador,args.historiales*args.multiplicador):
            raise SystemExit("Los conteos del esquema propio no coinciden")
        for modelo in (AlertaZabbix,HistorialIncidencia):
            with connection.cursor() as cursor:
                indices_actuales=connection.introspection.get_constraints(cursor,modelo._meta.db_table)
            if {"zbx_noc_ultimo_idx","zbx_noc_recuperacion_idx","hist_noc_accion_fecha_idx"}.intersection(indices_actuales):
                raise SystemExit("La continuación solo admite el estado anterior a los índices candidatos")
namespace = {"__name__": "incidencias.services.baseline_sql", "__package__": "incidencias.services"}
source = subprocess.check_output(["git", "show", "2c65c4d:incidencias/services/listado_noc.py"], cwd=ROOT).decode("utf-8")
exec(compile(source, "baseline_2c65c4d.py", "exec"), namespace)
ids = [t.pk for t in tickets]
desde = ahora-timedelta(minutes=settings.NOC_FLAPPING_VENTANA_MINUTOS)
campos = ("pk", "incidencia_seguimiento_id", *actual.CAMPOS_ALERTA)

def episodios(tipo):
    resultado = {}
    for lote in actual._lotes(ids):
        qs = AlertaZabbix.objects.filter(incidencia_seguimiento_id__in=lote).order_by()
        if tipo.startswith("window"):
            qs = qs.annotate(pos=Window(RowNumber(), partition_by=[F("incidencia_seguimiento_id")], order_by=[F("fecha_evento").desc(),F("pk").desc()])).filter(pos=1)
            if tipo == "window_full":
                filas = list(qs.values(*campos))
            else:
                pks = list(qs.values_list("pk", flat=True))
                filas = list(AlertaZabbix.objects.filter(pk__in=pks).order_by().values(*campos))
        else:
            fechas = list(qs.values("incidencia_seguimiento_id").annotate(fecha=Max("fecha_evento")))
            condicion = Q(pk__in=[])
            for f in fechas:
                condicion |= Q(incidencia_seguimiento_id=f["incidencia_seguimiento_id"], fecha_evento=f["fecha"])
            ganadores = list(AlertaZabbix.objects.filter(condicion).order_by().values("incidencia_seguimiento_id").annotate(pk_max=Max("pk")).values_list("pk_max", flat=True)) if fechas else []
            filas = list(AlertaZabbix.objects.filter(pk__in=ganadores).order_by().values(*campos))
        resultado.update((f["incidencia_seguimiento_id"],f) for f in filas)
    return resultado

def historial(tipo):
    resultado = {}
    manuales = {t.pk for t in tickets if t.origen != "ZABBIX"}
    for lote in actual._lotes(ids):
        qs = HistorialIncidencia.objects.filter(incidencia_id__in=lote).order_by()
        if tipo == "case":
            actividad = ~Q(accion="NOTIFICACION") & (~Q(accion="CREACION") | Q(incidencia_id__in=manuales.intersection(lote)))
            for f in qs.values("incidencia_id").annotate(ultima=Max("fecha_evento",filter=actividad),reincidente=Max(Case(When(accion="REINCIDENCIA_ALERTA",then=Value(1)),default=Value(0),output_field=IntegerField()))):
                resultado[f["incidencia_id"]] = {"ultima":f["ultima"],"reincidente":bool(f["reincidente"])}
        else:
            for f in qs.values("incidencia_id","accion").annotate(ultima=Max("fecha_evento")):
                r = resultado.setdefault(f["incidencia_id"],{"ultima":None,"reincidente":False})
                r["reincidente"] |= f["accion"] == "REINCIDENCIA_ALERTA"
                if f["accion"] != "NOTIFICACION" and (f["accion"] != "CREACION" or f["incidencia_id"] in manuales):
                    r["ultima"] = max(r["ultima"] or f["ultima"], f["ultima"])
    return resultado

def recientes(tipo):
    resultado = {}
    for lote in actual._lotes(ids):
        qs = AlertaZabbix.objects.filter(incidencia_seguimiento_id__in=lote).order_by()
        inicio, fin = Q(fecha_evento__range=(desde,ahora)), Q(fecha_recuperacion__range=(desde,ahora))
        if tipo == "or_full":
            filas = list(qs.filter(inicio|fin).values(*campos))
        elif tipo == "or_ids":
            pks = list(qs.filter(inicio|fin).values_list("pk",flat=True))
            filas = list(AlertaZabbix.objects.filter(pk__in=pks).order_by().values(*campos))
        else:
            filas = list(qs.filter(inicio).values(*campos)) + list(qs.filter(fin).values(*campos))
        resultado.update((f["pk"],f) for f in filas)
    return resultado

out = archivo_origen.parent
out.mkdir(parents=True,exist_ok=True)
cliente = Client(); cliente.force_login(usuario)
def huella():
    h = hashlib.sha256()
    for m in (Incidencia,AlertaZabbix,HistorialIncidencia):
        # Hash de todas las columnas dentro del motor: evita transferir cientos
        # de MB de JSON solo para verificar que el DDL no alteró registros.
        columnas=", ".join(connection.ops.quote_name(f.column) for f in m._meta.local_fields)
        tabla=connection.ops.quote_name(m._meta.db_table)
        funcion="SHA256" if args.motor == "sqlite" else "SHA2"
        expresion=f"{funcion}(JSON_ARRAY({columnas})" + (")" if args.motor == "sqlite" else ",256)")
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT {expresion} FROM {tabla} ORDER BY id")
            for fila in cursor.fetchall(): h.update(fila[0].encode())
    return h.hexdigest()
huella_antes = huella()
resultados = {"motor":version,"schema_sintetico":nombre,"volumen":{"incidencias":n,"alertas":na,"historial":nh},"payload_bytes":args.payload,"etapas":{}}
resultados["reloj_fijo_utc"] = ahora.isoformat()
resultados["entorno"] = {"python":sys.version.split()[0],"django":django.get_version()}
resultados["perfil"] = args.perfil
resultados["solo_indices_aditivos"] = args.indices_aditivos
resultados["distribucion"] = {
    "alertas_por_estado": list(AlertaZabbix.objects.order_by().values("estado_zabbix").annotate(total=Count("pk"))),
    "alertas_sin_seguimiento": AlertaZabbix.objects.filter(incidencia_seguimiento__isnull=True).count(),
    "tickets_con_seguimiento": AlertaZabbix.objects.exclude(incidencia_seguimiento__isnull=True).values("incidencia_seguimiento").distinct().count(),
    "historial_por_accion": list(HistorialIncidencia.objects.order_by().values("accion").annotate(total=Count("pk"))),
}
esperados = {} if args.solo_listado else {"episodios":episodios("window_full"),"historial":historial("case"),"recientes":recientes("or_full")}
resumen_base = namespace["cargar_resumen_noc"](Incidencia.objects.all(),ahora)

def medir(funcion, referencia=None):
    muestras, capturadas = [], []
    for _ in range(args.repeticiones):
        sqls = []
        def registrar(execute, sql, params, many, context):
            inicio = time.perf_counter()
            try: return execute(sql,params,many,context)
            finally: sqls.append({"sql":sql,"params":params,"segundos":time.perf_counter()-inicio})
        inicio = time.perf_counter()
        with connection.execute_wrapper(registrar): valor = funcion()
        if referencia is not None: assert valor == referencia, "La proyección cambió"
        muestras.append({"segundos":time.perf_counter()-inicio,"consultas":len(sqls),"segundos_sql":[q["segundos"] for q in sqls]})
        if not capturadas: capturadas = sqls
    for s in capturadas:
        if not s["sql"].lstrip().upper().startswith("SELECT"): continue
        with connection.cursor() as cursor:
            cursor.execute(("EXPLAIN QUERY PLAN " if args.motor == "sqlite" else "EXPLAIN ")+s["sql"],s["params"])
            cols=[c[0] for c in cursor.description]
            s["explain"]=[dict(zip(cols,r)) for r in cursor.fetchall()]
    return {"mediana":statistics.median(m["segundos"] for m in muestras),"muestras":muestras,"sql":capturadas}

referencia_pagina = None

def etapa(nombre_etapa):
    global referencia_pagina
    importlib.reload(actual)
    datos={}
    resultados["etapas"][nombre_etapa]=datos
    if connection.vendor == "mysql":
        indices = {}
        with connection.cursor() as cursor:
            for modelo in (AlertaZabbix, HistorialIncidencia):
                cursor.execute("SHOW INDEX FROM " + connection.ops.quote_name(modelo._meta.db_table))
                columnas = [c[0] for c in cursor.description]
                indices[modelo._meta.db_table] = [dict(zip(columnas,f)) for f in cursor.fetchall()]
        resultados.setdefault("indices_por_etapa",{})[nombre_etapa]=indices
    def pagina(servicio):
        p, contadores=servicio(Incidencia.objects.all(),orden="prioridad_noc",ahora=ahora)
        return ([(f.pk,*(getattr(f,c) for c in actual.CAMPOS_PROYECCION)) for f in p.object_list],contadores,p.paginator.count)
    if referencia_pagina is None:
        referencia_pagina=pagina(namespace["paginar_listado_noc"])
    pagina_base=referencia_pagina
    for etiqueta, func, ref in (
        ("ultimo_window_full",lambda:episodios("window_full"),esperados.get("episodios")),
        ("ultimo_window_ids",lambda:episodios("window_ids"),esperados.get("episodios")),
        ("ultimo_max_pares",lambda:episodios("max"),esperados.get("episodios")),
        ("historial_case",lambda:historial("case"),esperados.get("historial")),
        ("historial_accion",lambda:historial("accion"),esperados.get("historial")),
        ("recientes_or_full",lambda:recientes("or_full"),esperados.get("recientes")),
        ("recientes_or_ids",lambda:recientes("or_ids"),esperados.get("recientes")),
        ("recientes_split",lambda:recientes("split"),esperados.get("recientes")),
        ("resumen_antes",lambda:namespace["cargar_resumen_noc"](Incidencia.objects.all(),ahora),resumen_base),
        ("resumen_despues",lambda:actual.cargar_resumen_noc(Incidencia.objects.all(),ahora),resumen_base),
        ("paginar_antes",lambda:pagina(namespace["paginar_listado_noc"]),pagina_base),
        ("paginar_despues",lambda:pagina(actual.paginar_listado_noc),pagina_base),
    ):
        if args.solo_pagina and not etiqueta.startswith("paginar_"):
            continue
        if args.solo_listado and not etiqueta.startswith(("resumen_", "paginar_")):
            continue
        datos[etiqueta]=medir(func,ref)
        print(nombre_etapa,etiqueta,round(datos[etiqueta]["mediana"],6),flush=True)
        (out/("final.json" if args.reusar else "comparativa.json")).write_text(json.dumps(resultados,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
    assert actual.cargar_resumen_noc(Incidencia.objects.all(),ahora) == resumen_base
    for etiqueta, servicio in (() if args.solo_pagina else (("http_antes",namespace["paginar_listado_noc"]),("http_despues",actual.paginar_listado_noc))):
        def solicitar():
            with patch.object(views,"paginar_listado_noc",servicio), patch("django.utils.timezone.now",return_value=ahora):
                response=cliente.get("/incidencias/",{"ordenar":"prioridad_noc"})
                assert response.status_code==200
                return response.status_code
        datos[etiqueta]=medir(solicitar,200)
    resultados["etapas"][nombre_etapa]=datos
    (out/("final.json" if args.reusar else "comparativa.json")).write_text(json.dumps(resultados,ensure_ascii=False,indent=2,default=str),encoding="utf-8")

def analizar():
    with connection.cursor() as cursor:
        if args.motor == "sqlite":
            cursor.execute("ANALYZE")
        else:
            cursor.execute("ANALYZE TABLE incidencias_alertazabbix, incidencias_historialincidencia")
            cursor.fetchall()
if args.reusar:
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())
    experimentales = (
        (AlertaZabbix, Index(fields=["incidencia_seguimiento","fecha_evento","id"],name="sql_exp_alerta3")),
        (AlertaZabbix, Index(fields=["incidencia_seguimiento","fecha_evento","id","fecha_recuperacion"],name="sql_exp_alerta4")),
        (AlertaZabbix, Index(fields=["incidencia_seguimiento","fecha_recuperacion","id"],name="sql_exp_recuperacion")),
        (HistorialIncidencia, Index(fields=["incidencia","accion","fecha_evento"],name="sql_exp_historial")),
    )
    for modelo, indice in experimentales:
        with connection.cursor() as cursor:
            existen = connection.introspection.get_constraints(cursor, modelo._meta.db_table)
        if indice.name in existen:
            with connection.schema_editor() as editor: editor.remove_index(modelo,indice)
    analizar()
    etapa("indices_finales")
    antes_revertir = huella()
    executor = MigrationExecutor(connection)
    destinos = [n for n in executor.loader.graph.leaf_nodes() if n[0] != "incidencias"]
    executor.migrate(destinos+[("incidencias","0007_normalizar_historial_monitoreo")])
    assert huella() == antes_revertir
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())
    assert huella() == antes_revertir
    assert actual.cargar_resumen_noc(Incidencia.objects.all(),ahora) == resumen_base
    resultados["migracion_reversible"] = True
else:
    analizar()
    etapa("indices_originales")
    indices=[(AlertaZabbix,Index(fields=["incidencia_seguimiento","fecha_evento","id"],name="sql_exp_alerta3")),
             (AlertaZabbix,Index(fields=["incidencia_seguimiento","fecha_evento","id","fecha_recuperacion"],name="sql_exp_alerta4")),
             (HistorialIncidencia,Index(fields=["incidencia","accion","fecha_evento"],name="sql_exp_historial")),
             (AlertaZabbix,Index(fields=["incidencia_seguimiento","fecha_recuperacion","id"],name="sql_exp_recuperacion"))]
    if args.indices_aditivos:
        indices = [
            (HistorialIncidencia, Index(fields=["incidencia","accion","fecha_evento"],name="hist_noc_accion_fecha_idx")),
            (AlertaZabbix, Index(fields=["incidencia_seguimiento","fecha_evento","id"],name="zbx_noc_ultimo_idx")),
            (AlertaZabbix, Index(fields=["incidencia_seguimiento","fecha_recuperacion","id"],name="zbx_noc_recuperacion_idx")),
        ]
    for modelo, indice in indices:
        with connection.schema_editor() as editor: editor.add_index(modelo,indice)
        if indice.name=="sql_exp_alerta4":
            with connection.schema_editor() as editor: editor.remove_index(AlertaZabbix,indices[0][1])
        analizar()
        etapa(indice.name)
resultados["integridad_conservada"] = huella() == huella_antes
resultados["igualdad_resumen_pagina_y_contadores"] = True
assert resultados["integridad_conservada"]
(out/("final.json" if args.reusar else "comparativa.json")).write_text(json.dumps(resultados,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
print("Resultados",out,"integridad conservada",flush=True)
connection.close()
