"""Бот «Живой музыки» (livemusic_collect): сверка с сайтами заведений, защита от выдумок, поиск новых мест.

Сеть, ИИ и Perplexity подменены: тесты не ходят в интернет и ничего не тратят.
"""

from datetime import date, time, timedelta
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.utils import timezone

from livemusic import collector, models
from livemusic.collector import FoundSchedule
from livemusic.models import City, Kind, ScheduleCheck, Venue
from pipeline.models import AICall

from .helpers import FakeResponse

pytestmark = pytest.mark.django_db

FRIDAY = date(2026, 12, 4)
JAZZ_PAGE = b"""<html><head><script>var x = 'live music';</script></head><body>
<nav>Home | Menu | Events</nav>
<h2>Live Music</h2><table><tr><td>Friday &amp; Saturday</td><td>7pm - Jazz Trio</td></tr></table>
<p>Reservations recommended.</p></body></html>"""


@pytest.fixture(autouse=True)
def on_friday(monkeypatch, settings):
    monkeypatch.setattr(models, "today", lambda: FRIDAY)
    settings.PERPLEXITY_API_KEY = "test-key"
    settings.ANTHROPIC_API_KEY = ""  # по умолчанию — поиск через Perplexity-заглушку; DeepSeek и Claude — в своих
    settings.DEEPSEEK_API_KEY = ""
    settings.LIVEMUSIC_SEARCH_PROVIDER = "deepseek"
    settings.LIVEMUSIC_BUDGET_PER_DAY = "0.50"


class Session:
    """Сайты заведений: url → байты страницы (или код ошибки). robots.txt — из словаря или 404."""

    def __init__(self, pages, robots=None):
        self.pages, self.robots, self.calls = pages, robots or {}, []
        self.headers = {}

    def get(self, url, headers=None, timeout=None):
        self.calls.append(url)
        if url.endswith("/robots.txt"):
            body = self.robots.get(url)
            return FakeResponse(body.encode(), status=200) if body else FakeResponse(b"", status=404)
        value = self.pages[url]
        if isinstance(value, int):
            return FakeResponse(b"", status=value)
        return FakeResponse(value, headers={"Content-Type": "text/html; charset=utf-8"})


@pytest.fixture
def web(monkeypatch):
    holder = {}

    def install(pages, robots=None):
        holder["session"] = Session(pages, robots)
        monkeypatch.setattr("sources.fetch.make_session", lambda: holder["session"])
        return holder["session"]
    return install


@pytest.fixture
def ai(monkeypatch):
    """Ответы «ИИ» по очереди; каждый вызов пишет строку в AICall, как настоящий."""
    answers, calls = [], []

    def fake_ask(venue, url, text):
        calls.append((venue.name, url, text))
        AICall.objects.create(purpose=AICall.Purpose.LIVEMUSIC, model="test", cost_usd=Decimal("0.002"))
        return answers.pop(0)
    monkeypatch.setattr(collector, "ask_schedule", fake_ask)
    return answers, calls


def make(name="Jazz Bar", status=Venue.Status.PUBLISHED, days=("fri", "sat"), verified_days_ago=40, **kw):
    kw.setdefault("kind", Kind.BAR)
    kw.setdefault("source_url", "https://jazz.example.com/music")
    for code in days:
        kw[f"on_{code}"] = True
    return Venue.objects.create(name=name, status=status, city=City.objects.get(slug="orlando"),
                                last_verified_at=FRIDAY - timedelta(days=verified_days_ago), **kw)


def found(days=("fri", "sat"), starts="19:00", evidence="Friday & Saturday", **kw):
    return FoundSchedule(has_live_music=True, days=list(days), starts_at=starts, evidence=evidence,
                         schedule_text="Пт и сб с 19:00 — джазовое трио", genre="dzhaz", **kw)


def run(**kw):
    kw.setdefault("search", False)
    return collector.run(say=lambda *_: None, **kw)


def test_page_text_keeps_short_schedule_lines():
    text = collector.page_text(JAZZ_PAGE.decode())
    assert "Friday & Saturday" in text and "7pm - Jazz Trio" in text and "var x" not in text


def test_same_schedule_confirms_published_venue(web, ai):
    venue = make(starts_at=time(19, 0))
    web({"https://jazz.example.com/music": JAZZ_PAGE})
    ai[0].append(found())
    report = run()
    venue.refresh_from_db()
    assert report.confirmed == [venue] and venue.last_verified_at == FRIDAY and venue.verified_by == "bot"
    check = venue.checks.get()
    assert check.result == "same" and check.status == "info" and check.evidence == "Friday & Saturday"
    assert "Friday & Saturday" in ai[1][0][2]  # ИИ получил текст страницы


def test_card_says_checked_against_site(client, web, ai):
    make(starts_at=time(19, 0))
    web({"https://jazz.example.com/music": JAZZ_PAGE})
    ai[0].append(found())
    run()
    html = client.get("/zhivaya-muzyka/").content.decode()
    assert "Сверено с сайтом заведения 4 декабря" in html and "Расписание могло измениться" not in html


def test_changed_schedule_goes_to_editor_and_card_stays(web, ai, client):
    venue = make(days=("thu",), verified_days_ago=10)
    web({"https://jazz.example.com/music": JAZZ_PAGE})
    ai[0].append(found())
    report = run()
    venue.refresh_from_db()
    assert report.changed == [venue] and venue.day_codes == ["thu"] and venue.last_verified_at == FRIDAY - timedelta(10)
    check = venue.checks.get()
    assert check.result == "changed" and check.status == "new" and check.found["days"] == ["fri", "sat"]
    # редактор принимает находку в админке
    client.force_login(User.objects.create_superuser("ed", "ed@example.com", "x"))
    client.post("/admin/livemusic/schedulecheck/", {"action": "apply_found", "_selected_action": [check.pk]})
    venue.refresh_from_db()
    check.refresh_from_db()
    assert venue.day_codes == ["fri", "sat"] and venue.starts_at == time(19, 0) and venue.genre == "dzhaz"
    assert venue.last_verified_at == FRIDAY and venue.verified_by == "editor" and check.status == "applied"


def test_quote_not_on_page_is_rejected(web, ai):
    venue = make(starts_at=time(19, 0))
    web({"https://jazz.example.com/music": JAZZ_PAGE})
    ai[0].append(found(evidence="Live jazz every Friday and Saturday at 7"))  # такого текста на странице нет
    report = run()
    venue.refresh_from_db()
    assert report.no_info == [venue] and venue.verified_by == "editor"
    assert venue.last_verified_at == FRIDAY - timedelta(40)  # не подтверждено
    assert "цитату" in venue.checks.get().note


def test_no_music_on_page_flags_for_editor(web, ai):
    venue = make()
    web({"https://jazz.example.com/music": JAZZ_PAGE})
    ai[0].append(FoundSchedule(has_live_music=False))
    report = run()
    assert report.no_info == [venue] and venue.checks.get().status == "new"


def test_unchanged_page_confirmed_without_ai_next_day(web, ai, monkeypatch):
    venue = make(starts_at=time(19, 0))
    web({"https://jazz.example.com/music": JAZZ_PAGE})
    ai[0].append(found())
    run()
    ScheduleCheck.objects.update(created_at=timezone.now() - timedelta(days=1))  # прошлая сверка — вчера
    monkeypatch.setattr(models, "today", lambda: FRIDAY + timedelta(days=1))
    report = run()
    venue.refresh_from_db()
    assert report.confirmed == [venue] and len(ai[1]) == 1  # второй раз — без ИИ
    assert venue.last_verified_at == FRIDAY + timedelta(days=1)
    assert "без ИИ" in venue.checks.first().note


def test_robots_and_errors_are_recorded_without_ai(web, ai):
    blocked = make("Blocked", source_url="https://blocked.example.com/music")
    broken = make("Broken", source_url="https://broken.example.com/")
    web({"https://broken.example.com/": 500},
        robots={"https://blocked.example.com/robots.txt": "User-agent: *\nDisallow: /"})
    report = run()
    assert set(report.failed) == {blocked, broken} and not ai[1]
    assert "robots.txt" in blocked.checks.get().note


def test_social_only_venue_left_for_editor(web, ai):
    venue = make("Insta Only", source_url="https://www.instagram.com/insta_only/", website="")
    session = web({})
    report = run()
    assert report.manual == [venue] and not session.calls and not venue.checks.exists()


def test_apply_to_search_find_drops_fields_not_on_site(client):
    venue = make("Search Find", status=Venue.Status.DRAFT, days=("tue", "wed", "thu", "fri", "sat"),
                 starts_at=time(21, 0), genre="rok", cover_text="$10", schedule_text="из поиска")
    venue.last_verified_at = None
    venue.save()
    check = ScheduleCheck.objects.create(venue=venue, url="https://jazz.example.com/music", result="changed",
                                         status="new", found={"days": ["fri", "sat"], "starts_at": "", "genre": "",
                                                              "cover_text": "", "schedule_text": "Пт и сб — группы"})
    collector.apply_check(check)
    venue.refresh_from_db()
    assert venue.day_codes == ["fri", "sat"] and venue.starts_at is None and venue.genre == "" and venue.cover_text == ""
    assert venue.schedule_text == "Пт и сб — группы" and venue.last_verified_at == FRIDAY


def test_reads_own_site_rather_than_third_party_source():
    venue = Venue(name="X", source_url="https://guide.example.org/best-bars", website="https://www.xbar.example.com/")
    assert collector.read_url(venue) == "https://www.xbar.example.com/"
    venue.source_url = "https://xbar.example.com/live-music"
    assert collector.read_url(venue) == "https://xbar.example.com/live-music"
    venue.website = ""
    venue.source_url = "https://guide.example.org/best-bars"
    assert collector.read_url(venue) == "https://guide.example.org/best-bars"
    venue.source_url, venue.website = "https://instagram.com/x", "https://www.facebook.com/x"
    assert collector.read_url(venue) == ""
    venue.source_url, venue.website = "https://www.visitsarasota.com/listing/x", "https://www.opentable.com/r/x"
    assert collector.read_url(venue) == ""  # путеводители и бронирование — не сайт заведения


def test_drafts_checked_but_not_confirmed_archived_skipped(web, ai):
    draft = make("Draft", status=Venue.Status.DRAFT, starts_at=time(19, 0), verified_days_ago=200)
    make("Old", status=Venue.Status.ARCHIVED, source_url="https://old.example.com/")
    web({"https://jazz.example.com/music": JAZZ_PAGE})
    ai[0].append(found())
    report = run()
    draft.refresh_from_db()
    assert report.confirmed == [draft] and draft.last_verified_at == FRIDAY - timedelta(200)  # публикует редактор


def test_budget_stops_the_run(web, ai, settings):
    make("A", source_url="https://a.example.com/")
    make("B", source_url="https://b.example.com/")
    web({"https://a.example.com/": JAZZ_PAGE, "https://b.example.com/": JAZZ_PAGE})
    settings.LIVEMUSIC_BUDGET_PER_DAY = "0.001"
    ai[0].extend([found(), found()])
    report = run()
    assert len(ai[1]) == 1 and any("бюджет" in note for note in report.notes)


def test_one_check_per_venue_per_day(web, ai):
    make(starts_at=time(19, 0))
    web({"https://jazz.example.com/music": JAZZ_PAGE})
    ai[0].append(found())
    run()
    run()
    assert ScheduleCheck.objects.count() == 1


# --- поиск новых мест ---

SEARCH_RESULT = {"output_text": """{"venues": [
 {"name": "New Jazz Spot", "city": "Orlando, FL", "kind": "bar", "genre": "jazz", "days": ["fri", "sat"],
  "starts_at": "20:00", "schedule": "Fri and Sat 8pm jazz", "website": "https://newjazz.example.com/",
  "source_url": "https://newjazz.example.com/events"},
 {"name": "Романс на озере", "city": "Kissimmee", "kind": "restaurant", "genre": "mixed", "days": ["sat"],
  "russian_or_ukrainian_songs": true, "website": "https://romance-lake.example.com/",
  "source_url": "https://www.facebook.com/romance-lake"},
 {"name": "Only OpenTable", "city": "Sarasota", "kind": "restaurant", "website": "https://www.opentable.com/r/x",
  "source_url": "https://www.visitsarasota.com/x"},
 {"name": "No Source Bar", "city": "Orlando", "kind": "bar"},
 {"name": "Far Away Pub", "city": "Atlanta", "kind": "pub", "source_url": "https://far.example.com/"},
 {"name": "Jazz Bar", "city": "Orlando", "kind": "bar", "source_url": "https://jazz.example.com/music"}
]}"""}


@pytest.fixture
def perplexity(monkeypatch):
    queries = []

    def fake_search_raw(**kw):
        queries.append(kw["query"])
        AICall.objects.create(purpose=kw["purpose"], model="perplexity/sonar", cost_usd=Decimal("0.015"))
        return SEARCH_RESULT
    monkeypatch.setattr("social.collectors.search_raw", fake_search_raw)
    return queries


def test_discovery_creates_drafts_only_and_dedupes(perplexity):
    make("Jazz Bar")  # уже есть — дубль не создаём
    report = collector.run(check=False, say=lambda *_: None)
    names = {v.name for v in report.created}
    # без источника, вне справочника городов и без своего сайта (Jazz Bar, OpenTable) — пропущены
    assert names == {"New Jazz Spot", "Романс на озере"}
    spot = Venue.objects.get(name="New Jazz Spot")
    assert spot.status == "draft" and spot.origin == "bot" and spot.last_verified_at is None
    assert spot.day_codes == ["fri", "sat"] and spot.starts_at == time(20, 0) and spot.genre == "dzhaz"
    assert spot.source_url == "https://newjazz.example.com/events" and "Найдено ботом" in spot.editor_note
    romance = Venue.objects.get(name="Романс на озере")
    assert romance.ru_uk_music and romance.kind == Kind.RESTAURANT and romance.city.slug == "kissimmee"
    assert spot.checks.get().result == "new" and len(perplexity) == collector.SEARCH_QUERIES_PER_RUN
    again = collector.run(check=False, say=lambda *_: None)
    assert not again.created and Venue.objects.filter(origin="bot").count() == 2


def test_discovery_rotates_queries_and_includes_ru_uk():
    queries = set()
    for n in range(20):
        queries.update(collector.search_queries(FRIDAY + timedelta(days=n)))
    assert any("Kissimmee" in q for q in queries) and any("русском" in q for q in queries)
    assert any("українськими" in q for q in queries)
    everything = set()
    for n in range(80):
        everything.update(collector.search_queries(FRIDAY + timedelta(days=n)))
    assert any("Miami" in q for q in everything) and any("Pensacola" in q for q in everything)
    assert any("Санни-Айлс" in q for q in everything)


def test_discovery_needs_a_key(perplexity, settings):
    settings.PERPLEXITY_API_KEY = ""
    report = collector.run(check=False, say=lambda *_: None)
    assert not perplexity and "нет ключа" in report.notes[0]


class FakeClaude:
    """Клиент Anthropic: ответ веб-поиска Claude с текстом-JSON и счётчиком поисков в usage."""

    def __init__(self, text=SEARCH_RESULT["output_text"], searches=3):
        self.calls, self.text, self.searches = [], text, searches
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        usage = SimpleNamespace(input_tokens=20_000, output_tokens=800, cache_read_input_tokens=0,
                                cache_creation_input_tokens=0,
                                server_tool_use=SimpleNamespace(web_search_requests=self.searches))
        return SimpleNamespace(id="msg_test", stop_reason="end_turn", usage=usage,
                               content=[SimpleNamespace(type="server_tool_use"),
                                        SimpleNamespace(type="text", text=self.text)])


def test_discovery_via_claude_web_search_logs_cost(monkeypatch, settings, perplexity):
    settings.ANTHROPIC_API_KEY = "test"
    fake = FakeClaude()
    monkeypatch.setattr("pipeline.ai.get_client", lambda provider=None: fake)
    report = collector.run(check=False, say=lambda *_: None)
    assert {v.name for v in report.created} == {"New Jazz Spot", "Романс на озере"} and not perplexity
    request = fake.calls[0]
    assert request["model"] == "claude-haiku-5-5" and request["tools"][0]["type"] == "web_search_20250305"
    call = AICall.objects.filter(purpose=AICall.Purpose.LIVEMUSIC).order_by("pk").first()
    # Haiku 5.5: 20k входа × $0.10/M + 800 выхода × $0.50/M + 3 поиска × $0.01
    assert call.cost_usd == Decimal("0.0324") and call.success


def test_discovery_via_deepseek_flash_search(monkeypatch, settings, perplexity):
    from types import SimpleNamespace as NS

    settings.DEEPSEEK_API_KEY, settings.ANTHROPIC_API_KEY = "dk", "test"

    class FakeDeepSeek:
        def __init__(self):
            self.chat, self.calls = NS(completions=self), []

        def create(self, **kw):
            self.calls.append(kw)
            usage = NS(prompt_tokens=8_000, completion_tokens=900, prompt_cache_hit_tokens=0,
                       prompt_cache_miss_tokens=8_000)
            return NS(id="ds", usage=usage, choices=[NS(finish_reason="stop", message=NS(
                content=SEARCH_RESULT["output_text"], annotations=None, server_tool_calls=[]))])
    fake = FakeDeepSeek()
    monkeypatch.setattr("pipeline.ai.get_client", lambda provider=None: fake)
    report = collector.run(check=False, say=lambda *_: None)
    assert "New Jazz Spot" in {v.name for v in report.created} and not perplexity
    assert fake.calls[0]["tools"] == [{"type": "deepseek_web_search"}] and fake.calls[0]["model"] == "deepseek-flash"
    call = AICall.objects.filter(purpose=AICall.Purpose.LIVEMUSIC).first()
    assert call.model == "deepseek-flash" and call.cost_usd == Decimal("0.003480")  # 8k × 0.30/M + 900 × 1.20/M


def test_claude_failure_falls_back_to_perplexity(monkeypatch, settings, perplexity):
    from social.collectors import CollectorError

    settings.ANTHROPIC_API_KEY = "test"

    def broken(**kw):
        raise CollectorError("Claude: 529 overloaded")
    monkeypatch.setattr("social.collectors.search_claude_raw", broken)
    report = collector.run(check=False, say=lambda *_: None)
    assert perplexity and "New Jazz Spot" in {v.name for v in report.created}


def test_bot_drafts_in_admin_queue(client, perplexity):
    collector.run(check=False, say=lambda *_: None)
    client.force_login(User.objects.create_superuser("ed", "ed@example.com", "x"))
    assert "New Jazz Spot" in client.get("/admin/livemusic/submission/").content.decode()
    assert "New Jazz Spot" in client.get("/admin/livemusic/schedulecheck/?status__exact=new").content.decode()
    assert "New Jazz Spot" not in client.get("/zhivaya-muzyka/").content.decode()


def test_command_report(web, ai, perplexity):
    make(starts_at=time(19, 0))
    make("Insta Only", source_url="https://instagram.com/x", website="")
    web({"https://jazz.example.com/music": JAZZ_PAGE})
    ai[0].append(found())
    out = StringIO()
    call_command("livemusic_collect", stdout=out)
    text = out.getvalue()
    assert "сверено и совпало: 1" in text and "только соцсети (вручную): 1" in text and "новых черновиков: 2" in text
    assert "Insta Only: только соцсети" in text and "+ New Jazz Spot" in text and "потрачено сегодня: $0.0" in text


def test_api_exposes_verified_by(web, ai):
    from rest_framework.authtoken.models import Token
    from rest_framework.test import APIClient

    venue = make(starts_at=time(19, 0))
    web({"https://jazz.example.com/music": JAZZ_PAGE})
    ai[0].append(found())
    run()
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=User.objects.create_user('e', is_staff=True)).key}")
    assert api.get(f"/api/v1/livemusic/venues/{venue.pk}/").data["verified_by"] == "bot"
    assert api.post(f"/api/v1/livemusic/venues/{venue.pk}/verify/", {}, format="json").data["verified_by"] == "editor"
