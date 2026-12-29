from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("materials", "0005_course_dual_currency_prices"),
        ("users", "0006_coursepurchase"),
    ]

    operations = [
        migrations.AddField(
            model_name="payment",
            name="currency",
            field=models.CharField(
                blank=True,
                choices=[("CZK", "CZK"), ("EUR", "EUR")],
                max_length=3,
                null=True,
                verbose_name="Валюта",
            ),
        ),
    ]
