from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("users", "0008_unique_nonempty_stripe_session_id"),
    ]

    operations = [
        migrations.AlterField(
            model_name="payment",
            name="payment_url",
            field=models.URLField(
                blank=True,
                max_length=2000,
                null=True,
                verbose_name="Ссылка на оплату",
            ),
        ),
    ]
