from django.db import IntegrityError, transaction
from rest_framework import status
from rest_framework.test import APITestCase

from materials.models import Course, Lesson, LessonProgress
from users.models import CoursePurchase, Payment, User


class LearningProgressTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(email="owner-learning@example.com", password="password123")
        self.student = User.objects.create_user(email="student-learning@example.com", password="password123")
        self.other = User.objects.create_user(email="other-learning@example.com", password="password123")
        self.course = Course.objects.create(owner=self.owner, name="Course", description="Description", price=120, is_published=True)
        self.lessons = [Lesson.objects.create(owner=self.owner, course=self.course, name=f"Lesson {i}", description="Lesson text", theory="Theory text", code_example="print(1)", exercise="Try it", video_url="https://www.youtube.com/watch?v=test123", position=i) for i in range(1, 4)]
        self.payment = Payment.objects.create(user=self.student, course=self.course, amount=120, payment_method=Payment.PaymentMethod.TRANSFER, status=Payment.PaymentStatus.PAID)
        self.purchase = CoursePurchase.objects.create(user=self.student, course=self.course, payment=self.payment)
        self.client.force_authenticate(self.student)

    def test_individual_lesson_page_is_served_and_has_client_shell(self):
        response = self.client.get(f"/lessons/{self.lessons[0].id}/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertContains(response, "complete")
        self.assertContains(response, "curriculum")

    def test_lesson_detail_requires_course_access(self):
        self.client.force_authenticate(self.other)
        response = self.client.get(f"/api/lessons/{self.lessons[0].id}/")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertNotIn("Lesson text", str(response.data))

    def test_lesson_detail_returns_theory_code_exercise_and_external_video_url(self):
        response = self.client.get(f"/api/lessons/{self.lessons[0].id}/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["theory"], "Theory text")
        self.assertEqual(response.data["code_example"], "print(1)")
        self.assertEqual(response.data["exercise"], "Try it")
        self.assertIn("youtube.com", response.data["video_url"])

    def test_completion_and_course_percentage_are_persisted_and_idempotent(self):
        url = f"/api/lessons/{self.lessons[0].id}/complete/"
        self.assertEqual(self.client.post(url, {}, format="json").status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.post(url, {}, format="json").status_code, status.HTTP_200_OK)
        self.assertEqual(LessonProgress.objects.filter(user=self.student, lesson=self.lessons[0]).count(), 1)
        progress = LessonProgress.objects.get(user=self.student, lesson=self.lessons[0])
        self.assertTrue(progress.is_completed)
        self.assertIsNotNone(progress.completed_at)
        response = self.client.get(f"/api/courses/{self.course.id}/progress/")
        self.assertEqual(response.data["progress_percent"], 33)
        self.assertEqual(response.data["next_lesson_id"], self.lessons[1].id)

    def test_progress_records_are_unique_per_user_and_lesson(self):
        LessonProgress.objects.create(user=self.student, lesson=self.lessons[0], is_completed=True)
        with self.assertRaises(IntegrityError), transaction.atomic():
            LessonProgress.objects.create(user=self.student, lesson=self.lessons[0])

    def test_progress_is_isolated_between_users(self):
        LessonProgress.objects.create(user=self.student, lesson=self.lessons[0], is_completed=True)
        self.client.force_authenticate(self.other)
        response = self.client.get(f"/api/courses/{self.course.id}/progress/")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(LessonProgress.objects.filter(user=self.other).count(), 0)

    def test_revoked_access_blocks_lesson_and_progress_updates(self):
        CoursePurchase.objects.filter(pk=self.purchase.pk).update(status=CoursePurchase.AccessStatus.REVOKED)
        self.assertEqual(self.client.get(f"/api/lessons/{self.lessons[0].id}/").status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(self.client.post(f"/api/lessons/{self.lessons[0].id}/complete/").status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(self.client.get(f"/api/courses/{self.course.id}/progress/").status_code, status.HTTP_404_NOT_FOUND)

    def test_published_free_enrollment_creates_no_payment_for_regular_user(self):
        free = Course.objects.create(owner=self.owner, name="Free course", description="", price=0, is_published=True)
        response = self.client.post("/api/payments/create/", {"course": free.id, "currency": "czk"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        purchase = CoursePurchase.objects.get(user=self.student, course=free)
        self.assertEqual(purchase.status, CoursePurchase.AccessStatus.ACTIVE)
        self.assertIsNone(purchase.payment)
        self.assertFalse(Payment.objects.filter(user=self.student, course=free).exists())
