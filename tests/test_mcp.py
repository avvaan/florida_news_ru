"""Слой 2 для ИИ-агентов: публичный MCP-сервер /mcp (agents/mcp.py, agents/data.py).

Протокол: обе эпохи — 2026-07-28 (без рукопожатия, _meta и обязательные заголовки) и 2025-11-25 (initialize).
Данные: у каждого результата адрес, дата и статус проверки; черновики, скрытое и прошедшее не отдаются.
"""

import json
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from agents import mcp
from agents.models import AgentRequest
from directory.models import Listing
from events.models import Event
from guides.models import Guide
from kids.models import Club
from livemusic.models import City as MusicCity, Venue
from news.models import MIN_INDEX_WORDS, Article, Region, Topic
from sources.models import WeatherAlert

pytestmark = pytest.mark.django_db

META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {"name": "test-agent", "version": "1"}}


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()  # счётчики лимитов
    yield
    cache.clear()


def rpc(client, method, params=None, *, msg_id=1, headers=None, modern=False):
    body = {"jsonrpc": "2.0", "method": method}
    if msg_id is not None:
        body["id"] = msg_id
    params = dict(params or {})
    extra = {"HTTP_USER_AGENT": "TestAgent/1.0"}
    if modern:
        params["_meta"] = META
        extra.update(HTTP_MCP_PROTOCOL_VERSION="2026-07-28", HTTP_MCP_METHOD=method)
        if method == "tools/call":
            extra["HTTP_MCP_NAME"] = params.get("name", "")
    if params:
        body["params"] = params
    extra.update(headers or {})
    resp = client.post("/mcp", json.dumps(body), content_type="application/json", **extra)
    return resp, (json.loads(resp.content) if resp.content else None)


def call(client, name, arguments=None, modern=False):
    resp, body = rpc(client, "tools/call", {"name": name, "arguments": arguments or {}}, modern=modern)
    assert resp.status_code == 200, body
    return body["result"]


def article(title, **kw):
    defaults = dict(teaser=f"Анонс: {title}", body=("слово " * MIN_INDEX_WORDS).strip(),
                    status=Article.Status.PUBLISHED, published_at=timezone.now(),
                    region=Region.objects.get(slug="tampa"), topic=Topic.objects.get(slug="weather"))
    defaults.update(kw)
    return Article.objects.create(title=title, **defaults)


# --- Протокол ---------------------------------------------------------------------------------------

def test_legacy_handshake_is_stateless(client):
    resp, body = rpc(client, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                            "clientInfo": {"name": "c", "version": "1"}})
    assert resp.status_code == 200 and "Mcp-Session-Id" not in resp
    result = body["result"]
    assert result["protocolVersion"] == "2025-11-25" and result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["serverInfo"]["name"] == "tutflorida" and "verification" in result["instructions"]
    # неизвестная версия — отвечаем своей последней из эпохи рукопожатия
    assert rpc(client, "initialize", {"protocolVersion": "1999-01-01"})[1]["result"]["protocolVersion"] == "2025-11-25"
    resp, body = rpc(client, "notifications/initialized", msg_id=None)
    assert resp.status_code == 202 and body is None
    assert rpc(client, "ping")[1]["result"] == {}
    tools = rpc(client, "tools/list")[1]["result"]["tools"]
    assert {t["name"] for t in tools} >= {"search_site", "latest_news", "get_article", "weather_alerts",
                                           "upcoming_events", "list_guides", "get_guide", "search_directory",
                                           "kids_clubs", "live_music", "where_to_eat", "places_to_visit",
                                           "site_info", "submit_event"}
    for tool in tools:
        assert tool["description"] and tool["inputSchema"]["type"] == "object"
        assert "readOnlyHint" in tool["annotations"]
        if tool["name"] != "submit_event":
            assert tool["annotations"]["readOnlyHint"] is True
            assert {"ru", "uk"} <= set(tool["inputSchema"]["properties"]["lang"]["enum"])  # язык у всех инструментов


def test_modern_protocol_requires_meta_and_headers(client):
    resp, body = rpc(client, "server/discover", modern=True)
    assert resp.status_code == 200
    result = body["result"]
    assert result["resultType"] == "complete" and result["supportedVersions"][0] == "2026-07-28"
    assert "2025-11-25" in result["supportedVersions"] and result["capabilities"]["tools"] == {"listChanged": False}
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "tutflorida"
    listed = rpc(client, "tools/list", modern=True)[1]["result"]
    assert listed["cacheScope"] == "public" and listed["ttlMs"] > 0 and listed["resultType"] == "complete"
    # заголовок метода не совпадает с телом
    resp, body = rpc(client, "tools/list", modern=True, headers={"HTTP_MCP_METHOD": "server/discover"})
    assert resp.status_code == 400 and body["error"]["code"] == mcp.HEADER_MISMATCH
    # Mcp-Name не совпадает с инструментом
    resp, body = rpc(client, "tools/call", {"name": "site_info", "arguments": {}}, modern=True,
                     headers={"HTTP_MCP_NAME": "search_site"})
    assert resp.status_code == 400 and body["error"]["code"] == mcp.HEADER_MISMATCH
    # неизвестная версия: 400 и список поддерживаемых
    meta = {**META, "io.modelcontextprotocol/protocolVersion": "2099-01-01"}
    resp = client.post("/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                                           "params": {"_meta": meta}}), content_type="application/json",
                       HTTP_MCP_PROTOCOL_VERSION="2099-01-01", HTTP_MCP_METHOD="tools/list")
    error = json.loads(resp.content)["error"]
    assert resp.status_code == 400 and error["code"] == mcp.UNSUPPORTED_VERSION
    assert error["data"]["requested"] == "2099-01-01" and "2026-07-28" in error["data"]["supported"]
    # современный заголовок без _meta
    resp, body = rpc(client, "tools/list", headers={"HTTP_MCP_PROTOCOL_VERSION": "2026-07-28"})
    assert resp.status_code == 400 and body["error"]["code"] == mcp.INVALID_PARAMS
    # неизвестный метод в современной эпохе — 404
    resp, body = rpc(client, "resources/list", modern=True)
    assert resp.status_code == 404 and body["error"]["code"] == mcp.METHOD_NOT_FOUND
    result = call(client, "site_info", modern=True)
    assert result["resultType"] == "complete" and not result["isError"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]


def test_transport_rules(client):
    assert client.get("/mcp").status_code == 405 and client.delete("/mcp").status_code == 405
    preflight = client.options("/mcp")
    assert preflight.status_code == 204 and preflight["Access-Control-Allow-Origin"] == "*"
    assert "Mcp-Method" in preflight["Access-Control-Allow-Headers"]
    batch = client.post("/mcp", json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "ping"}]),
                        content_type="application/json")
    assert batch.status_code == 400
    assert client.post("/mcp", "{not json", content_type="application/json").status_code == 400
    bad_origin = client.post("/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
                             content_type="application/json", HTTP_ORIGIN="file://evil")
    assert bad_origin.status_code == 403
    ok = client.post("/mcp/", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
                     content_type="application/json", HTTP_ORIGIN="https://claude.ai")
    assert ok.status_code == 200 and ok["Cache-Control"] == "no-store"
    resp, body = rpc(client, "tools/call", {"name": "no_such_tool", "arguments": {}})
    assert body["error"]["code"] == mcp.INVALID_PARAMS


def test_rate_limit_per_address(client, monkeypatch):
    monkeypatch.setattr("agents.views.MCP_PER_MINUTE", 2)
    assert rpc(client, "ping")[0].status_code == 200
    assert rpc(client, "ping")[0].status_code == 200
    resp, body = rpc(client, "ping")
    assert resp.status_code == 429 and resp["Retry-After"] == "60" and body["error"]["code"] == mcp.RATE_LIMITED
    other = client.post("/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
                        content_type="application/json", HTTP_CF_CONNECTING_IP="203.0.113.9")
    assert other.status_code == 200  # у другого адреса свой счётчик


# --- Данные: адрес, дата, проверка; закрытое не отдаётся -----------------------------------------------

def test_every_result_has_url_date_and_verification(client):
    article("Шторм у Тампы")
    Guide.objects.create(title="Florida ID", slug="florida-id-test", teaser="Как получить", status="published",
                         published_at=timezone.now(), human_reviewed=True, reviewed_at=timezone.now(),
                         body="Вступление.\n\n## Документы\n\nПаспорт и два письма.\n\n## Цена\n\nПошлина $25.")
    for name, args in [("latest_news", {}), ("search_site", {"query": "шторм"}), ("list_guides", {}),
                       ("search_directory", {"category": "vrachi", "limit": 3}), ("kids_clubs", {"limit": 3})]:
        result = call(client, name, args)
        items = result["structuredContent"]["items"]
        assert items, name
        for item in items:
            assert item["url"].startswith("http") and item["verification"]["status"], (name, item)
            assert item["verification"]["note"]
    guide = call(client, "get_guide", {"slug": "florida-id-test"})["structuredContent"]
    assert guide["verification"]["status"] == "editor_verified" and guide["verification"]["checked_on"]
    assert guide["table_of_contents"] == ["Документы", "Цена"]
    part = call(client, "get_guide", {"slug": "florida-id-test", "section": "цена"})["structuredContent"]
    assert part["text"] == "Пошлина $25."
    listing = call(client, "search_directory", {"category": "vrachi", "limit": 1})["structuredContent"]["items"][0]
    assert listing["verification"]["status"] == "directory" and "не рекомендация" in listing["verification"]["note"]
    assert "is_recommended" not in listing and "paid_placement" in listing


def test_article_full_text_with_sources_and_verification(client):
    a = article("Эвакуация зоны A", verification={"ok": True, "confidence": 0.9, "issues": []},
                title_uk="Евакуація зони A", body_uk=("слово " * 20).strip())
    a.sources.create(name="NWS", url="https://www.weather.gov/x", title="Warning")
    data = call(client, "get_article", {"article": a.get_absolute_url()})["structuredContent"]
    assert data["primary_sources"] == [{"name": "NWS", "title": "Warning", "url": "https://www.weather.gov/x"}]
    assert data["verification"]["status"] == "auto_checked" and data["text"].startswith("слово")
    uk = call(client, "get_article", {"article": a.slug, "lang": "uk"})["structuredContent"]
    assert uk["title"] == "Евакуація зони A" and uk["url"].endswith(f"/uk/news/{a.slug}/") and uk["language"] == "uk"
    doubt = article("Сомнительная", verification={"ok": False, "issues": ["Сумма не подтверждена"]})
    data = call(client, "get_article", {"article": doubt.slug})["structuredContent"]
    assert data["verification"]["status"] == "auto_checked_doubts"
    assert data["verification"]["issues"] == ["Сумма не подтверждена"]


def test_drafts_hidden_and_past_items_are_never_returned(client):
    draft = article("Черновик об урагане", status=Article.Status.DRAFT, published_at=None)
    review = article("На проверке", status=Article.Status.REVIEW)
    for ref in (draft.slug, str(draft.pk), draft.get_absolute_url(), review.slug, str(review.pk)):
        result = call(client, "get_article", {"article": ref})
        assert result["isError"] and "не найдена" in result["structuredContent"]["error"]
    assert "Черновик" not in json.dumps(call(client, "search_site", {"query": "урагане"}), ensure_ascii=False)
    Guide.objects.create(title="Гайд-черновик", slug="guide-draft", body="Текст")
    assert call(client, "get_guide", {"slug": "guide-draft"})["isError"]

    now = timezone.now()
    WeatherAlert.objects.create(external_id="hidden", event="Hidden", area="Hillsborough", is_hidden=True,
                                expires=now + timedelta(hours=3))
    WeatherAlert.objects.create(external_id="expired", event="Expired", area="Hillsborough",
                                expires=now - timedelta(hours=1))
    WeatherAlert.objects.create(external_id="live", event="Flood Warning", event_ru="Наводнение",
                                area="Hillsborough; Pinellas", severity="Severe", url="https://alerts.weather.gov/1",
                                effective=now - timedelta(hours=1), expires=now + timedelta(hours=5))
    alerts = call(client, "weather_alerts", {"region": "tampa"})["structuredContent"]
    assert [a["event_en"] for a in alerts["items"]] == ["Flood Warning"]
    assert alerts["items"][0]["regions"] == ["tampa"] and alerts["items"][0]["expires"]
    assert alerts["official_sources"] and "twice a day" in alerts["refresh"]
    assert call(client, "weather_alerts", {"region": "miami"})["structuredContent"]["items"] == []

    region = Region.objects.get(slug="orlando")
    base = dict(description="Описание " * 20, venue="Hall", address="1 Main", city="Орландо", region=region,
                organizer="Org", contact_name="x", contact_email="x@example.com")
    Event.objects.create(title="Прошлое", slug="past", starts_on=timezone.localdate() - timedelta(days=2),
                         status=Event.Status.APPROVED, **base)
    Event.objects.create(title="Не проверено", slug="pending", starts_on=timezone.localdate() + timedelta(days=2),
                         status=Event.Status.PENDING, **base)
    Event.objects.create(title="Будущее", slug="future", starts_on=timezone.localdate() + timedelta(days=2),
                         status=Event.Status.APPROVED, moderated_at=now, **base)
    events = call(client, "upcoming_events", {"region": "orlando", "date_from": "2020-01-01"})["structuredContent"]
    titles = [e["title"] for e in events["items"]]
    assert "Будущее" in titles and "Прошлое" not in titles and "Не проверено" not in titles
    assert all(e["verification"]["status"] == "moderated" for e in events["items"])
    assert all(e["starts_on"] >= timezone.localdate().isoformat() or e["ends_on"] for e in events["items"])
    assert events["date_from"] == timezone.localdate().isoformat()  # раньше сегодняшнего не ищем

    hidden = Listing.objects.filter(is_active=False).first()
    if hidden:
        found = call(client, "search_directory", {"query": hidden.name.split()[0], "limit": 20})
        assert hidden.name not in json.dumps(found, ensure_ascii=False)
    Club.objects.create(name="Черновой кружок", category="shakhmaty", status=Club.Status.DRAFT)
    assert "Черновой кружок" not in json.dumps(call(client, "kids_clubs", {"query": "Черновой"}), ensure_ascii=False)


def test_live_music_for_a_day_only_with_fresh_verification(client):
    city = MusicCity.objects.create(name="Орландо", name_en="Orlando", name_locative="в Орландо", slug="orlando-m")
    today = timezone.localdate()
    every_day = {f"on_{d}": True for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
    Venue.objects.create(name="Свежий бар", kind="bar", city=city, status=Venue.Status.PUBLISHED,
                         last_verified_at=today - timedelta(days=3), verified_by="bot", **every_day)
    Venue.objects.create(name="Старый бар", kind="bar", city=city, status=Venue.Status.PUBLISHED,
                         last_verified_at=today - timedelta(days=60), **every_day)
    Venue.objects.create(name="Давно не проверяли", kind="bar", city=city, status=Venue.Status.PUBLISHED,
                         last_verified_at=today - timedelta(days=200), **every_day)
    tonight = call(client, "live_music", {"day": "today"})["structuredContent"]
    assert [v["name"] for v in tonight["items"]] == ["Свежий бар"] and tonight["fresh_only"]
    assert tonight["items"][0]["verification"]["status"] == "bot_verified"
    listing = call(client, "live_music", {})["structuredContent"]
    assert {v["name"] for v in listing["items"]} == {"Свежий бар", "Старый бар"}  # старше HIDE_DAYS — не на сайте
    assert next(v for v in listing["items"] if v["name"] == "Старый бар")["verification"]["fresh"] is False


def test_bad_arguments_are_tool_errors_not_crashes(client):
    for name, args in [("latest_news", {"region": "atlantis"}), ("upcoming_events", {"date_from": "завтра"}),
                       ("live_music", {"day": "someday"}), ("search_site", {"query": ""}),
                       ("latest_news", {"unexpected": 1})]:
        result = call(client, name, args)
        assert result["isError"] and result["structuredContent"]["error"], name


# --- Действие: предложить событие --------------------------------------------------------------------

EVENT = {"title": "Новогодний концерт хора", "description": "Хор общины поёт рождественские и новогодние песни на "
         "русском и украинском. Вход свободный, для всей семьи.", "venue": "Церковный зал", "address": "1 Main St",
         "city": "Орландо", "organizer": "Хор общины", "contact_name": "Анна", "contact_email": "anna@example.com",
         "organizer_confirmed": True}


def test_submit_event_goes_through_form_and_moderation(client, monkeypatch):
    started = []
    monkeypatch.setattr("events.moderation.start_moderation", started.append)
    args = {**EVENT, "starts_on": (timezone.localdate() + timedelta(days=10)).isoformat(), "starts_at": "18:00"}
    result = call(client, "submit_event", args)["structuredContent"]
    assert result["status"] == "received" and "/afisha/add/" in result["check_status_url"]
    event = Event.objects.get(title=EVENT["title"])
    assert event.status == Event.Status.PENDING and event.from_agent and started == [event]
    assert event.ip_hash  # тот же лимит заявок с адреса, что у формы
    log = AgentRequest.objects.get(tool="submit_event")
    assert "anna@example.com" not in json.dumps(log.arguments) and "Анна" not in log.question

    # та же проверка формы: дата в прошлом, короткое описание
    bad = call(client, "submit_event", {**EVENT, "starts_on": "2020-01-01", "description": "коротко"})
    assert bad["isError"] and set(bad["structuredContent"]["errors"]) == {"starts_on", "description"}
    unconfirmed = call(client, "submit_event", {**args, "organizer_confirmed": False})
    assert unconfirmed["isError"] and "organizer_confirmed" in unconfirmed["structuredContent"]["errors"]

    # лимит формы: 3 заявки в сутки с адреса
    for n in range(2):
        call(client, "submit_event", {**args, "title": f"Концерт {n}"})
    limited = call(client, "submit_event", {**args, "title": "Ещё один"})["structuredContent"]
    assert limited["status"] == "limited" and Event.objects.filter(from_agent=True).count() == 3


# --- Журнал --------------------------------------------------------------------------------------------

def test_tool_calls_are_logged_without_ip(client):
    article("Шторм у Тампы")
    call(client, "latest_news", {"region": "tampa"}, modern=True)
    call(client, "search_site", {"query": "zzqxw-несуществующее"})
    ok, empty = AgentRequest.objects.order_by("pk")
    assert ok.channel == "mcp" and ok.tool == "latest_news" and ok.status == "ok" and ok.result_count == 1
    assert ok.question == "region=tampa" and ok.client == "test-agent 1" and ok.user_agent == "TestAgent/1.0"
    assert ok.sources and ok.sources[0].startswith("http")
    assert empty.status == "empty" and empty.result_count == 0
    assert len(ok.ip_hash) == 32 and "127.0.0.1" not in ok.ip_hash
    assert rpc(client, "tools/list")[0].status_code == 200 and AgentRequest.objects.count() == 2  # список не пишем


def test_llms_txt_announces_mcp(client):
    assert "/mcp): public Model Context Protocol server" in client.get("/llms.txt").content.decode()


def test_registry_domain_proof_only_when_configured(client, settings):
    settings.MCP_REGISTRY_AUTH = ""
    assert client.get("/.well-known/mcp-registry-auth").status_code == 404
    settings.MCP_REGISTRY_AUTH = "v=MCPv1; k=ed25519; p=AAAA"
    resp = client.get("/.well-known/mcp-registry-auth")
    assert resp.status_code == 200 and resp.content.decode() == "v=MCPv1; k=ed25519; p=AAAA\n"


def test_event_search_finds_word_forms(client):
    Event.objects.create(title="Детский праздник в парке", slug="kids-fest", description="Игры " * 30,
                         starts_on=timezone.localdate() + timedelta(days=3), venue="Park", address="1 Main",
                         city="Орландо", region=Region.objects.get(slug="orlando"), organizer="Org",
                         contact_name="x", contact_email="x@example.com", status=Event.Status.APPROVED)
    found = call(client, "upcoming_events", {"region": "orlando", "query": "дети"})["structuredContent"]["items"]
    assert "Детский праздник в парке" in [e["title"] for e in found]


def test_kids_clubs_verified_first_unverified_last(client):
    today = timezone.localdate()
    Club.objects.create(name="Без проверки", category="shakhmaty", status=Club.Status.PUBLISHED)
    Club.objects.create(name="Проверен давно", category="shakhmaty", status=Club.Status.PUBLISHED,
                        last_verified_at=today - timedelta(days=200))
    Club.objects.create(name="Проверен вчера", category="shakhmaty", status=Club.Status.PUBLISHED,
                        last_verified_at=today - timedelta(days=1))
    names = [c["name"] for c in call(client, "kids_clubs", {"category": "shakhmaty", "limit": 20})
             ["structuredContent"]["items"]]
    mine = [n for n in names if n in {"Без проверки", "Проверен давно", "Проверен вчера"}]
    assert mine == ["Проверен вчера", "Проверен давно", "Без проверки"]
