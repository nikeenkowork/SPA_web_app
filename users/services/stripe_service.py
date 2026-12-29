
import logging
from decimal import Decimal, InvalidOperation

import stripe
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction

from materials.models import Course
from users.models import CoursePurchase, Payment


stripe.api_key = settings.STRIPE_SECRET_KEY

logger = logging.getLogger(__name__)


class StripePaymentMismatch(Exception):
    """Данные Stripe Checkout Session не совпадают с локальным платежом."""


def construct_webhook_event(payload, signature):
    secret = settings.STRIPE_WEBHOOK_SECRET
    if not secret:
        raise ImproperlyConfigured("STRIPE_WEBHOOK_SECRET is not configured.")

    return stripe.Webhook.construct_event(payload, signature, secret)


def create_checkout_session(payment):
    """Создаёт Stripe Checkout Session для платежа."""

    course = payment.course

    if not settings.STRIPE_SUCCESS_URL or not settings.STRIPE_CANCEL_URL:
        raise ImproperlyConfigured(
            "STRIPE_SUCCESS_URL and STRIPE_CANCEL_URL must be configured."
        )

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
        success_url=settings.STRIPE_SUCCESS_URL,
        cancel_url=settings.STRIPE_CANCEL_URL,
    )

    return session


def process_checkout_session(session):
    """Проверяет оплаченный Checkout Session и выдаёт доступ один раз."""
    if session.get("payment_status") != "paid":
        return "unpaid"

    session_id = session.get("id")
    metadata = session.get("metadata") or {}
    payment_id = metadata.get("payment_id")
    if not session_id or not payment_id:
        raise StripePaymentMismatch("Checkout Session is missing payment linkage.")

    amount_total = session.get("amount_total")
    currency = session.get("currency")
    try:
        paid_minor_units = Decimal(str(amount_total))
    except (InvalidOperation, TypeError, ValueError):
        raise StripePaymentMismatch("Checkout Session has an invalid amount.")

    if (
        not paid_minor_units.is_finite()
        or paid_minor_units != paid_minor_units.to_integral_value()
    ):
        raise StripePaymentMismatch("Checkout Session amount must be an integer in minor units.")

    with transaction.atomic():
        try:
            payment = (
                Payment.objects.select_for_update(of=("self",))
                .select_related("user", "course")
                .get(
                    pk=payment_id,
                    stripe_session_id=session_id,
                    payment_method=Payment.PaymentMethod.STRIPE,
                )
            )
        except (Payment.DoesNotExist, ValueError, TypeError):
            raise StripePaymentMismatch("Checkout Session does not match a Payment.")

        expected_minor_units = Decimal(payment.amount) * Decimal("100")
        if paid_minor_units != expected_minor_units:
            raise StripePaymentMismatch("Checkout Session amount does not match Payment.")
        if currency != "czk":
            raise StripePaymentMismatch("Checkout Session currency does not match Payment.")
        if payment.course_id is None:
            raise StripePaymentMismatch("Payment is not linked to a course.")

        # Блокируем курс, чтобы параллельные платежи одного пользователя
        # не столкнулись с ограничением уникальности покупки.
        course = Course.objects.select_for_update().get(pk=payment.course_id)
        payment.status = Payment.PaymentStatus.PAID
        payment.save(update_fields=["status"])

        existing_purchase = CoursePurchase.objects.filter(
            user_id=payment.user_id,
            course_id=course.id,
        ).first()
        if existing_purchase:
            if existing_purchase.payment_id == payment.id:
                return "already_processed"

            logger.warning(
                "Stripe payment received for an already-owned course; "
                "manual refund review required (payment_id=%s course_id=%s "
                "user_id=%s existing_payment_id=%s)",
                payment.id,
                course.id,
                payment.user_id,
                existing_purchase.payment_id,
            )
            return "already_owned"

        CoursePurchase.objects.create(
            user=payment.user,
            course=course,
            payment=payment,
        )
        return "purchased"
