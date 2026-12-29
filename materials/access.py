from users.permissions import IsModerator


def is_moderator(request):
    return IsModerator().has_permission(request, None)


def has_course_access(request, course):
    """Владелец, покупатель или модератор."""
    user = request.user
    return (
        course.owner_id == user.id
        or course.purchases.filter(user=user).exists()
        or is_moderator(request)
    )
