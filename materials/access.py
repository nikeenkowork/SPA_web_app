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
        payment__user=user,
        payment__course=course,
        payment__status=Payment.PaymentStatus.PAID,
    ).exists()
