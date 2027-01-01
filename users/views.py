from datetime import timedelta

import stripe
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import generics, status, viewsets
from rest_framework.filters import OrderingFilter
from rest_framework.generics import ListAPIView
from rest_framework.permissions import AllowAny, IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from materials.models import Course
from materials.serializers import PaymentSerializer

from .filters import PaymentFilter
from .models import CoursePurchase, Payment, Subscription, User
from .serializers import (
    PaymentCreateResponseSerializer,
    PaymentCreateSerializer,
    SubscriptionResponseSerializer,
    SubscriptionSerializer,
    UserRegistrationSerializer,
    UserSerializer,
)
from .services.stripe_service import (
    StripePaymentMismatch,
    amount_to_minor_units,
    construct_webhook_event,
    create_checkout_session,
    process_checkout_session,
    reconcile_checkout_sessions,
    retrieve_checkout_session,
    stripe_field,
)


@method_decorator(csrf_exempt, name="dispatch")
class StripeWebhookView(APIView):
    """Принимает события Stripe, проверяя их подпись по исходному телу."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        if not settings.STRIPE_WEBHOOK_SECRET:
            return Response(
                {"detail": "Stripe webhook is not configured."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        signature = request.headers.get("Stripe-Signature", "")
        try:
            event = construct_webhook_event(request.body, signature)
        except (stripe.SignatureVerificationError, ValueError):
            return Response(
                {"detail": "Invalid Stripe webhook signature or payload."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except ImproperlyConfigured:
            return Response(
                {"detail": "Stripe webhook is not configured."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        if hasattr(event, "to_dict"):
            event = event.to_dict()

        event_type = stripe_field(event, "type")
        if event_type not in {
            "checkout.session.completed",
            "checkout.session.async_payment_succeeded",
        }:
            return Response(status=status.HTTP_200_OK)

        try:
            data = stripe_field(event, "data")
            process_checkout_session(stripe_field(data, "object"))
        except StripePaymentMismatch:
            return Response(
                {"detail": "Stripe Checkout Session does not match a Payment."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(status=status.HTTP_200_OK)


class PaymentListView(ListAPIView):
    """Список платежей."""

    serializer_class = PaymentSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        payments = Payment.objects.all()
        if self.request.user.is_staff:
            return payments
        return payments.filter(user=self.request.user)

    filter_backends = [
        DjangoFilterBackend,
        OrderingFilter,
    ]

    filterset_class = PaymentFilter

    ordering_fields = ["payment_date"]
    ordering = ["-payment_date"]


class UserViewSet(viewsets.ModelViewSet):
    """CRUD пользователей."""

    serializer_class = UserSerializer

    def get_queryset(self):
        if self.request.user.is_staff:
            return User.objects.all()
        return User.objects.filter(pk=self.request.user.pk)

    def get_permissions(self):
        if self.action in {"retrieve", "update", "partial_update"}:
            permission_classes = [IsAuthenticated]
        else:
            permission_classes = [IsAdminUser]
        return [permission() for permission in permission_classes]


class RegistrationView(generics.CreateAPIView):
    """Регистрация пользователя."""

    serializer_class = UserRegistrationSerializer
    permission_classes = [AllowAny]


@extend_schema(
    summary="Добавление или удаление подписки",
    description=(
        "Добавляет подписку пользователя на курс " "или удаляет существующую подписку."
    ),
    request=SubscriptionSerializer,
    responses={
        200: SubscriptionResponseSerializer,
        401: OpenApiResponse(
            description="Пользователь не авторизован.",
        ),
        404: OpenApiResponse(
            description="Курс не найден.",
        ),
    },
)
class SubscriptionView(APIView):
    """Установка и удаление подписки на курс."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        course_id = request.data.get("course")

        course_item = get_object_or_404(
            Course,
            id=course_id,
        )

        subscription = Subscription.objects.filter(
            user=user,
            course=course_item,
        )

        if subscription.exists():
            subscription.delete()
            message = "Подписка удалена"
        else:
            Subscription.objects.create(
                user=user,
                course=course_item,
            )
            message = "Подписка добавлена"

        return Response(
            {"message": message},
        )


@extend_schema(
    summary="Создание платежа через Stripe",
    description=(
        "Создает платеж для выбранного курса через Stripe "
        "и возвращает ссылку на страницу оплаты."
    ),
    request=PaymentCreateSerializer,
    responses={
        201: PaymentCreateResponseSerializer,
        401: OpenApiResponse(
            description="Пользователь не авторизован.",
        ),
        404: OpenApiResponse(
            description="Курс не найден.",
        ),
    },
)
class CreatePaymentView(APIView):
    """Создание платежа через Stripe."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = PaymentCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        course_id = serializer.validated_data["course"]
        currency = (
            Payment.Currency.CZK
            if serializer.validated_data["currency"] == "czk"
            else Payment.Currency.EUR
        )

        # Free enrollment is handled before any Stripe configuration or API calls.
        free_course = get_object_or_404(
            Course.objects.filter(is_published=True), pk=course_id
        )
        if free_course.price <= 0:
            with transaction.atomic():
                free_course = Course.objects.select_for_update().get(pk=free_course.pk)
                if free_course.price > 0:
                    return Response(
                        {"detail": "Course price changed; please retry."},
                        status=status.HTTP_409_CONFLICT,
                    )
                purchase, created = CoursePurchase.objects.get_or_create(
                    user=request.user,
                    course=free_course,
                    defaults={"status": CoursePurchase.AccessStatus.ACTIVE},
                )
                if not created and purchase.status != CoursePurchase.AccessStatus.ACTIVE:
                    purchase.status = CoursePurchase.AccessStatus.ACTIVE
                    purchase.save(update_fields=["status"])
            return Response(
                {
                    "course_purchase_id": purchase.id,
                    "access_granted": True,
                },
                status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
            )

        if not settings.STRIPE_SUCCESS_URL or not settings.STRIPE_CANCEL_URL:
            return Response(
                {"detail": "Stripe Checkout is not configured."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        if not Course.objects.filter(id=course_id, is_published=True).exists():
            return Response(
                {"detail": "Course not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        terminal_without_session = Payment.objects.filter(
            user=request.user,
            course_id=course_id,
            payment_method=Payment.PaymentMethod.STRIPE,
            status__in=(Payment.PaymentStatus.FAILED, Payment.PaymentStatus.CANCELED),
        ).filter(Q(stripe_session_id__isnull=True) | Q(stripe_session_id=""))
        if terminal_without_session.exists():
            return Response(
                {"detail": "A previous payment has an unresolved Checkout Session."},
                status=status.HTTP_409_CONFLICT,
            )

        previous_payments = Payment.objects.filter(
            user=request.user,
            course_id=course_id,
            payment_method=Payment.PaymentMethod.STRIPE,
        ).exclude(status=Payment.PaymentStatus.PAID).exclude(
            stripe_session_id__isnull=True
        ).exclude(stripe_session_id="")
        try:
            reusable_session = reconcile_checkout_sessions(
                list(previous_payments), currency.lower()
            )
        except StripePaymentMismatch:
            return Response(
                {"detail": "A previous Checkout Session must be resolved before another payment."},
                status=status.HTTP_409_CONFLICT,
            )
        except stripe.StripeError:
            return Response(
                {"detail": "Stripe Checkout status is temporarily unavailable."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        with transaction.atomic():
            course = get_object_or_404(
                Course.objects.select_for_update(),
                id=course_id,
                is_published=True,
            )

            if request.user.course_purchases.filter(course=course).exists():
                return Response(
                    {"detail": "Курс уже куплен."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if Payment.objects.filter(
                user=request.user,
                course=course,
                status=Payment.PaymentStatus.PAID,
            ).exists():
                return Response(
                    {"detail": "Для этого курса уже подтверждён платёж."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if reusable_session is not None:
                payment = Payment.objects.select_for_update().get(
                    pk=reusable_session[0].pk,
                    user=request.user,
                    course=course,
                )
            else:
                payment = None

            pending_payments = Payment.objects.select_for_update().filter(
                    user=request.user,
                    course=course,
                    status=Payment.PaymentStatus.PENDING,
                    currency__in=(Payment.Currency.CZK, Payment.Currency.EUR),
                )
            if payment is None:
                payment = pending_payments.filter(currency=currency).order_by("-pk").first()

            if payment is None and pending_payments.exists():
                return Response(
                    {
                        "detail": (
                            "Для этого курса уже ожидается платёж в другой валюте. "
                            "Завершите или дождитесь истечения текущей сессии."
                        )
                    },
                    status=status.HTTP_409_CONFLICT,
                )

            if payment is None:
                amount = (
                    course.price_czk
                    if currency == Payment.Currency.CZK
                    else course.price_eur
                )
                try:
                    amount_to_minor_units(amount, allow_zero=True)
                except StripePaymentMismatch:
                    return Response(
                        {"detail": "Цена курса для выбранной валюты не настроена или некорректна."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if amount == 0:
                    return Response(
                        {"detail": "Бесплатный курс не требует оплаты."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                payment = Payment.objects.create(
                    user=request.user,
                    course=course,
                    amount=amount,
                    currency=currency,
                    payment_method=Payment.PaymentMethod.STRIPE,
                    status=Payment.PaymentStatus.PENDING,
                )

        if payment.stripe_session_id:
            try:
                session = retrieve_checkout_session(payment.stripe_session_id)
            except stripe.StripeError:
                return Response(
                    {"detail": "Stripe Checkout status is temporarily unavailable."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            if (
                not session
                or stripe_field(session, "id") != payment.stripe_session_id
                or stripe_field(session, "status") != "open"
                or not stripe_field(session, "url")
            ):
                return Response(
                    {"detail": "The existing Checkout Session is no longer payable."},
                    status=status.HTTP_409_CONFLICT,
                )
            return Response(
                {
                    "payment_id": payment.id,
                    "payment_url": stripe_field(session, "url"),
                    "session_id": stripe_field(session, "id"),
                    "currency": payment.currency.lower(),
                },
                status=status.HTTP_200_OK,
            )

        # Stripe may prune API v1 idempotency keys after at least 24 hours.
        # Once this Payment is old enough, replaying an unresolved create could
        # become a new operation, so fail closed instead of risking a duplicate.
        if payment.payment_date <= timezone.now() - timedelta(hours=23):
            return Response(
                {"detail": "The unresolved Checkout attempt is too old to retry safely."},
                status=status.HTTP_409_CONFLICT,
            )

        try:
            session = create_checkout_session(payment)
        except ImproperlyConfigured:
            return Response(
                {"detail": "Stripe Checkout is not configured."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except StripePaymentMismatch:
            return Response(
                {"detail": "Payment cannot be used to create a Checkout Session."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except stripe.StripeError:
            return Response(
                {"detail": "Stripe Checkout is temporarily unavailable."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            with transaction.atomic():
                payment = Payment.objects.select_for_update().get(pk=payment.pk)
                if payment.stripe_session_id and payment.stripe_session_id != session.id:
                    raise StripePaymentMismatch(
                        "Stripe returned a Session different from the one already bound to Payment."
                    )
                payment.stripe_session_id = session.id
                payment.payment_url = session.url
                payment.save(update_fields=["stripe_session_id", "payment_url"])
        except StripePaymentMismatch:
            return Response(
                {"detail": "Checkout Session could not be safely linked to the Payment."},
                status=status.HTTP_409_CONFLICT,
            )
        except DatabaseError:
            return Response(
                {"detail": "Checkout was created but could not be saved. Retry safely."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response(
            {
                "payment_id": payment.id,
                "payment_url": session.url,
                "session_id": session.id,
                "currency": payment.currency.lower(),
            },
            status=status.HTTP_201_CREATED,
        )
