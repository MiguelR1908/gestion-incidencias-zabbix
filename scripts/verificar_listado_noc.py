"""Ejecuta pruebas únicamente en bases temporales, nunca en la base configurada."""
import argparse
import os
from pathlib import Path
import sys
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
parser=argparse.ArgumentParser()
parser.add_argument("--motor",choices=["sqlite","mysql"],default="sqlite")
args=parser.parse_args()
os.environ["DJANGO_SETTINGS_MODULE"]="gestion_incidencias.settings"
os.environ["DEBUG"]="False"
from django.conf import settings
if args.motor == "sqlite":
    settings.DATABASES={"default":{"ENGINE":"django.db.backends.sqlite3","NAME":":memory:"}}
else:
    db=settings.DATABASES["default"].copy()
    if db.get("HOST") not in ("localhost","127.0.0.1","::1"):
        raise SystemExit("Solo se permiten pruebas MySQL locales")
    db.update(NAME="noc_tests_aislados",TEST={"NAME":"noc_perf_tests_"+uuid.uuid4().hex[:12]})
    settings.DATABASES={"default":db}
from django.core.management import execute_from_command_line
execute_from_command_line(["manage.py","test","incidencias","--noinput"])
