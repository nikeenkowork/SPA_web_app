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

from .interactive_views import LessonBlocksView, LessonBlockEditorView, LessonQuizAnswerView, FreeCourseEnrollView

router = DefaultRouter()
router.register("courses", CourseViewSet, basename="course")


urlpatterns = [
    path("", include(router.urls)),
    path("courses/<int:course_id>/enroll/", FreeCourseEnrollView.as_view(), name="free-course-enroll"),
    path("courses/<int:course_id>/progress/", CourseProgressView.as_view(), name="course-progress"),
    path(
        "lessons/",
        LessonListCreateView.as_view(),
        name="lesson-list-create",
    ),
    path("lessons/<int:lesson_id>/blocks/", LessonBlocksView.as_view(), name="lesson-blocks"),
    path("lessons/<int:lesson_id>/blocks/edit/", LessonBlockEditorView.as_view(), name="lesson-block-editor"),
    path("lessons/<int:lesson_id>/quiz/", LessonQuizAnswerView.as_view(), name="lesson-quiz-answer"),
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
