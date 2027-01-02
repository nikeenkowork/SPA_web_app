from decimal import Decimal, InvalidOperation

from django.db import transaction
from rest_framework import serializers

from users.models import Payment, Subscription

from .access import has_course_access, is_moderator
from .models import Course, Lesson, LessonProgress
from .validators import validate_youtube_url


class StrictPriceField(serializers.DecimalField):
    default_error_messages = {
        **serializers.DecimalField.default_error_messages,
        "decimal_places": "Цена должна содержать не более двух знаков после запятой.",
        "invalid": "Введите корректную десятичную цену.",
    }

    def to_internal_value(self, data):
        try:
            value = data if isinstance(data, Decimal) else Decimal(str(data))
        except (InvalidOperation, TypeError, ValueError):
            self.fail("invalid")

        if not value.is_finite():
            self.fail("invalid")
        if value.as_tuple().exponent < -self.decimal_places:
            self.fail("decimal_places")

        return super().to_internal_value(value)


class LessonSerializer(serializers.ModelSerializer):
    """Сериализатор для модели урока."""

    video_url = serializers.URLField(
        validators=[validate_youtube_url],
    )

    class Meta:
        model = Lesson
        exclude = ["interactive_blocks"]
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
    progress_percent = serializers.SerializerMethodField()
    price = StrictPriceField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0"),
        required=False,
    )
    price_czk = StrictPriceField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0"),
        required=False,
    )
    price_eur = StrictPriceField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0"),
        required=False,
        allow_null=True,
    )

    class Meta:
        model = Course
        fields = [
            "id",
            "name",
            "price",
            "price_czk",
            "price_eur",
            "description",
            "is_published",
            "lessons_count",
            "lessons",
            "is_subscribed",
            "progress_percent",
        ]

    def validate(self, attrs):
        legacy_price = attrs.get("price", serializers.empty)
        czk_price = attrs.get("price_czk", serializers.empty)

        if (
            legacy_price is not serializers.empty
            and czk_price is not serializers.empty
            and legacy_price != czk_price
        ):
            raise serializers.ValidationError(
                {"price_czk": "Цена price_czk должна совпадать с legacy-полем price."}
            )

        if legacy_price is serializers.empty and czk_price is serializers.empty:
            if self.instance is None:
                raise serializers.ValidationError(
                    {"price_czk": "Укажите цену в CZK через price или price_czk."}
                )
            return attrs

        synchronized_price = (
            legacy_price if legacy_price is not serializers.empty else czk_price
        )
        attrs["price"] = synchronized_price
        attrs["price_czk"] = synchronized_price
        return attrs

    def create(self, validated_data):
        with transaction.atomic():
            return super().create(validated_data)

    def update(self, instance, validated_data):
        with transaction.atomic():
            return super().update(instance, validated_data)

    def get_lessons_count(self, obj) -> int:
        """Возвращает количество уроков в курсе."""
        return obj.lessons.count()

    def get_progress_percent(self, obj) -> int:
        request = self.context.get("request")
        if not request or not request.user.is_authenticated or not has_course_access(request, obj):
            return 0
        total = obj.lessons.count()
        if not total:
            return 0
        completed = LessonProgress.objects.filter(
            user=request.user, lesson__course=obj, is_completed=True
        ).count()
        return round(completed * 100 / total)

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
