from decimal import Decimal
from unittest.mock import patch

from rest_framework import status
from rest_framework.test import APITestCase

from materials.models import Course
from materials.serializers import CourseSerializer
from users.models import CoursePurchase, Payment, User


class CoursePriceSynchronizationTests(APITestCase):
    url = "/api/courses/"

    def setUp(self):
        self.owner = User.objects.create_user(
            email="price-owner@example.test",
            password="safe-test-password",
        )
        self.client.force_authenticate(self.owner)
        self.base_payload = {
            "name": "Price test course",
            "description": "Course for price synchronization tests",
        }

    def create_course(self, **prices):
        response = self.client.post(
            self.url,
            {**self.base_payload, **prices},
            format="json",
        )
        return response

    def test_create_with_price_czk_syncs_legacy_price(self):
        response = self.create_course(price_czk="123.45")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        course = Course.objects.get(pk=response.data["id"])
        self.assertEqual(course.price, Decimal("123.45"))
        self.assertEqual(course.price_czk, Decimal("123.45"))

    def test_create_with_legacy_price_syncs_price_czk(self):
        response = self.create_course(price="23.40")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        course = Course.objects.get(pk=response.data["id"])
        self.assertEqual(course.price, Decimal("23.40"))
        self.assertEqual(course.price_czk, Decimal("23.40"))

    def test_create_with_matching_czk_prices_succeeds(self):
        response = self.create_course(price="19.99", price_czk="19.99")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        course = Course.objects.get(pk=response.data["id"])
        self.assertEqual(course.price, course.price_czk)

    def test_different_czk_prices_are_rejected(self):
        response = self.create_course(price="19.99", price_czk="20.00")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Course.objects.exists())

    def test_create_with_eur_price_keeps_it_independent(self):
        response = self.create_course(price_czk="100.00", price_eur="8.75")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        course = Course.objects.get(pk=response.data["id"])
        self.assertEqual(course.price, Decimal("100.00"))
        self.assertEqual(course.price_czk, Decimal("100.00"))
        self.assertEqual(course.price_eur, Decimal("8.75"))

    def test_create_without_eur_price_leaves_it_null(self):
        response = self.create_course(price_czk="100.00")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(Course.objects.get(pk=response.data["id"]).price_eur)

    def test_czk_update_changes_both_czk_fields(self):
        course = Course.objects.create(
            owner=self.owner,
            name="Update test course",
            description="Course for updates",
            price=Decimal("10.00"),
            price_czk=Decimal("10.00"),
            price_eur=Decimal("7.00"),
        )

        response = self.client.patch(
            f"{self.url}{course.pk}/",
            {"price_czk": "12.34"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        course.refresh_from_db()
        self.assertEqual(course.price, Decimal("12.34"))
        self.assertEqual(course.price_czk, Decimal("12.34"))
        self.assertEqual(course.price_eur, Decimal("7.00"))

    def test_eur_update_does_not_change_czk_prices(self):
        course = Course.objects.create(
            owner=self.owner,
            name="Update test course",
            description="Course for updates",
            price=Decimal("10.00"),
            price_czk=Decimal("10.00"),
            price_eur=Decimal("7.00"),
        )

        response = self.client.patch(
            f"{self.url}{course.pk}/",
            {"price_eur": "8.25"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        course.refresh_from_db()
        self.assertEqual(course.price, Decimal("10.00"))
        self.assertEqual(course.price_czk, Decimal("10.00"))
        self.assertEqual(course.price_eur, Decimal("8.25"))

    def test_partial_update_preserves_all_omitted_prices(self):
        course = Course.objects.create(
            owner=self.owner,
            name="Update test course",
            description="Course for updates",
            price=Decimal("10.00"),
            price_czk=Decimal("10.00"),
            price_eur=Decimal("7.00"),
        )

        response = self.client.patch(
            f"{self.url}{course.pk}/",
            {"name": "Renamed course"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        course.refresh_from_db()
        self.assertEqual(course.price, Decimal("10.00"))
        self.assertEqual(course.price_czk, Decimal("10.00"))
        self.assertEqual(course.price_eur, Decimal("7.00"))

    def test_explicit_null_clears_eur_price(self):
        course = Course.objects.create(
            owner=self.owner,
            name="Update test course",
            description="Course for updates",
            price=Decimal("10.00"),
            price_czk=Decimal("10.00"),
            price_eur=Decimal("7.00"),
        )

        response = self.client.patch(
            f"{self.url}{course.pk}/",
            {"price_eur": None},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        course.refresh_from_db()
        self.assertIsNone(course.price_eur)
        self.assertEqual(course.price, Decimal("10.00"))
        self.assertEqual(course.price_czk, Decimal("10.00"))

    def test_negative_prices_are_rejected(self):
        for field in ("price", "price_czk", "price_eur"):
            with self.subTest(field=field):
                response = self.create_course(**{field: "-0.01"})
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Course.objects.exists())

    def test_price_with_more_than_two_decimal_places_is_rejected(self):
        response = self.create_course(price_czk="10.001")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Course.objects.exists())

    def test_mismatch_failure_does_not_partially_update_prices(self):
        course = Course.objects.create(
            owner=self.owner,
            name="Update test course",
            description="Course for updates",
            price=Decimal("10.00"),
            price_czk=Decimal("10.00"),
            price_eur=Decimal("7.00"),
        )

        response = self.client.patch(
            f"{self.url}{course.pk}/",
            {"price": "11.00", "price_czk": "12.00"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        course.refresh_from_db()
        self.assertEqual(course.price, Decimal("10.00"))
        self.assertEqual(course.price_czk, Decimal("10.00"))
        self.assertEqual(course.price_eur, Decimal("7.00"))

    def test_database_save_failure_rolls_back_both_czk_fields(self):
        course = Course.objects.create(
            owner=self.owner,
            name="Update test course",
            description="Course for updates",
            price=Decimal("10.00"),
            price_czk=Decimal("10.00"),
            price_eur=Decimal("7.00"),
        )
        original_save = Course.save

        def save_then_fail(instance, *args, **kwargs):
            original_save(instance, *args, **kwargs)
            raise RuntimeError("simulated save failure")

        serializer = CourseSerializer(
            course,
            data={"price_czk": "12.00"},
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

        with patch.object(Course, "save", save_then_fail):
            with self.assertRaises(RuntimeError):
                serializer.save()

        course.refresh_from_db()
        self.assertEqual(course.price, Decimal("10.00"))
        self.assertEqual(course.price_czk, Decimal("10.00"))
        self.assertEqual(course.price_eur, Decimal("7.00"))

    def test_legacy_price_api_remains_compatible_for_create_and_update(self):
        response = self.create_course(price="5.50")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        course = Course.objects.get(pk=response.data["id"])

        update_response = self.client.patch(
            f"{self.url}{course.pk}/",
            {"price": "6.75"},
            format="json",
        )

        self.assertEqual(update_response.status_code, status.HTTP_200_OK)
        course.refresh_from_db()
        self.assertEqual(course.price, Decimal("6.75"))
        self.assertEqual(course.price_czk, Decimal("6.75"))

    def test_course_price_update_preserves_historical_payment_and_purchase(self):
        course = Course.objects.create(
            owner=self.owner,
            name="Purchased course",
            description="Course with historical purchase",
            price=Decimal("10.00"),
            price_czk=Decimal("10.00"),
        )
        buyer = User.objects.create_user(
            email="price-buyer@example.test",
            password="safe-test-password",
        )
        payment = Payment.objects.create(
            user=buyer,
            course=course,
            amount=Decimal("10.00"),
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PAID,
            currency=None,
        )
        purchase = CoursePurchase.objects.create(
            user=buyer,
            course=course,
            payment=payment,
        )

        response = self.client.patch(
            f"{self.url}{course.pk}/",
            {"price_czk": "15.00"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        payment.refresh_from_db()
        purchase.refresh_from_db()
        self.assertEqual(payment.amount, Decimal("10.00"))
        self.assertEqual(payment.status, Payment.PaymentStatus.PAID)
        self.assertIsNone(payment.currency)
        self.assertEqual(purchase.payment_id, payment.pk)
        self.assertEqual(purchase.course_id, course.pk)
        self.assertEqual(purchase.user_id, buyer.pk)
