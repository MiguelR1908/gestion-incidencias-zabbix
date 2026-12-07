# Auditoría UI/UX de Fiber Z Telecom NOC

Fecha de trabajo: 7 de diciembre de 2026. Cambios de presentación realizados en el proyecto local.

## Alcance y método

Se revisaron las rutas Django, las vistas que las renderizan, las plantillas completas y parciales y las tres capas CSS. La cobertura automatizada compila todas las plantillas y renderiza las pantallas con una base SQLite temporal. Se simulan las respuestas de Zabbix y se bloquean las llamadas HTTP reales durante esas pruebas. Las vistas de hosts y alertas generan logs al consultarse: por ese motivo no se recorrieron sobre la base de producción.

Las capturas se obtienen con Chrome headless local, sin instalar dependencias. Se utilizan ventanas de 1366×768, 1440×900 y 1920×1080, escala de dispositivo 1 y zoom predeterminado. Las métricas guardan también el viewport efectivo, que puede ser menor que la ventana. Las capturas completas se guardan localmente en `artifacts/ui_audit/`; se excluyen de Git para evitar incorporar perfiles y archivos generados.

Se incluyen vistas focalizadas de bitácora, reasignación y cierre. En esos HTML sintéticos se ocultan únicamente las secciones anteriores para capturar el componente sin desplazamiento; no se modifica la aplicación. La petición móvil de 390×844 tiene un viewport efectivo de 500 px en este Chrome para Windows; se registra el valor real y no se considera validación de un dispositivo físico de 390 px.

## Pantallas revisadas

| Área | Pantallas y componentes |
| --- | --- |
| Acceso | Login, acceso denegado y página no encontrada |
| Operación | Dashboard, incidencias, detalle continuo, panel lateral, bitácora, registro manual, asignación, formulario dinámico de seguimiento, diagnóstico, solución, reasignación y cierre |
| Avisos | Notificaciones y filtros de lectura |
| Infraestructura | Inventario, ubicaciones, nodos y componentes; listados, altas y edición |
| SLA | Listado y edición de configuraciones; tiempos y controles de activación |
| Reportes | Consulta general, reporte individual, vista imprimible, nodos/componentes, SLA/tiempos y técnicos |
| Integración | Configuración Zabbix, alta/edición, hosts, problemas activos y alertas almacenadas |
| Administración | Usuarios, creación/edición, administrador Django y formulario administrativo de incidencia con sus inlines |

La ruta antigua de resolver y el listado de asignaciones se incluyen aunque no formen parte del recorrido principal actual. Los demás modelos del administrador reutilizan las plantillas estándar: se revisó su registro en `admin.py` y se verificaron visualmente el índice y el formulario de incidencia como muestra de sus componentes compartidos.

## Correcciones realizadas

- Paleta azul corporativa centralizada en `ui_theme.css`, con variables para superficies, texto, bordes, acciones y estados semánticos.
- Tipografía compartida: texto de 14 px, etiquetas de 13–14 px y secundarios de al menos 12 px. Se sustituyeron 119 tamaños históricos de 9–11 px por una variable común.
- Encabezados flexibles, menús, filtros, botones, mensajes, formularios y tarjetas uniformes. Se retiraron estilos de pestañas sin uso y se conectó la paleta del detalle/listado a las variables compartidas.
- Corrección del texto oscuro forzado en los botones primarios y de los logos recortados por `object-fit: cover`.
- Corrección de fecha/hora pegadas en los indicadores del detalle. Se mantienen las duraciones destacadas y la diferencia entre el evento Zabbix y su procesamiento.
- Corrección de un checkbox oculto del formulario SLA que causaba desbordamiento horizontal. Se mantiene accesible por teclado.
- Tablas sin anchos mínimos fijos innecesarios. Para tablas con más de ocho columnas se ofrece un selector de columnas; los datos permanecen disponibles en el DOM y pueden mostrarse todos. En móviles se utilizan etiquetas por campo y presentación en tarjetas.
- Menú lateral de 250 px, contraíble a 64 px. Se inicia contraído en móviles cuando no existe una preferencia previa; se conserva la elección del usuario.
- Plantilla faltante `alertas/lista.html`: se implementó sobre el contexto y los filtros que ya proporcionaba la vista.
- Reportes individual y general: se corrigieron las plantillas que mostraban información de otra vista o fallaban por esperar una incidencia individual. Se conservan los datos y filtros suministrados por las vistas existentes. La impresión muestra todas las columnas y utiliza fondo blanco.
- El administrador usa la identidad corporativa mediante una plantilla del proyecto y sus variables de tema, conservando formularios y permisos oficiales.

## Archivos de esta auditoría

- `incidencias/static/incidencias/css/ui_theme.css`: fuente compartida de variables y componentes.
- `incidencias/static/incidencias/css/ui_admin.css`: adaptación del administrador.
- `incidencias/static/incidencias/css/styles.css`: tamaños mínimos y eliminación del color primario forzado.
- `incidencias/static/incidencias/css/noc_compacto.css`: conexión a variables y limpieza de reglas en desuso.
- `incidencias/static/incidencias/js/ui_components.js`: tablas progresivas y selector accesible de columnas.
- `incidencias/templates/incidencias/base.html`, `login.html`, `403.html`, `404.html`: carga del tema común y navegación.
- `incidencias/templates/incidencias/alertas/lista.html`: pantalla faltante.
- `incidencias/templates/incidencias/reportes/reporte_incidencia.html` y `reporte_incidencias_pdf.html`: reportes corregidos.
- `templates/admin/base_site.html` y `gestion_incidencias/settings.py`: personalización de presentación del administrador.
- `incidencias/templates/incidencias/sla/configuracion_lista.html`: número correcto de columnas en el estado vacío.
- `incidencias/tests_ui.py`, `scripts/auditar_ui.py`, `scripts/ui_metrics.js`, `scripts/resumir_auditoria_ui.py`: cobertura, capturas y comparación reproducibles.
- `.gitignore`: exclusión de archivos generados por la auditoría.

## Validación reproducible

Desde el entorno virtual del proyecto:

```powershell
.\.venv\Scripts\python.exe scripts/auditar_ui.py despues --pruebas-completas
.\.venv\Scripts\python.exe scripts/auditar_ui.py despues --capturas
.\.venv\Scripts\python.exe scripts/resumir_auditoria_ui.py
```

La suite completa aprobó 47 pruebas, incluidas las de formularios, permisos, filtros, reasignación, PROBLEM, RESOLVED y flapping. Las dos pruebas de UI recorren múltiples rutas mediante subcasos y compilan las plantillas. El visor `artifacts/ui_audit/index.html` permite comparar las imágenes y consultar los resultados de las mediciones. `resumen.json` y `metricas.json` contienen los resultados precisos por resolución.

Resultado local: 43 plantillas compiladas y 44 pantallas/estados visuales capturados. Se guardaron 114 capturas anteriores y 140 posteriores: 132 en las tres resoluciones de escritorio y ocho comprobaciones adicionales de ancho reducido. Las mediciones finales no detectan desbordamiento horizontal del documento ni textos visibles menores de 12 px. Se comprobó el selector de columnas y que las acciones de las tablas permanecen visibles. Estos resultados corresponden a las fixtures utilizadas, no garantizan por sí solos el ajuste de cualquier dato o volumen futuro.

## Límites y pendientes

- La revisión se realiza con datos sintéticos y respuestas simuladas de Zabbix. Queda la validación de aceptación en el servidor con volúmenes, nombres y permisos reales, sin ejecutar acciones de sincronización durante la inspección visual.
- No se modificaron registros reales ni se ejecutaron migraciones en esta auditoría. No se cambiaron servicios, modelos, formularios ni reglas de negocio.
- Se conserva el layout histórico que utilizan los módulos. `ui_theme.css` es la autoridad visual común; los estilos nuevos deben añadirse allí para evitar volver a introducir paletas o componentes incompatibles.
- Las mediciones de desbordamiento y tamaños de fuente complementan la inspección de capturas; no equivalen a una certificación completa de accesibilidad ni prueban por sí solas todos los widgets administrativos.
