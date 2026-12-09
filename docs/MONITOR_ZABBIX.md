# Monitor operativo `/zabbix/alertas/`

9 de diciembre de 2026. Cambio local en `develop`, sobre `de1f171`. No se hizo push, merge, despliegue ni consultas a Zabbix o servidores productivos durante las pruebas. No hay migraciones nuevas.

## Interfaz y fuentes de datos

La tabla tiene seis columnas permanentes: Host / Problema, Severidad, Tiempo activo, Nodo / IP, Monitoreo / Clasificación e Incidencia NOC. Al tener seis columnas, el componente común no activa el selector que antes ocultaba host y problema en la tabla de nueve columnas.

- El nombre principal sale de `hosts[].name`, con fallback a `hosts[].host`, sin sustituirlo por el nodo o el componente. El problema usa `problem.name`. Se muestran todos los hosts del trigger, con identificación secundaria por Host ID cuando hay varios o falta el nombre.
- Componente, nodo y ubicación son datos del inventario agrupados por `host_id_zabbix`. La IP de gestión usa el inventario si está disponible; en caso contrario se consultan las interfaces de los hosts afectados. El origen de la IP se indica en su tooltip. DNS e IP vacíos no se completan con valores ficticios.
- Event ID, Trigger ID, fecha original y tiempo activo exacto se consultan en «Datos técnicos». El tiempo principal usa unidades legibles; los segundos exactos permanecen en el tooltip y el desplegable. Las fechas inválidas o futuras no generan una duración inventada.
- El badge PROBLEM representa la respuesta activa de Zabbix. El estado administrativo aparece junto al enlace del ticket y se mantiene separado. No se cambia el estado operativo guardado del componente.
- Hay paginación de 25. La tabla usa tarjetas en anchos reducidos y reutiliza la paleta, botones, formularios y badges del tema común. La sincronización manual existente se conserva dentro de un desplegable, como POST explícito con confirmación; no se ejecuta al consultar o actualizar la vista.

## Contadores, filtros y orden

Los cinco indicadores representan el **conjunto completo de eventos únicos consultados**, antes de los filtros y la paginación. El texto superior lo explica. El formulario muestra aparte las coincidencias filtradas sobre ese total.

| Indicador | Definición |
| --- | --- |
| Problemas activos | Event ID únicos recibidos por la consulta activa de Zabbix |
| Críticos y altos | Eventos con severidad Zabbix 5 o 4 |
| Sin incidencia | Eventos sin relación local original ni de seguimiento |
| Flapping reciente | Eventos asociados de forma inequívoca a un ticket con ese indicador; se cuentan eventos, no tickets |
| Larga duración | Eventos con duración conocida >= `NOC_ZABBIX_LARGA_DURACION_MINUTOS`, predeterminado 240 minutos |

Un evento multihost cuenta una vez. Los Event ID repetidos se deduplican; registros sin identificador se omiten y se informa su cantidad. Si falla la API, los indicadores se muestran como desconocidos y no se comunica ausencia de fallas.

La búsqueda cubre host visible/técnico, problema, IP, DNS, componente, nodo, ubicación, Event ID, Trigger ID y código de ticket. Se puede filtrar por severidad, host, nodo, con/sin incidencia, clasificación y duración mínima en minutos. Todos los filtros se ejecutan sobre el conjunto completo y después se pagina. Los indicadores globales no cambian al pasar de página ni se reducen a las filas visibles.

El orden inicial prioriza severidad y, dentro de ella, duración real descendente. También están disponibles severidad, duración y fecha en ambos sentidos. La reincidencia o una actualización reciente no elevan automáticamente el evento. Fechas/duraciones desconocidas quedan al final del criterio correspondiente.

Los parámetros GET se conservan al paginar y pulsar «Actualizar vista». Al aplicar un filtro nuevo se vuelve a la primera página. Si un host/nodo deja de tener problemas, su selección permanece visible como ID sin eventos en la consulta, en lugar de mostrar «Todos» con un filtro oculto todavía aplicado. El POST manual de sincronización mantiene su navegación anterior; no se modificó su lógica o redirección.

## Asociación y flapping

Se busca cada alerta local por Event ID exacto, independientemente de que exista componente o host en el inventario. Se recuperan mediante JOIN tanto `incidencia_seguimiento` como la relación antigua `incidencia` de la alerta original. Los enlaces usan la ruta existente `incidencias:incidencia_detalle`.

Si ambos caminos coinciden, hay un solo enlace. Si apuntan a tickets diferentes, se muestran ambos y se advierte «Vínculos diferentes; verificar»; no se atribuye flapping de uno arbitrariamente. No se crean, reparan ni infieren relaciones por semejanza de host, nombre o trigger.

El monitor reutiliza `cargar_resumen_noc` de la mejora anterior para reincidencia histórica y flapping reciente de los tickets asociados. La secuencia PROBLEM/RESOLVED procede de episodios persistidos con sus fechas originales, no de la lista de problemas activos. Las etiquetas indican que la clasificación pertenece al ticket vinculado. Sin vínculo confiable se muestra información insuficiente. Se conservan la ventana y el umbral configurables existentes, incluido deshabilitar el indicador con ventana cero.

## Consultas y efectos de lectura

La vista anterior consultaba componente y alerta dentro del bucle y buscaba el ticket únicamente si había un componente. Además insertaba `LogIntegracionZabbix` en cada GET, incluso con errores. El monitor agrupa consultas por IDs y no escribe registros durante el GET. No se elimina ningún log existente; las bitácoras y los logs de sincronización permanecen intactos.

- Componentes, nodos y ubicaciones se recuperan por lotes de hasta 400 hosts mediante JOIN, seleccionando solo columnas necesarias.
- Alertas y los dos caminos hacia tickets se recuperan por lotes de hasta 400 Event ID, sin cargar sus JSON o descripciones largas.
- El resumen NOC se calcula una sola vez para los tickets asociados y se reutiliza. Se conserva su implementación por lotes, sin subconsultas dependientes.
- Se conserva el `problem.get` + `trigger.get` masivo existente. No hay llamadas de trigger por fila. Solo se pide `host.get` para equipos sin IP inventariada, en lotes de 200 IDs deduplicados, reutilizando la autenticación. Esa consulta auxiliar usa timeout de dos segundos; si falla, el monitor conserva los problemas y advierte sobre las interfaces. El timeout HTTP predeterminado de las llamadas existentes continúa en diez segundos.

No se cambiaron servicios de sincronización, reglas de generación/asignación/cierre, credenciales, modelos, índices o fechas. No se aumentan timeouts de Gunicorn/Nginx ni se añade caché que esconda datos activos.

## Validación y evidencia

**82 pruebas aprobadas en SQLite y 82 en MySQL local**, incluidas las 69 anteriores y 13 nuevas del monitor/API. Cubren nombre visible, fallback, multihost, relaciones originales/de seguimiento, ausencia de inventario, vínculos contradictorios, flapping real/histórico, búsqueda, filtros, orden, paginación, actualización, permisos, escape HTML, fallos API/configuración y lectura sin escrituras. `makemigrations incidencias --check --dry-run`, ejecutado contra SQLite en memoria, informa que no hay cambios.

La prueba de carga prepara 500 problemas API simulados, 500 hosts/componentes y 500 tickets distintos. El servicio ejecuta seis consultas con 50 eventos y once con 500: crecen por lotes, sin consultas por fila. La petición completa ejecuta 16 consultas incluyendo configuración, sesión, usuario y contexto; entrega 25 filas y calcula los totales sobre 500. Las tres muestras por motor completaron con HTTP 200. Se comprueba que el GET no ejecuta INSERT/UPDATE/DELETE y que los registros originales permanecen iguales.

| Motor | Mediana de tres peticiones completas | Consultas por petición |
| --- | ---: | ---: |
| SQLite en memoria | 0,250 s | 16 |
| MySQL local, base temporal | 0,257 s | 16 |

Las mediciones y EXPLAIN están en [benchmarks/monitor_zabbix](benchmarks/monitor_zabbix). Son pruebas locales del cliente Django con API simulada y base temporal, no mediciones de red, Gunicorn ni Nginx. El plan MySQL no presenta subconsultas dependientes. La validación con MariaDB y la latencia de la API real corresponde a SERVERAPLICACION antes de promover.

Se generaron **16 capturas sintéticas**: monitor normal, 500 eventos, trigger multihost y vista focalizada de tabla, en ventanas de 1366×768, 1440×900, 1920×1080 y 390×844. Las métricas no detectan desbordamiento horizontal ni texto visible menor de 12 px. El viewport efectivo se registra en `ui_metricas.json`: en este Chrome para Windows la ventana solicitada de 390 px produce un viewport de 500 px; no equivale a comprobar un dispositivo físico de 390 px.

Los PNG locales están en `artifacts/ui_audit/despues/`, excluidos de Git. `zabbix_monitor_tabla_*` oculta únicamente en el HTML sintético las secciones previas para inspeccionar las seis columnas; no modifica el layout de la aplicación. Las capturas no representan equipos o fallas reales de producción.

Reproducción aislada desde PowerShell, raíz del proyecto:

```powershell
$env:FIBER_MONITOR_BENCH_DIR = 'artifacts/noc_perf/monitor'
.\.venv\Scripts\python.exe scripts/verificar_listado_noc.py --motor sqlite
.\.venv\Scripts\python.exe scripts/verificar_listado_noc.py --motor mysql
.\.venv\Scripts\python.exe scripts/auditar_ui.py despues --capturas --pruebas-completas --solo zabbix_alertas_activas zabbix_monitor_500 zabbix_monitor_multihost zabbix_monitor_tabla --movil
```

El wrapper sustituye la base antes de inicializar Django; MySQL solo permite servidor local y usa una base temporal aleatoria que la suite elimina. Las llamadas API de las pruebas se simulan; no se ejecuta una sincronización real. Los benchmarks no deben ejecutarse en servidores productivos.

## Archivos modificados

| Archivo | Cambio |
| --- | --- |
| `incidencias/services/monitor_zabbix.py` | Proyección de solo lectura, asociaciones, agrupación SQL, filtros, indicadores y paginación |
| `incidencias/views.py` | GET del monitor, sin bucles SQL ni inserción de logs |
| `incidencias/zabbix_api.py` | Consulta auxiliar de interfaces por lote; timeout opcional con valor anterior por defecto |
| `incidencias/templates/incidencias/zabbix/alertas_activas.html` | Tabla de seis columnas, indicadores, formulario GET, datos desplegables y enlaces |
| `incidencias/static/incidencias/css/ui_theme.css` | Reglas del monitor usando las variables compartidas |
| `incidencias/templates/incidencias/base.html` | Versión del recurso CSS para actualizar la caché del navegador |
| `gestion_incidencias/settings.py` | Umbral opcional de larga duración, positivo, predeterminado de cuatro horas |
| `incidencias/tests_monitor_zabbix.py`, `incidencias/tests_ui.py` | Pruebas funcionales/carga y mock de interfaces en la auditoría |
| `docs/MONITOR_ZABBIX.md`, `docs/benchmarks/monitor_zabbix/*` | Decisiones, evidencia SQL, mediciones visuales y validación manual |

## Validar primero en SERVERAPLICACION y después en Ubuntu

No se ejecutaron estos pasos. No se necesita push para trasladar el commit: se puede crear un bundle local y transferirlo mediante el mecanismo autorizado habitual.

```powershell
New-Item -ItemType Directory -Force artifacts/noc_perf/monitor | Out-Null
git bundle create artifacts/noc_perf/monitor/monitor-zabbix.bundle develop
git bundle verify artifacts/noc_perf/monitor/monitor-zabbix.bundle
git rev-parse develop
```

Anotar el SHA entregado, transferir el bundle y ejecutar en Bash en **SERVERAPLICACION** con el usuario habitual de despliegue. Se solicitan las rutas/unidad porque este repositorio no define los valores de esos servidores:

```bash
set -euo pipefail
read -r -p 'Unidad systemd Gunicorn (.service): ' APP_UNIT
APP_DIR="$(systemctl show "$APP_UNIT" -p WorkingDirectory --value)"
test -n "$APP_DIR" && test -d "$APP_DIR/.git"
cd "$APP_DIR"
test -z "$(git status --porcelain)" # si falla, revisar cambios locales; no usar reset
read -r -p 'Ruta absoluta al bundle transferido: ' MONITOR_BUNDLE
read -r -p 'SHA completo entregado y revisado: ' RELEASE_SHA
git bundle verify "$MONITOR_BUNDLE"
git fetch "$MONITOR_BUNDLE" develop
test "$(git rev-parse FETCH_HEAD)" = "$RELEASE_SHA"
MONITOR_PREVIOUS_SHA="$(git rev-parse HEAD)"
printf 'Guardar para rollback: %s\n' "$MONITOR_PREVIOUS_SHA"
git switch --detach "$RELEASE_SHA"
if [ -x "$APP_DIR/.venv/bin/python" ]; then
  APP_PYTHON="$APP_DIR/.venv/bin/python"
elif [ -x "$APP_DIR/venv/bin/python" ]; then
  APP_PYTHON="$APP_DIR/venv/bin/python"
else
  read -r -p 'Python absoluto del virtualenv de Gunicorn: ' APP_PYTHON
  test -x "$APP_PYTHON"
fi
"$APP_PYTHON" manage.py check
"$APP_PYTHON" manage.py migrate --check # solo comprobar, no aplicar
"$APP_PYTHON" scripts/verificar_listado_noc.py --motor sqlite
"$APP_PYTHON" manage.py collectstatic --noinput
sudo nginx -t
sudo systemctl restart "$APP_UNIT"
sudo systemctl is-active "$APP_UNIT"
sudo journalctl -u "$APP_UNIT" --since '10 minutes ago' --no-pager
```

Esta entrega **sí requiere `collectstatic`** por el CSS, a diferencia de las correcciones anteriores limitadas al backend. No requiere instalar dependencias ni ejecutar `migrate`. Si el servidor usa releases/contenedores o el `WorkingDirectory` no es un checkout Git, adaptar el procedimiento a ese despliegue antes de continuar.

En sesión autenticada de administrador, verificar `/zabbix/alertas/`: nombres reales de equipos del mismo nodo, problema visible, multihost si existe, IP/ubicación, vínculo por reincidencia y navegación al ticket. Probar severidad, host/nodo, con/sin incidencia, duración, flapping, los órdenes, segunda página y «Actualizar vista». Comprobar indicadores contra Event ID únicos de la respuesta completa, tiempos HTTP autenticados y logs de Gunicorn/Nginx. No pulsar «Sincronizar alertas» durante esta validación de lectura. Registrar aceptación y SHA.

Solo tras aceptar Debian, repetir el bloque en **producción Ubuntu con el mismo bundle y SHA validado**, siguiendo la ventana y respaldo habituales. No ejecutar benchmarks ni pruebas MySQL en producción; la suite SQLite del bloque trabaja en memoria y con API simulada. No cambiar configuración de credenciales o timeouts, ni aplicar cambios de esquema.

Rollback de código y estáticos, sin rollback de datos:

```bash
git switch --detach "$MONITOR_PREVIOUS_SHA"
"$APP_PYTHON" manage.py collectstatic --noinput
sudo systemctl restart "$APP_UNIT"
```

Si falla una comprobación antes del reinicio, detener la promoción y volver al SHA anterior. La aceptación con la API real y el entorno completo de los servidores queda pendiente; las pruebas locales no garantizan la latencia de un servicio Zabbix remoto.
