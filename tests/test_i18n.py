"""Украинская версия: адреса /uk/…, переключатель языка, перевод контента (поля *_uk) и его SEO."""

from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone, translation

from core import translation as tr
from core.i18n import is_uk
from guides.models import Guide
from news.models import Article, Region, Topic

pytestmark = pytest.mark.django_db


@pytest.fixture
def article():
    return Article.objects.create(
        title="Налоговые каникулы на товары к урагану", teaser="Что входит в список",
        body="Первый абзац.\n\nВторой абзац.", region=Region.objects.get(slug="miami"),
        topic=Topic.objects.get(slug="money"), status=Article.Status.PUBLISHED, published_at=timezone.now(),
        keep_indexed=True,
    )


def test_russian_stays_at_root_and_ukrainian_under_prefix(client):
    ru = client.get("/").content.decode()
    uk = client.get("/uk/").content.decode()
    assert '<html lang="ru">' in ru and '<html lang="uk">' in uk


def test_ukrainian_browser_lands_on_uk_version(client):
    """Язык браузера решает, какая версия откроется; выбор в переключателе (cookie lang) важнее браузера."""
    to_uk = client.get("/guides/?page=2", HTTP_ACCEPT_LANGUAGE="uk-UA,uk;q=0.9,en;q=0.8")
    assert to_uk.status_code == 302 and to_uk["Location"] == "/uk/guides/?page=2"
    assert "Accept-Language" in to_uk["Vary"]
    for header in ("ru-RU,ru;q=0.9,uk;q=0.8", "en-US,en;q=0.9", ""):
        assert client.get("/guides/", HTTP_ACCEPT_LANGUAGE=header).status_code == 200
    assert client.get("/", HTTP_ACCEPT_LANGUAGE="en-US,uk;q=0.5").status_code == 302  # из ru/uk выше украинский
    client.cookies["lang"] = "ru"
    assert client.get("/", HTTP_ACCEPT_LANGUAGE="uk").status_code == 200
    client.cookies["lang"] = "uk"
    assert client.get("/", HTTP_ACCEPT_LANGUAGE="ru").status_code == 302


def test_bots_and_non_pages_are_not_redirected(client):
    assert client.get("/", HTTP_ACCEPT_LANGUAGE="uk", HTTP_USER_AGENT="Googlebot/2.1").status_code == 200
    for path in ("/sitemap.xml", "/robots.txt", "/healthz"):
        assert client.get(path, HTTP_ACCEPT_LANGUAGE="uk").status_code == 200, path
    assert client.get("/uk/", HTTP_ACCEPT_LANGUAGE="uk").status_code == 200


def test_old_domain_redirects_to_tutflorida(client, settings):
    settings.ALLOWED_HOSTS = ["*"]
    for host in ("florida-ru.com", "www.florida-ru.com"):
        resp = client.get("/guides/?page=2", HTTP_HOST=host)
        assert resp.status_code == 301 and resp["Location"] == f"{settings.SITE_URL}/guides/?page=2"
    assert client.get("/healthz", HTTP_HOST="florida-ru.com").status_code == 200


def test_switcher_points_to_same_page_in_other_language(client):
    html = client.get("/guides/").content.decode()
    assert 'href="/uk/guides/" hreflang="uk"' in html
    assert 'hreflang="uk" href="http' in html  # <link rel="alternate" hreflang="uk">
    html = client.get("/uk/guides/").content.decode()
    assert 'href="/guides/" hreflang="ru"' in html and 'aria-current="true">UA' in html


def test_reverse_adds_prefix_only_in_ukrainian():
    assert reverse("guides:list") == "/guides/"
    with translation.override("uk"):
        assert reverse("guides:list") == "/uk/guides/"
        assert is_uk()
    assert reverse("core-about") == "/about/"


def test_admin_and_api_stay_unprefixed(client):
    assert client.get("/uk/admin/").status_code == 404
    assert client.get("/admin/login/").status_code == 200


def test_navigation_uses_ukrainian_taxonomy(client):
    html = client.get("/uk/").content.decode()
    assert "Маямі" in html and "Увесь штат" in html
    assert "Майами" in client.get("/").content.decode()


def test_article_falls_back_to_russian_and_is_noindex_until_translated(client, article):
    url = f"/uk{article.get_absolute_url()}"
    html = client.get(url).content.decode()
    assert article.title in html
    assert 'content="noindex, follow"' in html
    assert 'hreflang="uk"' not in html.split("</head>")[0].split('rel="alternate" hreflang="ru"')[1].split("x-default")[0]
    ru = client.get(article.get_absolute_url()).content.decode()
    assert 'rel="alternate" hreflang="uk"' not in ru

    article.title_uk, article.teaser_uk = "Податкові канікули на товари до урагану", "Що входить до списку"
    article.body_uk = "Перший абзац.\n\nДругий абзац."
    article.save()
    html = client.get(url).content.decode()
    assert "Податкові канікули" in html and "Другий абзац." in html
    assert 'content="noindex, follow"' not in html
    assert 'rel="alternate" hreflang="uk"' in client.get(article.get_absolute_url()).content.decode()


def test_localized_properties(article):
    article.body_uk = "Перший.\n\n## Підзаголовок\n\nДругий."
    with translation.override("uk"):
        assert article.tr.title == article.title  # перевода заголовка нет — русский
        assert article.blocks == [("p", "Перший."), ("h", "Підзаголовок"), ("p", "Другий.")]
    assert article.blocks[0] == ("p", "Первый абзац.")


def test_uk_hash_marks_outdated_translation(article):
    assert article.uk_outdated
    article.title_uk = "Заголовок"
    article.uk_hash = article.source_hash()
    assert not article.uk_outdated
    article.body += "\n\nДобавили абзац."
    assert article.uk_outdated


def test_chunks_keep_text_intact():
    text = "\n\n".join(f"## Раздел {i}\n\n" + "Абзац текста. " * 120 for i in range(8))
    parts = tr._chunks(text, size=3000)
    assert len(parts) > 2 and all(len(p) < 6000 for p in parts)
    assert "\n\n".join(parts) == text


class FakeTranslator:
    """Вместо ИИ: «переводит», добавляя приставку UK: к каждому полю."""

    def __init__(self):
        self.calls = 0

    def __call__(self, *, output, user, **kw):
        import json

        self.calls += 1
        payload = json.loads(user.rsplit("\n\n", 1)[1])  # JSON записей — после пустой строки

        def item(d):
            return {k: (v if k == "id" else (f"UK:{v}" if v else "")) for k, v in d.items()}
        data = {"items": [item(d) for d in payload]} if isinstance(payload, list) else item(payload)
        return output.model_validate(data)


@pytest.mark.translation
def test_translate_pending_fills_fields_and_respects_hash(monkeypatch, article):
    fake = FakeTranslator()
    monkeypatch.setattr("pipeline.ai.ask", fake)
    done = tr.translate_pending(lambda *a: None, models_=["article"], budget=Decimal("5"))
    article.refresh_from_db()
    assert done == 1 and article.title_uk == f"UK:{article.title}" and article.for_you_uk == ""
    assert not article.uk_outdated
    # повторный проход ничего не переводит
    assert tr.translate_pending(lambda *a: None, models_=["article"], budget=Decimal("5")) == 0
    assert fake.calls == 1


@pytest.mark.translation
def test_long_guide_is_translated_in_chunks(monkeypatch):
    fake = FakeTranslator()
    monkeypatch.setattr("pipeline.ai.ask", fake)
    body = "\n\n".join(f"## Раздел {i}\n\n" + "Текст гайда. " * 200 for i in range(6))
    guide = Guide.objects.create(title="Гайд", slug="test-guide", teaser="Анонс", body=body,
                                 status=Guide.Status.PUBLISHED, published_at=timezone.now(), human_reviewed=True)
    tr.translate_objects(tr.Target(Guide, Guide.objects.all), [guide])
    guide.refresh_from_db()
    assert fake.calls > 2
    assert guide.title_uk == "UK:Гайд" and guide.body_uk.startswith("UK:## Раздел 0")
    assert guide.body_uk.count("UK:") == fake.calls - 1  # каждый кусок тела — отдельный запрос


@pytest.mark.translation
def test_truncated_piece_is_split_and_retried(monkeypatch):
    """Модель зациклилась на куске и упёрлась в max_tokens — кусок делится пополам, гайд всё равно переводится."""
    import json

    from pipeline.ai import AIError

    fake = FakeTranslator()

    def flaky(**kw):
        payload = json.loads(kw["user"].rsplit("\n\n", 1)[1])
        if len(payload.get("body", "")) > 1500:
            raise AIError("Ответ обрезан по max_tokens")
        return fake(**kw)

    monkeypatch.setattr("pipeline.ai.ask", flaky)
    body = "\n\n".join(f"## Раздел {i}\n\n" + "Текст гайда. " * 200 for i in range(2))
    guide = Guide.objects.create(title="Гайд", slug="test-guide-split", teaser="Анонс", body=body,
                                 status=Guide.Status.PUBLISHED, published_at=timezone.now(), human_reviewed=True)
    assert tr.translate_objects(tr.Target(Guide, Guide.objects.all), [guide]) == 1
    guide.refresh_from_db()
    assert not guide.uk_outdated and guide.body_uk.count("## Раздел") == 2 and "UK:" in guide.body_uk


@pytest.mark.translation
def test_translation_stops_at_budget(monkeypatch, article):
    fake = FakeTranslator()
    monkeypatch.setattr("pipeline.ai.ask", fake)
    assert tr.translate_pending(lambda *a: None, models_=["article"], budget=Decimal("0")) == 0
    assert fake.calls == 0


@pytest.mark.translation
def test_manual_publish_translates_in_background(monkeypatch, admin_client, article):
    """Опубликованное руками (админка, API) переводится сразу, а не к следующему проходу конвейера."""
    import sys
    from unittest import mock

    with mock.patch("core.translation.subprocess.Popen") as popen:
        assert tr.spawn_translation(limit=5)
    cmd = popen.call_args.args[0]
    assert cmd[:3] == [sys.executable, "manage.py", "translate_content"]
    assert cmd[3:] == ["--limit", "5", "--model", "article"]

    calls = []
    monkeypatch.setattr("core.translation.spawn_translation", lambda **kw: calls.append(kw) or True)
    article.status = Article.Status.REVIEW
    article.save()
    admin_client.post("/admin/news/article/", {"action": "action_publish", "_selected_action": [article.pk]})
    article.refresh_from_db()
    assert article.status == Article.Status.PUBLISHED and calls == [{"limit": 20}]


# --- Длинная заметка с фото в тексте: перевод не должен пропадать молча -------------------------------------------

PHOTO_IDS = [60, 61, 62, 63, 64, 65, 66, 67, 69, 70, 71]


@pytest.fixture
def long_article():
    """Как заметка-лонгрид: около 20 тысяч знаков, 68 абзацев, 11 врезок [[photo:…]], «что это значит» пусто."""
    paras, photos = [], iter(PHOTO_IDS)
    for i in range(57):
        if i % 4 == 0:
            paras.append(f"## Раздел {i // 4}")
        else:
            paras.append(f"Абзац {i}: " + "ураганы и наводнения во Флориде, хроника наблюдений. " * 8)
        if i % 5 == 2:
            paras.append(f"[[photo:{next(photos)}|Подпись к фото после абзаца {i}]]")
    body = "\n\n".join(paras)
    assert len(paras) == 68 and body.count("[[photo:") == 11 and 15_000 < len(body) < 25_000
    return Article.objects.create(
        title="Ураганы и наводнения во Флориде: 175 лет наблюдений", teaser="Как наблюдали за ураганами с XIX века",
        body=body, for_you="", topic=Topic.objects.get(slug="weather"), status=Article.Status.PUBLISHED,
        published_at=timezone.now() - timezone.timedelta(days=20), keep_indexed=True,
    )


class PickyTranslator(FakeTranslator):
    """ИИ с изъяном: bad(поле, текст, номер попытки) → что вернуть вместо перевода этого поля (None — перевести)."""

    def __init__(self, bad):
        super().__init__()
        self.bad, self.tries, self.prompts = bad, {}, []

    def __call__(self, *, output, user, **kw):
        import json

        self.prompts.append(user)
        result = super().__call__(output=output, user=user, **kw)
        payload = json.loads(user.rsplit("\n\n", 1)[1])
        sources = {d["id"]: d for d in (payload if isinstance(payload, list) else [payload])}
        for item in getattr(result, "items", [result]):
            for name, source in sources[item.id].items():
                if name == "id" or not source:
                    continue
                attempt = self.tries[name, source] = self.tries.get((name, source), 0) + 1
                if (value := self.bad(name, source, attempt)) is not None:
                    setattr(item, name, value)
        return result


def photo_ids(text):
    import re

    return [int(n) for n in re.findall(r"\[\[photo:(\d+)\|", text)]


def run_translation(**kw):
    said = []
    done = tr.translate_pending(said.append, models_=["article"], budget=Decimal("5"), **kw)
    return done, said


@pytest.mark.translation
def test_long_article_with_inline_photos_is_translated_whole(monkeypatch, long_article):
    fake = FakeTranslator()
    monkeypatch.setattr("pipeline.ai.ask", fake)
    data = tr._translate_long(tr.Target(Article, Article.objects.all), long_article)
    assert data["title"].startswith("UK:") and data["for_you"] == ""
    assert len(data["body"].split("\n\n")) == 68 and photo_ids(data["body"]) == PHOTO_IDS

    fake.calls = 0
    done, said = run_translation()
    long_article.refresh_from_db()
    assert done == 1 and not long_article.uk_outdated
    assert long_article.title_uk.startswith("UK:") and long_article.for_you_uk == ""
    assert len(long_article.body_uk.split("\n\n")) == 68 and photo_ids(long_article.body_uk) == PHOTO_IDS
    assert fake.calls > 5  # заголовок с анонсом и тело кусками
    assert said == ["Перевод на украинский: переведено записей 1 из 1, потрачено сегодня $0"]


@pytest.mark.translation
def test_empty_piece_of_long_text_is_asked_again_not_dropped(monkeypatch, long_article):
    """ИИ вернул пустой кусок длинного текста: раньше кусок молча выпадал из перевода (с ним и фото),
    а запись считалась переведённой. Теперь кусок запрашивается ещё раз."""
    fake = PickyTranslator(lambda name, source, attempt:
                           "" if name == "body" and "[[photo:63|" in source and attempt == 1 else None)
    monkeypatch.setattr("pipeline.ai.ask", fake)
    done, said = run_translation()
    long_article.refresh_from_db()
    assert done == 1 and not long_article.uk_outdated
    assert len(long_article.body_uk.split("\n\n")) == 68 and photo_ids(long_article.body_uk) == PHOTO_IDS
    assert sum("пришло пустым" in prompt for prompt in fake.prompts) == 1  # повторный запрос говорит, что не так
    assert len(said) == 1  # получилось со второго раза — в журнале только итог


@pytest.mark.translation
def test_untranslated_piece_keeps_record_pending_and_is_reported(monkeypatch, long_article, article):
    """Кусок так и не перевёлся: запись остаётся ждать перевода целиком, а в журнале прохода — id и поле."""
    fake = PickyTranslator(lambda name, source, attempt: "" if name == "body" and "[[photo:63|" in source else None)
    monkeypatch.setattr("pipeline.ai.ask", fake)
    done, said = run_translation()
    long_article.refresh_from_db()
    article.refresh_from_db()
    assert done == 1 and not article.uk_outdated  # соседняя заметка переведена
    assert long_article.uk_outdated and long_article.title_uk == "" and long_article.body_uk == ""
    report = next(line for line in said if "не удался" in line)
    assert f"заметка #{long_article.pk} " in report and "поле body" in report and "пустой перевод" in report
    assert "кусок" in report
    assert said[-1].startswith("Перевод на украинский: переведено записей 1 из 2, не удалось 1,")


@pytest.mark.translation
@pytest.mark.parametrize("field", ["title", "teaser"])
def test_empty_short_field_is_asked_separately(monkeypatch, long_article, field):
    """Пустой заголовок или анонс в общем ответе — поле запрашивается отдельно; раньше _apply молча отклонял запись."""
    fake = PickyTranslator(lambda name, source, attempt: "" if name == field and attempt == 1 else None)
    monkeypatch.setattr("pipeline.ai.ask", fake)
    done, said = run_translation()
    long_article.refresh_from_db()
    assert done == 1 and getattr(long_article, f"{field}_uk") == f"UK:{getattr(long_article, field)}"
    assert photo_ids(long_article.body_uk) == PHOTO_IDS and len(said) == 1

    # Поле не перевелось и отдельно — запись не записана, в журнале названо поле.
    long_article.uk_hash = ""
    long_article.save()
    monkeypatch.setattr("pipeline.ai.ask", PickyTranslator(lambda name, source, attempt: "" if name == field else None))
    done, said = run_translation()
    long_article.refresh_from_db()
    assert done == 0 and long_article.uk_outdated
    assert f"заметка #{long_article.pk} " in said[0] and f"поле {field}" in said[0]


@pytest.mark.translation
def test_record_missing_from_batch_answer_is_asked_alone(monkeypatch, article):
    """ИИ вернул в пачке не все записи (или сменил id): пропущенная запрашивается отдельно, а не теряется."""
    other = Article.objects.create(title="Вторая заметка", teaser="Анонс", body="Текст второй.", topic=article.topic,
                                   status=Article.Status.PUBLISHED, published_at=timezone.now())
    fake = FakeTranslator()

    def forgetful(*, output, **kw):
        result = fake(output=output, **kw)
        if hasattr(result, "items"):
            result.items = [item for item in result.items if item.id != other.pk]
        return result

    monkeypatch.setattr("pipeline.ai.ask", forgetful)
    done, said = run_translation()
    other.refresh_from_db()
    assert done == 2 and other.title_uk == "UK:Вторая заметка" and fake.calls == 2 and len(said) == 1


@pytest.mark.translation
def test_russian_text_returned_as_is_is_not_a_translation(monkeypatch, article):
    """ИИ вернул русский текст слово в слово — это не перевод: в украинские поля он не попадает."""
    article.body = "Вторые сутки шторм: власти объявили эвакуацию прибрежных районов, въезд на острова закрыт."
    article.save()
    fake = PickyTranslator(lambda name, source, attempt: source if name == "body" else None)
    monkeypatch.setattr("pipeline.ai.ask", fake)
    done, said = run_translation()
    article.refresh_from_db()
    assert done == 0 and article.body_uk == "" and article.uk_outdated
    assert f"заметка #{article.pk} " in said[0] and "поле body" in said[0] and "без перевода" in said[0]
    # Короткое и без русских букв (название, «Тампа») может совпадать с оригиналом — это не ошибка.
    assert not tr._defect("Тампа", "Тампа") and not tr._defect("Step Up For Students " * 5, "Step Up For Students " * 5)


@pytest.mark.translation
def test_ai_failure_on_one_record_is_reported_and_spares_the_rest(monkeypatch, long_article, article):
    import json

    from pipeline.ai import AIError

    fake = FakeTranslator()

    def flaky(**kw):
        payload = json.loads(kw["user"].rsplit("\n\n", 1)[1])
        if isinstance(payload, dict) and "[[photo:63|" in payload.get("body", ""):
            raise AIError("Ответ заблокирован фильтром содержимого")
        return fake(**kw)

    monkeypatch.setattr("pipeline.ai.ask", flaky)
    done, said = run_translation()
    article.refresh_from_db()
    assert done == 1 and not article.uk_outdated
    assert f"заметка #{long_article.pk} " in said[0] and "поле body" in said[0] and "фильтром" in said[0]


@pytest.mark.translation
def test_records_left_by_budget_or_limit_are_named(monkeypatch, long_article, article):
    monkeypatch.setattr("pipeline.ai.ask", FakeTranslator())
    said = []
    assert tr.translate_pending(said.append, models_=["article"], budget=Decimal("0")) == 0
    assert "бюджет" in said[0] and f"#{article.pk}" in said[0] and f"#{long_article.pk}" in said[0]
    assert said[-1].startswith("Перевод на украинский: переведено записей 0 из 2,")

    done, said = run_translation(limit=1)  # перевод идёт от новых к старым: старая длинная осталась ждать
    assert done == 1 and "лимит" in said[0] and f"#{long_article.pk}" in said[0] and f"#{article.pk}" not in said[0]


def test_batches_keep_every_record_once_and_in_order():
    """Нарезка очереди: длинная запись идёт отдельной пачкой, никто не теряется и порядок не меняется."""
    sizes = [900, 2500, 20_400, 300, 7900, 200, *[100] * 45]
    objs = [Article(pk=i, title="т", body="б" * size) for i, size in enumerate(sizes, 1)]
    batches = list(tr._batches(objs))
    assert [o.pk for batch in batches for o in batch] == list(range(1, len(sizes) + 1))
    assert [objs[2]] in batches and all(len(batch) <= tr.BATCH_SIZE for batch in batches)


@pytest.mark.translation
def test_many_failures_do_not_flood_the_journal(monkeypatch, article):
    from pipeline.ai import AIError

    for i in range(tr.REPORT_MAX + 3):  # длинные: каждая переводится отдельно — отдельная строка о сбое
        Article.objects.create(title=f"Заметка {i}", teaser="Анонс", body="Текст. " * 1100, topic=article.topic,
                               status=Article.Status.PUBLISHED, published_at=timezone.now())

    def down(**kw):
        raise AIError("APIConnectionError: Connection error.")

    monkeypatch.setattr("pipeline.ai.ask", down)
    done, said = run_translation()
    assert done == 0 and len(said) == tr.REPORT_MAX + 2
    assert "журнале сервера" in said[-2] and "не удалось 14," in said[-1]


@pytest.mark.translation
def test_empty_source_field_stays_empty(monkeypatch, article):
    """«Что это значит для вас» пусто — ИИ не должен сочинить его в украинской версии."""
    fake = FakeTranslator()

    def inventive(*, output, **kw):
        result = fake(output=output, **kw)
        result.for_you = "Вигадка"
        return result

    monkeypatch.setattr("pipeline.ai.ask", inventive)
    assert run_translation()[0] == 1
    article.refresh_from_db()
    assert article.for_you_uk == "" and article.title_uk.startswith("UK:")
