from django.db.models import F, Q
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics, viewsets
from rest_framework.filters import OrderingFilter
from rest_framework.permissions import SAFE_METHODS, IsAuthenticated

from users.filters import PaymentFilter
from users.models import CoursePurchase, Payment, Subscription
from users.permissions import IsModerator, IsOwner

from .access import is_moderator
from .models import Course, Lesson
from .paginators import CustomPagination
from .serializers import (
    CourseSerializer,
    LessonSerializer,
    PaymentSerializer,
)
from .tasks import send_course_update_email


def readable_lessons(request):
    """Уроки, содержимое которых пользователь может читать."""
    lessons = Lesson.objects.order_by("id")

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
