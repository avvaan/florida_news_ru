"""Конвейер: сбор → склейка → отбор → написание → проверка → публикация."""

from __future__ import annotations

import logging
import math
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core.models import SiteSettings
from guides.models import Guide
from news import stock
from news.covers import candidates_for, fresh_choices, primary_pool, replacement
from news.models import BUSINESS, Article, ArticleSource, Region, Story, Tag, Topic, neighbour_articles, neighbour_covers
from social.services import has_trusted_source, run_social
from sources.article_text import full_texts
from sources.fetch import fetch_all
from sources.models import Source, WeatherAlert

from . import ai, facebook, prompts, toponyms
from .budget import articles_by_group_today, counted_articles_today, current_budget, topic_group, urgent_by_group
from .clustering import cluster_items
from .decisions import decide
from .models import AICall, PipelineRun
from .schemas import Classification, CoverChoice, Draft, DuplicateCheck, Verification
from .telegram import post_article

log = logging.getLogger(__name__)

STALE_AFTER = timedelta(hours=48)
MAX_SOURCES_PER_ARTICLE = 3
MAX_SOURCES_AFTER_MERGE = 6
MERGE_WINDOW = timedelta(hours=48)
# До этого часа (по Флориде) идёт утренний проход: он берёт не больше половины дневного лимита.
MORNING_UNTIL_HOUR = 14


class RunLog:
    def __init__(self):
        self.lines: list[str] = []

    def __call__(self, message: str):
        log.info(message)
        stamp = timezone.localtime().strftime("%H:%M:%S")
        self.lines.append(f"{stamp} {message}")

    def text(self) -> str:
        return "\n".join(self.lines)


# --- Отбор -------------------------------------------------------------------

def story_items(story: Story):
    return list(story.items.select_related("source").order_by("-source__trust_weight", "published_at"))


def classify_story(story: Story) -> Story:
    items = story_items(story)
    newest = max((i.published_at or i.fetched_at for i in items), default=story.created_at)
    if timezone.now() - newest > STALE_AFTER:
        story.status = Story.Status.SKIPPED
        story.note = "Устаревшая новость (старше 48 часов)"
        story.save(update_fields=["status", "note", "updated_at"])
        return story

    recent = list(
        Article.objects.filter(created_at__gte=timezone.now() - MERGE_WINDOW)
        .exclude(status__in=[Article.Status.REJECTED, Article.Status.DRAFT]).order_by("-created_at")[:40]
    )
    result: Classification = ai.ask(
        purpose=AICall.Purpose.CLASSIFY,
        model=settings.AI_CLASSIFIER_MODEL,
        system=prompts.CLASSIFY_SYSTEM,
        user=(f"Сюжет:\n\n{prompts.story_brief(items)}{prompts.social_note(story.signals.count())}"
              f"{prompts.published_brief(recent)}"),
        output=Classification,
        max_tokens=1500,
        story=story,
    )
    story.classification = result.model_dump()
    story.score = max(0, min(10, result.score))
    story.is_urgent = result.is_urgent
    story.is_sensitive = result.is_sensitive
    story.topic = Topic.objects.filter(slug=result.topic).first()
    story.region = Region.objects.filter(slug=result.region).first()

    # Опасные предупреждения NWS — всегда срочно, вне зависимости от оценки модели.
    if any(i.source.kind == Source.Kind.NWS_ALERTS for i in items):
        story.is_urgent = True
        story.score = max(story.score, 9)
        story.topic = story.topic or Topic.objects.filter(slug="weather").first()

    same = next((a for a in recent if a.pk == result.same_as_article_id), None)
    if result.region == "outside":
        story.status = Story.Status.SKIPPED
        story.note = "Не про Флориду"
    elif same is not None:
        merge_into(same, items)
        story.status = Story.Status.MERGED
        story.note = f"То же событие, что заметка #{same.pk} «{same.title[:80]}»: добавили источники к ней"
    else:
        story.status = Story.Status.CLASSIFIED
        story.note = result.reason[:500]
    story.save()
    return story


def merge_into(article: Article, items) -> int:
    """Тот же сюжет от других СМИ: добавляем источники к уже написанной заметке вместо повтора."""
    known = set(article.sources.values_list("url", flat=True))
    order = article.sources.count()
    added = 0
    for item in items:
        if order >= MAX_SOURCES_AFTER_MERGE or item.url in known:
            continue
        ArticleSource.objects.create(article=article, source=item.source, name=item.source.name,
                                     url=item.url, title=item.title, order=order)
        known.add(item.url)
        order += 1
        added += 1
    if added and article.published_at:
        article.revised_at = timezone.now()
        article.save(update_fields=["revised_at", "updated_at"])
    return added


def classify_new(say: RunLog) -> int:
    count = 0
    for story in Story.objects.filter(status=Story.Status.NEW).order_by("created_at"):
        try:
            classify_story(story)
            count += 1
        except ai.AIError as exc:
            story.status = Story.Status.FAILED
            story.note = f"Классификация: {exc}"[:500]
            story.save(update_fields=["status", "note", "updated_at"])
            say(f"Ошибка классификации «{story.title[:60]}»: {exc}")
    return count


# --- Написание и проверка ---------------------------------------------------

# Лимит ответа автора. 8000 не хватало на крупные сюжеты с несколькими источниками (самолёт FedEx в MIA,
# наводнения — ноябрь 2026): ответ обрезался, заметка не писалась. Платим только за реально выданные токены.
WRITER_MAX_TOKENS = 16000


def write_article(story: Story, conf: SiteSettings, say: RunLog, *, buzz: bool = False) -> Article:
    """Заметка по сюжету. buzz — резонансная история сверх лимита: живая подача и строгая проверка."""
    items = story_items(story)
    texts = full_texts(items)
    if texts:
        say(f"«{story.title[:60]}»: полный текст статьи из {len(texts)} источн.")
    brief = prompts.story_brief(items, texts)
    region = story.region.name if story.region else "Флорида"
    topic = story.topic.name if story.topic else "—"

    neighbours = neighbour_covers(story.topic)
    covers = cover_choices(story.topic, story.is_urgent, neighbours)
    guides = list(Guide.objects.published().order_by("title"))
    draft: Draft = ai.ask(
        purpose=AICall.Purpose.WRITE,
        model=settings.AI_WRITER_MODEL,
        system=f"{prompts.WRITE_SYSTEM}\n\n{toponyms.prompt_block()}",
        user=(
            f"{prompts.BUZZ_FORMAT if buzz else ''}"
            f"Регион: {region}. Тема: {topic}.\n\nДанные источников:\n\n{brief}\n\n"
            f"{prompts.hints_context(story.hints.values_list('summary', flat=True))}"
            f"Обложки на выбор:\n{prompts.covers_brief(covers, set(neighbours))}\n\n"
            f"Гайды:\n{prompts.guides_brief(guides)}"
        ),
        output=Draft,
        max_tokens=WRITER_MAX_TOKENS,
        story=story,
        effort=settings.AI_WRITER_EFFORT or None,
    )
    # Страховка поверх словаря в промпте: частые ошибки транслитерации исправляем в готовом тексте.
    draft.title, draft.teaser, draft.body = (toponyms.fix_text(t) for t in (draft.title, draft.teaser, draft.body))
    draft.for_you = [toponyms.fix_text(p) for p in draft.for_you]
    verification: Verification = ai.ask(
        purpose=AICall.Purpose.VERIFY,
        model=settings.AI_VERIFIER_MODEL,
        system=prompts.VERIFY_SYSTEM,
        user=(
            f"Данные источников:\n\n{brief}\n\n"
            f"{prompts.article_for_check(draft)}"
        ),
        output=Verification,
        max_tokens=2000,
        story=story,
    )

    decision = decide(
        score=story.score or 0,
        is_urgent=story.is_urgent,
        is_sensitive=story.is_sensitive,
        has_official_source=any(i.source.is_official for i in items),
        verified_ok=verification.ok,
        verifier_confidence=verification.confidence,
        issues=verification.issues,
        insufficient_facts=draft.insufficient_facts,
        auto_publish_enabled=conf.auto_publish_enabled,
        publish_without_review=conf.publish_without_review,
        has_trusted_source=has_trusted_source(items),
        source_conflicts=verification.source_conflicts,
        word_count=len(draft.body.split()),
        min_words=conf.min_article_words,
        auto_publish_min_score=conf.auto_publish_min_score,
        min_confidence=conf.min_verifier_confidence,
        is_buzz=buzz,
    )

    if duplicate := find_published_duplicate(story, draft, say):
        existing, check = duplicate
        # Непроверенные факты (проверка не пройдена) в опубликованный текст не дописываем — только источник.
        update_existing(existing, items, check.new_facts if decision.publish else [])
        story.status = Story.Status.MERGED
        note = "" if decision.publish else f" Новые факты не добавлены: {decision.reason}"
        story.note = f"Дубль заметки #{existing.pk} «{existing.title[:80]}»: {check.reason}.{note}"[:500]
        story.save(update_fields=["status", "note", "updated_at"])
        say(f"Дубль: «{draft.title[:60]}» → обновили #{existing.pk} «{existing.title[:60]}»")
        return existing

    with transaction.atomic():
        article = Article.objects.create(
            story=story,
            title=draft.title.strip()[:120],
            teaser=draft.teaser.strip()[:300],
            body=draft.body.strip(),
            for_you="\n".join(p.strip() for p in draft.for_you[:4] if p.strip()),
            guide=next((g for g in guides if g.slug == draft.guide), None),
            region=story.region,
            topic=story.topic,
            author=conf.default_author if conf.default_author_id and conf.default_author.is_active else None,
            business_kind=business_kind(story),
            is_urgent=story.is_urgent,
            is_sensitive=story.is_sensitive,
            is_buzz=buzz,
            score=story.score,
            cover_image=draft.cover if draft.cover in {c.base for c in covers} else "",
            status=Article.Status.REVIEW,
            review_reason="" if decision.publish else decision.reason,
            verification={**verification.model_dump(), "decision": decision.reason},
        )
        attach_sources(article, items)
        attach_tags(article, draft.tags)
        story.status = Story.Status.WRITTEN
        story.save(update_fields=["status", "updated_at"])

    if decision.publish:
        publish_article(article, say=say)
    else:
        say(f"На проверку: «{article.title}» — {decision.reason}")
    return article


DEDUP_WINDOW = timedelta(hours=48)


def find_published_duplicate(story: Story, draft: Draft, say: RunLog):
    """Перед публикацией: та же ли это история, что уже опубликованная за 48 часов (Claude Haiku)?

    Возвращает (заметка, ответ) или None. Сбой ИИ не мешает публикации — пишем как обычно.
    """
    recent = list(
        Article.objects.filter(status=Article.Status.PUBLISHED, published_at__gte=timezone.now() - DEDUP_WINDOW)
        .order_by("-published_at")[:30]
    )
    if not recent:
        return None
    try:
        check: DuplicateCheck = ai.ask(
            purpose=AICall.Purpose.DEDUP, provider=settings.AI_DEDUP_PROVIDER, model=settings.AI_DEDUP_MODEL,
            system=prompts.DEDUP_SYSTEM, user=prompts.dedup_brief(draft, recent), output=DuplicateCheck,
            max_tokens=1500, story=story, effort="low" if settings.AI_DEDUP_PROVIDER == "anthropic" else None,
        )
    except ai.AIError as exc:
        say(f"Проверка дублей: сбой ИИ — {exc}; публикуем как обычно")
        return None
    existing = next((a for a in recent if a.pk == check.article_id), None)
    return (existing, check) if check.same_story and existing else None


def update_existing(article: Article, items, new_facts: list[str]) -> Article:
    """Дубль: новые источники и факты — в уже опубликованную заметку, отметка «Обновлено»."""
    merge_into(article, items)
    facts = [f.strip() for f in new_facts[:3] if f.strip()]
    if facts:
        article.body = article.body.rstrip() + "\n\nОбновлено: " + " ".join(facts)
    article.revised_at = timezone.now()
    article.save(update_fields=["body", "revised_at", "updated_at"])
    return article


def cover_choices(topic, is_urgent: bool, neighbours: list[str]):
    """Обложки, из которых ИИ выбирает: подходящие рубрике и не повторяющие соседей в ленте."""
    slug = topic.slug if topic else None
    return fresh_choices(candidates_for(slug, is_urgent), neighbours, primary_pool(slug, is_urgent))


def article_neighbours(article: Article) -> list[str]:
    return neighbour_covers(article.topic, at=article.published_at, exclude_pk=article.pk)


def choose_cover(article: Article) -> str:
    """Заново подбирает обложку уже написанной заметке по её тексту. Возвращает id или ""."""
    neighbours = article_neighbours(article)
    covers = cover_choices(article.topic, article.is_urgent, neighbours)
    choice: CoverChoice = ai.ask(
        purpose=AICall.Purpose.COVER,
        model=settings.AI_CLASSIFIER_MODEL,
        system=prompts.COVER_SYSTEM,
        user=(
            f"<article>\nЗаголовок: {article.title}\nАнонс: {article.teaser}\n\n{article.body}\n</article>\n\n"
            f"Обложки на выбор:\n{prompts.covers_brief(covers, set(neighbours))}"
        ),
        output=CoverChoice,
        max_tokens=500,
        story=article.story,
    )
    if choice.cover not in {c.base for c in covers}:
        return ""
    article.cover_image = choice.cover
    article.cover_manual = False
    article.save(update_fields=["cover_image", "cover_manual", "updated_at"])
    return choice.cover


def repeats_neighbour(article: Article) -> bool:
    """Обложка повторяет более раннюю соседнюю заметку или выбранную вручную более позднюю.

    Повтор с более поздней обычной заметкой исправит она сама: замены идут от старых к новым.
    """
    at = article.published_at or timezone.now()
    near = neighbour_articles(article.topic, at=at, exclude_pk=article.pk)
    return article.cover in {a.cover for a in near if a.published_at <= at or a.cover_manual}


def refresh_cover(article: Article) -> bool:
    """Если обложка повторяет соседей в ленте — ставит другую без ИИ. Вручную выбранную не трогает.

    Не сохраняет: вызывающий пишет cover_image сам. Возвращает True, если обложка сменилась.
    """
    if article.cover_manual:
        return False
    neighbours = article_neighbours(article)
    current = article.cover_info
    if current.base not in neighbours:
        return False
    slug = article.topic.slug if article.topic else None
    choices = cover_choices(article.topic, article.is_urgent, neighbours)
    new = replacement(choices, (current.pool, primary_pool(slug, article.is_urgent)), article.pk)
    if new.base == current.base:
        return False
    article.cover_image = new.base
    return True


def rechoose_covers(articles, *, run: PipelineRun | None = None) -> PipelineRun:
    """Подбор обложек пачке заметок. Журнал и итоги — в запуске конвейера, как у обычного прохода."""
    run = run or PipelineRun.objects.create(stats={"task": "covers"})
    say = RunLog()
    stats = {"task": "covers", "covers_changed": 0, "covers_failed": 0}
    try:
        for article in articles:
            budget = current_budget()
            if budget.money_exceeded:
                say(f"Лимит ИИ на сегодня исчерпан (${budget.spent_today:.2f}/${budget.budget}) — остановились")
                break
            try:
                cover = choose_cover(article)
            except ai.AIError as exc:
                stats["covers_failed"] += 1
                say(f"«{article.title[:60]}»: ошибка — {exc}")
                continue
            if cover:
                stats["covers_changed"] += 1
                say(f"«{article.title[:60]}» → {cover}")
            else:
                stats["covers_failed"] += 1
                say(f"«{article.title[:60]}»: ИИ вернул неизвестную обложку, оставили прежнюю")
        say(f"Обложки: подобрано {stats['covers_changed']}, не вышло {stats['covers_failed']}")
    except Exception as exc:  # noqa: BLE001
        run.success = False
        say(f"Сбой: {type(exc).__name__}: {exc}")
        log.exception("Сбой подбора обложек")
    run.finished_at = timezone.now()
    run.stats = {**run.stats, **stats}
    run.log = say.text()
    run.save()
    return run


def fix_repeated_covers(articles, *, use_ai: bool = True, run: PipelineRun | None = None) -> PipelineRun:
    """Заменяет обложки, которые повторяют соседей в ленте. Вручную выбранные не трогает.

    Идём от старых заметок к новым. Новую картинку подбирает ИИ из неповторяющихся; без ИИ
    (use_ai=False, лимит, сбой) — берём другую из того же набора.
    """
    run = run or PipelineRun.objects.create(stats={"task": "covers"})
    say = RunLog()
    stats = {"task": "covers", "covers_changed": 0, "covers_failed": 0}
    try:
        for article in sorted(articles, key=lambda a: (a.published_at or a.created_at, a.pk)):
            old = article.cover
            if article.cover_manual or not repeats_neighbour(article):
                continue
            cover = ""
            if use_ai and not current_budget().money_exceeded:
                try:
                    cover = choose_cover(article)
                except ai.AIError as exc:
                    say(f"«{article.title[:60]}»: ошибка ИИ — {exc}")
            if cover == old:
                cover = ""
            if not cover and refresh_cover(article):
                article.save(update_fields=["cover_image", "updated_at"])
                cover = article.cover_image
            if cover:
                stats["covers_changed"] += 1
                say(f"«{article.title[:60]}»: {old} → {cover}")
            else:
                stats["covers_failed"] += 1
                say(f"«{article.title[:60]}»: замены нет, оставили {old}")
        say(f"Повторы обложек: заменено {stats['covers_changed']}, не вышло {stats['covers_failed']}")
    except Exception as exc:  # noqa: BLE001
        run.success = False
        say(f"Сбой: {type(exc).__name__}: {exc}")
        log.exception("Сбой замены повторов обложек")
    run.finished_at = timezone.now()
    run.stats = {**run.stats, **stats}
    run.log = say.text()
    run.save()
    return run


def attach_sources(article: Article, items) -> None:
    seen_sources = set()
    order = 0
    for item in items:
        if item.source_id in seen_sources:
            continue
        seen_sources.add(item.source_id)
        ArticleSource.objects.create(
            article=article, source=item.source, name=item.source.name,
            url=item.url, title=item.title, order=order,
        )
        order += 1
        if order >= MAX_SOURCES_PER_ARTICLE:
            break


def attach_tags(article: Article, names: list[str]) -> None:
    for name in names[:4]:
        name = name.strip().strip("#")[:60]
        if not name:
            continue
        tag = Tag.objects.filter(name__iexact=name).first() or Tag.objects.create(name=name)
        article.tags.add(tag)


def business_kind(story: Story) -> str:
    """Блок раздела /business/ (акции, сделки, другое) — только для темы «Бизнес»."""
    if not story.topic or story.topic.slug != BUSINESS:
        return ""
    kind = (story.classification or {}).get("business_kind")
    return kind if kind in ("stocks", "deals", "other") else "other"


def publication_quota(conf: SiteSettings, business: bool = False, buzz: bool = False) -> int:
    """Сколько ещё несрочных заметок можно выпустить в этот проход.

    Утренний проход берёт не больше половины дневного лимита, вечерний — остаток.
    Срочное в лимит не входит и не считается. У раздела «Бизнес» и у резонансных историй свои лимиты.
    """
    now = timezone.localtime()
    used = counted_articles_today(business=business, buzz=buzz)
    if buzz:
        limit = conf.max_buzz_per_day
    else:
        limit = conf.max_business_per_day if business else conf.max_articles_per_day
    cap = math.ceil(limit / 2) if now.hour < MORNING_UNTIL_HOUR else limit
    return max(0, cap - used)


MAX_WRITE_FAILURES = 2  # столько неожиданных сбоев подряд — и запись заметок на этот запуск прекращается


def write_pending(say: RunLog) -> int:
    conf = SiteSettings.load()
    queue = (
        Story.objects.filter(status=Story.Status.CLASSIFIED, article__isnull=True).select_related("topic")
        .order_by("-is_urgent", "-score", "created_at")
    )
    written = failures = 0
    quotas = {False: publication_quota(conf), True: publication_quota(conf, business=True)}
    limits = {False: conf.max_articles_per_day, True: conf.max_business_per_day}
    # Разнообразие ленты: затяжное событие (наводнение) не должно занять все места.
    per_group, urgent_per_group = articles_by_group_today(), urgent_by_group()
    # Не прошедшие отбор по важности или лимитам — кандидаты в резонансные истории (см. write_buzz).
    leftovers: list[tuple[Story, str]] = []
    broken = False
    for story in queue:
        business = story.topic_id is not None and story.topic.slug == BUSINESS
        group = topic_group(story.topic.slug if story.topic_id else None)
        if story.is_urgent and not business and urgent_per_group[group] >= conf.urgent_per_topic_12h:
            # Срочное по этой теме уже было несколько раз за 12 часов: дальше — как обычная заметка.
            story.is_urgent = False
            story.note = (f"Срочных по теме за 12 часов уже {urgent_per_group[group]} — идёт как обычная. "
                          f"{story.note}")[:500]
            story.save(update_fields=["is_urgent", "note", "updated_at"])
        skip = ""
        if not story.is_urgent and (story.score or 0) < conf.min_score_to_write:
            skip = story.note or f"Важность {story.score} ниже порога {conf.min_score_to_write}"
        elif not story.is_urgent and quotas[business] <= 0:
            # Очередь отсортирована по важности: всё, что ниже, — менее важное, отклоняем.
            section = "бизнес-заметок" if business else "публикаций"
            skip = (f"Лимит {section} на сегодня ({limits[business]}): "
                    f"взяли более важные (важность {story.score})")
        elif not story.is_urgent and not business and per_group[group] >= conf.max_per_topic_per_day:
            name = story.topic.name if story.topic_id else "без темы"
            skip = (f"Лимит темы «{name}» на сегодня ({conf.max_per_topic_per_day}): "
                    f"оставляем место другим темам (важность {story.score})")
        if skip:
            if business:
                skip_story(story, skip)
            else:
                leftovers.append((story, skip))
            continue
        budget = current_budget(conf)
        if budget.money_exceeded if business else not budget.allows(story.is_urgent):
            say(
                f"Лимит: заметок {budget.articles_today}/{budget.max_articles}, "
                f"ИИ ${budget.spent_today:.2f}/${budget.budget} — пишем только срочное"
            )
            continue  # сюжет остаётся в очереди и может пойти завтра, если не устареет
        try:
            write_article(story, conf, say)
            written += 1
            if story.is_urgent:
                urgent_per_group[group] += 1
            else:
                quotas[business] -= 1
                per_group[group] += not business
            failures = 0
        except ai.AIError as exc:
            story.status = Story.Status.FAILED
            story.note = f"Написание: {exc}"[:500]
            story.save(update_fields=["status", "note", "updated_at"])
            say(f"Ошибка написания «{story.title[:60]}»: {exc}")
        except Exception as exc:  # noqa: BLE001 — сбой одной заметки не останавливает остальные
            log.exception("Сбой записи заметки по сюжету #%s", story.pk)
            failures += 1
            story.status = Story.Status.FAILED
            story.note = f"Сбой записи: {type(exc).__name__}: {exc}"[:500]
            story.save(update_fields=["status", "note", "updated_at"])
            say(f"Сбой записи «{story.title[:60]}»: {type(exc).__name__}: {str(exc)[:200]}")
            if failures >= MAX_WRITE_FAILURES:
                # Подряд падает одно и то же — похоже на поломку (база, выкладка), а не на сюжет.
                # Остальное оставляем в очереди до следующего запуска, деньги на ИИ не тратим.
                say(f"Сбой записи {failures} раза подряд — остальные сюжеты ждут следующего запуска")
                broken = True
                break
    if broken:
        for story, note in leftovers:
            skip_story(story, note)
        return written
    return written + write_buzz(leftovers, conf, say)


def skip_story(story: Story, note: str) -> None:
    story.status = Story.Status.SKIPPED
    story.note = note[:500]
    story.save(update_fields=["status", "note", "updated_at"])


def story_buzz(story: Story) -> int:
    """Резонанс сюжета 0–10 из ответа классификатора (у сюжетов, оценённых до появления оценки, — 0)."""
    try:
        return max(0, min(10, int((story.classification or {}).get("buzz") or 0)))
    except (TypeError, ValueError):
        return 0


def write_buzz(leftovers: list[tuple[Story, str]], conf: SiteSettings, say: RunLog) -> int:
    """Резонансные истории сверх лимита: скандалы и необычные случаи, которые не прошли отбор по важности.

    Из сюжетов, отсеянных в этом проходе, берём самые резонансные (не ниже порога) — не больше своего
    дневного лимита (утром половина). Остальные пропускаем с прежней причиной.
    """
    quota = publication_quota(conf, buzz=True)
    candidates = sorted(
        (pair for pair in leftovers if story_buzz(pair[0]) >= max(1, conf.min_buzz_score)),
        key=lambda pair: (-story_buzz(pair[0]), -(pair[0].score or 0), pair[0].created_at),
    )
    chosen = {story.pk for story, _ in candidates[:quota]}
    written = 0
    for story, note in leftovers:
        if story.pk not in chosen:
            if story_buzz(story) >= max(1, conf.min_buzz_score):
                note = f"{note}. Резонанс {story_buzz(story)}, но резонансные истории на сегодня уже взяты"
            skip_story(story, note)
            continue
        budget = current_budget(conf)
        if budget.money_exceeded:
            skip_story(story, f"{note}. Резонанс {story_buzz(story)}, но лимит $ на ИИ на сегодня исчерпан")
            continue
        say(f"Резонансная история (резонанс {story_buzz(story)}, важность {story.score}): «{story.title[:60]}»")
        try:
            write_article(story, conf, say, buzz=True)
            written += 1
        except ai.AIError as exc:
            story.status = Story.Status.FAILED
            story.note = f"Написание: {exc}"[:500]
            story.save(update_fields=["status", "note", "updated_at"])
            say(f"Ошибка написания «{story.title[:60]}»: {exc}")
        except Exception as exc:  # noqa: BLE001 — сбой одной заметки не останавливает остальные
            log.exception("Сбой записи резонансной заметки по сюжету #%s", story.pk)
            story.status = Story.Status.FAILED
            story.note = f"Сбой записи: {type(exc).__name__}: {exc}"[:500]
            story.save(update_fields=["status", "note", "updated_at"])
            say(f"Сбой записи «{story.title[:60]}»: {type(exc).__name__}: {str(exc)[:200]}")
    return written


# --- Публикация --------------------------------------------------------------

URGENT_DEFAULT_TTL = timedelta(hours=6)


def urgent_expiry(article: Article):
    """До какого времени «Срочно»: окончание предупреждения NWS из источников сюжета, иначе 6 часов."""
    start = article.published_at or timezone.now()
    guids = list(article.story.items.values_list("guid", flat=True)) if article.story_id else []
    ends = [e for e in WeatherAlert.objects.filter(external_id__in=guids).values_list("expires", flat=True) if e]
    return max(ends) if ends else start + URGENT_DEFAULT_TTL


def publish_article(article: Article, *, say=log.info) -> Article:
    article.status = Article.Status.PUBLISHED
    article.published_at = article.published_at or timezone.now()
    article.review_reason = ""
    if article.is_urgent and not article.expires_at:
        article.expires_at = urgent_expiry(article)
    # Пока заметка ждала проверки, соседи в ленте могли взять ту же картинку.
    refresh_cover(article)
    article.save(update_fields=["status", "published_at", "review_reason", "expires_at", "cover_image",
                                "updated_at"])
    say(f"Опубликовано: «{article.title}»")
    try:
        stock.attach(article, say=say)  # до соцсетей: пусть и там будет фото, а не рисунок
    except Exception as exc:  # noqa: BLE001 — без фото заметка остаётся с обложкой рубрики
        say(f"Фото со стока: ошибка — {type(exc).__name__}: {str(exc)[:200]}")
        log.exception("Сбой подбора фото")
    try:
        result = post_article(article)
        say(f"Telegram: {result}")
    except Exception as exc:  # noqa: BLE001 — сбой Telegram не отменяет публикацию на сайте
        say(f"Telegram: ошибка — {exc}")
    try:
        say(f"Facebook: {facebook.post_article(article)}")
    except Exception as exc:  # noqa: BLE001 — сбой Facebook тоже не отменяет публикацию
        say(f"Facebook: ошибка — {exc}")
    if article.is_urgent:
        try:
            from newsletter.mailer import send_alert

            say(f"Срочное письмо подписчикам: {send_alert(article)}")
        except Exception as exc:  # noqa: BLE001 — сбой почты тоже не отменяет публикацию
            say(f"Срочное письмо подписчикам: ошибка — {exc}")
            log.exception("Сбой срочной рассылки")
    return article


def reject_article(article: Article) -> Article:
    article.status = Article.Status.REJECTED
    article.save(update_fields=["status", "updated_at"])
    return article


# --- Полный проход -----------------------------------------------------------

def run_pipeline(*, fetch: bool = True, write: bool = True, run: PipelineRun | None = None) -> PipelineRun:
    run = run or PipelineRun.objects.create()
    say = RunLog()
    stats: dict = {}
    try:
        if fetch:
            results = fetch_all()
            stats["sources_ok"] = sum(1 for r in results if not r.error)
            stats["sources_failed"] = sum(1 for r in results if r.error)
            stats["items_new"] = sum(r.created for r in results)
            for r in results:
                if r.error:
                    say(f"Источник «{r.source.name}»: ошибка — {r.error[:200]}")
            say(f"Сбор: новых записей {stats['items_new']}, ошибок источников {stats['sources_failed']}")
        stats.update(cluster_items())
        say(f"Склейка: новых сюжетов {stats['new_stories']}, присоединено {stats['attached']}")
        if write:
            try:
                stats.update(run_social(say))
            except Exception as exc:  # noqa: BLE001 — сбой соцсетей не мешает новостям
                say(f"Соцсети: сбой этапа — {type(exc).__name__}: {exc}")
                log.exception("Сбой этапа сигналов")
            try:
                from directory.moderation import moderate_pending

                stats["submissions_moderated"] = moderate_pending(say)
            except Exception as exc:  # noqa: BLE001 — сбой модерации заявок не мешает новостям
                say(f"Заявки бизнесов: сбой — {type(exc).__name__}: {exc}")
                log.exception("Сбой модерации заявок")
            try:
                from events.moderation import moderate_pending as moderate_events

                stats["events_moderated"] = moderate_events(say)
            except Exception as exc:  # noqa: BLE001 — сбой афиши не мешает новостям
                say(f"Афиша: сбой — {type(exc).__name__}: {exc}")
                log.exception("Сбой модерации афиши")
            try:
                from classifieds.moderation import moderate_pending as moderate_ads

                stats["ads_moderated"] = moderate_ads(say)
            except Exception as exc:  # noqa: BLE001 — сбой объявлений не мешает новостям
                say(f"Объявления: сбой — {type(exc).__name__}: {exc}")
                log.exception("Сбой модерации объявлений")
            try:
                from comments.moderation import moderate_pending as moderate_comments

                stats["comments_moderated"] = moderate_comments(say)
            except Exception as exc:  # noqa: BLE001 — сбой комментариев не мешает новостям
                say(f"Комментарии: сбой — {type(exc).__name__}: {exc}")
                log.exception("Сбой модерации комментариев")
            try:
                from lenta.moderation import moderate_pending as moderate_lenta

                stats["lenta_moderated"] = moderate_lenta(say)
            except Exception as exc:  # noqa: BLE001 — сбой ленты не мешает новостям
                say(f"Лента: сбой модерации — {type(exc).__name__}: {exc}")
                log.exception("Сбой модерации ленты")
            stats["classified"] = classify_new(say)
            stats["written"] = write_pending(say)
            say(f"Отбор: {stats['classified']}, написано заметок: {stats['written']}")
            try:
                from lenta.bots import run_bots

                stats["lenta_bot_posts"] = run_bots(say)  # после новых заметок: дайджесту есть что пересказать
            except Exception as exc:  # noqa: BLE001 — сбой ботов ленты не мешает новостям
                say(f"Лента: сбой ботов — {type(exc).__name__}: {exc}")
                log.exception("Сбой ботов ленты")
            try:
                from core.translation import translate_pending

                stats["translated_uk"] = translate_pending(say)
            except Exception as exc:  # noqa: BLE001 — сбой перевода не мешает новостям
                say(f"Перевод на украинский: сбой — {type(exc).__name__}: {exc}")
                log.exception("Сбой перевода на украинский")
        stats["ai_cost_today"] = str(AICall.objects.today().total_cost())
    except Exception as exc:  # noqa: BLE001
        run.success = False
        say(f"Сбой конвейера: {type(exc).__name__}: {exc}")
        log.exception("Сбой конвейера")
    run.finished_at = timezone.now()
    run.stats = {**run.stats, **stats}
    run.log = say.text()
    run.save()
    return run
