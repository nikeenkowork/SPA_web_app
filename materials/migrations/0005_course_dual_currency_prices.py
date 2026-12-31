from django.db import migrations, models
from django.db.models import F


def copy_legacy_price_to_czk(apps, schema_editor):
    Course = apps.get_model("materials", "Course")
    alias = schema_editor.connection.alias
    Course.objects.using(alias).update(price_czk=F("price"))


class Migration(migrations.Migration):
    dependencies = [
        ("materials", "0004_course_is_published"),
    ]

    operations = [
        migrations.AddField(
            model_name="course",
            name="price_czk",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                max_digits=10,
                null=True,
                verbose_name="Цена в CZK",
            ),
        ),
        migrations.AddField(
            model_name="course",
            name="price_eur",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                max_digits=10,
                null=True,
                verbose_name="Цена в EUR",
            ),
        ),
        migrations.RunPython(
            copy_legacy_price_to_czk,
            migrations.RunPython.noop,
        ),
    ]
