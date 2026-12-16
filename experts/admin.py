from django import forms
from django.contrib import admin, messages
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.html import format_html

from core import images
from core.i18n import uk_fieldset

from . import context_processors, mail, moderation, photos, service
from .models import Answer, Article, ContactClick, Expert, Invitation, Question, Topic


@admin.register(Topic)
class TopicAdmin(admin.ModelAdmin):
    list_display = ("name", "ask_whom", "slug", "order", "experts_count")
    list_editable = ("order",)
    prepopulated_fields = {"slug": ("name",)}
    fieldsets = ((None, {"fields": ("name", "slug", "description", "ask_whom", "order")}), uk_fieldset(Topic))

    @admin.display(description="специалистов на сайте")
    def experts_count(self, obj):
        return obj.experts.active().count()


# --- специалисты -------------------------------------------------------------------------------

class ExpertForm(forms.ModelForm):
    photo = forms.FileField(label="Загрузить фото", required=False, help_text="JPG, PNG или WebP до 8 МБ",
                            widget=forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}))

    class Meta:
        model = Expert
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.photo_bytes = None

    def clean_photo(self):
        upload = self.cleaned_data.get("photo")
        if not upload:
            return None
        if not images.storage_available():
            raise forms.ValidationError("Не настроен ImageKit (IMAGEKIT_PRIVATE_KEY) — фото некуда загрузить.")
        try:
            self.photo_bytes = images.prepare(upload)
        except images.ImageError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return upload


@admin.action(description="✉ Отправить приглашение в кабинет")
def action_invite(modeladmin, request, queryset):
    for expert in queryset:
        if expert.user_id:
            modeladmin.message_user(request, f"{expert}: уже в кабинете, приглашение не нужно", messages.WARNING)
            continue
        expert.renew_invite()
        expert.save(update_fields=["invite_token", "invite_expires_at"])
        if mail.invite(expert):
            expert.invited_at = timezone.now()
            expert.save(update_fields=["invited_at"])
            modeladmin.message_user(request, f"{expert}: приглашение отправлено на {expert.email}", messages.SUCCESS)
        else:
            modeladmin.message_user(
                request, f"{expert}: письмо не ушло. Ссылку можно отправить самому: {mail.invite_url(expert)}",
                messages.ERROR)


@admin.action(description="🔒 Закрыть доступ в кабинет")
def action_revoke(modeladmin, request, queryset):
    for expert in queryset:
        expert.user = None
        expert.renew_invite()
        expert.invite_expires_at = None
        expert.save()
    modeladmin.message_user(request, "Доступ закрыт. Вернуть — новым приглашением.", messages.SUCCESS)


@admin.register(Expert)
class ExpertAdmin(admin.ModelAdmin):
    form = ExpertForm
    list_display = ("name", "headline", "is_active", "cabinet", "waiting", "answers_count", "articles_count",
                    "missing_list", "accepts_questions", "is_trusted", "order")
    list_editable = ("is_active", "order")
    list_filter = ("is_active", "topics", "accepts_questions", "is_trusted")
    search_fields = ("name", "headline", "email", "company")
    filter_horizontal = ("topics",)
    raw_id_fields = ("listing",)
    readonly_fields = ("photo_preview", "cabinet", "invite_link", "page")
    actions = [action_invite, action_revoke]
    fieldsets = (
        (None, {"fields": ("name", "headline", "email", "topics", "is_active", "accepts_questions", "is_trusted")}),
        ("Кабинет", {"fields": ("cabinet", "invite_link", "page")}),
        ("Страница", {"fields": ("photo_preview", "photo", "about", "company", "city", "languages", "phone",
                                 "public_email", "website", "license_text", "license_url", "listing", "slug", "order")}),
    )

    @admin.display(description="кабинет")
    def cabinet(self, obj):
        if not obj.pk:
            return "—"
        if obj.user_id:
            return f"✓ вошёл {timezone.localtime(obj.joined_at):%d.%m.%Y}" if obj.joined_at else "✓ вошёл"
        if obj.invite_is_valid:
            return f"приглашён, ссылка до {timezone.localtime(obj.invite_expires_at):%d.%m.%Y}"
        return "не приглашён"

    @admin.display(description="ссылка-приглашение")
    def invite_link(self, obj):
        if obj.pk and obj.invite_is_valid:
            return format_html('<input type="text" readonly size="80" value="{}" onclick="this.select()">'
                               "<br>Можно отправить в мессенджере. Срабатывает один раз.", mail.invite_url(obj))
        return "появится после действия «Отправить приглашение» в списке специалистов"

    @admin.display(description="страница")
    def page(self, obj):
        if not obj.pk:
            return "—"
        return format_html('<a href="{0}" target="_blank">{0}</a>', obj.get_absolute_url())

    @admin.display(description="фото")
    def photo_preview(self, obj):
        return format_html('<img src="{}" style="height:120px;border-radius:8px">', images.resized(obj.photo_url, 240)) \
            if obj.photo_url else "нет"

    @admin.display(description="не хватает на странице")
    def missing_list(self, obj):
        return ", ".join(obj.missing) or "✓ всё есть"

    @admin.display(description="ждут ответа")
    def waiting(self, obj):
        return service.new_count(obj) or ""

    @admin.display(description="ответов")
    def answers_count(self, obj):
        return obj.answers.count()

    @admin.display(description="статей")
    def articles_count(self, obj):
        return obj.articles.filter(status=Article.Status.PUBLISHED).count()

    def save_model(self, request, obj, form, change):
        if change and "email" in form.changed_data and obj.user_id:
            obj.user = None  # по старому адресу в кабинет больше не войти
            obj.renew_invite()
            obj.invite_expires_at = None
            self.message_user(request, "E-mail изменён: отправьте специалисту новое приглашение.", messages.WARNING)
        super().save_model(request, obj, form, change)
        context_processors.forget()
        if form.photo_bytes:
            try:
                photos.replace(obj, form.photo_bytes)
            except images.ImageError as exc:
                self.message_user(request, f"Фото не загрузилось: {exc}", messages.ERROR)


@admin.register(Invitation)
class InvitationAdmin(admin.ModelAdmin):
    """Ссылка, по которой новый специалист сам заполняет анкету. Удалили запись — ссылка не работает."""

    list_display = ("__str__", "state", "expert", "created_at")
    list_select_related = ("expert",)
    fields = ("note", "link", "state", "expert")
    readonly_fields = ("link", "state", "expert")

    @admin.display(description="ссылка")
    def link(self, obj):
        if not obj.pk:
            return "появится после сохранения"
        if not obj.is_open:
            return "больше не действует"
        return format_html('<input type="text" readonly size="80" value="{}" onclick="this.select()"><br>Отправьте её '
                           "специалисту. Срабатывает один раз.", mail.signup_url(obj))

    @admin.display(description="состояние")
    def state(self, obj):
        if not obj.pk:
            return "—"
        if obj.used_at:
            return f"✓ использована {timezone.localtime(obj.used_at):%d.%m.%Y}"
        until = f"{timezone.localtime(obj.expires_at):%d.%m.%Y}"
        return f"ждёт, действует до {until}" if obj.is_open else f"истекла {until}"

    def response_add(self, request, obj, post_url_continue=None):
        self.message_user(request, "Ссылка готова: скопируйте её ниже.", messages.SUCCESS)
        return redirect("admin:experts_invitation_change", obj.pk)


# --- вопросы -----------------------------------------------------------------------------------

class AnswerInline(admin.StackedInline):
    model = Answer
    extra = 0
    fields = ("expert", "text", "is_hidden", "created_at", "asker_notified_at")
    readonly_fields = ("expert", "created_at", "asker_notified_at")

    def has_add_permission(self, request, obj=None):
        return False


@admin.action(description="✓ Передать специалистам (без проверки ИИ)")
def action_pass(modeladmin, request, queryset):
    allowed = [Question.Status.PENDING, Question.Status.REJECTED]
    done = 0
    for question in queryset.filter(status__in=allowed).select_related("topic", "expert"):
        moderation.pass_by_editor(question)
        done += 1
    modeladmin.message_user(request, f"Передано: {done}", messages.SUCCESS if done else messages.WARNING)


@admin.action(description="Открыть всем специалистам темы")
def action_open(modeladmin, request, queryset):
    for question in queryset.filter(status=Question.Status.OPEN).select_related("topic", "expert"):
        service.open_to_topic(question)
    modeladmin.message_user(request, "Готово", messages.SUCCESS)


@admin.action(description="Снять с сайта")
def action_hide_question(modeladmin, request, queryset):
    done = queryset.update(status=Question.Status.HIDDEN)
    modeladmin.message_user(request, f"Снято: {done}", messages.WARNING)


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = ("created_at", "short", "topic", "expert", "status", "reminded", "answers_count")
    list_filter = ("status", "topic", "expert")
    search_fields = ("title", "text", "public_text", "email")
    date_hierarchy = "created_at"
    list_select_related = ("topic", "expert")
    actions = [action_pass, action_open, action_hide_question]
    inlines = [AnswerInline]
    raw_id_fields = ("expert",)
    readonly_fields = ("status", "text", "email", "violation", "reason", "attempts", "declined", "created_at",
                       "opened_at", "notified_at", "reminded_at", "escalated_at", "published_at", "page")
    fieldsets = (
        (None, {"fields": ("status", "page", "topic", "expert", "open_to_topic", "title", "public_text", "city")}),
        ("Как прислали", {"fields": ("text", "email", "violation", "reason", "attempts")}),
        ("Ход", {"fields": ("created_at", "opened_at", "notified_at", "reminded_at", "escalated_at", "declined",
                            "published_at")}),
    )

    @admin.display(description="вопрос")
    def short(self, obj):
        return str(obj)[:90]

    @admin.display(description="напоминали", boolean=True)
    def reminded(self, obj):
        return obj.reminded_at is not None

    @admin.display(description="ответов")
    def answers_count(self, obj):
        return obj.answers.count()

    @admin.display(description="отказались")
    def declined(self, obj):
        return ", ".join(e.name for e in obj.declined_by.all()) or "—"

    @admin.display(description="на сайте")
    def page(self, obj):
        if obj.pk and obj.status == Question.Status.ANSWERED:
            return format_html('<a href="{0}" target="_blank">{0}</a>', obj.get_absolute_url())
        return "—"

    def has_add_permission(self, request):
        return False


# --- статьи ------------------------------------------------------------------------------------

@admin.action(description="✓ Опубликовать")
def action_publish(modeladmin, request, queryset):
    done = 0
    for article in queryset.select_related("expert"):
        if article.status == Article.Status.PUBLISHED and article.submitted_at is None:
            continue  # уже на сайте, на проверку ничего не прислали
        if not (article.new_text or article.text):
            continue
        service.publish_article(article)
        done += 1
    modeladmin.message_user(request, f"Опубликовано: {done}", messages.SUCCESS if done else messages.WARNING)


@admin.action(description="↩ Вернуть автору на правки")
def action_return(modeladmin, request, queryset):
    done = 0
    for article in queryset.exclude(submitted_at=None).select_related("expert"):
        service.return_article(article)
        done += 1
    modeladmin.message_user(request, f"Возвращено: {done}. Замечания берутся из поля «что поправить».",
                            messages.SUCCESS if done else messages.WARNING)


@admin.action(description="Снять с сайта")
def action_hide_article(modeladmin, request, queryset):
    queryset.update(status=Article.Status.HIDDEN, submitted_at=None)
    modeladmin.message_user(request, "Снято", messages.WARNING)


class WaitingFilter(admin.SimpleListFilter):
    title = "очередь"
    parameter_name = "queue"

    def lookups(self, request, model_admin):
        return [("review", "ждут проверки")]

    def queryset(self, request, queryset):
        return queryset.exclude(submitted_at=None) if self.value() == "review" else queryset


@admin.register(Article)
class ArticleAdmin(admin.ModelAdmin):
    list_display = ("title", "expert", "status", "waiting", "created_at", "published_at")
    list_filter = (WaitingFilter, "status", "expert")
    search_fields = ("title", "text", "expert__name")
    list_select_related = ("expert",)
    actions = [action_publish, action_return, action_hide_article]
    readonly_fields = ("status", "preview", "created_at", "submitted_at", "published_at", "revised_at")
    fieldsets = (
        (None, {"fields": ("expert", "status", "preview", "title", "text", "editor_note")}),
        ("Правки опубликованной статьи", {"fields": ("new_title", "new_text")}),
        ("Даты", {"fields": ("created_at", "submitted_at", "published_at", "revised_at")}),
    )

    @admin.display(description="ждёт проверки", boolean=True)
    def waiting(self, obj):
        return obj.submitted_at is not None

    @admin.display(description="посмотреть")
    def preview(self, obj):
        if not obj.pk:
            return "—"
        links = format_html('<a href="{}" target="_blank">как на сайте</a>', obj.get_absolute_url())
        if obj.has_revision:
            links = format_html('{} · <a href="{}?novoe" target="_blank">с правками</a>', links, obj.get_absolute_url())
        return links


@admin.register(ContactClick)
class ContactClickAdmin(admin.ModelAdmin):
    list_display = ("date", "expert", "kind", "count")
    list_filter = ("kind", "expert")
    date_hierarchy = "date"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
