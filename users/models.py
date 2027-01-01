from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.contrib.auth.models import AbstractUser, BaseUserManager

from materials.models import Course, Lesson


class CustomUserManager(BaseUserManager):
    """Менеджер пользователей с авторизацией по email."""

    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("Email обязателен.")

        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)

        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)

        if not extra_fields.get("is_staff"):
            raise ValueError("Суперпользователь должен иметь is_staff=True.")

        if not extra_fields.get("is_superuser"):
            raise ValueError("Суперпользователь должен иметь is_superuser=True.")

        return self.create_user(
            email=email,
            password=password,
            **extra_fields,
        )


class User(AbstractUser):
    username = None

    email = models.EmailField(
        unique=True,
        verbose_name="Email",
    )
    phone = models.CharField(
        max_length=20,
        blank=True,
        verbose_name="Телефон",
    )
    city = models.CharField(
        max_length=100,
        blank=True,
        verbose_name="Город",
    )
    avatar = models.ImageField(
        upload_to="users/avatars/",
        blank=True,
        null=True,
        verbose_name="Аватар",
    )

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = CustomUserManager()

    def __str__(self):
        return self.email


class Payment(models.Model):
    """Модель платежа пользователя."""

    class Currency(models.TextChoices):
        CZK = "CZK", "CZK"
        EUR = "EUR", "EUR"

    class PaymentStatus(models.TextChoices):
        PENDING = "pending", "Ожидает оплаты"
        PAID = "paid", "Оплачено"
        FAILED = "failed", "Ошибка оплаты"
        CANCELED = "canceled", "Отменено"

    class PaymentMethod(models.TextChoices):
        CASH = "cash", "Наличные"
        TRANSFER = "transfer", "Перевод на счет"
        STRIPE = "stripe", "Stripe"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="payments",
        verbose_name="Пользователь",
    )

    payment_date = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Дата оплаты",
    )

    course = models.ForeignKey(
        Course,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="payments",
        verbose_name="Оплаченный курс",
    )

    lesson = models.ForeignKey(
        Lesson,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="payments",
        verbose_name="Оплаченный урок",
    )

    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        verbose_name="Сумма оплаты",
    )

    currency = models.CharField(
        max_length=3,
        choices=Currency.choices,
        null=True,
        blank=True,
        verbose_name="Валюта",
    )

    payment_url = models.URLField(
        max_length=2000,
        blank=True,
        null=True,
        verbose_name="Ссылка на оплату",
    )

    stripe_session_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="Stripe Session ID",
    )

    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        verbose_name="Способ оплаты",
    )

    status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.PENDING,
        verbose_name="Статус платежа",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["stripe_session_id"],
                condition=models.Q(stripe_session_id__isnull=False)
                & ~models.Q(stripe_session_id=""),
                name="unique_nonempty_stripe_session_id",
            )
        ]

    def __str__(self):
        return f"{self.user.email} — {self.amount}"


class Subscription(models.Model):
    """Подписка пользователя на обновления курса."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="subscriptions",
        verbose_name="Пользователь",
    )

    course = models.ForeignKey(
        Course,
        on_delete=models.CASCADE,
        related_name="subscriptions",
        verbose_name="Курс",
    )

    class Meta:
        unique_together = ("user", "course")
        verbose_name = "Подписка"
        verbose_name_plural = "Подписки"

    def __str__(self):
        return f"{self.user.email} — {self.course.name}"


class CoursePurchase(models.Model):
    """Покупка курса с постоянным доступом."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="course_purchases",
        verbose_name="Пользователь",
    )

    course = models.ForeignKey(
        Course,
        on_delete=models.PROTECT,
        related_name="purchases",
        verbose_name="Купленный курс",
    )

    payment = models.OneToOneField(
        Payment,
        on_delete=models.PROTECT,
        related_name="course_purchase",
        null=True,
        blank=True,
        verbose_name="Платёж",
    )

    class AccessStatus(models.TextChoices):
        ACTIVE = "active", "Доступ предоставлен"
        REVOKED = "revoked", "Доступ отозван"

    status = models.CharField(
        max_length=10,
        choices=AccessStatus.choices,
        default=AccessStatus.ACTIVE,
        verbose_name="Статус доступа",
    )

    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="granted_course_access",
        verbose_name="Кем предоставлен доступ",
    )

    purchased_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Дата покупки",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "course"],
                name="unique_user_course_purchase",
            )
        ]
        verbose_name = "Покупка курса"
        verbose_name_plural = "Покупки курсов"

    def clean(self):
        super().clean()

        if not self.payment_id:
            return

        payment = self.payment
        if payment.status != Payment.PaymentStatus.PAID:
            raise ValidationError(
                {"payment": "Покупку можно создать только после подтверждения оплаты."}
            )
        if payment.user_id != self.user_id:
            raise ValidationError(
                {"payment": "Платёж должен принадлежать покупателю курса."}
            )
        if payment.course_id != self.course_id:
            raise ValidationError(
                {"payment": "Платёж должен относиться к покупаемому курсу."}
            )

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user.email} — {self.course.name}"
