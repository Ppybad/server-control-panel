from django.db import migrations, models


class Migration(migrations.Migration):
    """El modelo ya no usa is_online: si es obligatoria, impide crear hosts en bases nuevas."""

    dependencies = [
        ('servidores', '0019_ensure_host_monitoring_columns'),
    ]

    operations = [
        migrations.AlterField(
            model_name='host',
            name='is_online',
            field=models.BooleanField(blank=True, null=True),
        ),
    ]
