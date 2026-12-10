"""Diagnóstico SELECT/SHOW/EXPLAIN de la versión instalada, sin DDL ni API.

Ejecutar desde la raíz del proyecto con su virtualenv. Puede copiarse como un
archivo suelto sin desplegar el cambio de aplicación. No imprime credenciales.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time


def diagnosticar(contar=False):
    import django
    django.setup()
    from django.db import connection
    from django.utils import timezone
    from incidencias.models import AlertaZabbix, HistorialIncidencia, Incidencia
    from incidencias.services.listado_noc import paginar_listado_noc

    connection.ensure_connection()
    if connection.vendor != "mysql":
        raise RuntimeError("Este diagnóstico de servidor requiere MySQL/MariaDB")
    resultado = {"solo_lectura": True, "sql": [], "indices": {}}
    with connection.cursor() as cursor:
        cursor.execute("START TRANSACTION READ ONLY")
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT VERSION(), @@innodb_buffer_pool_size, @@tmp_table_size, @@max_heap_table_size")
            version, buffer, temporal, heap = cursor.fetchone()
            resultado.update(version=version, buffer_pool_bytes=buffer, tmp_table_bytes=temporal, max_heap_bytes=heap)
            for modelo in (Incidencia, AlertaZabbix, HistorialIncidencia):
                tabla = modelo._meta.db_table
                cursor.execute("SHOW INDEX FROM " + connection.ops.quote_name(tabla))
                columnas = [c[0] for c in cursor.description]
                resultado["indices"][tabla] = [dict(zip(columnas, fila)) for fila in cursor.fetchall()]
            if contar:
                resultado["conteos_exactos"] = {}
                for modelo in (Incidencia, AlertaZabbix, HistorialIncidencia):
                    cursor.execute("SELECT COUNT(*) FROM " + connection.ops.quote_name(modelo._meta.db_table))
                    resultado["conteos_exactos"][modelo._meta.db_table] = cursor.fetchone()[0]
        capturadas = []
        def registrar(execute, sql, params, many, context):
            # Cualquier futura escritura accidental del servicio queda bloqueada
            # antes de enviarse, además de la transacción READ ONLY del servidor.
            if not sql.lstrip().upper().startswith("SELECT"):
                raise RuntimeError("El servicio intentó una sentencia que no es SELECT")
            inicio = time.perf_counter()
            try:
                return execute(sql, params, many, context)
            finally:
                capturadas.append((sql, params, time.perf_counter()-inicio))
        inicio = time.perf_counter()
        with connection.execute_wrapper(registrar):
            pagina, contadores = paginar_listado_noc(Incidencia.objects.using(connection.alias).all(), orden="prioridad_noc", ahora=timezone.now())
            filas = list(pagina.object_list)
        resultado.update(segundos_totales=time.perf_counter()-inicio, consultas=len(capturadas),
                         incidencias=pagina.paginator.count, filas_pagina=len(filas), contadores=contadores)
        for sql, params, segundos in capturadas:
            with connection.cursor() as cursor:
                cursor.execute("EXPLAIN " + sql, params) # EXPLAIN simple, no ANALYZE.
                columnas = [c[0] for c in cursor.description]
                plan = [dict(zip(columnas, fila)) for fila in cursor.fetchall()]
            resultado["sql"].append({"sql": sql, "parametros": params, "segundos_execute": segundos, "explain": plan})
        return resultado
    finally:
        connection.rollback()
        connection.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--salida", help="JSON técnico local opcional; por defecto stdout")
    parser.add_argument("--contar", action="store_true", help="Obtener COUNT(*) de las tres tablas, además de cardinalidades estimadas")
    args = parser.parse_args()
    if not (Path.cwd()/"manage.py").exists():
        raise SystemExit("Ejecutar desde la raíz del proyecto instalado")
    sys.path.insert(0, str(Path.cwd()))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "gestion_incidencias.settings")
    datos = json.dumps(diagnosticar(contar=args.contar), ensure_ascii=False, indent=2, default=str)
    if args.salida:
        Path(args.salida).write_text(datos, encoding="utf-8")
        print("Diagnóstico de solo lectura guardado en", args.salida)
    else:
        print(datos)
