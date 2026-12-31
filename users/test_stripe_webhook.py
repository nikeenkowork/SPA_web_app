import hashlib
import hmac
import json
import time
from decimal import Decimal
from unittest.mock import patch

import stripe
from django.test import override_settings
from rest_framework.test import APIClient, APITestCase

from materials.models import Course
from users.models import CoursePurchase, Payment, User
from users.services.stripe_service import create_checkout_session


DUMMY_WEBHOOK_SECRET = "whsec_test"


def sign_payload(payload, secret):
    timestamp = int(time.time())
    signed_payload = str(timestamp).encode() + b"." + payload
    signature = hmac.new(
        secret.encode(),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()
    return f"t={timestamp},v1={signature}"


@override_settings(
    STRIPE_SECRET_KEY="sk_test_dummy",
    STRIPE_WEBHOOK_SECRET=DUMMY_WEBHOOK_SECRET,
)
class StripeWebhookTests(APITestCase):
    url = "/api/stripe/webhook/"

    def setUp(self):
        # Клиент проверяет CSRF: endpoint должен принимать подпись Stripe
        # без браузерной сессии, CSRF-токена и JWT.
        self.client = APIClient(enforce_csrf_checks=True)
        self.user = User.objects.create_user(
            email="stripe-buyer@example.com",
            password="safe-test-password",
        )
        self.course = Course.objects.create(
            owner=self.user,
            name="Stripe course",
            description="Course description",
            price=Decimal("10.00"),
        )
        self.payment = Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=Decimal("10.00"),
            currency=Payment.Currency.CZK,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PENDING,
            stripe_session_id="cs_test_123",
        )
        self.session = {
            "id": "cs_test_123",
            "payment_status": "paid",
            "amount_total": 1000,
            "currency": "czk",
            "metadata": {
                "payment_id": str(self.payment.id),
                "user_id": str(self.user.id),
                "course_id": str(self.course.id),
            },
        }

    def post_event(self, event_type, session=None):
        event = {
            "type": event_type,
            "data": {"object": session or self.session},
        }
        with patch(
            "users.views.construct_webhook_event",
            return_value=event,
        ) as construct_event:
            response = self.client.post(
                self.url,
                data=b'{"raw":"stripe event"}',
                content_type="application/json",
                HTTP_STRIPE_SIGNATURE="test-signature",
            )
        construct_event.assert_called_once_with(
            b'{"raw":"stripe event"}',
            "test-signature",
        )
        return response

    def test_signed_webhook_verifies_real_event_and_session_objects(self):
        event = {
            "id": "evt_local_signed_test",
            "object": "event",
            "type": "checkout.session.completed",
            "data": {"object": self.session},
        }
        payload = json.dumps(event, separators=(",", ":")).encode()
        signature = sign_payload(payload, DUMMY_WEBHOOK_SECRET)

        response = self.client.post(
            self.url,
            data=payload,
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE=signature,
        )

        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.PaymentStatus.PAID)
        self.assertTrue(CoursePurchase.objects.filter(payment=self.payment).exists())

    @override_settings(STRIPE_WEBHOOK_SECRET="")
    def test_empty_webhook_secret_rejects_request_without_verification(self):
        with patch("users.views.construct_webhook_event") as construct_event:
            response = self.client.post(
                self.url,
                data=b"{}",
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 503)
        construct_event.assert_not_called()

    def test_invalid_signature_returns_400(self):
        error = stripe.SignatureVerificationError("invalid signature", "sig")
        with patch(
            "users.views.construct_webhook_event",
            side_effect=error,
        ):
            response = self.client.post(
                self.url,
                data=b"{}",
                content_type="application/json",
                HTTP_STRIPE_SIGNATURE="invalid",
            )

        self.assertEqual(response.status_code, 400)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.PaymentStatus.PENDING)

    def test_ignored_event_type_returns_200(self):
        response = self.post_event("payment_intent.created")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(CoursePurchase.objects.exists())

    def test_unpaid_checkout_session_does_not_grant_access(self):
        session = {**self.session, "payment_status": "unpaid"}

        response = self.post_event("checkout.session.completed", session)

        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.PaymentStatus.PENDING)
        self.assertFalse(CoursePurchase.objects.exists())

    def test_completed_paid_session_marks_payment_and_grants_access(self):
        response = self.post_event("checkout.session.completed")

        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.PaymentStatus.PAID)
        self.assertTrue(
            CoursePurchase.objects.filter(
                user=self.user,
                course=self.course,
                payment=self.payment,
            ).exists()
        )

    def test_signed_webhook_binds_session_when_api_persistence_has_not_finished(self):
        self.payment.stripe_session_id = None
        self.payment.save(update_fields=["stripe_session_id"])

        response = self.post_event("checkout.session.completed")

        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.stripe_session_id, "cs_test_123")
        self.assertEqual(self.payment.status, Payment.PaymentStatus.PAID)
        self.assertTrue(CoursePurchase.objects.filter(payment=self.payment).exists())

    def test_verified_paid_session_can_reconcile_local_failed_status(self):
        self.payment.status = Payment.PaymentStatus.FAILED
        self.payment.save(update_fields=["status"])

        response = self.post_event("checkout.session.completed")

        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.PaymentStatus.PAID)
        self.assertTrue(CoursePurchase.objects.filter(payment=self.payment).exists())

    def test_completed_paid_eur_session_grants_access(self):
        self.payment.currency = Payment.Currency.EUR
        self.payment.save(update_fields=["currency"])
        session = {**self.session, "currency": "eur"}

        response = self.post_event("checkout.session.completed", session)

        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.PaymentStatus.PAID)
        self.assertTrue(CoursePurchase.objects.filter(payment=self.payment).exists())

    def test_null_currency_payment_cannot_confirm_new_purchase(self):
        self.payment.currency = None
        self.payment.save(update_fields=["currency"])

        response = self.post_event("checkout.session.completed")

        self.assertEqual(response.status_code, 400)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.PaymentStatus.PENDING)
        self.assertFalse(CoursePurchase.objects.exists())

    def test_existing_paid_null_currency_purchase_remains_idempotent(self):
        self.payment.currency = None
        self.payment.status = Payment.PaymentStatus.PAID
        self.payment.save(update_fields=["currency", "status"])
        purchase = CoursePurchase.objects.create(
            user=self.user,
            course=self.course,
            payment=self.payment,
        )

        response = self.post_event("checkout.session.completed")

        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        purchase.refresh_from_db()
        self.assertIsNone(self.payment.currency)
        self.assertEqual(self.payment.status, Payment.PaymentStatus.PAID)
        self.assertEqual(purchase.payment_id, self.payment.id)
        self.assertEqual(CoursePurchase.objects.count(), 1)

    def test_async_payment_succeeded_grants_access(self):
        response = self.post_event("checkout.session.async_payment_succeeded")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(CoursePurchase.objects.count(), 1)

    def test_repeated_event_does_not_create_duplicate_purchase(self):
        first = self.post_event("checkout.session.completed")
        second = self.post_event("checkout.session.completed")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(CoursePurchase.objects.count(), 1)

    def test_amount_mismatch_returns_400_without_granting_access(self):
        session = {**self.session, "amount_total": 999}

        response = self.post_event("checkout.session.completed", session)

        self.assertEqual(response.status_code, 400)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.PaymentStatus.PENDING)
        self.assertFalse(CoursePurchase.objects.exists())

    def test_currency_mismatch_returns_400_without_granting_access(self):
        session = {**self.session, "currency": "usd"}

        response = self.post_event("checkout.session.completed", session)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(CoursePurchase.objects.exists())

    def test_session_must_match_payment_record(self):
        session = {**self.session, "id": "cs_wrong_session"}

        response = self.post_event("checkout.session.completed", session)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(CoursePurchase.objects.exists())

    def test_session_metadata_must_match_payment_user_and_course(self):
        invalid_sessions = (
            {**self.session, "metadata": {**self.session["metadata"], "user_id": "9999"}},
            {
                **self.session,
                "metadata": {**self.session["metadata"], "course_id": "9999"},
            },
        )

        for session in invalid_sessions:
            with self.subTest(metadata=session["metadata"]):
                response = self.post_event("checkout.session.completed", session)
                self.assertEqual(response.status_code, 400)
                self.assertFalse(CoursePurchase.objects.exists())
                self.payment.refresh_from_db()
                self.assertEqual(self.payment.status, Payment.PaymentStatus.PENDING)

    def test_existing_course_owner_is_logged_without_duplicate_purchase(self):
        previous_payment = Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=self.course.price,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PAID,
            stripe_session_id="cs_previous_payment",
        )
        CoursePurchase.objects.create(
            user=self.user,
            course=self.course,
            payment=previous_payment,
        )

        with self.assertLogs("users.services.stripe_service", level="WARNING") as logs:
            response = self.post_event("checkout.session.completed")

        self.assertEqual(response.status_code, 200)
        self.assertIn("manual refund review required", logs.output[0])
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.PaymentStatus.PAID)
        self.assertEqual(CoursePurchase.objects.count(), 1)

    def test_processing_error_returns_server_error_for_stripe_retry(self):
        with patch(
            "users.views.process_checkout_session",
            side_effect=RuntimeError("temporary failure"),
        ):
            self.client.raise_request_exception = False
            response = self.post_event("checkout.session.completed")

        self.assertEqual(response.status_code, 500)

    @override_settings(
        STRIPE_SUCCESS_URL="https://app.example/success/?session_id={CHECKOUT_SESSION_ID}",
        STRIPE_CANCEL_URL="https://app.example/cancel/",
    )
    def test_checkout_uses_return_urls_from_settings(self):
        with patch(
            "users.services.stripe_service.stripe.checkout.Session.create",
            return_value=stripe.checkout.Session.construct_from(
                {
                    "id": "cs_created",
                    "url": "https://checkout.example",
                },
                None,
            ),
        ) as create_session:
            create_checkout_session(self.payment)

        kwargs = create_session.call_args.kwargs
        self.assertEqual(
            kwargs["success_url"],
            "https://app.example/success/?session_id={CHECKOUT_SESSION_ID}",
        )
        self.assertEqual(kwargs["cancel_url"], "https://app.example/cancel/")
