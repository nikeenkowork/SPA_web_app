from django.contrib.auth.models import Group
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

    def test_purchased_filter_returns_only_courses_with_paid_purchase(self):
        pending_course = Course.objects.create(
            name="Pending course",
            description="Not purchased yet",
            price=100,
            owner=self.owner,
            is_published=True,
        )
        pending_payment = Payment.objects.create(
            user=self.buyer,
            course=pending_course,
            amount=100,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PAID,
        )
        CoursePurchase.objects.create(
            user=self.buyer,
            course=pending_course,
            payment=pending_payment,
        )
        Payment.objects.filter(pk=pending_payment.pk).update(
            status=Payment.PaymentStatus.PENDING
        )

        canceled_course = Course.objects.create(
            name="Canceled course",
            description="Payment was canceled",
            price=100,
            owner=self.owner,
            is_published=True,
        )
        canceled_payment = Payment.objects.create(
            user=self.buyer,
            course=canceled_course,
            amount=100,
            payment_method=Payment.PaymentMethod.STRIPE,
            status=Payment.PaymentStatus.PAID,
        )
        CoursePurchase.objects.create(
            user=self.buyer,
            course=canceled_course,
            payment=canceled_payment,
        )
        Payment.objects.filter(pk=canceled_payment.pk).update(
            status=Payment.PaymentStatus.CANCELED
        )

        self.login(self.buyer)
        response = self.client.get("/api/courses/?purchased=true")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        ids = [course["id"] for course in response.data["results"]]
        self.assertEqual(ids, [self.course.id])
        self.assertEqual(len(ids), len(set(ids)))

    def test_purchased_filter_excludes_free_owned_and_moderator_access(self):
        free_course = Course.objects.create(
            name="Free course",
            description="Available without purchase",
            price=0,
            owner=self.owner,
            is_published=True,
        )
        Lesson.objects.create(
            course=free_course,
            owner=self.owner,
            name="Free lesson",
            description="Open lesson",
            video_url=VIDEO_URL,
        )
        owned_course = Course.objects.create(
            name="Owned course",
            description="Owned but not purchased",
            price=100,
            owner=self.buyer,
            is_published=True,
        )
        Lesson.objects.create(
            course=owned_course,
            owner=self.buyer,
            name="Owned lesson",
            description="Owner access",
            video_url=VIDEO_URL,
        )

        moderator = self.make_user("moderator-filter@example.com")
        moderators, _ = Group.objects.get_or_create(name="Модераторы")
        moderator.groups.add(moderators)

        for user in (self.stranger, self.buyer, moderator):
            with self.subTest(user=user.email):
                self.login(user)
                response = self.client.get("/api/courses/?purchased=true")
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                ids = [course["id"] for course in response.data["results"]]
                self.assertNotIn(free_course.id, ids)
                self.assertNotIn(owned_course.id, ids)
                if user != self.buyer:
                    self.assertEqual(ids, [])

    def test_purchased_filter_requires_authentication(self):
        self.client.force_authenticate(user=None)

        response = self.client.get("/api/courses/?purchased=true")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_purchased_filter_keeps_pagination_and_returns_all_courses_once(self):
        purchased_ids = {self.course.id}
        for number in range(11):
            course = Course.objects.create(
                name=f"Purchased course {number}",
                description="Purchased course for pagination",
                price=100,
                owner=self.owner,
                is_published=True,
            )
            payment = Payment.objects.create(
                user=self.buyer,
                course=course,
                amount=100,
                payment_method=Payment.PaymentMethod.TRANSFER,
                status=Payment.PaymentStatus.PAID,
            )
            CoursePurchase.objects.create(
                user=self.buyer,
                course=course,
                payment=payment,
            )
            purchased_ids.add(course.id)

        self.login(self.buyer)
        response = self.client.get("/api/courses/?purchased=true&page_size=4")
        collected = []
        while True:
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            collected.extend(course["id"] for course in response.data["results"])
            if not response.data["next"]:
                break
            response = self.client.get(response.data["next"])

        self.assertEqual(set(collected), purchased_ids)
        self.assertEqual(len(collected), len(purchased_ids))

    def test_courses_list_without_purchased_filter_keeps_catalog_behavior(self):
        self.login(self.stranger)

        response = self.client.get("/api/courses/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn(self.course.id, [course["id"] for course in response.data["results"]])

    def test_authenticated_user_can_access_published_free_course(self):
        free_course = Course.objects.create(
            name="Free course",
            description="Open course",
            price=0,
            owner=self.owner,
            is_published=True,
        )
        Lesson.objects.create(
            course=free_course,
            owner=self.owner,
            name="Free lesson",
            description="Open lesson",
            video_url=VIDEO_URL,
        )

        self.login(self.stranger)
        response = self.client.post(
            "/api/payments/create/",
            {"course": free_course.id, "currency": "czk"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(response.data["access_granted"])
        response = self.client.get(f"/api/courses/{free_course.id}/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data["lessons"]), 1)

    def test_authenticated_user_can_access_lessons_of_published_free_course(self):
        free_course = Course.objects.create(
            name="Free course",
            description="Open course",
            price=0,
            owner=self.owner,
            is_published=True,
        )
        free_lesson = Lesson.objects.create(
            course=free_course,
            owner=self.owner,
            name="Free lesson",
            description="Open lesson",
            video_url=VIDEO_URL,
        )

        self.login(self.stranger)
        self.client.post(
            "/api/payments/create/",
            {"course": free_course.id, "currency": "czk"},
            format="json",
        )
        list_response = self.client.get("/api/lessons/")
        detail_response = self.client.get(f"/api/lessons/{free_lesson.id}/")

        self.assertEqual(list_response.status_code, status.HTTP_200_OK)
        self.assertEqual(detail_response.status_code, status.HTTP_200_OK)
        items = list_response.data.get("results", list_response.data)
        self.assertIn(free_lesson.id, [item["id"] for item in items])

    def test_admin_grant_opens_paid_course_and_revocation_removes_access(self):
        purchase = CoursePurchase.objects.create(
            user=self.stranger,
            course=self.course,
            granted_by=self.owner,
        )
        self.login(self.stranger)

        course_response = self.client.get(self.course_url)
        lesson_response = self.client.get(self.lesson_url)
        self.assertEqual(course_response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(course_response.data["lessons"]), 1)
        self.assertEqual(lesson_response.status_code, status.HTTP_200_OK)

        CoursePurchase.objects.filter(pk=purchase.pk).update(
            status=CoursePurchase.AccessStatus.REVOKED
        )
        lesson_response = self.client.get(self.lesson_url)
        self.assertEqual(lesson_response.status_code, status.HTTP_404_NOT_FOUND)

    def test_unauthenticated_user_cannot_access_course_or_lesson_content(self):
        free_course = Course.objects.create(
            name="Free course",
            description="Open course",
            price=0,
            owner=self.owner,
            is_published=True,
        )
        free_lesson = Lesson.objects.create(
            course=free_course,
            owner=self.owner,
            name="Free lesson",
            description="Open lesson",
            video_url=VIDEO_URL,
        )

        self.client.force_authenticate(user=None)
        course_response = self.client.get(f"/api/courses/{free_course.id}/")
        lesson_response = self.client.get(f"/api/lessons/{free_lesson.id}/")

        self.assertEqual(course_response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(lesson_response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_paid_course_content_is_hidden_without_purchase(self):
        self.login(self.stranger)

        course_response = self.client.get(self.course_url)
        lesson_response = self.client.get(self.lesson_url)

        # Published paid course metadata remains discoverable; its lessons do not.
        self.assertEqual(course_response.status_code, status.HTTP_200_OK)
        self.assertNotIn("lessons", course_response.data)
        self.assertEqual(lesson_response.status_code, status.HTTP_404_NOT_FOUND)

    def test_pending_payment_does_not_grant_course_access(self):
        Payment.objects.filter(user=self.buyer, course=self.course).update(
            status=Payment.PaymentStatus.PENDING
        )

        self.login(self.buyer)
        course_response = self.client.get(self.course_url)
        lesson_response = self.client.get(self.lesson_url)

        self.assertNotIn("lessons", course_response.data)
        self.assertEqual(lesson_response.status_code, status.HTTP_404_NOT_FOUND)

    def test_paid_course_with_paid_purchase_grants_course_and_lesson_access(self):
        self.login(self.buyer)

        course_response = self.client.get(self.course_url)
        lesson_response = self.client.get(self.lesson_url)

        self.assertEqual(course_response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(course_response.data["lessons"]), 1)
        self.assertEqual(lesson_response.status_code, status.HTTP_200_OK)

    def test_free_course_access_does_not_allow_course_edit_or_delete(self):
        free_course = Course.objects.create(
            name="Free course",
            description="Open course",
            price=0,
            owner=self.owner,
            is_published=True,
        )
        self.login(self.stranger)

        edit_response = self.client.patch(
            f"/api/courses/{free_course.id}/", {"name": "Changed"}, format="json"
        )
        delete_response = self.client.delete(f"/api/courses/{free_course.id}/")

        self.assertEqual(edit_response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(delete_response.status_code, status.HTTP_404_NOT_FOUND)
        free_course.refresh_from_db()
        self.assertEqual(free_course.name, "Free course")

    def test_owner_can_manage_unpublished_course(self):
        self.login(self.owner)

        response = self.client.patch(
            self.course_url, {"name": "Owner updated"}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_moderator_can_read_and_manage_unpublished_course(self):
        moderator = self.make_user("moderator@example.com")
        group, _ = Group.objects.get_or_create(name="Модераторы")
        moderator.groups.add(group)
        self.course.is_published = False
        self.course.save(update_fields=["is_published"])
        self.login(moderator)

        read_response = self.client.get(self.course_url)
        edit_response = self.client.patch(
            self.course_url, {"name": "Moderator updated"}, format="json"
        )

        self.assertEqual(read_response.status_code, status.HTTP_200_OK)
        self.assertEqual(edit_response.status_code, status.HTTP_200_OK)

    def test_unpublished_free_course_is_not_open_to_other_users(self):
        unpublished = Course.objects.create(
            name="Unpublished free course",
            description="Not open yet",
            price=0,
            owner=self.owner,
            is_published=False,
        )
        lesson = Lesson.objects.create(
            course=unpublished,
            owner=self.owner,
            name="Unpublished lesson",
            description="Not open yet",
            video_url=VIDEO_URL,
        )
        self.login(self.stranger)

        course_response = self.client.get(f"/api/courses/{unpublished.id}/")
        lesson_response = self.client.get(f"/api/lessons/{lesson.id}/")

        self.assertEqual(course_response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(lesson_response.status_code, status.HTTP_404_NOT_FOUND)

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
