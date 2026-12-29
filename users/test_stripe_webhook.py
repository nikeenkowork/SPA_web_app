from decimal import Decimal
from unittest.mock import patch

import stripe
from django.test import override_settings
from rest_framework.test import APIClient, APITestCase

from materials.models import Course
from users.models import CoursePurchase, Payment, User
from users.services.stripe_service import create_checkout_session


@override_settings(STRIPE_WEBHOOK_SECRET="whsec_test")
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
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PENDING,
            stripe_session_id="cs_test_123",
        )
        self.session = {
            "id": "cs_test_123",
            "payment_status": "paid",
            "amount_total": 1000,
            "currency": "czk",
            "metadata": {"payment_id": str(self.payment.id)},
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
            return_value={"id": "cs_created", "url": "https://checkout.example"},
        ) as create_session:
            create_checkout_session(self.payment)

        kwargs = create_session.call_args.kwargs
        self.assertEqual(
            kwargs["success_url"],
            "https://app.example/success/?session_id={CHECKOUT_SESSION_ID}",
        )
        self.assertEqual(kwargs["cancel_url"], "https://app.example/cancel/")
