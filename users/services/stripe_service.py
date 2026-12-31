
import logging
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

import stripe
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction

from materials.models import Course
from users.models import CoursePurchase, Payment


stripe.api_key = settings.STRIPE_SECRET_KEY

logger = logging.getLogger(__name__)


def stripe_field(resource, name, default=None):
    """Read a field from a StripeObject or a plain mapping.

    Stripe's SDK resource objects are not dictionaries and intentionally reject
    ``.get()``. Mappings are still accepted for fixtures and decoded payloads.
    """
    if isinstance(resource, Mapping):
        return resource.get(name, default)
    try:
        return getattr(resource, name)
    except AttributeError:
        return default


class StripePaymentMismatch(Exception):
    """Данные Stripe Checkout Session не совпадают с локальным платежом."""


def payment_currency_code(currency):
    if not isinstance(currency, str):
        raise StripePaymentMismatch("Payment currency is missing or unsupported.")

    normalized = currency.upper()
    if normalized not in {Payment.Currency.CZK, Payment.Currency.EUR}:
        raise StripePaymentMismatch("Payment currency is missing or unsupported.")
    return normalized.lower()


def amount_to_minor_units(amount, *, allow_zero=False):
    try:
        value = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        raise StripePaymentMismatch("Payment amount is invalid.")

    if not value.is_finite() or value.as_tuple().exponent < -2:
        raise StripePaymentMismatch("Payment amount must have at most two decimals.")
    if value < 0 or (value == 0 and not allow_zero):
        raise StripePaymentMismatch("Payment amount must be positive.")

    minor_units = value * Decimal("100")
    if minor_units != minor_units.to_integral_value():
        raise StripePaymentMismatch("Payment amount cannot be represented in minor units.")
    return int(minor_units)


def construct_webhook_event(payload, signature):
    secret = settings.STRIPE_WEBHOOK_SECRET
    if not secret:
        raise ImproperlyConfigured("STRIPE_WEBHOOK_SECRET is not configured.")

    return stripe.Webhook.construct_event(payload, signature, secret)


def _configure_stripe_api_key():
    # Read the active Django setting for each request so test overrides always
    # replace any key that was present when this module was imported.
    stripe.api_key = settings.STRIPE_SECRET_KEY


def create_checkout_session(payment):
    """Создаёт идемпотентную Checkout Session из снимка Payment."""

    if payment.status != Payment.PaymentStatus.PENDING:
        raise StripePaymentMismatch("Only pending payments can start Checkout.")
    if payment.currency is None:
        raise StripePaymentMismatch("A currency is required for Checkout.")

    currency = payment_currency_code(payment.currency)
    amount = amount_to_minor_units(payment.amount)
    if payment.course_id is None:
        raise StripePaymentMismatch("Payment is not linked to a course.")
    course = payment.course

    if not settings.STRIPE_SUCCESS_URL or not settings.STRIPE_CANCEL_URL:
        raise ImproperlyConfigured(
            "STRIPE_SUCCESS_URL and STRIPE_CANCEL_URL must be configured."
        )

    _configure_stripe_api_key()
    session = stripe.checkout.Session.create(
        mode="payment",
        line_items=[
            {
                "price_data": {
                    "currency": currency,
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
        idempotency_key=f"ritm-payment-checkout-{payment.pk}",
    )

    if not session or not stripe_field(session, "id") or not stripe_field(session, "url"):
        raise StripePaymentMismatch("Stripe returned an invalid Checkout Session.")

    return session


def retrieve_checkout_session(session_id):
    """Return Stripe's current state for a previously persisted Checkout Session."""
    _configure_stripe_api_key()
    return stripe.checkout.Session.retrieve(session_id)


def expire_checkout_session(session_id):
    """Expire an open Session and verify the authoritative resulting state."""
    _configure_stripe_api_key()
    session = stripe.checkout.Session.expire(session_id)
    if (
        session
        and stripe_field(session, "id") == session_id
        and stripe_field(session, "status") == "expired"
    ):
        return session

    # Expiration can race with completion or another expiration request. Read
    # the Session again and only treat an authoritative expired state as safe.
    session = retrieve_checkout_session(session_id)
    if (
        session
        and stripe_field(session, "id") == session_id
        and stripe_field(session, "status") == "expired"
    ):
        return session
    raise StripePaymentMismatch("Checkout Session expiration was not confirmed.")


def reconcile_checkout_sessions(payments, requested_currency):
    """Return one verified open Session and expire other known open Sessions.

    An expired Session in the requested currency is reported as a mismatch: the
    current schema has no durable replacement-attempt record, so creating a
    replacement could outlive Stripe's idempotency-key retention window.
    """
    reusable = None

    for payment in payments:
        if not payment.stripe_session_id:
            continue

        session = retrieve_checkout_session(payment.stripe_session_id)
        if not session or stripe_field(session, "id") != payment.stripe_session_id:
            raise StripePaymentMismatch("Stripe returned a mismatched Checkout Session.")

        session_status = stripe_field(session, "status")
        same_currency = (
            payment.currency is not None
            and payment_currency_code(payment.currency) == requested_currency
        )
        if session_status == "expired":
            if payment.currency is not None and payment.status == Payment.PaymentStatus.PENDING:
                Payment.objects.filter(
                    pk=payment.pk,
                    status=Payment.PaymentStatus.PENDING,
                ).update(status=Payment.PaymentStatus.CANCELED)
            continue

        if session_status == "complete":
            # A completed unpaid Session can still finish an asynchronous method.
            raise StripePaymentMismatch("A previous Checkout Session is complete.")

        if session_status != "open":
            raise StripePaymentMismatch("Stripe returned an unknown Checkout Session state.")

        if same_currency and reusable is None:
            reusable = (payment, session)
            continue

        expire_checkout_session(payment.stripe_session_id)
        if (
            payment.currency is not None
            and payment.status == Payment.PaymentStatus.PENDING
        ):
            # Only after Stripe confirms expiration can this pending snapshot
            # become terminal. Legacy NULL-currency records remain untouched.
            Payment.objects.filter(
                pk=payment.pk,
                status=Payment.PaymentStatus.PENDING,
            ).update(status=Payment.PaymentStatus.CANCELED)

    if reusable is not None:
        return reusable
    return None


def process_checkout_session(session):
    """Проверяет оплаченный Checkout Session и выдаёт доступ один раз."""
    if stripe_field(session, "payment_status") != "paid":
        return "unpaid"

    session_id = stripe_field(session, "id")
    metadata = stripe_field(session, "metadata") or {}
    payment_id = stripe_field(metadata, "payment_id")
    metadata_user_id = stripe_field(metadata, "user_id")
    metadata_course_id = stripe_field(metadata, "course_id")
    if not session_id or not payment_id or not metadata_user_id or not metadata_course_id:
        raise StripePaymentMismatch("Checkout Session is missing payment linkage.")

    amount_total = stripe_field(session, "amount_total")
    currency = stripe_field(session, "currency")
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
                .get(pk=payment_id, payment_method=Payment.PaymentMethod.STRIPE)
            )
        except (Payment.DoesNotExist, ValueError, TypeError):
            raise StripePaymentMismatch("Checkout Session does not match a Payment.")

        if (
            str(metadata_user_id) != str(payment.user_id)
            or str(metadata_course_id) != str(payment.course_id)
            or payment.course_id is None
        ):
            raise StripePaymentMismatch("Checkout Session user or course does not match Payment.")

        existing_purchase = CoursePurchase.objects.filter(payment_id=payment.id).first()
        if payment.currency is None:
            if (
                payment.status == Payment.PaymentStatus.PAID
                and payment.stripe_session_id == session_id
                and existing_purchase is not None
                and existing_purchase.user_id == payment.user_id
                and existing_purchase.course_id == payment.course_id
            ):
                return "already_processed"
            raise StripePaymentMismatch("A currency is required to confirm a new payment.")

        if payment.stripe_session_id and payment.stripe_session_id != session_id:
            raise StripePaymentMismatch("Checkout Session does not match the stored Payment Session.")

        currency = payment_currency_code(payment.currency)
        expected_minor_units = amount_to_minor_units(payment.amount)
        if paid_minor_units != Decimal(expected_minor_units):
            raise StripePaymentMismatch("Checkout Session amount does not match Payment.")
        if not isinstance(currency, str) or currency != stripe_field(session, "currency"):
            raise StripePaymentMismatch("Checkout Session currency does not match Payment.")
        if payment.status not in {
            Payment.PaymentStatus.PENDING,
            Payment.PaymentStatus.PAID,
            Payment.PaymentStatus.FAILED,
            Payment.PaymentStatus.CANCELED,
        }:
            raise StripePaymentMismatch("Payment is not eligible for confirmation.")

        if (
            payment.status == Payment.PaymentStatus.PAID
            and existing_purchase is not None
            and existing_purchase.user_id == payment.user_id
            and existing_purchase.course_id == payment.course_id
        ):
            return "already_processed"

        # Блокируем курс, чтобы параллельные платежи одного пользователя
        # не столкнулись с ограничением уникальности покупки.
        course = Course.objects.select_for_update().get(pk=payment.course_id)
        payment.status = Payment.PaymentStatus.PAID
        update_fields = ["status"]
        if not payment.stripe_session_id:
            # The signed event can arrive after Stripe created the Session but
            # before the API persisted the response. Metadata, amount, currency,
            # and relationships have all been validated above, so bind it now.
            payment.stripe_session_id = session_id
            update_fields.append("stripe_session_id")
        payment.save(update_fields=update_fields)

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
