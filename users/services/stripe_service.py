
import stripe
from django.conf import settings


stripe.api_key = settings.STRIPE_SECRET_KEY


def create_checkout_session(payment):
    """Создаёт Stripe Checkout Session для платежа."""

    course = payment.course

    amount = int(payment.amount * 100)

    session = stripe.checkout.Session.create(
        mode="payment",
        line_items=[
            {
                "price_data": {
                    "currency": "czk",
                    "unit_amount": amount,
                    "product_data": {
                        "name": course.name,
                        "description": course.description[:500],
                    },
                },
                "quantity": 1,
            }
        ],
        metadata={
            "payment_id": str(payment.id),
            "user_id": str(payment.user_id),
            "course_id": str(course.id),
        },
        success_url=(
            "http://127.0.0.1:8000/payment/success/"
            "?session_id={CHECKOUT_SESSION_ID}"
        ),
        cancel_url="http://127.0.0.1:8000/payment/cancel/",
    )

    return session
