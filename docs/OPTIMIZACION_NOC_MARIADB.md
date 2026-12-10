# Optimización de lecturas NOC en MariaDB

Continuación del 10 de diciembre con el resumen de índices productivos y una carga de 49 mil alertas/53 mil historiales: [VALIDACION_NOC_49K_53K.md](VALIDACION_NOC_49K_53K.md). Las cifras siguientes corresponden al ensayo anterior de 52 mil/26 mil.

9 de diciembre de 2026. Trabajo local en `develop`, conservando el Monitor Zabbix de `2c65c4d`. No se accedió a producción, no se sincronizó Zabbix, no se cambiaron credenciales ni timeouts y no se ejecutaron migraciones en servidores reales.

## Diagnóstico y alcance de la evidencia

La medición aportada de producción es de 273 incidencias, siete consultas y 7,852 s: historial 3,149 s, alertas 2,234 s y último episodio 1,994 s. No se dispone aún de sus `EXPLAIN` ni `SHOW INDEX`; por ello los planes locales documentados aquí no se presentan como planes confirmados de producción.

Se reprodujeron tres costes en bases sintéticas: materialización y ordenamiento de las alertas vinculadas con `ROW_NUMBER()`, lectura de todo el historial candidato para los agregados condicionales y búsqueda de flapping con `OR` entre inicio y recuperación. El número pequeño de consultas ocultaba la cantidad de trabajo dentro de cada una. No se detectó una necesidad de tablas resumen, cachés persistentes ni cambios de infraestructura.

Las comparaciones ejecutan el servicio original obtenido con `git show 2c65c4d:incidencias/services/listado_noc.py` y el servicio nuevo, sobre los mismos registros y con el mismo reloj. Las pruebas locales usan 273 incidencias, 52 000 alertas, 26 000 bitácoras y textos/JSON sintéticos de 2048 bytes. Incluyen tickets manuales, alertas originales sin FK de seguimiento, cierres administrativos y episodios recientes alternantes. No constituyen una copia de los datos productivos.

## Cambios implementados

- Último episodio: `MAX(fecha_evento)` por incidencia y después `MAX(id)` restringido a cada par `(incidencia, fecha máxima)`. Conserva el desempate original y no confunde una importación tardía con el episodio más reciente. Se compara con la alerta original obtenida por JOIN de PK para mantener las relaciones antiguas.
- Flapping: dos lecturas por rango, una por inicio y otra por recuperación, deduplicadas por PK. Se reutilizan los datos del ganador si ya están en la ventana; solo se consultan por PK los ganadores faltantes. La ventana, las transiciones, los umbrales y la reincidencia histórica conservan sus reglas.
- Historial: existencia de reincidencia mediante `DISTINCT incidencia_id` y actividad mediante máximos por `(incidencia, acción)`, con las exclusiones originales en SQL. Así se conserva también el comportamiento de las colaciones de MariaDB/MySQL ante valores legados con distinta capitalización. No se leen descripciones ni JSON.
- El resumen sigue alimentando conjuntamente prioridad NOC, SLA, filtros, cuatro contadores y ordenamiento. La página sigue teniendo 25 filas, con las mismas relaciones precargadas. Hay consultas por lotes de 400 incidencias, sin consultas por fila ni subconsultas dependientes.
- El Monitor utiliza una proyección compartida limitada a clasificación histórica y flapping; no calcula el último episodio ni el SLA cuando no los necesita. Sus pruebas originales conservan el límite de 16 consultas HTTP con 500 alertas.

Los cambios no escriben registros durante el listado. No cambian estados, fechas, bitácoras, permisos, asignación, resolución, cierre ni sincronización.

## Índices medidos y migración

La migración nueva `0008_indices_lecturas_noc` agrega únicamente:

| Tabla | Índice | Columnas |
| --- | --- | --- |
| AlertaZabbix | `zbx_noc_ultimo_idx` | incidencia_seguimiento_id, fecha_evento, id |
| AlertaZabbix | `zbx_noc_recuperacion_idx` | incidencia_seguimiento_id, fecha_recuperacion, id |
| HistorialIncidencia | `hist_noc_accion_fecha_idx` | incidencia_id, accion, fecha_evento |

Se compararon el índice de último episodio, una alternativa de cuatro columnas incluyendo recuperación, el índice del historial y el de recuperación. El índice de cuatro columnas no elimina por sí solo el coste de `ROW_NUMBER()` ni convierte el `OR` de ambas fechas en dos rangos selectivos. Se eligieron índices estrechos para los accesos reales de la consulta final. Los índices existentes se conservan; no hay `RunSQL` para cambiar registros ni migración de datos.

InnoDB puede sustituir el índice implícito de una FK al agregar un compuesto con el mismo prefijo. La reversión de `0008` restaura primero un índice simple si falta, antes de retirar los compuestos; esto evita dejar la FK sin índice. El avance, retroceso y nuevo avance se ensayan solamente en los esquemas sintéticos. El rollback habitual de aplicación debe conservar los índices aditivos; no se prescribe revertir DDL productivo automáticamente.

## Resultados y pruebas

Los resultados detallados, muestras y planes se entregan en `docs/benchmarks/noc_lecturas/`. La cantidad de consultas puede aumentar respecto de la versión anterior: se cambia trabajo masivo dentro de unas pocas consultas por accesos pequeños y acotados. No hay crecimiento por cada fila de la tabla.

Herramientas de reproducción desde la raíz del checkout local:

```powershell
.venv\Scripts\python.exe scripts/verificar_listado_noc.py --motor sqlite
.venv\Scripts\python.exe scripts/verificar_listado_noc.py --motor mysql
.venv\Scripts\python.exe scripts/verificar_listado_noc.py --motor mariadb
.venv\Scripts\python.exe scripts/benchmark_consultas_noc.py --motor sqlite --repeticiones 3
.venv\Scripts\python.exe scripts/benchmark_consultas_noc.py --motor mysql --repeticiones 3
.venv\Scripts\python.exe scripts/benchmark_consultas_noc.py --motor mysql --repeticiones 3 --reusar
.venv\Scripts\python.exe scripts/benchmark_consultas_noc.py --motor mariadb --repeticiones 3
.venv\Scripts\python.exe scripts/benchmark_consultas_noc.py --motor mariadb --repeticiones 3 --reusar --solo-listado
```

`--reusar` solo acepta el esquema sintético `noc_sql_<12 hex>` registrado por la ejecución anterior en `artifacts/noc_perf/sql_273/<motor>/x1/comparativa.json`. Aplica los índices oficiales exclusivamente allí, retira los índices experimentales propios, mide y comprueba reversibilidad e integridad. SQLite usa memoria; no admite reuso. La matriz completa incluye variantes deliberadamente lentas y puede tardar varios minutos. Los JSON completos y las bases experimentales quedan ignorados por Git; la evidencia seleccionada se conserva en `docs`.

`--solo-listado` omite las microvariantes y mide servicio completo, página e HTTP. Ejecutar los benchmarks separados de la creación de bases de prueba y de otras cargas de DDL. Las corridas finales de MariaDB se separaron de esas tareas; las matrices exploratorias se conservan como evidencia del desarrollo, no como una estimación de latencia productiva.

La instancia portátil ensayada fue MariaDB **10.6.24 winx64**, obtenida del [archivo oficial](https://archive.mariadb.org/mariadb-10.6.24/winx64-packages/mariadb-10.6.24-winx64.zip), ZIP SHA-256 `694721f01b2bd90c6fa08ea39b2dd9053f408d44afe30651d595dd423d622f26`. Se inicializó un directorio nuevo dentro de `artifacts/noc_perf/mariadb106`, se ejecutó sin instalar un servicio Windows y escuchó únicamente en `127.0.0.1:58557`. El marcador local `instancia.json` identifica puerto y directorio; las herramientas contrastan `VERSION()` y `@@datadir` antes de crear bases. El buffer pool fue 128 MiB y los límites temporales 16 MiB, sin cambiar configuración productiva. No se incluye un instalador ni credenciales en Git.

Al finalizar se detuvo únicamente esa instancia portátil; el servicio MySQL existente permanece en ejecución. Los binarios, bases sintéticas y marcador se conservan localmente, fuera del commit. Para repetir `--motor mariadb` hay que iniciar de nuevo esa instancia aislada; no reutilizar el marcador con otro servidor.

La suite completa `manage.py test incidencias` terminó con **88 pruebas correctas** en cada motor: SQLite 3.50.4 (35,216 s), MySQL 8.0.46 (23,104 s) y MariaDB 10.6.24 (74,360 s). Estos tiempos corresponden a la ejecución de las pruebas, no incluyen toda la creación/destrucción del esquema temporal.

Se agregaron seis regresiones: backfill con PK mayor y fecha menor; 450 episodios con fecha empatada; equivalencia de clasificación del Monitor; recuperación dentro de ventana de un episodio anterior; colaciones nativas con acciones legadas; y 401 incidencias repartidas en lotes sin N+1. Continúan pasando los casos existentes de permisos, bandejas técnicas, filtros, contadores, SLA, prioridad persistente, recuperación, flapping y lectura sin escrituras. Se mantuvieron los límites del Monitor con aproximadamente 500 alertas.

También se verificó `makemigrations --check --dry-run` en SQLite en memoria: sin cambios pendientes. El diagnóstico de lectura se ensayó en el esquema sintético MySQL, incluidos `SHOW INDEX`, `EXPLAIN`, 25 filas y el bloqueo de un UPDATE antes de ejecutarlo.

Medianas de tres repeticiones con el mismo esquema indexado para el código anterior y el nuevo (segundos):

| Motor | Resumen anterior → nuevo | Página anterior → nueva | HTTP autenticado anterior → nuevo |
| --- | --- | --- | --- |
| MariaDB 10.6.24 | 2,590 → **0,822** | 2,907 → **1,186** | 3,011 → **1,016** |
| MySQL 8.0.46 | 2,598 → **0,370** | 2,761 → **0,460** | 2,700 → **0,483** |
| SQLite 3.50.4 | 0,618 → **0,438** | 0,846 → **0,667** | 1,005 → **0,978** |

La página MariaDB mejora aproximadamente **59 %** al cambiar el código sobre los mismos índices. El objetivo ideal de menos de un segundo **no se alcanza todavía para su mediana de paginación**; sus muestras nuevas fueron 0,906 / 1,186 / 1,216 s. El resumen sí queda debajo del segundo. No se compara directamente este resultado local con los 7,852 s productivos, ni se promete esa latencia en Ubuntu.

En MariaDB y MySQL la tabla usa los tres índices oficiales. SQLite compara con los índices experimentales finales: la alternativa de último episodio incluye además recuperación; se declara esa diferencia y no se extrapolan sus tiempos a MariaDB. La medición HTTP utiliza el cliente de pruebas Django autenticado, renderiza la plantilla y simula el reloj; no incluye red, Nginx ni Gunicorn.

Con esta carga, resumen / página / HTTP pasaron de **4 / 5 / 10 consultas a 7 / 8 / 13**, respectivamente, en los tres motores. Una alerta ganadora fuera de la ventana puede requerir una consulta adicional por lote; no una por ticket. La cifra de siete consultas aportada de producción corresponde a su propia medición: no se sustituye por estos conteos de otro alcance.

Los planes finales de MariaDB muestran:

| Lectura | Plan anterior | Plan nuevo |
| --- | --- | --- |
| Último episodio | derivada `ROW_NUMBER`, `ALL`, estimación 43 340 alertas y `Using temporary` | `range`, `zbx_noc_ultimo_idx`, `Using index for group-by`; estimaciones 273 grupos y 1 en desempate |
| Historial | máximo condicional con estimación 10 920 entradas del índice | existencia y máximo por acción con `Using index for group-by`; estimaciones 68 y 112 |
| Flapping | `index_merge` y `sort_union` entre fechas | dos `range`, inicio y recuperación; estimaciones 739 y 565 |

Son estimaciones de `EXPLAIN`, no contadores de filas realmente examinadas. El recorrido completo de las 273 incidencias candidatas se conserva: hace falta para la prioridad global y los contadores. Lo eliminado es el recorrido masivo de sus tablas dependientes y la materialización de todas sus alertas. En MySQL también desaparecen los `ALL` de alertas de la consulta anterior; los índices cubren los agregados. No hay `DEPENDENT SUBQUERY` ni `ROW_NUMBER()` en las consultas del servicio nuevo.

Las matrices exploratorias midieron cada alternativa de índice. En MySQL, por ejemplo, el máximo condicional del historial pasó de 1,191 s sin el compuesto a 0,105 s al agregarlo; el acceso reciente separado pasó de 0,765 s a 0,062 s al incorporar el índice de recuperación. En MariaDB la matriz se detuvo antes de completar todas las variantes lentas; se conserva explícitamente como **parcial**, y la comparación final de servicio sí terminó. Las corridas exploratorias con DDL concurrente no se utilizan como comparativo principal de latencia.

El benchmark verifica igualdad completa del resumen contra `2c65c4d`, de los campos proyectados de las 25 filas, del orden, total y contadores. Compara hashes de todas las columnas de incidencias, alertas e historial antes/después. **Integridad conservada** en los tres motores; **reversión y reaplicación de 0008 correctas** en MariaDB y MySQL, sin alterar esos registros. En SQLite se probó la aplicación de la migración con la suite; no se presenta un ensayo equivalente de reversión con esta carga.

Los JSON de MariaDB y MySQL incluyen también el `SHOW INDEX` final de ambas tablas. No se presenta como sustituto del `SHOW INDEX` todavía pendiente de producción.

Archivos modificados: `incidencias/services/listado_noc.py`, `incidencias/services/monitor_zabbix.py`, `incidencias/models.py`, `incidencias/tests_listado_noc.py`, `scripts/verificar_listado_noc.py`. Archivos nuevos: `incidencias/migrations/0008_indices_lecturas_noc.py`, `scripts/benchmark_consultas_noc.py`, `scripts/diagnosticar_lecturas_noc.py`, este documento y los tres JSON de `docs/benchmarks/noc_lecturas/`. No se modificaron vistas, plantillas, estilos ni sincronización.

## Obtener evidencia de producción mediante solo lectura

El archivo `scripts/diagnosticar_lecturas_noc.py` puede copiarse individualmente a `/tmp/diagnosticar_lecturas_noc.py`, sin desplegar el resto del cambio. Ejecutarlo desde el directorio del proyecto instalado y con su virtualenv y entorno habitual del servicio:

```bash
cd /ruta/real/del/proyecto
/ruta/real/del/virtualenv/bin/python /tmp/diagnosticar_lecturas_noc.py --salida /tmp/noc-lecturas-antes.json
```

No introducir credenciales en el comando. El script usa la configuración instalada, abre `START TRANSACTION READ ONLY`, captura las consultas reales de `paginar_listado_noc(..., orden="prioridad_noc")`, ejecuta `SHOW INDEX` y `EXPLAIN` simple y termina con `ROLLBACK`. Una protección adicional impide enviar sentencias distintas de SELECT desde el servicio. No invoca vistas HTTP, API Zabbix, sincronizaciones, `ANALYZE TABLE` ni DDL. Se verificó localmente que bloquea un UPDATE simulado y conserva el registro intacto.

Consultas equivalentes para obtener índices y contexto con un cliente SQL ya configurado:

```sql
SELECT VERSION(), @@innodb_buffer_pool_size, @@tmp_table_size, @@max_heap_table_size;
SHOW INDEX FROM incidencias_alertazabbix;
SHOW INDEX FROM incidencias_historialincidencia;
```

Para los planes exactos es preferible el script: conserva los parámetros y las consultas generadas por la versión realmente instalada. Compartir el JSON técnico, sin archivos `.env`, cookies ni credenciales. El recorrido consume recursos de lectura: ejecutarlo una vez en una ventana de baja carga. No ejecutar el benchmark sintético ni los scripts de pruebas contra producción.

## Validación y promoción posterior

Esta entrega no aplica DDL ni despliega en SERVERAPLICACION o Ubuntu. La restricción actual de no cambiar esquemas de servidores reales se mantiene. El procedimiento queda dividido en preparación de lectura y una promoción posterior expresamente autorizada.

1. Registrar SHA instalado, unidad y virtualenv reales; obtener el diagnóstico anterior de solo lectura. No asumir rutas o nombres de servicio.
2. Revisar el diff contra `2c65c4d`, las tres definiciones de índices, el plan de migraciones y el respaldo habitual. `python manage.py migrate --plan` y `python manage.py sqlmigrate incidencias 0008` muestran el plan/SQL sin aplicar la migración. No ejecutar `migrate` en servidores bajo la restricción actual.
3. Repetir pruebas y benchmark en una base aislada con el motor del servidor y datos sintéticos. Las herramientas incluidas rechazan hosts remotos y usan nombres de esquemas de prueba separados; no apuntarlas al esquema real. Para MariaDB portátil se requiere además el marcador de la instancia local propia y la comprobación de su directorio de datos.
4. Una vez aprobada la aplicación de los tres índices, validar primero el mismo SHA en SERVERAPLICACION Debian, con cambio de código y esquema planificados por el responsable del despliegue. No instalar el código nuevo esperando el rendimiento medido sin sus índices. La creación de índices puede requerir recursos o bloqueos; su estrategia debe revisarse en ese servidor, sin asumir DDL instantáneo ni sin bloqueo.
5. En Debian, obtener diagnóstico posterior, comprobar las mismas bandejas/filtros/órdenes/contadores, prioridad de fallas persistentes, página 2, fechas, SLA, tickets manuales y legados, flapping y Monitor. Comparar tiempos autenticados y logs. No pulsar sincronizaciones para esta validación.
6. Solo después de aceptar Debian y autorizar la ventana/esquema, promover exactamente el SHA validado a Ubuntu con el procedimiento habitual de respaldo y reinicio. Repetir las verificaciones de lectura. Esta tarea no ejecuta esa promoción.

El cambio actual es de backend; no agrega CSS ni requiere `collectstatic` por sí mismo. Si se parte de una versión anterior al Monitor `2c65c4d`, se conservan los pasos de estáticos documentados en `MONITOR_ZABBIX.md`. No se cambian Gunicorn, Nginx ni sus timeouts.

Rollback de aplicación: volver al SHA registrado previamente y reiniciar la unidad real con el procedimiento habitual; mantener los índices aditivos. Una eventual reversión de índices requiere un plan y autorización propios. Los resultados locales no garantizan un tiempo de producción: falta contrastar sus planes, distribución de datos y carga concurrente.
