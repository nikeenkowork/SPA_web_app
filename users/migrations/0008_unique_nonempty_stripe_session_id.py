from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("users", "0007_payment_currency"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="payment",
            constraint=models.UniqueConstraint(
                fields=("stripe_session_id",),
                condition=models.Q(stripe_session_id__isnull=False)
                & ~models.Q(stripe_session_id=""),
                name="unique_nonempty_stripe_session_id",
            ),
        ),
    ]
