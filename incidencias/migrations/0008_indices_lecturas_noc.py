from django.db import migrations, models


def asegurar_indices_fk_al_revertir(apps, schema_editor):
    """InnoDB puede sustituir el índice FK implícito por uno compuesto.

    Antes de retirar los compuestos, restaura un índice simple solo si falta.
    No cambia registros ni restricciones.
    """
    for nombre, campo, indice in (
        ("AlertaZabbix", "incidencia_seguimiento", "zbx_noc_fk_restore_idx"),
        ("HistorialIncidencia", "incidencia", "hist_noc_fk_restore_idx"),
    ):
        modelo = apps.get_model("incidencias", nombre)
        columna = modelo._meta.get_field(campo).column
        with schema_editor.connection.cursor() as cursor:
            constraints = schema_editor.connection.introspection.get_constraints(cursor, modelo._meta.db_table)
        if not any(c.get("index") and c.get("columns") == [columna] for c in constraints.values()):
            schema_editor.add_index(modelo, models.Index(fields=[campo], name=indice))


class Migration(migrations.Migration):
    dependencies = [("incidencias", "0007_normalizar_historial_monitoreo")]
    operations = [
        migrations.AddIndex(
            model_name="alertazabbix",
            index=models.Index(fields=["incidencia_seguimiento", "fecha_evento", "id"], name="zbx_noc_ultimo_idx"),
        ),
        migrations.AddIndex(
            model_name="alertazabbix",
            index=models.Index(fields=["incidencia_seguimiento", "fecha_recuperacion", "id"], name="zbx_noc_recuperacion_idx"),
        ),
        migrations.AddIndex(
            model_name="historialincidencia",
            index=models.Index(fields=["incidencia", "accion", "fecha_evento"], name="hist_noc_accion_fecha_idx"),
        ),
        migrations.RunPython(migrations.RunPython.noop, asegurar_indices_fk_al_revertir, atomic=False),
    ]
