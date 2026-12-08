from django.contrib import admin
from django.shortcuts import redirect

from . import views
from .models import Letter, MailSettings


class _Entry(admin.ModelAdmin):
    """Пункт меню, который ведёт на страницу почты, а не в стандартный список записей."""

    target = ""
    perm = ""

    def has_module_permission(self, request):
        return request.user.has_perm(self.perm)

    def has_view_permission(self, request, obj=None):
        return request.user.has_perm(self.perm)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        return redirect(self.target)


@admin.register(Letter)
class LetterAdmin(_Entry):
    target, perm = "admin:inbox-list", "inbox.use_mailbox"


@admin.register(MailSettings)
class MailSettingsAdmin(_Entry):
    target, perm = "admin:inbox-settings", "inbox.change_mailsettings"


def install(site: admin.AdminSite) -> None:
    original_get_urls = site.get_urls

    def get_urls():
        return [*views.urls(site), *original_get_urls()]

    site.get_urls = get_urls


install(admin.site)
