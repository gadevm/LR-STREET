from datetime import time

from django.db import migrations


def initialize_store(apps, schema_editor):
    settings = apps.get_model("shop", "StoreSettings")
    landing = apps.get_model("shop", "Landing")
    settings.objects.get_or_create(pk=1, defaults={"delivery_fee": 35000, "daily_report_time": time(21)})
    landing.objects.get_or_create(pk=1)


class Migration(migrations.Migration):
    dependencies = [("shop", "0001_initial")]
    operations = [migrations.RunPython(initialize_store, migrations.RunPython.noop)]
