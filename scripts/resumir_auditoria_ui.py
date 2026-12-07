"""Genera un visor antes/después y un resumen de las mediciones del navegador."""
import html
import json
from pathlib import Path

root = Path(__file__).resolve().parent.parent / "artifacts/ui_audit"
datos = {}
for fase in ("antes", "despues"):
    archivo = root / fase / "metricas.json"
    datos[fase] = json.loads(archivo.read_text(encoding="utf-8")) if archivo.exists() else []
resumen = {}
for fase, filas in datos.items():
    resumen[fase] = {
        "capturas": sum(bool(f.get("captura")) for f in filas),
        "pantallas": len({f["pantalla"] for f in filas}),
        "desbordamientos": [{"pantalla": f["pantalla"], "resolucion": f["resolucion"]} for f in filas if f.get("anchoDocumento",0) > f.get("ancho",99999)],
        "errores_medicion": [f for f in filas if f.get("error")],
        "textos_menores_12px": sum(f.get("textosPequenos",0) for f in filas),
    }
(root / "resumen.json").write_text(json.dumps(resumen,ensure_ascii=False,indent=2),encoding="utf-8")
pantallas = sorted({f["pantalla"] for filas in datos.values() for f in filas})
opciones = ''.join(f'<option value="{html.escape(p)}">{html.escape(p)}</option>' for p in pantallas)
pagina = '''<!doctype html><html lang="es"><meta charset="utf-8"><title>Auditoría UI · Fiber Z NOC</title><meta name="viewport" content="width=device-width,initial-scale=1"><style>
body{margin:0;background:#08162e;color:#edf3fc;font:15px/1.6 system-ui;padding:24px}h1{margin:0}small,p{color:#b3c4dd}select{font:inherit;padding:10px;background:#17325a;color:#fff;border:1px solid #365279;border-radius:8px}header{margin-bottom:20px}label{margin-right:20px}.comparacion{display:grid;grid-template-columns:1fr 1fr;gap:20px}section{background:#102547;border:1px solid #365279;border-radius:12px;padding:16px;min-width:0}img{width:100%;height:auto}a{color:#b3dcff}pre{white-space:pre-wrap}table{border-collapse:collapse;width:100%;margin:20px 0}td,th{padding:10px;text-align:left;border-bottom:1px solid #365279}@media(max-width:800px){.comparacion{grid-template-columns:1fr}}
</style><header><h1>Auditoría UI/UX · Fiber Z Telecom NOC</h1><p>Datos sintéticos. Navegador local headless, escala 1 y zoom predeterminado. Las capturas no representan datos de producción.</p><label>Pantalla <select id="pantalla">OPCIONES</select></label><label>Resolución <select id="resolucion"><option>1366x768</option><option>1440x900</option><option>1920x1080</option><option>390x844</option></select></label></header><div class="comparacion"><section><h2>Antes</h2><a id="link-antes" target="_blank"><img id="antes" alt="Captura anterior"></a><p id="nota-antes"></p></section><section><h2>Después</h2><a id="link-despues" target="_blank"><img id="despues" alt="Captura posterior"></a><p id="nota-despues"></p></section></div><h2>Mediciones</h2><p>El ancho de ventana solicitado y el viewport efectivo quedan registrados en metricas.json. El desplazamiento vertical es normal; se mide el desbordamiento horizontal del documento. Mostrar todas las columnas opcionales puede requerir desplazamiento dentro de una tabla.</p><pre>RESUMEN</pre><script>
const datos=DATOS;function actualizar(){for(const fase of ['antes','despues']){const imagen=document.getElementById(fase),nota=document.getElementById('nota-'+fase),enlace=document.getElementById('link-'+fase);const pantalla=document.getElementById('pantalla').value,res=document.getElementById('resolucion').value;const registro=datos[fase].find(f=>f.pantalla===pantalla&&f.resolucion===res);imagen.hidden=!registro?.captura;if(registro?.captura){imagen.src=fase+'/'+pantalla+'_'+res+'.png';enlace.href=imagen.src;nota.textContent='Viewport: '+registro.ancho+' × '+registro.alto+' · Textos <12 px: '+registro.textosPequenos;}else{nota.textContent='Sin captura anterior disponible para esta pantalla o resolución.';enlace.removeAttribute('href')}}}document.querySelectorAll('select').forEach(s=>s.addEventListener('change',actualizar));actualizar();
</script></html>'''
pagina = pagina.replace('OPCIONES',opciones).replace('RESUMEN',html.escape(json.dumps(resumen,ensure_ascii=False,indent=2))).replace('DATOS',json.dumps(datos,ensure_ascii=False).replace('</','<\\/'))
(root / "index.html").write_text(pagina,encoding="utf-8")
print(json.dumps(resumen,ensure_ascii=False,indent=2))
