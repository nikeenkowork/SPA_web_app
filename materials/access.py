from django.db.models import Q

from users.models import CoursePurchase, Payment
from users.permissions import IsModerator


def is_moderator(request):
    return IsModerator().has_permission(request, None)


def has_course_access(request, course):
    """Return whether the authenticated user may read this course's content."""
    user = request.user
    if not user.is_authenticated:
        return False

    if course.owner_id == user.id or is_moderator(request):
        return True

    if course.is_published and course.price <= 0:
        return True

    return CoursePurchase.objects.filter(
        user=user,
        course=course,
        status=CoursePurchase.AccessStatus.ACTIVE,
    ).filter(
        # A null payment represents a free enrollment or an administrator grant.
        # Paid purchases still require their matching, confirmed payment.
        Q(payment__isnull=True)
        | Q(
            payment__user=user,
            payment__course=course,
            payment__status=Payment.PaymentStatus.PAID,
        )
    ).exists()
