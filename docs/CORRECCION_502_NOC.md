# Corrección del 502 en `/incidencias/`

Fecha: 9 de diciembre de 2026. Base del cambio: `721df0d`. Trabajo local en `develop`; sin despliegue, acceso a producción ni cambios en sus datos o esquema.

## Causa y evidencia

Los mensajes de Gunicorn y Nginx aportados son compatibles con una petición que no termina antes de que muera el worker. Se reprodujo un cuello de botella SQL con el código exacto de `721df0d`, suficiente para impedir que el listado termine a tiempo sin necesitar fallos de migraciones o presión de memoria. No se consultó el plan ni se midieron los recursos del servidor real; la evidencia adicional de este documento procede del MySQL local 8.0.46. La validación en Debian y Ubuntu debe confirmar el resultado en esa infraestructura.

La selección del episodio más reciente usaba:

```python
Q(incidencia_seguimiento_id=OuterRef("pk")) | Q(pk=OuterRef("alerta_zabbix_id"))
```

El `OR` une dos caminos distintos: la FK de seguimiento y la PK de la alerta original. En la reproducción, MySQL recorría el índice global de `fecha_evento` hacia atrás para encontrar la primera coincidencia de cada incidencia. Las alertas recientes sin ticket hacían especialmente costoso ese recorrido. El plan estimaba una sola fila, aunque para encontrarla podía atravesar muchas alertas ajenas.

Además, Django expandía las subconsultas de las anotaciones al utilizarlas dentro de otras expresiones: estado, inicio, recuperación, duración y última actividad. El plan de la consulta principal compilada de `721df0d` contiene **17 subconsultas dependientes distintas**. Los cuatro contadores y el conteo del paginador ejecutaban trabajo adicional sobre esas anotaciones antes de entregar 25 filas. La primera consulta de contador ya superó el límite preventivo de cinco segundos del benchmark MySQL.

Por tanto, reducir consultas por sí solo no basta: el problema principal es el trabajo repetido dentro de cada consulta. `Using temporary` o `Using filesort` aislados tampoco demuestran un defecto; la consulta nueva de ventana puede ordenar/materializar un conjunto una vez, sin ejecutar una búsqueda dependiente por cada incidencia.

## Implementación

1. Se aplican en SQL los mismos permisos, búsqueda, nodo, severidad, estado administrativo y fechas existentes. Solo se cargan los metadatos de las incidencias candidatas.
2. La alerta original se obtiene mediante `LEFT JOIN` por PK. Se conserva así la compatibilidad con incidencias antiguas cuya alerta no tenga `incidencia_seguimiento`.
3. `ROW_NUMBER() OVER (PARTITION BY incidencia_seguimiento_id ORDER BY fecha_evento DESC, id DESC)` obtiene en bloque el último episodio vinculado. La aplicación recibe únicamente el ganador por incidencia, no todas las alertas. Se compara con la alerta original usando exactamente `(fecha_evento, pk)`.
4. El historial se agrupa por incidencia con `MAX` condicional para última actividad y reincidencia. Se mantiene la exclusión de notificaciones y de la creación automática Zabbix para última actividad.
5. Un mismo resumen alimenta los cuatro contadores, el filtro rápido, el orden y la paginación de **25**. Ya no hay cuatro cálculos SQL independientes ni un `COUNT` sobre anotaciones costosas.
6. Se recuperan los modelos completos únicamente para la página elegida, con nodo y técnico mediante `select_related`. Las anotaciones públicas que usan las plantillas se conservan mediante `CASE` limitado a esa página. Los datetime de ese `CASE` llevan `CAST` en MySQL para mantener su tipo y microsegundos.
7. Alertas e historial se consultan en lotes de hasta 400 IDs. No hay consultas por fila de la tabla ni llamadas a Zabbix en este recorrido.

El tiempo activo sigue partiendo del inicio del **último episodio**, y el recuperado conserva la diferencia entre las fechas reales de ese PROBLEM y su RESOLVED. RESOLVED sigue separado del estado administrativo. No se ejecutan escrituras de incidencias, alertas o bitácoras ni se reparan relaciones históricas durante la lectura.

La selección y el orden se calculan en el servidor Django sobre metadatos, antes de recuperar la página; el navegador sigue recibiendo solo 25 incidencias. El coste en memoria y ordenación crece con las incidencias candidatas. No es una garantía de coste constante para cientos de miles de incidencias. Para ese volumen futuro habría que medir de nuevo y considerar una proyección persistente con reglas explícitas de actualización. Las consultas por lotes tampoco constituyen una instantánea transaccional ante sincronizaciones concurrentes; no se añade bloqueo del flujo de Zabbix.

## Índices y compatibilidad

Se revisaron modelos, migraciones y `SHOW INDEX` en las bases sintéticas: existen PK, índice FK de seguimiento, FK del historial e índices separados de fecha/acción. El plan anterior podía preferir el índice de fecha global pese a los demás índices.

Se ensayó también `(incidencia_seguimiento_id, fecha_evento, id)` exclusivamente en una base sintética. El listado final con ese índice tuvo mediana de 0,463 s frente a 0,386 s sin él; esta prueba corta no demuestra una mejora que justifique el cambio de esquema. **La corrección entregada no necesita ese índice ni contiene una migración nueva.** Los resultados principales y el crecimiento de tres veces se obtuvieron sin él. El experimento y sus planes se incluyen por separado; no se atribuyen sus índices a la solución sin migraciones.

La consulta requiere ventanas SQL. Se comprobó en MySQL 8.0.46 y SQLite 3.50.4. El backend MySQL de la versión Django 6.0.6 instalada exige MySQL >= 8.0.11 o MariaDB >= 10.6; confirmar versión y `supports_over_clause` en Debian antes de promover. No se verificó MariaDB en esta estación.

## Medición antes/después

Cliente Django autenticado, renderizado HTML completo, `DEBUG=False`, misma máquina Windows y datos sintéticos equivalentes por motor. Incluye autenticación, contexto y selects del listado. No mide Nginx, Gunicorn, TLS ni latencia de red. No se utilizaron cachés para ocultar el coste.

| Motor / carga | Antes (`721df0d`) | Después | Consultas por petición |
| --- | --- | --- | --- |
| MySQL; 267 / 52 000 / 26 000 | Interrumpido a 5,087 s en el primer contador | Mediana 0,386 s; HTTP 200 | Antes: 4 intentadas hasta la interrupción; después: 9 completas |
| SQLite; 267 / 52 000 / 26 000 | 0,410 s; HTTP 200 | Mediana 0,266 s; HTTP 200 | **11 → 9**, peticiones completas |
| MySQL; 801 / 156 000 / 78 000 | No ejecutado | 1,198 s; HTTP 200 | 13 completas; tres lotes de metadatos relacionados |

Las tres muestras del listado nuevo MySQL fueron 0,718 / 0,386 / 0,375 s. SQLite nuevo usa tres muestras; SQLite anterior y crecimiento MySQL usan una. El anterior MySQL se aborta preventivamente por `MAX_EXECUTION_TIME=5000` de **esa conexión sintética**: no es una medición de su tiempo total ni permite afirmar que su petición completa usara cuatro consultas. No se cambia ningún timeout de la aplicación o del servidor.

También se midieron activas, recuperadas, reincidentes, duración descendente, segunda página y búsqueda. Las medianas MySQL sin índice para los seis primeros casos amplios están entre 0,374 y 0,390 s, y la búsqueda en 0,037 s. Las ocho variantes del crecimiento de tres veces y de SQLite nuevo terminaron en HTTP 200, incluido el resultado vacío. Los cuatro órdenes y los filtros restantes cuentan con pruebas funcionales.

En los planes finales del listado MySQL no aparecen `DEPENDENT SUBQUERY`: la selección por ventana y el agrupamiento de historial trabajan por lotes. El índice FK o un escaneo simple pueden elegirse según selectividad; no se fuerza un índice ni se depende de estimaciones de una subconsulta correlacionada. La ordenación de la página queda acotada a 25 filas.

Los JSON de [benchmarks/noc_perf](benchmarks/noc_perf) conservan mediciones, inventario de índices y `EXPLAIN` de las consultas de negocio del listado. El plan principal anterior está identificado como **compilado sin ejecutar** porque la petición anterior se interrumpió antes de alcanzarlo. Los planes de autenticación se omiten de las copias publicadas; el número de consultas de la medición sí los incluye. Las salidas completas locales están en `artifacts/noc_perf/`, excluidas de Git.

El benchmark compara SHA-256 de todos los campos de incidencias, alertas e historial antes y después de las peticiones: **integridad conservada** en las ejecuciones publicadas.

## Pruebas y reproducción aislada

**58 pruebas aprobadas en SQLite y 58 en MySQL**, con comprobaciones Django sin errores. Se conservan las pruebas anteriores de PROBLEM, RESOLVED, flapping, sincronización repetida, asignación, cierre, permisos y UI. Las 11 nuevas comprueban contadores, todos los filtros rápidos, compatibilidad de relación antigua, episodio reciente, empates de fecha, duraciones, nulos, paginación, filtros combinados de vista, exclusión de notificaciones, lectura sin escrituras y ausencia de N+1. Con 35 y 80 incidencias, el servicio ejecuta tres consultas de resumen y una de hidratación de la página en ambos casos.

En Windows, desde la raíz:

```powershell
.\.venv\Scripts\python.exe scripts/verificar_listado_noc.py --motor sqlite
.\.venv\Scripts\python.exe scripts/verificar_listado_noc.py --motor mysql
.\.venv\Scripts\python.exe scripts/benchmark_listado_noc.py --fase antes --motor mysql --repeticiones 1
.\.venv\Scripts\python.exe scripts/benchmark_listado_noc.py --fase despues --motor mysql --repeticiones 3
.\.venv\Scripts\python.exe scripts/benchmark_listado_noc.py --fase despues --motor mysql --multiplicador 3 --repeticiones 1
.\.venv\Scripts\python.exe scripts/benchmark_listado_noc.py --fase despues --motor mysql --indice-experimental --repeticiones 3
```

Para comparar peticiones completas por cantidad de consultas, repetir `--fase antes` y `--fase despues` con `--motor sqlite`. Los scripts sustituyen la base configurada **antes** de inicializar Django. SQLite trabaja en memoria. MySQL rechaza hosts remotos; requiere una cuenta local con permiso para crear bases y usa nombres aleatorios `noc_perf_*`. Nunca se debe ejecutar el benchmark en un servidor productivo, aunque MySQL sea local. Se aplican las migraciones existentes únicamente en esas bases sintéticas.

La suite destruye su propia base temporal de pruebas; el benchmark conserva su esquema sintético para inspección posterior. No elimina ninguna base existente. Su limpieza posterior corresponde al administrador, comprobando el nombre exacto generado. La fase `antes` lee el código original mediante `git show 721df0d`; se necesita disponer de ese commit. La fase `despues` sale con error si alguna petición falla o cambia la huella de datos.

## Archivos del cambio

| Archivo | Cambio |
| --- | --- |
| `incidencias/services/listado_noc.py` | Resumen por lotes, último episodio, contadores, orden y paginación compartidos; compatibilidad del detalle |
| `incidencias/views.py` | Integración del paginador optimizado en `incidencias_page()` |
| `incidencias/tests_listado_noc.py` | 11 regresiones funcionales y de acceso SQL |
| `scripts/verificar_listado_noc.py` | Suite sobre bases temporales aisladas |
| `scripts/benchmark_listado_noc.py` | Carga representativa, baseline exacto, tiempos, SQL, EXPLAIN e integridad |
| `.gitignore` | Excluye salidas locales del benchmark |
| `docs/CORRECCION_502_NOC.md`, `docs/benchmarks/noc_perf/*` | Diagnóstico, evidencia y despliegue manual |

No hay cambios en modelos, credenciales, configuración, plantillas, servicios de sincronización ni reglas de asignación/cierre. No cambian dependencias ni archivos estáticos. **No se requiere `migrate` ni `collectstatic` por este cambio.**

## Despliegue manual: primero SERVERAPLICACION (Debian)

El commit queda preparado localmente en `develop`; no se publica ni despliega automáticamente. Desde la estación de desarrollo, después de revisar el commit:

```bash
git switch develop
git status --short
git log -1 --format='%H %s'
git push origin develop
```

Anotar el SHA completo mostrado. Los siguientes comandos son para Bash en **SERVERAPLICACION**, con el usuario habitual de despliegue. Los nombres de unidad y directorios no están definidos en este repositorio; se piden explícitamente para no inventarlos. No ejecutar como una actualización ciega de `main`.

```bash
set -euo pipefail
read -r -p 'Unidad systemd Gunicorn de esta aplicación (incluya .service): ' APP_UNIT
APP_DIR="$(systemctl show "$APP_UNIT" -p WorkingDirectory --value)"
test -n "$APP_DIR" && test -d "$APP_DIR/.git"
cd "$APP_DIR"
test -z "$(git status --porcelain)" # si falla: detenerse y revisar cambios locales
read -r -p 'SHA completo de develop revisado: ' RELEASE_SHA
git fetch origin develop
git cat-file -e "${RELEASE_SHA}^{commit}"
git merge-base --is-ancestor "$RELEASE_SHA" origin/develop
PREVIOUS_SHA="$(git rev-parse HEAD)"
printf 'Guardar para rollback: %s\n' "$PREVIOUS_SHA"
git switch --detach "$RELEASE_SHA"

if [ -x "$APP_DIR/.venv/bin/python" ]; then
  APP_PYTHON="$APP_DIR/.venv/bin/python"
elif [ -x "$APP_DIR/venv/bin/python" ]; then
  APP_PYTHON="$APP_DIR/venv/bin/python"
else
  read -r -p 'Ruta absoluta al Python del virtualenv que usa Gunicorn: ' APP_PYTHON
  test -x "$APP_PYTHON"
fi

"$APP_PYTHON" -m pip check
"$APP_PYTHON" manage.py check
"$APP_PYTHON" manage.py migrate --check # comprobación; no aplica migraciones
"$APP_PYTHON" manage.py shell -c 'from django.db import connection; connection.ensure_connection(); print(connection.vendor, connection.features.supports_over_clause); assert connection.features.supports_over_clause; c=connection.cursor(); c.execute("SELECT VERSION()"); print(c.fetchone()[0]); c.close()'
"$APP_PYTHON" scripts/verificar_listado_noc.py --motor sqlite
sudo nginx -t
sudo systemctl restart "$APP_UNIT"
sudo systemctl is-active "$APP_UNIT"
sudo journalctl -u "$APP_UNIT" --since '10 minutes ago' --no-pager
```

Si la instalación usa un directorio de releases, contenedor o un `WorkingDirectory` sin checkout Git, detenerse y adaptar el procedimiento al mecanismo ya existente. Si falla una comprobación tras cambiar de commit, no reiniciar el servicio; volver al SHA anterior con el procedimiento de rollback. No instalar dependencias ni cambiar variables del servidor para ocultar un fallo.

En el navegador, con sesión autenticada al 100 % de zoom, validar `/incidencias/`: HTTP 200, máximo 25 filas, segunda página, cuatro contadores, todos los filtros rápidos, búsqueda, filtros avanzados y cuatro órdenes. Comprobar una incidencia antigua y otra con flapping/RESOLVED sin ejecutar sincronización ni acciones de negocio. Verificar también la bandeja activa e histórica de un técnico. Medir tiempos de solicitudes autenticadas y revisar logs de Gunicorn/Nginx; un `302` al login no demuestra que el listado funcione. Registrar aceptación y SHA exacto. El entorno completo Gunicorn/Nginx aún requiere esta validación: las mediciones de esta entrega son locales.

## Promoción manual: producción Ubuntu

Solo después de la aceptación en SERVERAPLICACION, ejecutar **el mismo bloque Bash** en Ubuntu seleccionando la unidad y el directorio de producción y usando **el mismo `RELEASE_SHA` validado**, no un `git pull` que pueda introducir cambios nuevos. Se mantiene el procedimiento habitual de respaldo y ventana de reinicio del servidor. El test SQLite del bloque usa memoria y no toca la base productiva; no ejecutar los benchmarks ni pruebas MySQL en producción.

`migrate --check` debe terminar sin pendientes (0006 y 0007 ya están aplicadas según el diagnóstico aportado). Si no lo hace, detener la promoción: esta corrección no autoriza aplicar cambios de esquema. No cambiar timeouts de Nginx/Gunicorn. Tras reiniciar, repetir la validación autenticada del listado y revisar ambos logs. No se fusiona `develop` a `main` como parte de estos pasos.

Rollback del código, desde el mismo directorio y con el SHA anterior anotado:

```bash
git switch --detach "$PREVIOUS_SHA"
sudo systemctl restart "$APP_UNIT"
sudo systemctl is-active "$APP_UNIT"
```

No requiere rollback de base de datos. Volver a `721df0d` puede reintroducir la lentitud; usar este recurso según la validación operativa, sin alterar datos para compensarla.
