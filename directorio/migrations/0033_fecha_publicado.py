from django.db import migrations, models
from django.db.models.functions import Coalesce


def fecha_aproximada(apps, schema_editor):
    """No se guardaba cuándo se publicó cada perfil. A los que ya están marcados como publicados se les pone
    una fecha aproximada (cuando se confirmó el pago o, si no hay, cuando se registraron) para que entren al orden;
    de acá en adelante la fecha real se anota sola."""
    Psicologo = apps.get_model('directorio', 'Psicologo')
    Psicologo.objects.filter(publicado_por_usuario=True, fecha_publicado__isnull=True).update(
        fecha_publicado=Coalesce('fecha_pago_confirmado', 'fecha_alta'))


class Migration(migrations.Migration):

    dependencies = [
        ('directorio', '0032_resenas'),
    ]

    operations = [
        migrations.AddField(
            model_name='psicologo',
            name='fecha_publicado',
            field=models.DateTimeField(blank=True, editable=False, null=True, verbose_name='Fecha en que se publicó'),
        ),
        migrations.RunPython(fecha_aproximada, migrations.RunPython.noop),
    ]
