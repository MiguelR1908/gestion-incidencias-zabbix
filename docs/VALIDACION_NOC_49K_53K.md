# Validación NOC con 49 mil alertas y 53 mil historiales

10 de diciembre de 2026. Continuación de `d1db8a9`, exclusivamente en `develop`. Se conserva el Monitor de `2c65c4d` y la prioridad NOC. Sin acceso a producción, push, merge, despliegue ni cambios de configuración.

## Evidencia de producción recibida

El usuario compartió el resumen de `SHOW INDEX` de MariaDB 10.6: PK y UNIQUE de Event ID, índices separados de seguimiento/inicio/estado/trigger/host en alertas; índices separados de incidencia/acción/fecha en historial; y los índices individuales de incidencia y sus FKs. No aparecen compuestos de seguimiento/fecha ni incidencia/acción/fecha.

Las cardinalidades informadas son 264 para incidencias, 49 083 para alertas y 52 871 para historial. Son estimaciones del optimizador, no conteos exactos de filas. Django contó 273 incidencias. Se mantienen como mediciones productivas aportadas: historial 3,149 s, alertas 2,234 s, último episodio 1,994 s y total 7,852 s. No se dispone todavía de los planes exactos de esas consultas: los planes de este documento son de la instancia local.

## Ensayo aislado y reproducible

Se reutilizó únicamente el binario/instancia portátil propia de MariaDB 10.6.24, con directorio bajo `artifacts/noc_perf/mariadb106`, loopback y comprobación de versión y `@@datadir`. El generador abre un esquema nuevo `noc_sql_<12 hex>`; no usa el `DB_NAME` configurado. Aplica hasta `0007` para partir de los índices individuales, genera los datos de prueba y conserva el esquema al terminar.

Entorno local: Python **3.14.4**, Django **6.0.6** (igual a `requirements.txt`), MariaDB **10.6.24**. Se mantuvo el buffer pool de 128 MiB y límites temporales de 16 MiB del ensayo anterior. No se ajustaron para conseguir el resultado y no se infieren los valores del servidor productivo.

Carga exacta: **273 incidencias, 49 000 alertas y 53 000 historiales**. JSON/descripciones de 2048 bytes. El perfil `concentrado` asigna aproximadamente el 80 % de las selecciones históricas a un quinto de los tickets; los demás se distribuyen entre todos. Los tickets manuales no reciben FK de seguimiento y se conserva un ticket Zabbix legado con solo alerta original. Solo un tercio recibe tres episodios recientes; los restantes conservan episodios anteriores para no limitar el ensayo a tickets recién actualizados. Se incluyen PROBLEM, RESOLVED, cierres administrativos, reincidencias y notificaciones.

Esa distribución es una hipótesis de estrés determinista; no se conoce la distribución real de episodios por ticket ni el tamaño real de sus textos. Los conteos de prueba son reales dentro del esquema sintético; no se atribuyen a producción. El JSON de evidencia informa la distribución obtenida.

Comando, ejecutado sin otras pruebas ni DDL concurrentes:

```powershell
.venv\Scripts\python.exe scripts/benchmark_consultas_noc.py --motor mariadb --alertas 49000 --historiales 53000 --perfil concentrado --indices-aditivos --solo-pagina --repeticiones 3
```

El nuevo modo `--indices-aditivos` exige un esquema nuevo y rechaza `--reusar`. Solo agrega, progresivamente, los tres candidatos ya definidos en `0008`: historial, último episodio y recuperación. No entra en las ramas históricas que retiran índices experimentales o revierten migraciones. No ejecuta `DROP INDEX`, borrados de registros ni reversión de esquema. Se guarda `SHOW INDEX` en cada etapa. `ANALYZE TABLE` se utiliza únicamente sobre las dos tablas de este esquema sintético para actualizar sus estadísticas, nunca en producción.

La exploración inicial medía también resumen y HTTP, repitiendo las mismas agregaciones. Se detuvo esa corrida de lectura y se continuó sobre el mismo esquema, todavía sin compuestos, para medir solo la paginación completa. `--continuar-aditivo` exige `--indices-aditivos --solo-pagina`, el marcador previo del propio experimento, los mismos volúmenes/perfil/payload, conteos exactos y ausencia de los tres índices candidatos; no aplica migraciones ni retira índices. El comando anterior reproduce el ensayo completo desde cero. Agregar `--continuar-aditivo` permite continuar únicamente ese estado inicial registrado y evita repetir la preparación de datos.

La comparación cruza dos implementaciones en cada etapa: código exacto de `2c65c4d` (ROW_NUMBER, agregado condicional, OR entre fechas) y la reescritura de `d1db8a9` (máximos fecha/PK, agregado por acción y existencia, rangos de fechas separados). Así se separa la mejora del SQL de la mejora del índice. No se introducen tablas resumen ni cachés persistentes.

Se fija el mismo reloj para ambos servicios. Se comprueba la igualdad del resumen completo en cada etapa, del orden y campos de las 25 filas proyectadas, total y contadores. Se guardan tres muestras completas y tiempos de cada SQL por muestra, además de `EXPLAIN` simple con parámetros. Un hash de todas las columnas de incidencias, alertas e historial compara el estado anterior y posterior al ensayo. La referencia de página se obtiene una sola vez: los registros y el reloj permanecen iguales entre etapas. Se mide servicio y materialización de página; esta corrida no incluye render HTTP, Zabbix remoto, Gunicorn, Nginx ni red.

## Resultados

Evidencia completa seleccionada: [mariadb_49k_53k_concentrado.json](benchmarks/noc_lecturas/mariadb_49k_53k_concentrado.json). Medianas de tres repeticiones de `paginar_listado_noc(..., orden="prioridad_noc")`, incluyendo la materialización de sus 25 modelos:

| Índices acumulados | Código `2c65c4d` | Reescritura `d1db8a9` |
| --- | ---: | ---: |
| Individuales del esquema inicial | 36,212 s | 23,279 s |
| + `(incidencia_id, accion, fecha_evento)` | 11,089 s | 5,911 s |
| + `(incidencia_seguimiento_id, fecha_evento, id)` | 4,878 s | 1,731 s |
| + `(incidencia_seguimiento_id, fecha_recuperacion, id)` | 3,433 s | **0,315 s** |

Las muestras de la configuración final optimizada fueron **0,434 / 0,315 / 0,299 s**. Con los mismos tres índices, cambiar el código anterior por la reescritura mejora aproximadamente el 91 %. El cambio combinado de SQL e índices mejora aproximadamente el 99 % respecto de la referencia inicial de este ensayo. Cada índice produjo una reducción de mediana en la secuencia medida; no se justifica agregar un cuarto índice ni crear cachés/tablas resumen.

La reescritura sola no alcanza el objetivo: requiere sus índices. En la comparación local final sí se cumple menos de un segundo para esta distribución. No se aplica ese porcentaje a los 7,852 s productivos ni se promete la misma latencia en Ubuntu. Tampoco se presenta 0,315 s como una mejora adicional de código frente a 1,186 s del ensayo anterior: el código de aplicación es el mismo y cambiaron el volumen/distribución y las condiciones de caché. Hay variación entre muestras; la evidencia conserva todas.

Los conteos exactos confirmados fueron 12 250 alertas PROBLEM y 36 750 RESOLVED; 17 996 sin seguimiento, 233 tickets con seguimiento. Historial: 37 100 notificaciones y 5300 registros de cada tipo CREACION, REINCIDENCIA_ALERTA y SEGUIMIENTO. Se mantuvo la alerta original de un ticket sin FK de seguimiento. La ausencia de seguimiento no implica por sí sola ausencia de incidencia: puede existir la relación original.

### EXPLAIN y coste de las lecturas

Las siguientes cifras SQL son medianas de `execute` por posición de consulta, no tiempos de fila examinada ni la suma exacta de la mediana total:

| Lectura | Referencia con índices individuales | Reescritura con los tres compuestos |
| --- | --- | --- |
| Último episodio | `ROW_NUMBER`, derivada `ALL`, estimación 40 840 alertas y `Using temporary`; 4,126 s | máximo de fecha `range`, `zbx_noc_ultimo_idx`, `Using index for group-by`; 0,005 s. Desempate por PK: `range`, índice cubierto, estimación 233; 0,066 s |
| Historial | rango por FK individual, estimación 23 478 entradas, sin cobertura de acción/fecha; 26,161 s | existencia y máximo por acción: `range`, `hist_noc_accion_fecha_idx`, `Using index for group-by`; 0,008 + 0,025 s |
| Flapping reciente | `ALL`, estimación 40 840 alertas con OR de fechas; 5,612 s | inicio por índice de fecha existente y recuperación por `zbx_noc_recuperacion_idx`; `range`, estimaciones 273 y 370; 0,006 + 0,009 s |

El plan exacto se guarda por consulta y etapa. Las estimaciones no son conteos reales de filas examinadas; no se ejecutó `EXPLAIN ANALYZE`. La tabla de incidencias conserva un recorrido de 273 candidatos y JOIN por PK a SLA/alerta original; es necesario para la prioridad global y los contadores y no constituye el coste dominante. La hidratación de 25 modelos mantiene un pequeño `Using temporary/filesort` con el JOIN de nodo, con mediana de 0,020 s en el caso final; no se agregan índices para perseguir ese detalle menor.

En este conjunto, la referencia hace **5 consultas** y la reescritura **9**, constantes en las cuatro etapas. Los últimos episodios antiguos que no aparecen en la ventana se hidratan en una única consulta por sus 155 PK, sin un acceso por ticket. La mejora proviene del trabajo evitado dentro de SQL; no de reducir el conteo de consultas.

### Conservación de datos y de índices

Pasaron las comprobaciones de igualdad del resumen completo, orden/campos de página, total y contadores en cada etapa. La huella de todas las columnas de las tres tablas fue igual antes y después. No se cambió ningún registro de esas tablas durante la medición y no se accedió a datos reales.

Se emitieron únicamente las adiciones de los tres índices candidatos, sin `DROP INDEX` ni reversión de migraciones en esta corrida. **El SHOW INDEX sí detectó una sustitución automática de índices implícitos de FK por InnoDB en la base sintética**: desaparecieron los simples `incidencias_historia_incidencia_id_529271d5_fk_incidenci` y `incidencias_alertaza_incidencia_seguimien_e5ebbcd1_fk_incidenci` al crearse los compuestos con el mismo prefijo. Las FKs conservan soporte en los índices compuestos; ningún otro índice inicial desapareció.

Esto no se oculta bajo la expresión “solo agregar”: el motor puede retirar índices implícitos redundantes aunque el cliente no emita DROP. Si una futura promoción debe conservar cada índice físico y su nombre, también los implícitos, necesita revisión específica del responsable de la base antes de ejecutar DDL. Esta tarea no autoriza ni ejecuta esa operación en producción. No se prescribe borrar ningún índice productivo.

### Pruebas y herramientas

El diagnóstico ampliado se verificó en las bases sintéticas MySQL y MariaDB: SHOW INDEX de tres tablas, conteos exactos, EXPLAIN y 25 filas. Un UPDATE simulado fue bloqueado antes de enviarse y el registro conservó su título original.

Pruebas Django repetidas después de terminar los benchmarks: SQLite **88 correctas** (33,870 s), MySQL **88 correctas** (15,417 s) y MariaDB **88 correctas** (36,661 s). Las pruebas se ejecutan solo en memoria/esquemas temporales independientes; sus tiempos no incluyen toda la preparación y destrucción de la base. Se conservan sin cambios las pruebas de Monitor con 500 alertas, prioridad NOC, SLA, permisos, bandejas técnicas, flapping, relaciones antiguas, filtros, contadores, integridad y lotes sin N+1.

`makemigrations --check --dry-run` sobre SQLite en memoria: sin cambios pendientes. Verificación de sintaxis de ambas herramientas correcta. El modo aditivo rechaza `--reusar` antes de conectarse; la continuación verifica que no existan ya los índices candidatos antes de medir o agregar nada.

## Capturar las consultas y planes exactos de producción

Copiar **solo** `scripts/diagnosticar_lecturas_noc.py` a `/tmp/diagnosticar_lecturas_noc.py`, sin desplegar la aplicación nueva. Desde la raíz de la versión instalada, con el virtualenv y entorno habituales del servicio:

```bash
cd /ruta/real/del/proyecto
/ruta/real/del/virtualenv/bin/python /tmp/diagnosticar_lecturas_noc.py --salida /tmp/noc-explain-antes.json
```

El script usa `START TRANSACTION READ ONLY`, ejecuta una vez `paginar_listado_noc(..., orden="prioridad_noc")`, captura sus SELECT y parámetros reales, obtiene `EXPLAIN` simple y `SHOW INDEX` de las tres tablas y termina con `ROLLBACK`. Un interceptor bloquea cualquier sentencia que no sea SELECT desde el servicio. No llama vistas HTTP, API Zabbix ni sincronizaciones. No ejecuta `EXPLAIN ANALYZE`, `ANALYZE TABLE`, DDL ni migraciones. Lee usando exclusivamente la conexión protegida.

Para distinguir cardinalidad y conteos exactos, puede añadirse `--contar`; esto ejecuta además un `SELECT COUNT(*)` por tabla dentro de la misma transacción de lectura. Es opcional y sus tiempos no se mezclan con los del listado:

```bash
/ruta/real/del/virtualenv/bin/python /tmp/diagnosticar_lecturas_noc.py --contar --salida /tmp/noc-explain-conteos.json
```

Elegir una de las dos variantes y ejecutarla una vez en baja carga. No hace falta cambiar credenciales ni configuración. El JSON técnico permite contrastar el plan instalado; no compartir archivos `.env` ni credenciales. Los parámetros incluyen IDs/filtros y deben tratarse como información técnica interna.

Registrar junto al JSON el SHA instalado (`git rev-parse HEAD`, si el despliegue conserva Git) y la versión de Django (`python -m django --version`). La captura corresponde al servicio sin filtros sobre todas las incidencias, con orden `prioridad_noc`; no simula una bandeja técnica filtrada ni una petición autenticada específica.

Equivalente para obtener solo índices y volumen exacto con un cliente ya configurado:

```sql
START TRANSACTION READ ONLY;
SELECT VERSION();
SHOW INDEX FROM incidencias_incidencia;
SHOW INDEX FROM incidencias_alertazabbix;
SHOW INDEX FROM incidencias_historialincidencia;
SELECT COUNT(*) FROM incidencias_incidencia;
SELECT COUNT(*) FROM incidencias_alertazabbix;
SELECT COUNT(*) FROM incidencias_historialincidencia;
ROLLBACK;
```

## Alcance del cambio y pendientes

Se amplía el generador de benchmarks con volúmenes/perfiles, un modo aditivo y tiempos SQL por muestra; el diagnóstico incorpora índices de incidencias y conteos exactos opcionales. No se cambian los servicios de aplicación, modelos, vistas, plantillas, sincronización ni reglas de prioridad/estado. No se agrega otra migración: los tres índices candidatos ya pertenecen a `0008`.

La aplicación de índices en SERVERAPLICACION o producción queda fuera de esta tarea. Para una validación posterior se mantiene el procedimiento de `OPTIMIZACION_NOC_MARIADB.md`, respetando la restricción de no aplicar DDL en servidores reales. Falta contrastar los EXPLAIN exactos productivos y validar allí la latencia con su distribución y carga reales.

Al finalizar se detuvo solo la instancia portátil propia, dejando sus bases, archivos e índices sintéticos disponibles en el directorio local ignorado por Git. No se detuvo el servicio MySQL existente. Archivos modificados en esta continuación: `scripts/benchmark_consultas_noc.py`, `scripts/diagnosticar_lecturas_noc.py`, `docs/OPTIMIZACION_NOC_MARIADB.md`; archivos nuevos: este informe y `docs/benchmarks/noc_lecturas/mariadb_49k_53k_concentrado.json`.
