"""Installs the constraints and triggers in sql/stock_integrity.sql."""

from pathlib import Path

from django.db import migrations

SQL = (Path(__file__).resolve().parent.parent / "sql" / "stock_integrity.sql").read_text(encoding="utf-8")


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0002_initial"),
        ("sales", "0001_initial"),
        ("stocktake", "0001_initial"),
        ("procurement", "0001_initial"),
        ("audit", "0001_initial"),
    ]

    # The whole script runs as one statement so function bodies are not split.
    operations = [migrations.RunSQL([SQL])]
