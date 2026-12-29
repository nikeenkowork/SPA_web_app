from rest_framework import status
from rest_framework.test import APITestCase

from materials.models import Course, Lesson
from users.models import CoursePurchase, Payment, User

VIDEO_URL = "https://www.youtube.com/watch?v=test123"


class CourseAccessTests(APITestCase):
    """Доступ покупателя и постороннего пользователя к курсу."""

    def setUp(self):
        self.owner = self.make_user("owner@example.com")
        self.buyer = self.make_user("buyer@example.com")
        self.stranger = self.make_user("stranger@example.com")

        self.course = Course.objects.create(
            name="Плавание",
            description="Курс плавания",
            price=1000,
            owner=self.owner,
            is_published=True,
        )
        self.lesson = Lesson.objects.create(
            course=self.course,
            name="Урок 1",
            description="Введение",
            video_url=VIDEO_URL,
            owner=self.owner,
        )
        payment = Payment.objects.create(
            user=self.buyer,
            course=self.course,
            amount=1000,
            payment_method="transfer",
            status=Payment.PaymentStatus.PAID,
        )
        CoursePurchase.objects.create(
            user=self.buyer,
            course=self.course,
            payment=payment,
        )

        self.course_url = f"/api/courses/{self.course.id}/"
        self.lesson_url = f"/api/lessons/{self.lesson.id}/"

    def make_user(self, email):
        return User.objects.create_user(email=email, password="testpassword123")

    def login(self, user):
        self.client.force_authenticate(user=user)

    def test_buyer_sees_course_lessons(self):
        self.login(self.buyer)
        response = self.client.get(self.course_url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data["lessons"]), 1)

    def test_stranger_sees_published_course_without_lessons(self):
        self.login(self.stranger)
        response = self.client.get(self.course_url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertNotIn("lessons", response.data)

    def test_unpublished_course_hidden_from_stranger_only(self):
        self.course.is_published = False
        self.course.save()

        self.login(self.stranger)
        response = self.client.get(self.course_url)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

        self.login(self.buyer)
        response = self.client.get(self.course_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_buyer_can_read_lesson(self):
        self.login(self.buyer)
        response = self.client.get(self.lesson_url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_stranger_cannot_read_lesson(self):
        self.login(self.stranger)
        response = self.client.get(self.lesson_url)

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_buyer_cannot_change_or_delete_lesson(self):
        self.login(self.buyer)

        response = self.client.patch(
            self.lesson_url, {"name": "Взлом"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

        response = self.client.delete(self.lesson_url)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

        self.lesson.refresh_from_db()
        self.assertEqual(self.lesson.name, "Урок 1")

    def test_buyer_cannot_change_course(self):
        self.login(self.buyer)
        response = self.client.patch(
            self.course_url, {"name": "Взлом"}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_stranger_cannot_add_lesson_to_course(self):
        self.login(self.stranger)
        response = self.client.post(
            "/api/lessons/",
            {
                "course": self.course.id,
                "name": "Чужой урок",
                "description": "Текст",
                "video_url": VIDEO_URL,
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Lesson.objects.count(), 1)

    def test_payments_visible_only_to_their_owner(self):
        for user, expected in ((self.buyer, 1), (self.stranger, 0)):
            self.login(user)
            response = self.client.get("/api/payments/")
            self.assertEqual(response.status_code, status.HTTP_200_OK)

            data = response.data
            items = data["results"] if isinstance(data, dict) else data
            self.assertEqual(len(items), expected)
