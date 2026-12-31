from decimal import Decimal

from django.core.exceptions import ValidationError
from rest_framework import status
from rest_framework.test import APITestCase

from materials.models import Course
from users.models import CoursePurchase, Payment, User


class PaymentAccessTests(APITestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(
            email="payment-a@example.com",
            password="safe-test-password",
        )
        self.user_b = User.objects.create_user(
            email="payment-b@example.com",
            password="safe-test-password",
        )
        self.admin = User.objects.create_superuser(
            email="payment-admin@example.com",
            password="safe-test-password",
        )
        self.course = Course.objects.create(
            owner=self.user_a,
            name="Test course",
            description="Isolated test course",
            price=Decimal("20.00"),
        )
        self.payment_a = self.create_payment(self.user_a, "cs_test_a")
        self.payment_b = self.create_payment(self.user_b, "cs_test_b")

    def create_payment(self, user, session_id):
        return Payment.objects.create(
            user=user,
            course=self.course,
            amount=Decimal("20.00"),
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PENDING,
            stripe_session_id=session_id,
            payment_url="https://checkout.stripe.com/test",
        )

    def test_user_lists_only_own_payments_even_with_query_parameters(self):
        self.client.force_authenticate(self.user_a)

        response = self.client.get(
            "/api/payments/",
            {"user": self.user_b.id, "course": self.course.id},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        payment_ids = {row["id"] for row in response.data["results"]}
        self.assertEqual(payment_ids, {self.payment_a.id})
        self.assertNotIn("stripe_session_id", response.data["results"][0])

    def test_user_cannot_retrieve_another_users_payment_by_id(self):
        self.client.force_authenticate(self.user_a)

        response = self.client.get(f"/api/payments/{self.payment_b.id}/")

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_unauthenticated_user_cannot_list_payments(self):
        response = self.client.get("/api/payments/")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_staff_can_list_all_payments(self):
        self.client.force_authenticate(self.admin)

        response = self.client.get("/api/payments/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        payment_ids = {row["id"] for row in response.data["results"]}
        self.assertEqual(payment_ids, {self.payment_a.id, self.payment_b.id})


class UserAdministrationTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="account@example.com",
            password="safe-test-password",
            phone="111",
        )
        self.other_user = User.objects.create_user(
            email="private@example.com",
            password="safe-test-password",
            phone="222",
        )
        self.admin = User.objects.create_superuser(
            email="account-admin@example.com",
            password="safe-test-password",
        )

    def test_regular_user_cannot_list_users(self):
        self.client.force_authenticate(self.user)

        response = self.client.get("/api/users/")

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_regular_user_cannot_retrieve_another_user(self):
        self.client.force_authenticate(self.user)

        response = self.client.get(f"/api/users/{self.other_user.id}/")

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_regular_user_can_view_and_update_own_profile(self):
        self.client.force_authenticate(self.user)

        response = self.client.get(f"/api/users/{self.user.id}/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        response = self.client.patch(
            f"/api/users/{self.user.id}/",
            {"city": "Budapest"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertEqual(self.user.city, "Budapest")

    def test_staff_can_manage_users(self):
        self.client.force_authenticate(self.admin)

        response = self.client.get("/api/users/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 3)

    def test_registration_and_jwt_authentication_still_work(self):
        registration = self.client.post(
            "/api/register/",
            {
                "email": "new-account@example.com",
                "password": "another-safe-password",
            },
            format="json",
        )
        self.assertEqual(registration.status_code, status.HTTP_201_CREATED)

        token_response = self.client.post(
            "/api/token/",
            {
                "email": "new-account@example.com",
                "password": "another-safe-password",
            },
            format="json",
        )
        self.assertEqual(token_response.status_code, status.HTTP_200_OK)
        self.assertIn("access", token_response.data)
        self.assertIn("refresh", token_response.data)

        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {token_response.data['access']}"
        )
        payment_response = self.client.get("/api/payments/")
        self.assertEqual(payment_response.status_code, status.HTTP_200_OK)


class CourseOwnershipTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            email="course-owner@example.com",
            password="safe-test-password",
        )
        self.other_user = User.objects.create_user(
            email="course-reader@example.com",
            password="safe-test-password",
        )
        self.course = Course.objects.create(
            owner=self.owner,
            name="Private course",
            description="Course owner data",
            price=Decimal("10.00"),
        )
        self.other_course = Course.objects.create(
            owner=self.other_user,
            name="Another course",
            description="Separate course",
            price=Decimal("15.00"),
        )

    def test_course_owner_can_manage_course(self):
        self.client.force_authenticate(self.owner)

        response = self.client.patch(
            f"/api/courses/{self.course.id}/",
            {"name": "Updated course"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.course.refresh_from_db()
        self.assertEqual(self.course.name, "Updated course")

    def test_other_user_cannot_retrieve_restricted_course(self):
        self.client.force_authenticate(self.other_user)

        response = self.client.get(f"/api/courses/{self.course.id}/")

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_unauthenticated_user_cannot_access_course_details(self):
        response = self.client.get(f"/api/courses/{self.course.id}/")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_purchase_records_have_no_public_api_route(self):
        self.client.force_authenticate(self.other_user)

        response = self.client.get("/api/course-purchases/")

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_unpaid_payment_cannot_create_course_purchase(self):
        payment = Payment.objects.create(
            user=self.owner,
            course=self.course,
            amount=self.course.price,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PENDING,
        )

        with self.assertRaises(ValidationError):
            CoursePurchase.objects.create(
                user=self.owner,
                course=self.course,
                payment=payment,
            )

    def test_purchase_requires_payment_owner_and_course_to_match(self):
        payment = Payment.objects.create(
            user=self.owner,
            course=self.course,
            amount=self.course.price,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PAID,
        )

        with self.assertRaises(ValidationError):
            CoursePurchase.objects.create(
                user=self.other_user,
                course=self.course,
                payment=payment,
            )

        with self.assertRaises(ValidationError):
            CoursePurchase.objects.create(
                user=self.owner,
                course=self.other_course,
                payment=payment,
            )

    def test_confirmed_payment_can_create_matching_purchase(self):
        payment = Payment.objects.create(
            user=self.owner,
            course=self.course,
            amount=self.course.price,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PAID,
        )

        purchase = CoursePurchase.objects.create(
            user=self.owner,
            course=self.course,
            payment=payment,
        )

        self.assertEqual(purchase.payment_id, payment.id)
