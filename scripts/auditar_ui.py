"""Auditoría reproducible aislada: HTML y capturas de datos sintéticos.

Uso: python scripts/auditar_ui.py antes [--capturas]
     python scripts/auditar_ui.py despues [--capturas]
"""
import argparse
import html
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
parser = argparse.ArgumentParser()
parser.add_argument("fase", choices=["antes", "despues"])
parser.add_argument("--capturas", action="store_true")
parser.add_argument("--solo", nargs="*")
parser.add_argument("--existentes", action="store_true", help="Usar HTML ya generado sin volver a renderizar vistas")
parser.add_argument("--pruebas-completas", action="store_true")
parser.add_argument("--movil", action="store_true", help="Añadir comprobación a 390x844")
args = parser.parse_args()
destino = ROOT / "artifacts/ui_audit" / args.fase
os.environ["FIBER_UI_AUDIT_DIR"] = str(destino / "html")
os.environ["FIBER_UI_BASELINE"] = "1" if args.fase == "antes" else "0"
os.environ["DJANGO_SETTINGS_MODULE"] = "gestion_incidencias.settings"
os.environ["DEBUG"] = "False"
from django.conf import settings
settings.DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
from django.core.management import call_command
import django
django.setup()
if not args.existentes:
    call_command("test", "incidencias" if args.pruebas_completas else "incidencias.tests_ui", interactive=False)
if not args.capturas:
    sys.exit(0)
navegador = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
if not navegador.exists():
    navegador = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
if not navegador.exists():
    raise RuntimeError("No se encontró un navegador local compatible")
seleccion = args.solo or [archivo.stem for archivo in sorted((destino / "html").glob("*.html"))]
metricas_path = destino / "metricas.json"
metricas = json.loads(metricas_path.read_text(encoding="utf-8")) if metricas_path.exists() else []
script = '<script data-ui-metrics>' + (ROOT / 'scripts/ui_metrics.js').read_text(encoding='utf-8') + '</script>'
for nombre in seleccion:
    archivo = destino / "html" / f"{nombre}.html"
    if not archivo.exists():
        continue
    contenido = archivo.read_text(encoding="utf-8")
    if args.fase == "antes" and (destino / "styles_original.css").exists():
        contenido = contenido.replace((ROOT / "incidencias/static/incidencias/css/styles.css").as_uri(), (destino / "styles_original.css").as_uri())
    contenido = re.sub(r"<script>document.addEventListener\('DOMContentLoaded',\(\)=>\{setTimeout.*?</script>", "", contenido, flags=re.DOTALL)
    contenido = re.sub(r"<script data-ui-metrics>.*?</script>", "", contenido, flags=re.DOTALL)
    contenido = contenido.replace("</body>", script + "</body>")
    archivo.write_text(contenido, encoding="utf-8")
    resoluciones = [(1366, 768), (1440, 900), (1920, 1080)] + ([(390, 844)] if args.movil else [])
    for ancho, alto in resoluciones:
        captura = destino / f"{nombre}_{ancho}x{alto}.png"
        comando = [str(navegador), "--headless=new", "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--disable-extensions", "--disable-sync", "--allow-file-access-from-files", f"--user-data-dir={ROOT / ('artifacts/ui_audit/browser-profile-' + args.fase)}", f"--window-size={ancho},{alto}", "--force-device-scale-factor=1", "--virtual-time-budget=1200", f"--screenshot={captura}", "--dump-dom", archivo.as_uri()]
        try:
            for intento in range(2):
                resultado = subprocess.run(comando, capture_output=True, timeout=30, encoding="utf-8", errors="replace")
                match = re.search(r'<script id="metricas-ui" type="application/json">(.*?)</script>', resultado.stdout, re.DOTALL)
                if match:
                    break
            datos = json.loads(html.unescape(match[1])) if match else {"error": "No se obtuvieron métricas"}
            datos.update(pantalla=nombre, resolucion=f"{ancho}x{alto}", captura=captura.exists())
            metricas = [item for item in metricas if (item['pantalla'],item['resolucion']) != (nombre,datos['resolucion'])]
            metricas.append(datos)
            (destino / "metricas.json").write_text(json.dumps(metricas, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"{nombre} {ancho}x{alto}: captura={captura.exists()} desborde={datos.get('anchoDocumento',0)>datos.get('ancho',ancho)} textos<12={datos.get('textosPequenos','?')}", flush=True)
        except subprocess.TimeoutExpired:
            print(f"Tiempo agotado: {nombre} {ancho}x{alto}", flush=True)
