from decimal import Decimal
from datetime import timedelta
from unittest.mock import patch

import stripe
from django.db import DatabaseError
from django.test import override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from materials.models import Course
from users.models import CoursePurchase, Payment, User
from users.services.stripe_service import (
    StripePaymentMismatch,
    amount_to_minor_units,
    create_checkout_session,
)


def stripe_session(**fields):
    return stripe.checkout.Session.construct_from(fields, None)


@override_settings(
    STRIPE_SECRET_KEY="sk_test_dummy",
    STRIPE_SUCCESS_URL="https://app.example/success/?session_id={CHECKOUT_SESSION_ID}",
    STRIPE_CANCEL_URL="https://app.example/cancel/",
)
class DualCurrencyPaymentAPITests(APITestCase):
    url = "/api/payments/create/"

    def setUp(self):
        self.user = User.objects.create_user(
            email="phase3-buyer@example.test",
            password="safe-test-password",
        )
        self.client.force_authenticate(self.user)
        self.course = Course.objects.create(
            owner=self.user,
            name="Dual currency course",
            description="Payment API test course",
            price=Decimal("24.50"),
            price_czk=Decimal("24.50"),
            price_eur=Decimal("20.00"),
            is_published=True,
        )

    def mock_checkout(self, session_id="cs_phase3", url="https://checkout.example/pay"):
        return patch(
            "users.services.stripe_service.stripe.checkout.Session.create",
            return_value=stripe_session(id=session_id, url=url),
        )

    def post_payment(self, currency, **extra):
        return self.client.post(
            self.url,
            {"course": self.course.pk, "currency": currency, **extra},
            format="json",
        )

    def test_payment_saves_long_checkout_url_in_postgresql(self):
        checkout_url = "https://checkout.stripe.com/c/pay/" + ("x" * 512)
        payment = Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=Decimal("24.50"),
            currency=Payment.Currency.CZK,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PENDING,
            payment_url=checkout_url,
        )

        payment.refresh_from_db()
        self.assertGreater(len(payment.payment_url), 200)
        self.assertEqual(payment.payment_url, checkout_url)

    def test_creates_czk_payment_and_checkout_from_course_czk_price(self):
        with self.mock_checkout() as create_session:
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["currency"], "czk")
        payment = Payment.objects.get(pk=response.data["payment_id"])
        kwargs = create_session.call_args.kwargs
        self.assertEqual(payment.amount, Decimal("24.50"))
        self.assertEqual(payment.currency, Payment.Currency.CZK)
        self.assertEqual(payment.status, Payment.PaymentStatus.PENDING)
        self.assertEqual(payment.user_id, self.user.id)
        self.assertEqual(payment.course_id, self.course.id)
        self.assertEqual(payment.stripe_session_id, "cs_phase3")
        self.assertEqual(kwargs["line_items"][0]["price_data"]["currency"], "czk")
        self.assertEqual(kwargs["line_items"][0]["price_data"]["unit_amount"], 2450)
        self.assertEqual(kwargs["idempotency_key"], f"ritm-payment-checkout-{payment.pk}")

    def test_creates_eur_payment_and_checkout_from_course_eur_price(self):
        with self.mock_checkout() as create_session:
            response = self.post_payment("eur")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["currency"], "eur")
        payment = Payment.objects.get(pk=response.data["payment_id"])
        kwargs = create_session.call_args.kwargs
        self.assertEqual(payment.amount, Decimal("20.00"))
        self.assertEqual(payment.currency, Payment.Currency.EUR)
        self.assertEqual(kwargs["line_items"][0]["price_data"]["currency"], "eur")
        self.assertEqual(kwargs["line_items"][0]["price_data"]["unit_amount"], 2000)

    def test_missing_and_unsupported_currency_are_rejected(self):
        missing = self.client.post(self.url, {"course": self.course.pk}, format="json")
        unsupported = self.post_payment("usd")

        self.assertEqual(missing.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(unsupported.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Payment.objects.exists())

    def test_eur_without_configured_course_price_is_rejected(self):
        Course.objects.filter(pk=self.course.pk).update(price_eur=None)

        with self.mock_checkout() as create_session:
            response = self.post_payment("eur")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Payment.objects.exists())
        create_session.assert_not_called()

    def test_client_amount_is_rejected(self):
        response = self.post_payment("czk", amount="0.01")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("amount", response.data)
        self.assertFalse(Payment.objects.exists())

    def test_negative_course_price_is_rejected(self):
        Course.objects.filter(pk=self.course.pk).update(price_czk=Decimal("-1.00"))

        with self.mock_checkout() as create_session:
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Payment.objects.exists())
        create_session.assert_not_called()

    def test_free_course_creates_access_without_payment_or_checkout(self):
        Course.objects.filter(pk=self.course.pk).update(
            price=Decimal("0.00"),
            price_czk=Decimal("0.00"),
        )

        with self.mock_checkout() as create_session:
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(response.data["access_granted"])
        self.assertFalse(Payment.objects.exists())
        purchase = CoursePurchase.objects.get(user=self.user, course=self.course)
        self.assertIsNone(purchase.payment)
        self.assertEqual(purchase.status, CoursePurchase.AccessStatus.ACTIVE)
        create_session.assert_not_called()

    def test_free_course_enrollment_is_idempotent(self):
        Course.objects.filter(pk=self.course.pk).update(price=0, price_czk=0)
        first = self.post_payment("czk")
        second = self.post_payment("eur")

        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(CoursePurchase.objects.filter(user=self.user, course=self.course).count(), 1)
        self.assertFalse(Payment.objects.exists())

    def test_paid_course_still_uses_stripe_checkout(self):
        with self.mock_checkout() as create_session:
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn("payment_url", response.data)
        self.assertEqual(Payment.objects.count(), 1)
        self.assertFalse(CoursePurchase.objects.exists())
        create_session.assert_called_once()

    def test_unpublished_course_is_not_payable(self):
        Course.objects.filter(pk=self.course.pk).update(is_published=False)

        with self.mock_checkout() as create_session:
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(Payment.objects.exists())
        create_session.assert_not_called()

    def test_unauthenticated_user_cannot_create_payment(self):
        self.client.force_authenticate(user=None)

        with self.mock_checkout() as create_session:
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertFalse(Payment.objects.exists())
        create_session.assert_not_called()

    def test_null_currency_historical_payment_is_not_reused(self):
        old_payment = Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=Decimal("24.50"),
            currency=None,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PENDING,
            stripe_session_id="cs_legacy",
            payment_url="https://checkout.example/legacy",
        )

        with (
            patch(
                "users.services.stripe_service.stripe.checkout.Session.retrieve",
                return_value={"id": "cs_legacy", "status": "open", "url": old_payment.payment_url},
            ),
            patch(
                "users.services.stripe_service.stripe.checkout.Session.expire",
                return_value={"id": "cs_legacy", "status": "expired"},
            ),
            self.mock_checkout("cs_new") as create_session,
        ):
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        new_payment = Payment.objects.get(pk=response.data["payment_id"])
        old_payment.refresh_from_db()
        self.assertNotEqual(new_payment.pk, old_payment.pk)
        self.assertEqual(new_payment.currency, Payment.Currency.CZK)
        self.assertIsNone(old_payment.currency)
        self.assertEqual(old_payment.stripe_session_id, "cs_legacy")
        self.assertEqual(create_session.call_count, 1)

    def test_payment_amount_and_currency_are_snapshots_after_course_price_changes(self):
        with self.mock_checkout() as create_session:
            response = self.post_payment("eur")
        payment = Payment.objects.get(pk=response.data["payment_id"])

        Course.objects.filter(pk=self.course.pk).update(price_eur=Decimal("99.99"))
        payment.refresh_from_db()
        with self.mock_checkout("cs_snapshot") as snapshot_session:
            create_checkout_session(payment)

        kwargs = snapshot_session.call_args.kwargs
        self.assertEqual(payment.amount, Decimal("20.00"))
        self.assertEqual(payment.currency, Payment.Currency.EUR)
        self.assertEqual(kwargs["line_items"][0]["price_data"]["unit_amount"], 2000)
        self.assertEqual(kwargs["line_items"][0]["price_data"]["currency"], "eur")

    def test_minor_unit_conversion_is_exact(self):
        self.assertEqual(amount_to_minor_units(Decimal("12.34")), 1234)
        self.assertEqual(amount_to_minor_units(Decimal("0.01")), 1)
        with self.assertRaises(StripePaymentMismatch):
            amount_to_minor_units(Decimal("12.345"))

    def test_null_unsupported_or_non_pending_payment_cannot_create_checkout(self):
        payment = Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=Decimal("24.50"),
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PENDING,
            currency=None,
        )
        with self.assertRaises(StripePaymentMismatch):
            create_checkout_session(payment)

        payment.currency = "USD"
        payment.save(update_fields=["currency"])
        with self.assertRaises(StripePaymentMismatch):
            create_checkout_session(payment)

        payment.currency = Payment.Currency.CZK
        payment.status = Payment.PaymentStatus.FAILED
        payment.save(update_fields=["currency", "status"])
        with self.assertRaises(StripePaymentMismatch):
            create_checkout_session(payment)

    def test_stripe_error_returns_generic_retryable_error_and_keeps_payment_pending(self):
        with patch(
            "users.services.stripe_service.stripe.checkout.Session.create",
            side_effect=stripe.StripeError("sensitive provider detail"),
        ):
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertNotIn("sensitive provider detail", str(response.data))
        payment = Payment.objects.get()
        self.assertEqual(payment.status, Payment.PaymentStatus.PENDING)
        self.assertIsNone(payment.stripe_session_id)
        self.assertIsNone(payment.payment_url)

    def test_repeated_same_currency_request_reuses_pending_session(self):
        with (
            self.mock_checkout("cs_reused") as create_session,
            patch(
                "users.services.stripe_service.stripe.checkout.Session.retrieve",
                return_value=stripe_session(
                    id="cs_reused",
                    status="open",
                    url="https://checkout.example/pay",
                ),
            ),
        ):
            first = self.post_payment("czk")
            second = self.post_payment("czk")

        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(first.data["payment_id"], second.data["payment_id"])
        self.assertEqual(first.data["session_id"], second.data["session_id"])
        self.assertEqual(Payment.objects.count(), 1)
        create_session.assert_called_once()

    def test_terminal_payment_with_open_session_is_reused(self):
        payment = Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=Decimal("24.50"),
            currency=Payment.Currency.CZK,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.CANCELED,
            stripe_session_id="cs_still_open",
            payment_url="https://checkout.example/stale-local-url",
        )
        with (
            patch(
                "users.services.stripe_service.stripe.checkout.Session.retrieve",
                return_value={
                    "id": "cs_still_open",
                    "status": "open",
                    "url": "https://checkout.example/current-url",
                },
            ),
            self.mock_checkout() as create_session,
        ):
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["payment_id"], payment.pk)
        self.assertEqual(response.data["payment_url"], "https://checkout.example/current-url")
        create_session.assert_not_called()

    def test_expired_same_currency_session_allows_new_payment(self):
        payment = Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=Decimal("24.50"),
            currency=Payment.Currency.CZK,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.CANCELED,
            stripe_session_id="cs_expired",
            payment_url="https://checkout.example/expired",
        )
        with (
            patch(
                "users.services.stripe_service.stripe.checkout.Session.retrieve",
                return_value=stripe_session(
                    id="cs_expired", status="expired", url=None
                ),
            ),
            self.mock_checkout("cs_replacement") as create_session,
        ):
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Payment.objects.count(), 2)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.PaymentStatus.CANCELED)
        replacement = Payment.objects.get(pk=response.data["payment_id"])
        self.assertNotEqual(replacement.pk, payment.pk)
        self.assertEqual(replacement.status, Payment.PaymentStatus.PENDING)
        self.assertEqual(replacement.stripe_session_id, "cs_replacement")
        create_session.assert_called_once()

    def test_complete_session_blocks_new_payment(self):
        Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=Decimal("24.50"),
            currency=Payment.Currency.CZK,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.CANCELED,
            stripe_session_id="cs_completed_unpaid",
        )
        with (
            patch(
                "users.services.stripe_service.stripe.checkout.Session.retrieve",
                return_value={"id": "cs_completed_unpaid", "status": "complete"},
            ),
            self.mock_checkout() as create_session,
        ):
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(Payment.objects.count(), 1)
        create_session.assert_not_called()

    def test_other_currency_open_session_must_be_confirmed_expired_first(self):
        old_payment = Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=Decimal("20.00"),
            currency=Payment.Currency.EUR,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PENDING,
            stripe_session_id="cs_eur_open",
            payment_url="https://checkout.example/eur",
        )
        with (
            patch(
                "users.services.stripe_service.stripe.checkout.Session.retrieve",
                return_value=stripe_session(
                    id="cs_eur_open",
                    status="open",
                    url="https://checkout.example/eur",
                ),
            ),
            patch(
                "users.services.stripe_service.stripe.checkout.Session.expire",
                return_value=stripe_session(
                    id="cs_eur_open", status="expired"
                ),
            ) as expire_session,
            self.mock_checkout("cs_czk_new") as create_session,
        ):
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        expire_session.assert_called_once_with("cs_eur_open")
        old_payment.refresh_from_db()
        self.assertEqual(old_payment.status, Payment.PaymentStatus.CANCELED)
        self.assertEqual(Payment.objects.count(), 2)
        create_session.assert_called_once()

    def test_unconfirmed_expiration_blocks_new_currency_payment(self):
        Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=Decimal("20.00"),
            currency=Payment.Currency.EUR,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PENDING,
            stripe_session_id="cs_eur_open",
            payment_url="https://checkout.example/eur",
        )
        with (
            patch(
                "users.services.stripe_service.stripe.checkout.Session.expire",
                return_value=stripe_session(id="cs_eur_open", status="open"),
            ),
            patch(
                "users.services.stripe_service.stripe.checkout.Session.retrieve",
                side_effect=[
                    stripe_session(
                        id="cs_eur_open",
                        status="open",
                        url="https://checkout.example/eur",
                    ),
                    stripe_session(
                        id="cs_eur_open",
                        status="open",
                        url="https://checkout.example/eur",
                    ),
                ],
            ),
            self.mock_checkout() as create_session,
        ):
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(Payment.objects.count(), 1)
        create_session.assert_not_called()

    def test_unknown_session_status_blocks_replacement(self):
        Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=Decimal("20.00"),
            currency=Payment.Currency.CZK,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.CANCELED,
            stripe_session_id="cs_unknown_state",
        )
        with (
            patch(
                "users.services.stripe_service.stripe.checkout.Session.retrieve",
                return_value={"id": "cs_unknown_state", "status": "processing"},
            ),
            self.mock_checkout() as create_session,
        ):
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        create_session.assert_not_called()

    def test_database_session_save_failure_returns_retryable_error_and_reuses_key(self):
        original_save = Payment.save
        failed_once = {"value": False}

        def fail_session_save(instance, *args, **kwargs):
            if kwargs.get("update_fields") == ["stripe_session_id", "payment_url"] and not failed_once["value"]:
                failed_once["value"] = True
                raise DatabaseError("simulated local persistence failure")
            return original_save(instance, *args, **kwargs)

        with (
            self.mock_checkout("cs_idempotent_retry") as create_session,
            patch.object(Payment, "save", new=fail_session_save),
        ):
            failed = self.post_payment("czk")
            retried = self.post_payment("czk")

        self.assertEqual(failed.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(retried.status_code, status.HTTP_201_CREATED)
        self.assertEqual(create_session.call_count, 2)
        first_key = create_session.call_args_list[0].kwargs["idempotency_key"]
        retry_key = create_session.call_args_list[1].kwargs["idempotency_key"]
        self.assertEqual(first_key, retry_key)
        payment = Payment.objects.get()
        self.assertEqual(payment.status, Payment.PaymentStatus.PENDING)
        self.assertEqual(payment.stripe_session_id, "cs_idempotent_retry")

    def test_old_unresolved_payment_is_not_retried_after_idempotency_window(self):
        payment = Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=Decimal("24.50"),
            currency=Payment.Currency.CZK,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PENDING,
        )
        Payment.objects.filter(pk=payment.pk).update(
            payment_date=timezone.now() - timedelta(days=2)
        )

        with self.mock_checkout() as create_session:
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(Payment.objects.count(), 1)
        create_session.assert_not_called()

    def test_pending_payment_in_other_currency_conflicts_without_duplicate(self):
        payment = Payment.objects.create(
            user=self.user,
            course=self.course,
            amount=Decimal("20.00"),
            currency=Payment.Currency.EUR,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PENDING,
        )

        with self.mock_checkout() as create_session:
            response = self.post_payment("czk")

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(payment.currency, Payment.Currency.EUR)
        create_session.assert_not_called()
