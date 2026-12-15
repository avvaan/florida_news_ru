def member(request):
    """Шапка сайта: вошёл ли участник ленты и сколько у него новых ответов."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    from .models import Profile
    from .views import unread_replies

    profile = Profile.objects.filter(user=user).first()
    return {"lenta_member": profile, "lenta_unread": unread_replies(user, profile) if profile else 0}
