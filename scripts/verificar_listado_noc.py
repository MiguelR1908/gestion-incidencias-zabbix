"""Ejecuta pruebas únicamente en bases temporales, nunca en la base configurada."""
import argparse
import json
import os
from pathlib import Path
import sys
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
parser=argparse.ArgumentParser()
parser.add_argument("--motor",choices=["sqlite","mysql","mariadb"],default="sqlite")
args=parser.parse_args()
os.environ["DJANGO_SETTINGS_MODULE"]="gestion_incidencias.settings"
os.environ["DEBUG"]="False"
from django.conf import settings
if args.motor == "sqlite":
    settings.DATABASES={"default":{"ENGINE":"django.db.backends.sqlite3","NAME":":memory:"}}
else:
    db=settings.DATABASES["default"].copy()
    if args.motor == "mariadb":
        raiz=Path(__file__).resolve().parent.parent
        marcador=json.loads((raiz/"artifacts/noc_perf/mariadb106/instancia.json").read_text(encoding="utf-8-sig"))
        esperado=Path(marcador["datadir"]).resolve()
        if not esperado.is_relative_to(raiz/"artifacts/noc_perf/mariadb106"):
            raise SystemExit("El marcador no pertenece a la instancia portátil propia")
        db.update(HOST="127.0.0.1",PORT=str(marcador["port"]),USER="root",PASSWORD="")
        import MySQLdb
        servidor=MySQLdb.connect(host=db["HOST"],port=marcador["port"],user="root",passwd="")
        with servidor.cursor() as cursor:
            cursor.execute("SELECT VERSION(), @@datadir")
            version,datadir=cursor.fetchone()
            if not version.startswith("10.6.") or Path(datadir).resolve()!=esperado:
                raise SystemExit("Servidor distinto de la instancia MariaDB 10.6 portátil propia")
        servidor.close()
    if db.get("HOST") not in ("localhost","127.0.0.1","::1"):
        raise SystemExit("Solo se permiten pruebas MySQL locales")
    db.update(NAME="noc_tests_aislados",TEST={"NAME":"noc_perf_tests_"+uuid.uuid4().hex[:12]})
    settings.DATABASES={"default":db}
from django.core.management import execute_from_command_line
execute_from_command_line(["manage.py","test","incidencias","--noinput"])
