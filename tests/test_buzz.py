"""Резонансные истории: каждый день пара скандалов и необычных случаев сверх лимита, даже если по важности
они не прошли бы отбор. Свой дневной лимит, живая подача, но строгая проверка фактов."""

from unittest import mock

import pytest
from django.test import override_settings
from django.utils import timezone

from core.models import SiteSettings
from news.models import Article, Story, Topic
from pipeline import ai, prompts, services
from pipeline.decisions import decide
from pipeline.schemas import Classification, Draft, Verification
from pipeline.services import RunLog, classify_story, write_pending

from .test_social import FakeDeepSeek
from .test_value_seo import answers, make_story

pytestmark = pytest.mark.django_db


def story(title, *, score, buzz, topic=None):
    s = make_story(title, score=score)
    Story.objects.filter(pk=s.pk).update(topic=Topic.objects.get(slug=topic) if topic else None,
                                         classification={"buzz": buzz})
    s.refresh_from_db()
    return s


def run(fake=None):
    fake = fake or FakeDeepSeek(answers())
    with mock.patch.object(ai, "get_client", return_value=fake):
        write_pending(RunLog())
    return fake


def written_ids():
    return set(Article.objects.filter(story__isnull=False).values_list("story_id", flat=True))


@pytest.fixture
def evening(monkeypatch):
    monkeypatch.setattr(services, "MORNING_UNTIL_HOUR", 0)  # вечерний проход: весь дневной лимит


@override_settings(AI_PROVIDER="deepseek")
def test_scandal_below_score_threshold_is_written_as_buzz(evening):
    SiteSettings.objects.update(min_score_to_write=5, max_buzz_per_day=2, min_buzz_score=7)
    scandal = story("Miami commissioner charged with stealing campaign funds", score=3, buzz=9)
    fake = run()
    article = Article.objects.get(story=scandal)
    assert article.is_buzz and article.status == Article.Status.PUBLISHED
    write_call = next(c for c in fake.calls if c["schema"] is Draft)
    assert write_call["user"].startswith(prompts.BUZZ_FORMAT)
    assert "Формат: резонансная история" in write_call["system"]  # правило 16 в системном промпте


@override_settings(AI_PROVIDER="deepseek")
def test_regular_article_gets_no_buzz_format(evening):
    regular = story("Florida changes driver license rules", score=8, buzz=2, topic="laws")
    fake = run()
    assert not Article.objects.get(story=regular).is_buzz
    write_call = next(c for c in fake.calls if c["schema"] is Draft)
    assert prompts.BUZZ_FORMAT not in write_call["user"]


@override_settings(AI_PROVIDER="deepseek")
def test_most_resonant_win_and_rest_are_skipped_with_reason(evening):
    SiteSettings.objects.update(min_score_to_write=5, max_buzz_per_day=2, min_buzz_score=7)
    top = story("Sheriff fired after secret recordings leak", score=4, buzz=10)
    second = story("HOA board sued over 300 dollar fines for flamingos", score=2, buzz=8)
    third = story("Mayor caught parking in fire lane again", score=3, buzz=7)
    dull = story("County updates library hours", score=2, buzz=1)
    run()
    assert written_ids() == {top.pk, second.pk}
    third.refresh_from_db()
    dull.refresh_from_db()
    assert third.status == Story.Status.SKIPPED and "резонансные истории на сегодня уже взяты" in third.note
    assert dull.status == Story.Status.SKIPPED and "ниже порога" in dull.note and "Резонанс" not in dull.note


@override_settings(AI_PROVIDER="deepseek")
def test_buzz_is_on_top_of_daily_and_topic_limits(evening):
    SiteSettings.objects.update(max_articles_per_day=1, max_per_topic_per_day=1, min_score_to_write=4,
                                max_buzz_per_day=2, min_buzz_score=7)
    important = story("New law on rental deposits", score=9, buzz=3, topic="laws")
    # Важная, но место в общем лимите уже занято — а резонанс высокий: идёт резонансной.
    skipped_by_limit = story("Tampa police chief resigns amid scandal", score=7, buzz=9, topic="laws")
    low = story("Florida man wrestles alligator in Walmart parking lot", score=2, buzz=8, topic="incidents")
    run()
    assert written_ids() == {important.pk, skipped_by_limit.pk, low.pk}
    assert set(Article.objects.filter(is_buzz=True).values_list("story_id", flat=True)) == {skipped_by_limit.pk,
                                                                                            low.pk}
    # Резонансные не съедают общий лимит и лимит темы на завтрашние проходы этого дня.
    assert services.counted_articles_today() == 1
    assert services.articles_by_group_today()["laws"] == 1
    assert services.counted_articles_today(buzz=True) == 2


@override_settings(AI_PROVIDER="deepseek")
def test_morning_takes_half_and_evening_the_rest(monkeypatch):
    SiteSettings.objects.update(min_score_to_write=5, max_buzz_per_day=2, min_buzz_score=7)
    monkeypatch.setattr(services, "MORNING_UNTIL_HOUR", 24)  # утро
    first = story("Developer accused of bribing zoning board", score=3, buzz=9)
    story("School board member arrested at protest", score=3, buzz=8)
    run()
    assert written_ids() == {first.pk}

    monkeypatch.setattr(services, "MORNING_UNTIL_HOUR", 0)  # вечер
    evening_story = story("Theme park worker films guests in secret", score=3, buzz=8)
    run()
    assert evening_story.pk in written_ids() and Article.objects.filter(is_buzz=True).count() == 2
    third = story("Another scandal the same day", score=3, buzz=10)
    run()
    assert third.pk not in written_ids()  # дневной лимит резонансных исчерпан


@override_settings(AI_PROVIDER="deepseek")
def test_zero_limit_turns_buzz_off(evening):
    SiteSettings.objects.update(min_score_to_write=5, max_buzz_per_day=0)
    scandal = story("Miami commissioner charged with stealing campaign funds", score=3, buzz=10)
    run()
    scandal.refresh_from_db()
    assert not Article.objects.exists() and scandal.status == Story.Status.SKIPPED


@override_settings(AI_PROVIDER="deepseek")
def test_business_overflow_is_not_a_buzz_candidate(evening):
    SiteSettings.objects.update(max_business_per_day=0, max_buzz_per_day=2, min_buzz_score=7)
    biz = story("Florida bank CEO charged with fraud", score=7, buzz=9, topic="business")
    run()
    biz.refresh_from_db()
    assert not Article.objects.exists() and "бизнес-заметок" in biz.note


@override_settings(AI_PROVIDER="deepseek")
def test_old_stories_without_buzz_score_are_not_picked(evening):
    SiteSettings.objects.update(min_score_to_write=5, max_buzz_per_day=2, min_buzz_score=0)
    old = make_story("Classified before buzz existed", score=3)  # classification == {}
    run()
    old.refresh_from_db()
    assert not Article.objects.exists() and old.status == Story.Status.SKIPPED


@override_settings(AI_PROVIDER="deepseek")
def test_doubtful_scandal_goes_to_review_even_when_publishing_everything(evening):
    SiteSettings.objects.update(min_score_to_write=5, publish_without_review=True)
    scandal = story("Miami commissioner charged with stealing campaign funds", score=3, buzz=9)
    fake_answers = answers()
    fake_answers[Verification] = Verification(ok=False, confidence=0.7, issues=["Обвинение без ссылки на полицию"])
    run(FakeDeepSeek(fake_answers))
    article = Article.objects.get(story=scandal)
    assert article.status == Article.Status.REVIEW and article.is_buzz
    assert "Резонансная история, а проверка сомневается" in article.review_reason


def test_decide_buzz_rule():
    base = dict(score=3, is_urgent=False, is_sensitive=True, has_official_source=False, verified_ok=True,
                verifier_confidence=0.95, issues=[], insufficient_facts=False, auto_publish_enabled=True,
                auto_publish_min_score=7, min_confidence=0.8, publish_without_review=True, word_count=450,
                min_words=400)
    assert decide(**base, is_buzz=True).publish  # чистая проверка — выходит как всё остальное
    doubt = decide(**{**base, "issues": ["имя частного лица"]}, is_buzz=True)
    assert not doubt.publish and "имя частного лица" in doubt.reason
    assert decide(**{**base, "issues": ["имя частного лица"]}).publish  # обычная заметка — как раньше


@override_settings(AI_PROVIDER="deepseek")
def test_classifier_stores_buzz_and_prompt_explains_it():
    s = make_story("Orlando mayor's aide caught selling city parking permits", status=Story.Status.NEW)
    classification = Classification(score=3, topic="other", region="orlando", is_urgent=False, is_sensitive=True,
                                    reason="скандал в мэрии", buzz=9)
    with mock.patch.object(ai, "get_client", return_value=FakeDeepSeek(answers(classification=classification))):
        classify_story(s)
    s.refresh_from_db()
    assert services.story_buzz(s) == 9
    assert "Резонанс (buzz, 0–10)" in prompts.CLASSIFY_SYSTEM
    # Ответ без поля buzz (старый формат) тоже разбирается: резонанс 0.
    assert Classification.model_validate_json(
        '{"score": 5, "topic": "other", "region": "miami", "is_urgent": false, "is_sensitive": false,'
        ' "reason": "x"}').buzz == 0


def test_story_buzz_tolerates_bad_values():
    s = Story(title="x", created_at=timezone.now())
    for value, expected in ((None, 0), ("8", 8), ("много", 0), (15, 10), (-3, 0)):
        s.classification = {"buzz": value}
        assert services.story_buzz(s) == expected
