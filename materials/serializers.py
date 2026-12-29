from rest_framework import serializers

from users.models import Payment, Subscription

from .access import has_course_access, is_moderator
from .models import Course, Lesson
from .validators import validate_youtube_url


class LessonSerializer(serializers.ModelSerializer):
    """Сериализатор для модели урока."""

    video_url = serializers.URLField(
        validators=[validate_youtube_url],
    )

    class Meta:
        model = Lesson
        fields = "__all__"
        read_only_fields = ["owner"]

    def validate_course(self, course):
        request = self.context["request"]

        if (
            course is not None
            and course.owner_id != request.user.id
            and not is_moderator(request)
        ):
            raise serializers.ValidationError(
                "Нельзя добавлять уроки в чужой курс."
            )

        return course


class CourseSerializer(serializers.ModelSerializer):
    """Сериализатор для модели курса."""

    lessons_count = serializers.SerializerMethodField()
    lessons = LessonSerializer(many=True, read_only=True)
    is_subscribed = serializers.SerializerMethodField()

    class Meta:
        model = Course
        fields = [
            "id",
            "name",
            "price",
            "description",
            "is_published",
            "lessons_count",
            "lessons",
            "is_subscribed",
        ]

    def get_lessons_count(self, obj) -> int:
        """Возвращает количество уроков в курсе."""
        return obj.lessons.count()

    def get_is_subscribed(self, obj) -> bool:
        """Проверяет подписку текущего пользователя на курс."""
        user = self.context["request"].user

        if not user.is_authenticated:
            return False

        return Subscription.objects.filter(user=user, course=obj).exists()

    def to_representation(self, instance):
        data = super().to_representation(instance)

        if not has_course_access(self.context["request"], instance):
            data.pop("lessons", None)

        return data


class PaymentSerializer(serializers.ModelSerializer):
    """Сериализатор для модели платежа."""

    class Meta:
        model = Payment
        fields = [
            "id",
            "user",
            "payment_date",
            "course",
            "lesson",
            "amount",
            "payment_url",
            "payment_method",
            "status",
        ]
