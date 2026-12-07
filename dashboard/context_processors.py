from accounts.models import CustomUser
from .models import Notification


def unread_notifications(request):
    user = getattr(request, "user", None)
    if (
        user is not None
        and user.is_authenticated
        and getattr(user, "role", None) == CustomUser.Role.STUDENT
        and hasattr(user, "student_profile")
    ):
        return {
            "unread_notifications": Notification.objects.filter(
                student=user.student_profile, is_read=False
            ).count()
        }
    return {"unread_notifications": 0}
