from django.contrib import admin, messages
from django.utils import timezone
from django.utils.html import format_html

from . import bots, moderation, queue, rating
from .models import Like, Post, PostComment, PostImage, Profile, QueuedPost, Report, Status


@admin.action(description="Проверить ИИ ещё раз (только «на проверке»)")
def action_remoderate(modeladmin, request, queryset):
    done = sum(moderation.moderate(o).status != Status.PENDING for o in queryset.filter(status=Status.PENDING))
    modeladmin.message_user(request, f"Проверено: {done}", messages.SUCCESS)


@admin.action(description="Скрыть с сайта")
def action_hide(modeladmin, request, queryset):
    for obj in queryset:
        moderation.reject(obj, "other", f"Скрыто редакцией ({request.user})", "Скрыто редакцией.")
    modeladmin.message_user(request, "Скрыто", messages.WARNING)


@admin.action(description="Опубликовать (жалобы необоснованны)")
def action_publish(modeladmin, request, queryset):
    for obj in queryset:
        obj.report_set.all().delete()
        obj.reports = 0
        moderation.approve(obj, f"Опубликовано редакцией ({request.user})")
    modeladmin.message_user(request, "Опубликовано", messages.SUCCESS)


class ModeratedAdmin(admin.ModelAdmin):
    list_filter = ("status", "violation")
    search_fields = ("text", "author__email", "author__lenta_profile__name")
    date_hierarchy = "created_at"
    actions = [action_remoderate, action_hide, action_publish]
    raw_id_fields = ("author",)
    readonly_fields = ("status", "violation", "reason", "public_reason", "attempts", "reports", "likes_count",
                       "ip_hash", "created_at", "moderated_at", "link")

    @admin.display(description="автор")
    def who(self, obj):
        profile = getattr(obj.author, "lenta_profile", None)
        return f"{profile.name}{' 🤖' if profile.is_bot else ''}" if profile else obj.author.username

    @admin.display(description="текст")
    def short_text(self, obj):
        return (obj.title + ": " if getattr(obj, "title", "") else "") + obj.text[:90]

    @admin.display(description="на сайте")
    def link(self, obj):
        return format_html('<a href="{}" target="_blank">{}</a>', obj.get_absolute_url(), obj.get_absolute_url()) \
            if obj.pk else "—"

    def has_add_permission(self, request):
        return False


class PostImageInline(admin.TabularInline):
    model = PostImage
    extra = 0
    fields = ("preview", "order", "status", "note")
    readonly_fields = ("preview", "status", "note")
    can_delete = True

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="картинка")
    def preview(self, obj):
        if obj.url:
            return format_html('<a href="{}" target="_blank"><img src="{}" style="max-height:120px;border-radius:6px"></a>',
                               obj.url, obj.thumb)
        return "ещё не загружена" if obj.status in ("pending", "checked") else "—"


@admin.register(Post)
class PostAdmin(ModeratedAdmin):
    inlines = [PostImageInline]
    list_display = ("created_at", "who", "short_text", "status", "violation", "likes_count", "comments_count",
                    "reports")
    list_filter = ("status", "violation", "author__lenta_profile__is_bot")
    raw_id_fields = ("author", "region")
    readonly_fields = ModeratedAdmin.readonly_fields + ("comments_count",)


@admin.register(PostComment)
class PostCommentAdmin(ModeratedAdmin):
    list_display = ("created_at", "who", "short_text", "status", "violation", "likes_count", "reports")
    raw_id_fields = ("author", "post", "parent")


@admin.action(description="🤖 Бот: опубликовать пост сейчас")
def action_bot_post(modeladmin, request, queryset):
    for profile in queryset.filter(is_bot=True):
        bot = bots.BY_KEY.get(profile.bot_key)
        post = bot and bots.run_bot(bot, force=True)
        modeladmin.message_user(request, f"{profile.name}: {'пост #' + str(post.pk) if post else 'нечего писать'}",
                                messages.SUCCESS if post else messages.WARNING)


@admin.action(description="Пересчитать рейтинг")
def action_recalc(modeladmin, request, queryset):
    for profile in queryset:
        rating.recalc(profile.user)
    modeladmin.message_user(request, "Готово", messages.SUCCESS)


@admin.action(description="🔑 Временный пароль (участник забыл пароль, а e-mail не привязан)")
def action_temp_password(modeladmin, request, queryset):
    import secrets

    for profile in queryset.select_related("user"):
        user = profile.user
        if profile.is_bot or user.is_staff or user.is_superuser or not profile.login:
            modeladmin.message_user(request, f"{profile.name}: пропущен (бот, сотрудник или без логина)",
                                    messages.WARNING)
            continue
        password = "-".join(secrets.token_hex(3) for _ in range(3))
        user.set_password(password)
        user.save(update_fields=["password"])
        modeladmin.message_user(request, f"{profile.name}: логин {profile.login}, временный пароль {password} — "
                                "передайте участнику и попросите сменить его в кабинете", messages.SUCCESS)


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("name", "login", "slug", "city", "rating", "is_bot", "blog_only", "is_banned", "created_at")
    list_filter = ("is_bot", "blog_only", "is_banned")
    search_fields = ("name", "slug", "login", "user__email")
    raw_id_fields = ("user",)
    readonly_fields = ("rating", "replies_seen_at", "ip_hash", "created_at")
    actions = [action_bot_post, action_recalc, action_temp_password]


class QueueStateFilter(admin.SimpleListFilter):
    title = "состояние"
    parameter_name = "state"

    def lookups(self, request, model_admin):
        return [("waiting", "в очереди"), ("published", "вышли")]

    def queryset(self, request, queryset):
        if self.value() in ("waiting", "published"):
            return queryset.filter(published_at__isnull=self.value() == "waiting")
        return queryset


@admin.action(description="Опубликовать сейчас (вне очереди)")
def action_publish_queued(modeladmin, request, queryset):
    done = 0
    for entry in queryset.filter(published_at__isnull=True).order_by("profile_id", "position", "pk"):
        try:
            queue.publish_entry(entry)
        except ValueError:  # успел опубликовать cron
            continue
        done += 1
    modeladmin.message_user(request, f"Опубликовано: {done}", messages.SUCCESS if done else messages.WARNING)


@admin.register(QueuedPost)
class QueuedPostAdmin(admin.ModelAdmin):
    list_display = ("profile", "position", "short_text", "state", "link")
    list_display_links = ("position", "short_text")
    list_filter = (QueueStateFilter, ("profile", admin.RelatedOnlyFieldListFilter))
    search_fields = ("title", "text")
    list_select_related = ("profile", "post")
    raw_id_fields = ("profile", "region")
    readonly_fields = ("post", "published_at", "link")
    actions = [action_publish_queued]

    def get_readonly_fields(self, request, obj=None):
        # Вышедшую запись здесь не правим: на сайте уже пост, его текст — в «Постах».
        if obj and obj.is_published:
            return ("profile", "title", "text", "region", "position", "created_at", *self.readonly_fields)
        return self.readonly_fields

    @admin.display(description="запись")
    def short_text(self, obj):
        return (obj.title + ": " if obj.title else "") + obj.text[:90]

    @admin.display(description="состояние", ordering="published_at")
    def state(self, obj):
        return f"вышла {timezone.localtime(obj.published_at):%d.%m.%Y %H:%M}" if obj.is_published else "в очереди"

    @admin.display(description="на сайте")
    def link(self, obj):
        return format_html('<a href="{}" target="_blank">{}</a>', obj.post.get_absolute_url(),
                           obj.post.get_absolute_url()) if obj.post_id else "—"


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = ("created_at", "user", "post", "comment")
    raw_id_fields = ("user", "post", "comment")


@admin.register(Like)
class LikeAdmin(admin.ModelAdmin):
    list_display = ("created_at", "user", "post", "comment", "article")
    raw_id_fields = ("user", "post", "comment", "article")
