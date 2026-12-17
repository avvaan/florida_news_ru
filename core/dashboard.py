"""Главная страница админки: сводка «что происходит и что требует внимания» на одном экране.

Всё считается при открытии страницы обычными запросами к базе — без кэша и фоновых задач.
Редактору нужно за минуту понять: работает ли конвейер, что ждёт проверки, сколько потрачено и
сколько читают.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, time, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal

from django.conf import settings
from django.contrib import admin, messages
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.shortcuts import redirect
from django.urls import path, reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

# Расписание конвейера из deploy/crontab.example: «7 10,22 * * *» по UTC.
PIPELINE_SCHEDULE_UTC = (time(10, 7), time(22, 7))
# Запуск конвейера дважды в день: если последнего успешного прохода нет дольше — что-то не так.
PIPELINE_STALE_AFTER = timedelta(hours=14)
SOURCE_STALE_AFTER = timedelta(hours=48)
CHART_DAYS = 14


def admin_url(name: str, query: str = "") -> str:
    url = reverse(f"admin:{name}")
    return f"{url}?{query}" if query else url


def local_day_start(day) -> datetime:
    return timezone.make_aware(datetime.combine(day, time.min))


def next_scheduled_run(now: datetime | None = None) -> datetime:
    now = (now or timezone.now()).astimezone(dt_timezone.utc)
    for days in (0, 1):
        day = now.date() + timedelta(days=days)
        for at in PIPELINE_SCHEDULE_UTC:
            moment = datetime.combine(day, at, tzinfo=dt_timezone.utc)
            if moment > now:
                return timezone.localtime(moment)
    raise AssertionError("unreachable")


def pct(part, whole) -> int:
    return min(100, round(float(part) / float(whole) * 100)) if whole else 0


# --- блоки ---------------------------------------------------------------------------------------


def pipeline_block(now) -> dict:
    from pipeline.models import PipelineRun
    from pipeline.runner import active_run

    runs = []
    for run in PipelineRun.objects.all()[:30]:
        if run.stats.get("task") == "covers":
            continue
        stats = run.stats or {}
        duration = (run.finished_at - run.started_at) if run.finished_at else None
        runs.append({
            "run": run,
            "url": reverse("admin:pipeline_pipelinerun_change", args=[run.pk]),
            "duration_min": round(duration.total_seconds() / 60, 1) if duration else None,
            "unfinished": run.finished_at is None,
            "items_new": stats.get("items_new"),
            "new_stories": stats.get("new_stories"),
            "classified": stats.get("classified"),
            "written": stats.get("written"),
            "sources_failed": stats.get("sources_failed"),
            "source": stats.get("source", "cron"),
        })
        if len(runs) == 6:
            break
    last_ok = next((r["run"] for r in runs if r["run"].success and r["run"].finished_at), None)
    return {
        "runs": runs,
        "last": runs[0] if runs else None,
        "last_ok": last_ok,
        "stale": last_ok is None or now - last_ok.finished_at > PIPELINE_STALE_AFTER,
        "active": active_run(),
        "next_run": next_scheduled_run(now),
    }


def budget_block(conf) -> dict:
    from pipeline.budget import counted_articles_today, current_budget
    from pipeline.models import AICall

    budget = current_budget(conf)
    month = AICall.objects.this_month().aggregate(cost=Sum("cost_usd"), calls=Count("id"))
    today = timezone.localdate()
    days_passed = today.day
    month_cost = month["cost"] or Decimal("0")
    failed_today = AICall.objects.today().filter(success=False).count()
    return {
        "state": budget,
        "spent_pct": pct(budget.spent_today, budget.budget),
        "articles_pct": pct(budget.articles_today, budget.max_articles),
        "business_today": counted_articles_today(business=True),
        "max_business": conf.max_business_per_day,
        "month_cost": month_cost,
        "month_calls": month["calls"],
        "month_forecast": month_cost / days_passed * 30 if days_passed else Decimal("0"),
        "failed_today": failed_today,
    }


def content_block(now) -> dict:
    from news.models import Article

    today = timezone.localdate()
    start = today - timedelta(days=CHART_DAYS - 1)
    published = Article.objects.filter(status=Article.Status.PUBLISHED)
    per_day = dict(
        published.filter(published_at__gte=local_day_start(start))
        .annotate(day=TruncDate("published_at")).values("day").annotate(n=Count("id")).values_list("day", "n")
    )
    series = [{"date": start + timedelta(days=i), "n": per_day.get(start + timedelta(days=i), 0)}
              for i in range(CHART_DAYS)]
    peak = max([d["n"] for d in series] + [1])
    for d in series:
        d["pct"] = round(d["n"] / peak * 100, 1)

    day_start = local_day_start(today)
    week_ago = now - timedelta(days=7)
    by_topic = (published.filter(published_at__gte=week_ago).values("topic__name")
                .annotate(n=Count("id")).order_by("-n"))
    topic_total = sum(r["n"] for r in by_topic) or 1
    return {
        "series": series,
        "peak": peak,
        "today": published.filter(published_at__gte=day_start).count(),
        "yesterday": published.filter(published_at__gte=day_start - timedelta(days=1),
                                      published_at__lt=day_start).count(),
        "week": published.filter(published_at__gte=week_ago).count(),
        "total": published.count(),
        "urgent_now": published.filter(is_urgent=True).filter(
            Q(expires_at__isnull=True) | Q(expires_at__gt=now)).count(),
        "not_in_telegram": published.filter(published_at__gte=week_ago, telegram_posted_at__isnull=True).count(),
        "by_topic": [{"name": r["topic__name"] or "без темы", "n": r["n"], "pct": pct(r["n"], topic_total)}
                     for r in by_topic[:8]],
    }


def funnel_block(now) -> dict:
    """Что конвейер сделал за последние сутки: от записей фидов до публикации."""
    from news.models import Article, Story
    from sources.models import FeedItem

    since = now - timedelta(hours=24)
    stories = Counter(dict(Story.objects.filter(created_at__gte=since).values("status")
                           .annotate(n=Count("id")).values_list("status", "n")))
    articles = Counter(dict(Article.objects.filter(created_at__gte=since).values("status")
                            .annotate(n=Count("id")).values_list("status", "n")))
    S, A = Story.Status, Article.Status
    steps = [
        ("Записей из фидов", FeedItem.objects.filter(fetched_at__gte=since).count(), admin_url("sources_feeditem_changelist")),
        ("Новых сюжетов", sum(stories.values()), admin_url("news_story_changelist")),
        ("Пропущено как неважное", stories[S.SKIPPED], admin_url("news_story_changelist", "status__exact=skipped")),
        ("Написано заметок", sum(articles.values()), admin_url("news_article_changelist")),
        ("Опубликовано", articles[A.PUBLISHED], admin_url("news_article_changelist", "status__exact=published")),
        ("На проверке", articles[A.REVIEW], admin_url("news_reviewarticle_changelist")),
        ("Отклонено", articles[A.REJECTED], admin_url("news_article_changelist", "status__exact=rejected")),
    ]
    failed = stories[S.FAILED]
    if failed:
        steps.append(("Ошибки при обработке", failed, admin_url("news_story_changelist", "status__exact=failed")))
    peak = max([n for _, n, _ in steps] + [1])
    return {"steps": [{"label": label, "n": n, "url": url, "pct": pct(n, peak)} for label, n, url in steps]}


def traffic_block(now) -> dict:
    from news.models import Article
    from stats.models import Hit

    today = timezone.localdate()
    start = today - timedelta(days=CHART_DAYS - 1)
    humans = Hit.objects.filter(is_bot=False)
    rows = {r["date"]: r for r in humans.filter(date__gte=start).values("date")
            .annotate(views=Count("id"), visitors=Count("visitor", distinct=True))}
    series = []
    for i in range(CHART_DAYS):
        day = start + timedelta(days=i)
        r = rows.get(day, {})
        series.append({"date": day, "views": r.get("views", 0), "visitors": r.get("visitors", 0)})
    peak = max([d["visitors"] for d in series] + [1])
    for d in series:
        d["pct"] = round(d["visitors"] / peak * 100, 1)
    today_row, yesterday_row = series[-1], series[-2]
    week = series[-7:]
    prev_week = series[-14:-7]
    week_visitors = sum(d["visitors"] for d in week)
    prev_visitors = sum(d["visitors"] for d in prev_week)

    # Самые читаемые заметки за 7 дней — по адресам /news/<slug>/.
    paths = (humans.filter(date__gte=today - timedelta(days=6), path__startswith="/news/")
             .values("path").annotate(n=Count("id")).order_by("-n")[:8])
    slugs = {p["path"].strip("/").split("/")[-1]: p["n"] for p in paths}
    titles = dict(Article.objects.filter(slug__in=slugs).values_list("slug", "title"))
    top = [{"title": titles.get(slug, slug), "path": f"/news/{slug}/", "n": n} for slug, n in slugs.items()]

    sources = (humans.filter(date__gte=today - timedelta(days=6)).exclude(source="")
               .values("source").annotate(n=Count("id")).order_by("-n")[:5])
    from stats.tracking import source_name
    src_total = sum(s["n"] for s in sources) or 1
    return {
        "series": series,
        "peak": peak,
        "today": today_row,
        "yesterday": yesterday_row,
        "week_visitors": week_visitors,
        "week_change": round((week_visitors - prev_visitors) / prev_visitors * 100) if prev_visitors else None,
        "bots_today": Hit.objects.filter(date=today, is_bot=True).count(),
        "top": top,
        "sources": [{"name": source_name(s["source"]), "n": s["n"], "pct": pct(s["n"], src_total)} for s in sources],
    }


def sources_block(now) -> dict:
    from sources.models import Source, WeatherAlert

    active = Source.objects.filter(is_active=True)
    broken = list(active.filter(Q(is_broken=True) | Q(consecutive_failures__gt=0))
                  .order_by("-is_broken", "-consecutive_failures")[:8])
    stale = list(active.filter(is_broken=False, consecutive_failures=0)
                 .filter(Q(last_success_at__lt=now - SOURCE_STALE_AFTER) | Q(last_success_at__isnull=True))[:8])
    alerts = list(WeatherAlert.objects.filter(is_active=True, is_hidden=False)
                  .filter(Q(expires__isnull=True) | Q(expires__gt=now)).order_by("expires")[:6])
    return {
        "total": Source.objects.count(),
        "active": active.count(),
        "healthy": active.filter(is_broken=False, consecutive_failures=0).count(),
        "broken": broken,
        "broken_count": active.filter(is_broken=True).count(),
        "stale": stale,
        "alerts": alerts,
    }


def community_block(now) -> dict:
    from classifieds.models import Ad
    from comments.models import Comment
    from directory.models import Listing
    from events.models import Event
    from guides.models import Guide

    since = now - timedelta(hours=24)
    return [
        {"label": "Комментариев за сутки", "n": Comment.objects.filter(created_at__gte=since).count(),
         "url": admin_url("comments_comment_changelist")},
        {"label": "Ближайших событий в афише", "n": Event.objects.upcoming().count(),
         "url": admin_url("events_event_changelist", "status__exact=approved")},
        {"label": "Активных объявлений", "n": Ad.objects.active().count(),
         "url": admin_url("classifieds_ad_changelist", "status__exact=approved")},
        {"label": "Записей в справочнике", "n": Listing.objects.count(),
         "url": admin_url("directory_listing_changelist")},
        {"label": "Гайдов опубликовано", "n": Guide.objects.filter(status=Guide.Status.PUBLISHED).count(),
         "url": admin_url("guides_guide_changelist", "status__exact=published")},
    ]


def attention_block(conf, pipeline, budget, sources) -> list[dict]:
    """Список «требует внимания»: от самого срочного к справочному. Пусто — всё в порядке."""
    from classifieds.models import Ad
    from comments.models import Comment
    from directory.models import Submission
    from events.models import Event
    from experts.models import Article as ExpertArticle
    from experts.models import Expert
    from experts.models import Question as ExpertQuestion
    from news.models import Article
    from social.models import Hint

    items = []

    def add(level, text, url, n=None):
        items.append({"level": level, "text": text, "url": url, "n": n})

    if pipeline["stale"]:
        last = pipeline["last_ok"]
        add("critical", "Конвейер давно не проходил успешно" + (
            f" — последний успешный {timezone.localtime(last.finished_at):%d.%m %H:%M}" if last else ""),
            admin_url("pipeline_pipelinerun_changelist"))
    elif pipeline["last"] and not pipeline["last"]["run"].success:
        add("serious", "Последний проход конвейера завершился со сбоем", pipeline["last"]["url"])
    provider = getattr(settings, "AI_PROVIDER", "deepseek")
    key_name = "ANTHROPIC_API_KEY" if provider == "anthropic" else "DEEPSEEK_API_KEY"
    if not getattr(settings, key_name, ""):
        add("critical", f"Не задан {key_name} — заметки не пишутся", admin_url("pipeline_aicall_changelist"))
    if sources["broken_count"]:
        add("serious", "Источники сломаны (3 ошибки подряд)", admin_url("sources_source_changelist", "is_broken__exact=1"),
            sources["broken_count"])
    state = budget["state"]
    if state.money_exceeded:
        add("serious", f"Бюджет на ИИ исчерпан: ${state.spent_today:.2f} из ${state.budget} — пишем только срочное",
            admin_url("pipeline_aicall_changelist"))
    elif state.articles_exceeded:
        add("info", "Дневной лимит заметок выбран — дальше только срочное", admin_url("core_sitesettings_changelist"))
    if budget["failed_today"]:
        add("warning", "Ошибки вызовов ИИ сегодня", admin_url("pipeline_aicall_changelist", "success__exact=0"),
            budget["failed_today"])

    asked = ExpertQuestion.objects.filter
    queues = [
        ("warning", "Новые специалисты ждут проверки",
         Expert.objects.filter(is_active=False, invitation__used_at__gte=timezone.now() - timedelta(days=30)).count(),
         admin_url("experts_expert_changelist", "is_active__exact=0")),
        ("warning", "Статьи специалистов ждут проверки", ExpertArticle.objects.exclude(submitted_at=None).count(),
         admin_url("experts_article_changelist", "queue=review")),
        ("warning", "Вопросы специалистам: нет ответа после напоминания",
         asked(status=ExpertQuestion.Status.OPEN).exclude(escalated_at=None).count(),
         admin_url("experts_question_changelist", "status__exact=open")),
        ("info", "Вопросы специалистам ждут проверки", asked(status=ExpertQuestion.Status.PENDING).count(),
         admin_url("experts_question_changelist", "status__exact=pending")),
        ("warning", "Заметки ждут проверки", Article.objects.filter(status=Article.Status.REVIEW).count(),
         admin_url("news_reviewarticle_changelist")),
        ("warning", "Комментарии скрыты по жалобам", Comment.objects.filter(status=Comment.Status.HIDDEN).count(),
         admin_url("comments_comment_changelist", "status__exact=hidden")),
        ("warning", "Объявления скрыты по жалобам", Ad.objects.filter(status=Ad.Status.HIDDEN).count(),
         admin_url("classifieds_ad_changelist", "status__exact=hidden")),
        ("info", "Комментарии ждут проверки", Comment.objects.filter(status=Comment.Status.PENDING).count(),
         admin_url("comments_comment_changelist", "status__exact=pending")),
        ("info", "Объявления ждут проверки", Ad.objects.filter(status=Ad.Status.PENDING).count(),
         admin_url("classifieds_ad_changelist", "status__exact=pending")),
        ("info", "События ждут проверки", Event.objects.filter(status=Event.Status.PENDING).count(),
         admin_url("events_event_changelist", "status__exact=pending")),
        ("info", "Заявки бизнесов ждут проверки", Submission.objects.filter(status=Submission.Status.PENDING).count(),
         admin_url("directory_submission_changelist", "status__exact=pending")),
        ("info", "💡 Подсказки из соцсетей ждут подтверждения", Hint.objects.filter(status=Hint.Status.OPEN).count(),
         admin_url("social_hint_changelist", "status__exact=open")),
    ]
    for level, text, n, url in queues:
        if n:
            add(level, text, url, n)
    if not conf.telegram_enabled:
        add("info", "Telegram в режиме dry-run: посты не отправляются в канал", admin_url("core_sitesettings_changelist"))
    order = {"critical": 0, "serious": 1, "warning": 2, "info": 3}
    return sorted(items, key=lambda i: order[i["level"]])


def build_dashboard() -> dict:
    from core.models import SiteSettings

    now = timezone.now()
    conf = SiteSettings.load()
    pipeline = pipeline_block(now)
    budget = budget_block(conf)
    sources = sources_block(now)
    return {
        "now": now,
        "conf": conf,
        "pipeline": pipeline,
        "budget": budget,
        "content": content_block(now),
        "funnel": funnel_block(now),
        "traffic": traffic_block(now),
        "sources": sources,
        "community": community_block(now),
        "attention": attention_block(conf, pipeline, budget, sources),
        "mail": mail_block(),
    }


def mail_block() -> dict:
    """Ящик редакции: настроен ли и сколько непрочитанных (по последнему открытию почты, без IMAP здесь)."""
    from django.core.cache import cache

    from inbox.models import MailSettings
    from inbox.views import UNSEEN_CACHE_KEY

    ms = MailSettings.load()
    return {"ms": ms, "unseen": cache.get(UNSEEN_CACHE_KEY)}


# --- подключение к админке ------------------------------------------------------------------------


@require_POST
def run_pipeline_now(request):
    from pipeline.runner import AlreadyRunning, start_pipeline

    if not request.user.is_superuser:
        messages.error(request, "Запускать конвейер вручную может только администратор")
        return redirect("admin:index")
    try:
        run = start_pipeline(fetch=True, write=True, source="admin")
    except AlreadyRunning as exc:
        messages.warning(request, f"Конвейер уже работает (запуск от {timezone.localtime(exc.run.started_at):%H:%M})")
        return redirect("admin:index")
    messages.success(request, "Конвейер запущен в фоне — ход виден в журнале запуска")
    return redirect("admin:pipeline_pipelinerun_change", run.pk)


def install(site: admin.AdminSite) -> None:
    """Главная админки показывает сводку; кнопка «Запустить конвейер» — отдельный POST-адрес."""
    original_index = site.index
    original_get_urls = site.get_urls

    def index(request, extra_context=None):
        return original_index(request, {**build_dashboard(), **(extra_context or {})})

    def get_urls():
        return [path("dashboard/run-pipeline/", site.admin_view(run_pipeline_now), name="dashboard-run-pipeline"),
                *original_get_urls()]

    site.index = index
    site.get_urls = get_urls
