from django.contrib import admin, messages
from django.core.mail import send_mail
from django.http import HttpResponseRedirect
from django.urls import path, reverse

from directory.models import Listing
from inbox.backend import mailbox_connection

from . import mailer
from .models import OptOut, OutreachEmail, OutreachSettings


@admin.register(OutreachSettings)
class OutreachSettingsAdmin(admin.ModelAdmin):
    fields = ("enabled", "per_day", "from_email", "subject", "body", "postal_address")

    def has_add_permission(self, request):
        return not OutreachSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        conf = OutreachSettings.load()
        return HttpResponseRedirect(reverse("admin:outreach_outreachsettings_change", args=[conf.pk]))

    def response_change(self, request, obj):
        return HttpResponseRedirect(reverse("admin:outreach_outreachemail_changelist"))


@admin.register(OutreachEmail)
class OutreachEmailAdmin(admin.ModelAdmin):
    """Страница рассылки: сводка, очередь на сегодня, образец письма и журнал отправленного."""

    change_list_template = "admin/outreach/outreachemail_change_list.html"
    list_display = ("created_at", "email", "listing", "status", "error")
    list_filter = ("status",)
    search_fields = ("email", "listing__name")
    list_select_related = ("listing",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def get_urls(self):
        return [
            path("send-test/", self.admin_site.admin_view(self.send_test), name="outreach_send_test"),
            path("send-now/", self.admin_site.admin_view(self.send_now), name="outreach_send_now"),
            path("find-emails/", self.admin_site.admin_view(self.find_emails), name="outreach_find_emails"),
        ] + super().get_urls()

    def changelist_view(self, request, extra_context=None):
        data = mailer.stats()
        sample = data["queue_next"][0] if data["queue_next"] else Listing.objects.filter(
            category__kind="business", is_active=True).first()
        if sample:
            data["preview_subject"], data["preview_body"] = mailer.render(data["conf"], sample, OutreachEmail())
        return super().changelist_view(request, extra_context={**(extra_context or {}), **data})

    def send_test(self, request):
        """Образец письма — на адрес текущего администратора, без записи в журнал."""
        back = HttpResponseRedirect(reverse("admin:outreach_outreachemail_changelist"))
        if request.method != "POST":
            return back
        if not request.user.email:
            self.message_user(request, "У вашей учётной записи не указан e-mail", messages.ERROR)
            return back
        if not mailer.smtp_ready():
            self.message_user(request, "Почта не настроена: Админка → Почта → Настройки почты", messages.ERROR)
            return back
        conf = OutreachSettings.load()
        sample = mailer.queue().first() or Listing.objects.filter(category__kind="business", is_active=True).first()
        if sample is None:
            self.message_user(request, "В справочнике нет бизнесов для образца", messages.ERROR)
            return back
        subject, body = mailer.render(conf, sample, OutreachEmail())
        try:
            send_mail(f"[ТЕСТ] {subject}", body, mailer.sender(conf), [request.user.email],
                      connection=mailbox_connection())
        except Exception as exc:  # показать администратору причину, а не страницу 500
            self.message_user(request, f"Не отправилось: {exc}", messages.ERROR)
        else:
            self.message_user(request, f"Тестовое письмо отправлено на {request.user.email}", messages.SUCCESS)
        return back

    def send_now(self, request):
        """Несколько писем из сегодняшнего лимита сразу; остальные отправит ежедневный запуск."""
        if request.method == "POST":
            try:
                result = mailer.run(find=False, limit=mailer.SEND_IN_ADMIN)
            except Exception as exc:
                self.message_user(request, f"Ошибка отправки: {exc}", messages.ERROR)
            else:
                for note in result.notes:
                    self.message_user(request, note, messages.WARNING)
                self.message_user(request, f"Отправлено: {result.sent}, адрес не принят: {result.failed}",
                                  messages.SUCCESS)
        return HttpResponseRedirect(reverse("admin:outreach_outreachemail_changelist"))


    def find_emails(self, request):
        """Поиск почты на сайтах бизнесов — в фоне, страница не ждёт."""
        if request.method == "POST":
            if mailer.start_lookup():
                self.message_user(request, f"Ищем e-mail на сайтах {mailer.LOOKUP_IN_ADMIN} бизнесов. Это займёт "
                                           "несколько минут — обновите страницу позже.", messages.SUCCESS)
            else:
                self.message_user(request, "Поиск уже идёт — обновите страницу позже.", messages.WARNING)
        return HttpResponseRedirect(reverse("admin:outreach_outreachemail_changelist"))


@admin.register(OptOut)
class OptOutAdmin(admin.ModelAdmin):
    list_display = ("email", "created_at")
    search_fields = ("email",)
