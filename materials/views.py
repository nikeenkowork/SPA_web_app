from django.db.models import F, Q
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics, status, viewsets
from rest_framework.filters import OrderingFilter
from rest_framework.permissions import SAFE_METHODS, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from django.shortcuts import get_object_or_404
from django.utils import timezone

from users.filters import PaymentFilter
from users.models import CoursePurchase, Payment, Subscription
from users.permissions import IsModerator, IsOwner

from .access import has_course_access, is_moderator
from .models import Course, Lesson, LessonProgress
from .paginators import CustomPagination
from .serializers import (
    CourseSerializer,
    LessonSerializer,
    PaymentSerializer,
)
from .tasks import send_course_update_email


def readable_lessons(request):
    """Уроки, содержимое которых пользователь может читать."""
    lessons = Lesson.objects.order_by("position", "id")

    if is_moderator(request):
        return lessons

    user = request.user
    if not user.is_authenticated:
        return lessons.none()

    verified_course_ids = CoursePurchase.objects.filter(
        user=user,
        status=CoursePurchase.AccessStatus.ACTIVE,
    ).filter(
        Q(payment__isnull=True)
        | Q(
            payment__user=user,
            payment__status=Payment.PaymentStatus.PAID,
            payment__course_id=F("course_id"),
        )
    ).values("course_id")

    return lessons.filter(
        Q(owner=user)
        | Q(course__owner=user)
        | Q(course__is_published=True, course__price__lte=0)
        | Q(course_id__in=verified_course_ids)
    ).distinct()


class CourseViewSet(viewsets.ModelViewSet):
    """CRUD курсов."""

    serializer_class = CourseSerializer
    pagination_class = CustomPagination

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Course.objects.none()

        courses = Course.objects.order_by("id")
        user = self.request.user

        if (
            self.action == "list"
            and self.request.query_params.get("purchased", "").lower() == "true"
        ):
            purchased_course_ids = CoursePurchase.objects.filter(
                user=user,
                status=CoursePurchase.AccessStatus.ACTIVE,
            ).filter(
                Q(payment__isnull=True)
                | Q(
                    payment__user=user,
                    payment__status=Payment.PaymentStatus.PAID,
                    payment__course_id=F("course_id"),
                )
            ).values("course_id")
            return courses.filter(pk__in=purchased_course_ids).distinct()

        if is_moderator(self.request):
            return courses

        if self.action in ("list", "retrieve"):
            return courses.filter(
                Q(owner=user)
                | Q(purchases__user=user, purchases__status=CoursePurchase.AccessStatus.ACTIVE)
                | Q(is_published=True)
            ).distinct()

        return courses.filter(owner=user)

    def get_permissions(self):
        permission_classes = [IsAuthenticated]

        if self.action not in ("list", "retrieve", "create"):
            permission_classes.append(IsModerator | IsOwner)

        return [permission() for permission in permission_classes]

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)

    def perform_update(self, serializer):
        course = serializer.save()

        subscriptions = Subscription.objects.filter(course=course).select_related(
            "user"
        )

        for subscription in subscriptions:
            send_course_update_email.delay(
                subscription.user.email,
                course.name,
            )


class LessonListCreateView(generics.ListCreateAPIView):
    """Список и создание уроков."""

    serializer_class = LessonSerializer
    pagination_class = CustomPagination
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Lesson.objects.none()

        return readable_lessons(self.request)

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)


class LessonRetrieveUpdateDestroyView(generics.RetrieveUpdateDestroyAPIView):
    """Просмотр, изменение и удаление урока."""

    serializer_class = LessonSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Lesson.objects.none()

        if self.request.method in SAFE_METHODS:
            return readable_lessons(self.request)

        return Lesson.objects.all()

    def get_permissions(self):
        permission_classes = [IsAuthenticated]

        if self.request.method not in SAFE_METHODS:
            permission_classes.append(IsModerator | IsOwner)

        return [permission() for permission in permission_classes]


class CourseProgressView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, course_id):
        course = get_object_or_404(Course, pk=course_id)
        if not has_course_access(request, course):
            return Response({"detail": "\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u043a\u0443\u0440\u0441\u0443."}, status=status.HTTP_404_NOT_FOUND)
        lessons = list(course.lessons.all())
        progress = {
            item.lesson_id: item.is_completed
            for item in LessonProgress.objects.filter(user=request.user, lesson__course=course)
        }
        completed_ids = [lesson.id for lesson in lessons if progress.get(lesson.id, False)]
        next_lesson = next((lesson for lesson in lessons if not progress.get(lesson.id, False)), None)
        total = len(lessons)
        return Response({
            "course_id": course.id,
            "total_lessons": total,
            "completed_lessons": len(completed_ids),
            "progress_percent": round(len(completed_ids) * 100 / total) if total else 0,
            "completed_lesson_ids": completed_ids,
            "next_lesson_id": next_lesson.id if next_lesson else None,
            "lessons": [{"id": lesson.id, "name": lesson.name,
                         "position": lesson.position,
                         "is_completed": progress.get(lesson.id, False)} for lesson in lessons],
        })


class LessonCompleteView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, lesson_id):
        lesson = get_object_or_404(readable_lessons(request).select_related("course"), pk=lesson_id)
        if not has_course_access(request, lesson.course):
            return Response({"detail": "\u041d\u0435\u0442 \u0434\u043e\u0441\u0442\u0443\u043f\u0430 \u043a \u043a\u0443\u0440\u0441\u0443."}, status=status.HTTP_404_NOT_FOUND)
        progress, _ = LessonProgress.objects.get_or_create(
            user=request.user,
            lesson=lesson,
            defaults={"is_completed": True, "completed_at": timezone.now()},
        )
        if not progress.is_completed:
            progress.is_completed = True
            progress.completed_at = timezone.now()
            progress.save(update_fields=["is_completed", "completed_at"])
        return Response({"lesson_id": lesson.id, "is_completed": True,
                         "completed_at": progress.completed_at}, status=status.HTTP_200_OK)


class PaymentListView(generics.ListAPIView):
    """Список собственных платежей, для staff всех."""

    serializer_class = PaymentSerializer
    permission_classes = [IsAuthenticated]

    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = PaymentFilter
    ordering_fields = ["payment_date"]
    ordering = ["-payment_date"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Payment.objects.none()

        if self.request.user.is_staff:
            return Payment.objects.all()

        return Payment.objects.filter(user=self.request.user)
