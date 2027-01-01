from django.urls import include, path
from rest_framework.routers import DefaultRouter
from users.views import PaymentListView

from .views import (
    CourseViewSet,
    LessonListCreateView,
    LessonRetrieveUpdateDestroyView,
    CourseProgressView,
    LessonCompleteView,
)

router = DefaultRouter()
router.register("courses", CourseViewSet, basename="course")


urlpatterns = [
    path("", include(router.urls)),
    path("courses/<int:course_id>/progress/", CourseProgressView.as_view(), name="course-progress"),
    path(
        "lessons/",
        LessonListCreateView.as_view(),
        name="lesson-list-create",
    ),
    path("lessons/<int:lesson_id>/complete/", LessonCompleteView.as_view(), name="lesson-complete"),
    path(
        "lessons/<int:pk>/",
        LessonRetrieveUpdateDestroyView.as_view(),
        name="lesson-detail",
    ),
    path(
        "payments/",
        PaymentListView.as_view(),
        name="payment-list",
    ),
]
