"""Отдельный ключ только для чтения статистики — чтобы не выдавать автопилоту ключ админа."""

import hmac

from django.conf import settings
from rest_framework.permissions import SAFE_METHODS, BasePermission, IsAdminUser


class AnalyticsKeyOrAdmin(BasePermission):
    """Админ — как везде; иначе GET с заголовком X-Analytics-Key, равным ANALYTICS_API_KEY."""

    def has_permission(self, request, view):
        if IsAdminUser().has_permission(request, view):
            return True
        expected = settings.ANALYTICS_API_KEY
        given = request.headers.get("X-Analytics-Key", "")
        return (request.method in SAFE_METHODS and bool(expected) and bool(given)
                and hmac.compare_digest(given.encode(), expected.encode()))
