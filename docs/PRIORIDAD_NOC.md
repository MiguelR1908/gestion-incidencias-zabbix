# Orden operativo de incidencias NOC

Trabajo local del 9 de diciembre de 2026 en `develop`, sobre `ee847d3`. No se desplegó ni se modificaron datos reales, credenciales, sincronización o reglas de asignación/cierre. No hay cambios de modelos ni migraciones.

## Orden predeterminado

`prioridad_noc` es el valor inicial del servicio y de la vista, y también la alternativa cuando el parámetro `ordenar` es inválido. El selector conserva última actividad ascendente/descendente y duración ascendente/descendente. Los enlaces de paginación conservan el orden seleccionado.

El criterio se aplica por niveles; se pasa al siguiente cuando hay empate:

1. Grupo operativo: trabajo abierto (PROBLEM y reportes manuales/sin monitoreo pendientes), recuperadas pendientes de cierre, cerradas y canceladas. Una manual `RESUELTA` sin evento se ordena con las pendientes de validación; una NOC `RESUELTA` con PROBLEM conserva la visibilidad de la falla activa. Ninguno de estos grupos modifica estados guardados.
2. Severidad: crítica, alta, media, baja e informativa.
3. Prioridad del ticket: urgente, alta, media y baja.
4. SLA pendiente: vencido, en riesgo y resto. Una incidencia sin SLA no se considera vencida ni se penaliza frente a otra en plazo.
5. Mayor duración del **episodio actual**. En manuales sin evento se usa la antigüedad desde detección únicamente para ordenar, manteniendo duración Zabbix desconocida en la pantalla.
6. Necesidad de asignación: sin técnico antes que asignadas a igualdad de los criterios anteriores.
7. Fecha de detección más antigua y PK ascendente como desempates estables.

Ni `ultima_actividad`, ni la reincidencia histórica, ni el nuevo indicador de flapping reciente forman parte de esa clave. Una falla persistente conserva su lugar frente a un episodio reciente de igual severidad, prioridad y nivel SLA, aunque este último reciba numerosos registros. Un SLA más urgente o una prioridad superior sí pueden justificar un cambio de posición. Los cuatro ordenamientos explícitos anteriores mantienen sus reglas y desempates por PK descendente.

El filtro rápido «Recuperadas pendientes de cierre» mantiene su definición previa: Zabbix RESOLVED y estado NOC distinto de cerrada/cancelada. Las manuales siguen disponibles en el listado y sus filtros habituales; no se les asigna artificialmente PROBLEM ni RESOLVED. El ámbito del rol, la bandeja del técnico, los filtros comunes y los contadores se aplican como antes de este cambio. El filtro «Reincidentes» sigue reflejando el antecedente registrado en la bitácora.

## SLA utilizado para priorizar

Se evalúan exclusivamente etapas pendientes y se toma la mayor urgencia entre:

| Etapa | Pendiente si | Base del plazo |
| --- | --- | --- |
| Asignación | No hay técnico actual | Fecha de registro + máximo de asignación |
| Inicio de atención | Hay técnico y falta inicio de atención | Fecha de asignación + máximo de inicio |
| Resolución NOC | Falta fecha de resolución administrativa | Fecha de detección + máximo de resolución |

Se usan los plazos del SLA ya vinculado al ticket, con los mismos puntos de inicio de `Incidencia.evaluar_sla()`. No se busca un SLA por fila ni se ejecuta `evaluar_sla()` o `save()`. Tampoco se recalculan ni escriben los campos históricos `cumple_sla_*`. Los plazos completados no elevan la urgencia; las fechas faltantes no se inventan. Cerradas y canceladas no tienen etapas pendientes para esta clasificación.

Vencido significa tiempo transcurrido mayor que el plazo; «en riesgo» comienza al 80 % por defecto. RESOLVED no rellena `fecha_resolucion` y una reincidencia no reinicia el SLA administrativo desde otra fecha. El cálculo produce el metadato de lectura `noc_sla_estado`.

## Flapping reciente y reincidencia histórica

Se incorpora un indicador separado, visible junto al estado Zabbix, obtenido de las fechas originales de los episodios asociados. No depende de comentarios, número de sincronizaciones ni existencia de una bitácora migrada.

La ventana predeterminada es de 30 minutos. Se forma una secuencia temporal de entradas PROBLEM y recuperaciones RESOLVED y se agrupan los estados consecutivos iguales. El primer marcador dentro de la ventana cuenta como un evento de estado observado; el indicador exige por defecto **cuatro marcadores alternantes y al menos dos episodios distintos**. Por ejemplo, PROBLEM → RESOLVED → PROBLEM → RESOLVED. Si se configura el mínimo en tres, RESOLVED → PROBLEM → RESOLVED también puede cumplir, aun si el primer PROBLEM ocurrió antes de la ventana.

La alerta original se combina con las vinculadas mediante PK, evitando contarla dos veces, y se admite la relación antigua sin `incidencia_seguimiento`. Las fechas futuras y recuperaciones anteriores al inicio se excluyen de este indicador; no se corrigen ni sobrescriben. A igualdad exacta de marca temporal se utiliza PK de episodio y orden PROBLEM/RESOLVED dentro del episodio; con precisión temporal insuficiente no puede reconstruirse un orden subsegundo que Zabbix no haya entregado.

La interfaz muestra «Flapping reciente» cuando se cumple la ventana. En otro caso, si existe el antecedente histórico, muestra «Reincidencia histórica». El badge principal PROBLEM/RESOLVED permanece visible. La etiqueta histórica significa que hay un antecedente en bitácora, no que todas las reincidencias sean antiguas. Ninguno de los indicadores aumenta la prioridad.

Configuración opcional por entorno, con valores predeterminados en `settings.py`:

| Variable | Predeterminado | Restricción |
| --- | ---: | --- |
| `NOC_FLAPPING_VENTANA_MINUTOS` | 30 | Entero >= 0; **0** deshabilita indicador y consulta adicional |
| `NOC_FLAPPING_MIN_CAMBIOS` | 4 | Entero >= 3 |
| `NOC_SLA_RIESGO_PORCENTAJE` | 80 | Entero entre 1 y 100 |

No se modificó ningún archivo de entorno real. Deshabilitar el indicador reciente conserva el nuevo orden, el estado Zabbix y el antecedente histórico.

## Rendimiento y aislamiento

Se conserva la estructura de `ee847d3`: alerta original por JOIN PK, último episodio con ventana SQL, historial agrupado, resumen común para contadores/filtros y carga completa de solo 25 filas. Se añade el SLA mediante JOIN PK en la consulta de metadatos, sin N+1.

Para reconstruir flapping reciente se agrega **una consulta por lote de hasta 400 incidencias**. La consulta limita primero los IDs de seguimiento y luego las fechas recientes; no contiene referencias correlacionadas a una fila exterior. Su `OR` entre fechas pertenece a un único conjunto ya limitado por FK, no al patrón dependiente de dos relaciones corregido en el 502.

Con el indicador habilitado, hay cuatro consultas de resumen y una para hidratar la página en un lote. La petición completa tiene normalmente diez consultas, incluyendo sesión, usuario, notificaciones y nodos; `ee847d3` tenía nueve. Al deshabilitarlo se omite la consulta reciente. Los contadores no vuelven a calcular el resumen.

La memoria para este indicador depende también de los episodios dentro de la ventana. No se cargan JSON, descripciones de alertas ni bitácoras completas. Una ventana excesiva o una ráfaga masiva requieren medir nuevamente; el coste no es constante respecto del número de episodios recientes.

Las mediciones comparan código de servicio y vista de `ee847d3` contra el cambio local, con el cliente Django autenticado y renderizado completo, `DEBUG=False`, misma máquina y fixture equivalente por motor. Incluyen 267 incidencias, 52 000 alertas, 26 000 historiales, SLA vinculados y 534 episodios recientes con mezcla de PROBLEM y RESOLVED. Cada fase crea su propia base sintética. Los planes de negocio se guardan sin consultas de autenticación; las mediciones sí incluyen estas últimas.

| Motor y carga | `ee847d3` | Prioridad NOC + indicador reciente | Consultas |
| --- | ---: | ---: | --- |
| MySQL 8.0.46; 267 / 52 000 / 26 000 | 0,397 s | 0,520 s | 9 → 10 |
| SQLite 3.50.4; 267 / 52 000 / 26 000 | 0,165 s | 0,221 s | 9 → 10 |
| MySQL; 801 / 156 000 / 78 000 | No repetido con esta fixture | 1,615 s (una muestra) | 16; tres lotes |

Las cifras normales son medianas de tres solicitudes, no tiempos de producción. El primer acceso también está incluido: MySQL nuevo 0,608 / 0,520 / 0,517 s. La carga triple tiene una muestra por variante y 1 602 episodios recientes; sus 16 consultas crecen por lotes, no por fila de la página. El indicador tiene un coste medido; no se afirma una mejora de velocidad frente a `ee847d3`. Las nueve variantes medidas en cada ejecución terminaron en HTTP 200 y las huellas SHA-256 de incidencias, alertas e historiales permanecieron iguales después de las peticiones. Ningún índice o timeout productivo se cambia.

Los archivos en [benchmarks/prioridad_noc](benchmarks/prioridad_noc) contienen muestras, consultas y EXPLAIN. Los planes nuevos no tienen subconsultas dependientes; las consultas de ventana y los agrupamientos pueden seguir usando materialización/ordenación. Los resultados del 502 anterior, conservados en `CORRECCION_502_NOC.md`, pertenecen a otra distribución de datos y no se mezclan con esta comparación.

## Pruebas y reproducción

Resultado final: **69 pruebas aprobadas en SQLite y 69 en MySQL**, con `System check` sin problemas. `makemigrations incidencias --check --dry-run` sobre SQLite en memoria informó `No changes detected`. Se añadieron 11 pruebas a las 58 anteriores. MySQL 8.0.46 fue el motor de la familia MySQL/MariaDB disponible para esta validación; no se ejecutó MariaDB ni el entorno Gunicorn/Nginx del servidor.

La suite existente se conserva y se amplía con prioridad frente a actividad frecuente de menor prioridad, persistencia de igual gravedad frente a flapping real, manuales críticas, grupos operativos, SLA de asignación/inicio/resolución, configuración de riesgo, asignación y empates estables. Se prueban ventanas de flapping, umbrales, duplicados, datos antiguos sin FK, fechas fuera de rango, lectura sin escrituras, consulta por lote, permisos y bandejas activa/histórica con asignaciones duplicadas.

Dos expectativas anteriores se adaptan deliberadamente: el badge histórico deja de llamarse flapping y la prueba de paginación conserva explícitamente `actividad_desc` entre sus dos solicitudes. Las pruebas anteriores de PROBLEM/RESOLVED, flapping y sincronización idempotente no se eliminan.

Desde la raíz del proyecto, en Windows:

```powershell
.\.venv\Scripts\python.exe scripts/verificar_listado_noc.py --motor sqlite
.\.venv\Scripts\python.exe scripts/verificar_listado_noc.py --motor mysql
.\.venv\Scripts\python.exe scripts/benchmark_listado_noc.py --fase antes --commit-base ee847d3 --serie prioridad_noc --motor mysql --repeticiones 3
.\.venv\Scripts\python.exe scripts/benchmark_listado_noc.py --fase despues --commit-base ee847d3 --serie prioridad_noc --motor mysql --repeticiones 3
.\.venv\Scripts\python.exe scripts/benchmark_listado_noc.py --fase despues --commit-base ee847d3 --serie prioridad_noc --motor mysql --multiplicador 3 --repeticiones 1
```

Repetir los dos benchmarks normales con `--motor sqlite` para comparar en memoria. No ejecutar benchmarks ni pruebas MySQL sobre servidores productivos. Los scripts rechazan hosts MySQL remotos y sustituyen la base antes de inicializar Django; únicamente usan bases locales temporales de nombre aleatorio. El benchmark conserva su base sintética para inspección, y la suite elimina solo su propia base de pruebas. Se necesita el commit `ee847d3` disponible para reconstruir el baseline. No se agregaron dependencias.

## Archivos y validación operativa

| Archivo | Cambio |
| --- | --- |
| `incidencias/services/listado_noc.py` | Clave de prioridad, SLA pendiente y flapping reciente por lotes |
| `incidencias/views.py` | Orden inicial y fallback `prioridad_noc` |
| `gestion_incidencias/settings.py` | Tres ajustes opcionales de indicadores con validación |
| `incidencias/templates/incidencias/incidencias/lista.html` | Selector con el orden nuevo y explicación de criterios |
| `incidencias/templates/incidencias/incidencias/estado_zabbix.html` | Distinción de flapping reciente y antecedente histórico |
| `incidencias/tests.py`, `incidencias/tests_listado_noc.py` | Regresiones existentes adaptadas y nuevas comprobaciones |
| `scripts/benchmark_listado_noc.py` | Baseline configurable y serie aislada con SLA/episodios recientes |
| `docs/PRIORIDAD_NOC.md`, `docs/benchmarks/prioridad_noc/*` | Decisiones, mediciones y planes |

La validación de aceptación en Debian y luego Ubuntu sigue siendo manual; no se realizó push, merge ni despliegue. Usar el procedimiento de `CORRECCION_502_NOC.md` con el SHA que se quiera validar. No ejecutar migraciones por este cambio. Comprobar en sesión autenticada el orden inicial, los cuatro órdenes alternativos, bandejas/filtros, una manual crítica y un PROBLEM persistente junto a un ticket con flapping reciente. No pulsar sincronización ni registrar acciones para una inspección visual.
