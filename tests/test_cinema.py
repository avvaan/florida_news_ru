"""«Что посмотреть»: страница с фильмами и кинотеатрами, фильтры, формы и бот cinema_collect.

Сеть, поиск и ИИ подменены: тесты никуда не ходят и ничего не тратят.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from cinema import collector, models
from cinema.collector import PageFilm, PageRepertoire
from cinema.models import Cinema, Film, Report, Showing
from livemusic.collector import BotError
from livemusic.models import City
from pipeline.models import AICall

pytestmark = pytest.mark.django_db
TODAY = date(2026, 12, 11)
FACTS = [{"text": "Сцену погони снимали без компьютерной графики, на настоящих машинах.", "source": "https://ex.com/a"},
         {"text": "Композитор написал музыку ещё до начала съёмок по сценарию.", "source": "https://ex.com/b"}]


@pytest.fixture(autouse=True)
def frozen_today(monkeypatch):
    """«Сегодня» — TODAY везде, где раздел спрашивает дату: на сайте (cinema.models) и в ответах агентам и MCP
    (agents.data). Иначе показ, созданный на TODAY, выпадает из окна SHOWING_DAYS по настоящему календарю."""
    from agents import data

    monkeypatch.setattr(models, "today", lambda: TODAY)
    monkeypatch.setattr(data, "today", lambda: TODAY)


def make_cinema(name="Test Cinema 12", city="orlando", **kw):
    kw.setdefault("status", "published")
    kw.setdefault("website", f"https://{name.split()[0].lower()}.example.com/")
    return Cinema.objects.create(name=name, city=City.objects.get(slug=city), **kw)


def make_film(title="Погоня", original="The Chase", **kw):
    kw.setdefault("status", "published")
    kw.setdefault("description", "Фильм о погоне через всю Флориду. " * 4)
    kw.setdefault("facts", FACTS)
    kw.setdefault("genres", ["boevik"])
    return Film.objects.create(title=title, original_title=original, **kw)


def show(film, cinema, days_ago=0, **kw):
    seen = TODAY - timedelta(days=days_ago)
    return Showing.objects.create(film=film, cinema=cinema, first_seen=seen, last_seen=seen, **kw)


def page(client, url="/chto-posmotret/"):
    resp = client.get(url)
    assert resp.status_code == 200
    return resp.content.decode()


# --- Страница -----------------------------------------------------------------

def test_empty_page_and_menu(client):
    html = page(client)
    assert "Раздел только начинает наполняться" in html and 'content="noindex, follow"' in html
    assert 'href="/chto-posmotret/"' in page(client, "/zhivaya-muzyka/")  # пункт в «Куда сходить»


def test_film_card_with_facts_and_cinemas(client):
    cinema = make_cinema(address="1 Main St", showtimes_url="https://test.example.com/showtimes")
    film = make_film(rating="PG-13", runtime_min=128, director="Джон Доу", year=2026)
    show(film, cinema, times_text="пт–вс 12:40, 19:30", formats="IMAX")
    html = page(client)
    assert "Погоня" in html and "The Chase, 2026" in html and "2 ч 08 мин" in html and "PG-13" in html
    assert "Сцену погони снимали" in html and 'href="https://ex.com/a"' in html and ">ex.com<" in html
    assert "пт–вс 12:40, 19:30" in html and "IMAX" in html and f'href="#{cinema.anchor}"' in html
    assert "Новинка проката" in html and 'href="https://test.example.com/showtimes"' in html
    assert film.get_report_url() in html and cinema.get_report_url() in html


def test_hidden_films_and_old_showings(client):
    cinema = make_cinema()
    draft_cinema = make_cinema("Draft Cinema", status="draft")
    show(make_film("Черновик", "Draft Film", status="draft"), cinema)
    show(make_film("Старый", "Old Film"), cinema, days_ago=models.SHOWING_DAYS + 1)
    show(make_film("В черновом кино", "Hidden Place Film"), draft_cinema)
    show(make_film("Идёт", "Now Film"), cinema, days_ago=models.SHOWING_DAYS)
    html = page(client)
    assert "Идёт" in html
    for gone in ("Черновик", "Старый", "В черновом кино", "Draft Cinema"):
        assert gone not in html


def test_filters(client):
    orlando, miami = make_cinema(), make_cinema("Miami Cinema", city="miami")
    show(make_film("Мультик", "Toon", genres=["multfilm"], rating="PG"), orlando)
    show(make_film("Ужастик", "Scary", genres=["uzhasy"], rating="R"), miami)
    show(make_film("Русский фильм", "Russkiy", genres=["drama"], language="ru"), miami)
    html = page(client, "/chto-posmotret/?city=miami")
    assert "Ужастик" in html and "Мультик" not in html and 'content="noindex, follow"' in html
    html = page(client, "/chto-posmotret/?kids=1")
    assert "Мультик" in html and "Ужастик" not in html
    html = page(client, "/chto-posmotret/?ru=1")
    assert "Русский фильм" in html and "Ужастик" not in html and "Фильм на русском" in html
    html = page(client, "/chto-posmotret/?genre=uzhasy&region=tsentr")
    assert "По этим условиям фильмов нет" in html


def test_indexable_from_five_films(client):
    cinema = make_cinema()
    for n in range(5):
        show(make_film(f"Фильм {n}", f"Film {n}"), cinema)
    html = page(client)
    assert 'content="noindex' not in html and '"@type": "Movie"' in html
    from django.core.cache import cache

    cache.clear()
    xml = client.get("/sitemap.xml").content.decode()
    assert "/chto-posmotret/</loc>" in xml and "/uk/chto-posmotret/</loc>" not in xml  # перевода ещё нет


def test_localized_facts_in_ukrainian(client):
    film = make_film()
    film.facts_text_uk = "Перший факт.\nДругий факт."
    film.save()
    from django.utils import translation

    with translation.override("uk"):
        assert [f["text"] for f in film.localized_facts()] == ["Перший факт.", "Другий факт."]
    assert film.localized_facts()[0]["text"].startswith("Сцену погони")


# --- Формы --------------------------------------------------------------------

def test_submit_creates_draft(client):
    data = {"submitter_role": "visitor", "name": "Neighborhood Cinema", "city_choice": "orlando",
            "website": "https://nc.example.com/", "showtimes_url": "https://nc.example.com/now",
            "submitter_name": "Анна", "submitter_email": "a@example.com", "agree": "on"}
    resp = client.post("/chto-posmotret/dobavit/", data)
    assert resp.status_code == 302 and resp["Location"].endswith("/chto-posmotret/dobavit/spasibo/")
    cinema = Cinema.objects.get()
    assert cinema.status == "draft" and cinema.origin == "form" and cinema.city.slug == "orlando" and cinema.ip_hash


def test_report_film(client):
    film = make_film()
    resp = client.post(film.get_report_url(), {"reason": "facts", "comment": "Факт неверный"})
    assert resp.status_code == 302
    report = Report.objects.get()
    assert report.film == film and report.cinema is None and report.reason == "facts"
    assert client.get(make_film("Черн", "Dr", status="draft").get_report_url()).status_code == 404


# --- Бот ----------------------------------------------------------------------

PAGES = {
    "https://site.example.com/showtimes": "Now Playing\nThe Chase (IMAX)\n12:40pm 7:30pm\nPaddington in Peru\n"
                                          "11:00am\nTickets",
}


@pytest.fixture
def bot(monkeypatch, settings):
    settings.CINEMA_BUDGET_PER_DAY = "1.00"
    calls = {"search_repertoire": [], "search_film": []}

    def fake_fetch(url, session, robots):
        if url not in PAGES:
            raise BotError("на странице почти нет текста")
        return PAGES[url]

    def fake_ask(cinema, url, text):
        AICall.objects.create(purpose=AICall.Purpose.CINEMA, model="deepseek-flash", cost_usd=Decimal("0.002"))
        return PageRepertoire(is_showtimes_page=True, films=[
            PageFilm(title_on_page="The Chase (IMAX)", original_title="The Chase", times_text="12:40, 19:30",
                     formats="IMAX"),
            PageFilm(title_on_page="Paddington in Peru", original_title="Paddington in Peru", times_text="11:00"),
            PageFilm(title_on_page="Invented Film", original_title="Invented Film"),  # нет на странице
        ])

    def fake_search_repertoire(cinema):
        calls["search_repertoire"].append(cinema.name)
        return [{"title": "The Chase", "year": 2026}, {"title": "Moana 3"}], "https://www.fandango.com/x"

    def fake_search_film(film):
        calls["search_film"].append(film.original_title)
        if film.original_title == "Moana 3":
            return {"title_ru": "Моана 3", "description": "Коротко."}
        return {"title_ru": f"RU {film.original_title}", "description": "Описание фильма без спойлеров. " * 5,
                "year": 2026, "runtime_min": "101", "rating": "pg", "genres": ["semeynyy", "nonsense", "komediya"],
                "language": "en", "trailer_url": "https://evil.example.com/x",
                "facts": [*FACTS, {"text": "Факт без источника, его быть не должно на сайте.", "source": ""},
                          {"text": "short", "source": "https://ex.com/c"}]}

    monkeypatch.setattr(collector, "fetch_page", fake_fetch)
    monkeypatch.setattr(collector, "ask_repertoire", fake_ask)
    monkeypatch.setattr(collector, "search_repertoire", fake_search_repertoire)
    monkeypatch.setattr(collector, "search_film", fake_search_film)
    monkeypatch.setattr(collector, "discover", lambda report, on, **kw: None)
    monkeypatch.setattr("cinema.media.update_media", lambda report, on, **kw: None)  # без Википедии и YouTube
    monkeypatch.setattr(collector, "has_search_key", lambda: True)
    return calls


def run_bot():
    return collector.run(say=lambda *_: None)


def test_bot_reads_site_and_falls_back_to_search(bot, client):
    on_site = make_cinema("Site Cinema", showtimes_url="https://site.example.com/showtimes")
    js_only = make_cinema("Chain Cinema", city="miami", website="https://chain.example.com/theatre")
    report = run_bot()
    assert report.from_site == [on_site] and report.from_search == [js_only]
    titles = set(Showing.objects.filter(cinema=on_site).values_list("film__original_title", flat=True))
    assert titles == {"The Chase", "Paddington in Peru"}  # выдуманный фильм отброшен
    chase = Showing.objects.get(cinema=on_site, film__original_title="The Chase")
    assert chase.method == "site" and chase.times_text == "12:40, 19:30" and chase.formats == "IMAX"
    # Тот же фильм из поиска во втором кинотеатре — тот же Film
    assert Film.objects.filter(original_title="The Chase").count() == 1
    searched = Showing.objects.get(cinema=js_only, film__original_title="The Chase")
    assert searched.method == "search" and searched.source_url == "https://www.fandango.com/x"
    on_site.refresh_from_db(), js_only.refresh_from_db()
    assert on_site.checked_on_site and on_site.last_checked_at == TODAY and not js_only.checked_on_site

    film = Film.objects.get(original_title="The Chase")
    assert film.status == "published" and film.origin == "bot" and not film.reviewed and film.enriched_at
    assert film.title == "RU The Chase" and film.rating == "PG" and film.runtime_min == 101
    assert film.genres == ["semeynyy", "komediya"] and film.trailer_url == ""
    assert film.facts == FACTS  # без источника и слишком короткие факты отброшены
    moana = Film.objects.get(original_title="Moana 3")
    assert moana.status == "draft" and moana.enriched_at is None and moana.enrich_attempts == 1

    html = page(client)
    assert "RU The Chase" in html and "по данным поиска" in html and "Моана" not in html

    # Второй проход в тот же день кинотеатры не перечитывает, а описания не собирает заново
    report = run_bot()
    assert report.from_site == [] and bot["search_film"].count("The Chase") == 1


def test_reviewed_film_not_overwritten(bot):
    cinema = make_cinema("Site Cinema", showtimes_url="https://site.example.com/showtimes")
    film = make_film("Погоня (ред.)", "The Chase", reviewed=True, status="draft", origin="bot")
    show(film, cinema)
    collector.apply_film_data(film, collector.clean_film_data({"title_ru": "Другое", "description": "x" * 200,
                                                               "facts": FACTS}))
    film.refresh_from_db()
    assert film.title == "Погоня (ред.)"


def test_budget_stops_bot(bot, settings):
    settings.CINEMA_BUDGET_PER_DAY = "0"
    make_cinema("Site Cinema", showtimes_url="https://site.example.com/showtimes")
    report = run_bot()
    assert report.from_site == [] and any("бюджет" in n for n in report.notes)


def test_cinema_from_search():
    raw = {"name": "Indie Screen", "city": "Orlando, FL", "website": "https://indie.example.com/",
           "showtimes_url": "https://www.fandango.com/indie"}
    cinema = collector.cinema_from_search(raw, "q", TODAY)
    assert cinema.status == "draft" and cinema.origin == "bot" and cinema.showtimes_url == ""
    assert collector.cinema_from_search(raw, "q", TODAY) is None  # дубль
    assert collector.cinema_from_search({**raw, "name": "X", "website": "https://www.imdb.com/x"}, "q", TODAY) is None
    assert collector.cinema_from_search({**raw, "name": "Y", "city": "Atlanta"}, "q", TODAY) is None


def test_title_key():
    assert models.title_key("The Chase (2026)") == models.title_key("Chase") == "chase"
    assert models.title_key("Avatar: Fire and Ash 3D") == models.title_key("Avatar Fire and Ash IMAX")


# --- Agent API, MCP и /ask ----------------------------------------------------

@pytest.fixture
def api(client, django_user_model):
    staff = django_user_model.objects.create_user("editor", password="x", is_staff=True)
    client.force_login(staff)
    return client


def test_agent_api_films_and_cinemas(api, client):
    resp = api.post("/api/v1/cinema/films/", {"title": "Погоня", "original_title": "The Chase", "genres": ["boevik"],
                                              "facts": [{"text": "Факт без ссылки на источник.", "source": ""}]},
                    content_type="application/json")
    assert resp.status_code == 400 and "facts" in resp.json()  # факт без источника не принимается
    resp = api.post("/api/v1/cinema/films/", {"title": "Погоня", "original_title": "The Chase", "genres": ["boevik"],
                                              "description": "Коротко."}, content_type="application/json")
    film = resp.json()
    assert resp.status_code == 201 and film["status"] == "draft" and film["origin"] == "admin"
    resp = api.post(f"/api/v1/cinema/films/{film['id']}/publish/")
    assert resp.status_code == 400 and "описания" in resp.json()["detail"]
    api.patch(f"/api/v1/cinema/films/{film['id']}/", {"description": "Описание фильма. " * 10, "facts": FACTS},
              content_type="application/json")
    assert api.post(f"/api/v1/cinema/films/{film['id']}/publish/").json()["status"] == "published"
    assert api.post(f"/api/v1/cinema/films/{film['id']}/review/").json()["reviewed"] is True
    assert Film.objects.get().facts_text.startswith("Сцену погони")

    resp = api.post("/api/v1/cinema/cinemas/", {"name": "Indie Screen", "website": "https://indie.example.com/"},
                    content_type="application/json")
    cinema = resp.json()
    assert resp.status_code == 201 and cinema["status"] == "draft"
    assert api.post(f"/api/v1/cinema/cinemas/{cinema['id']}/publish/").status_code == 400  # нет города
    api.patch(f"/api/v1/cinema/cinemas/{cinema['id']}/", {"city": "orlando"}, content_type="application/json")
    assert api.post(f"/api/v1/cinema/cinemas/{cinema['id']}/publish/").json()["status"] == "published"

    data = {"cinema": cinema["slug"], "film": film["slug"], "times_text": "пт 19:00"}
    assert api.post("/api/v1/cinema/showings/", data, content_type="application/json").status_code == 201
    data["times_text"] = "пт 20:00"
    api.post("/api/v1/cinema/showings/", data, content_type="application/json")  # та же пара — обновление
    showing = Showing.objects.get()
    assert showing.times_text == "пт 20:00" and showing.method == "editor" and showing.last_seen == TODAY
    assert api.get("/api/v1/cinema/films/?now_showing=1").json()["results"][0]["now_showing"] is True

    client.logout()
    assert client.get("/api/v1/cinema/films/").status_code in (401, 403)  # только сотрудникам


def test_movies_for_agents():
    from agents import data

    orlando, miami = make_cinema(address="1 Main St"), make_cinema("Miami Cinema", city="miami")
    chase = make_film(director="Джон Доу", year=2026)
    show(chase, orlando, times_text="пт 19:30", method="site", source_url="https://test.example.com/")
    show(chase, miami, method="search")
    show(make_film("Мультик", "Toon", genres=["multfilm"], rating="PG"), miami)
    show(make_film("Черновик", "Draft", status="draft"), miami)

    found = data.movies(lang="ru")
    assert [i["title"] for i in found["items"]] == ["Погоня", "Мультик"]  # больше кинотеатров — выше
    item = found["items"][0]
    assert item["type"] == "movie" and item["original_title"] == "The Chase" and item["cinemas_count"] == 2
    assert item["facts"][0]["source"] == "https://ex.com/a" and item["verification"]["status"] == "film_collected"
    assert {s["source"] for s in item["showing_at"]} == {"cinema_site", "search"}
    assert item["url"].endswith(f"/chto-posmotret/#{chase.anchor}")
    assert [s["cinema"] for s in data.movies("Orlando")["items"][0]["showing_at"]] == ["Test Cinema 12"]
    assert [i["title"] for i in data.movies(kids=True)["items"]] == ["Мультик"]
    assert [i["title"] for i in data.movies(query="Доу")["items"]] == ["Погоня"]
    assert data.movies("Atlanta")["items"] == []
    with pytest.raises(data.BadArgument):
        data.movies(genre="nope")
    assert [i["title"] for i in data.search("погоня", "cinema")["items"]] == ["Погоня"]
    assert data.site_info()["forms"]["add_cinema"].endswith("/chto-posmotret/dobavit/")


def test_mcp_movies_tool(client):
    from tests.test_mcp import call, rpc

    show(make_film(), make_cinema())
    names = {t["name"] for t in rpc(client, "tools/list")[1]["result"]["tools"]}
    assert "movies" in names
    result = call(client, "movies", {"city": "Orlando"})
    assert "Погоня" in json_text(result)


def json_text(result) -> str:
    import json

    return json.dumps(result, ensure_ascii=False)


def test_ask_routes_cinema_questions():
    from agents import ask

    assert ask.rule_triage("Где идёт фильм Дюна в Орландо?").topic == "cinema"
    assert ask.rule_triage("What movies are playing in Miami?").topic == "cinema"
    assert ask.rule_triage("Что посмотреть в Ки-Уэсте?").topic == "places"
    assert ask.CINEMA_WORDS.match("фильм") and not ask.CINEMA_WORDS.match("дюна")


def test_ask_answers_from_movies(monkeypatch):
    from django.core.cache import cache

    from core.models import SiteSettings
    from tests.test_ask import run

    cache.clear()
    SiteSettings.objects.update_or_create(pk=1, defaults={"ask_enabled": True})
    monkeypatch.setattr("pipeline.ai.get_client", lambda *a, **kw: pytest.fail("настоящая модель"))
    monkeypatch.setattr("agents.data.today", lambda: TODAY)
    show(make_film(), make_cinema())
    show(make_film("Другой", "Other Film"), make_cinema("Second Cinema"))
    result, ai = run("Где идёт погоня?", triage={"topic": "cinema", "keywords_ru": "идёт погоня"},
                     answer="«Погоня» идёт в Test Cinema 12 [1].")
    assert result.status == "answered" and result.sources[0]["type"] == "movie"
    prompt = ai.prompt()
    assert prompt.index("[1] movie: Погоня") < prompt.index("movie: Другой")  # названный фильм — первым
    assert "Сцену погони" in prompt and "https://ex.com/a" in prompt


# --- Ручной запуск бота -------------------------------------------------------

@pytest.fixture
def spawned(monkeypatch):
    """Процесс не запускается: записываем команду. Кэш (замок и итог) — чистый."""
    from django.core.cache import cache

    from cinema import runs

    cache.delete_many([runs.LOCK_KEY, runs.LAST_KEY])
    calls = []

    class Proc:
        def __init__(self, cmd, **kw):
            calls.append(cmd)

        def wait(self):
            return 0

    monkeypatch.setattr(runs.subprocess, "Popen", Proc)
    yield calls
    cache.delete_many([runs.LOCK_KEY, runs.LAST_KEY])


def test_api_collect_starts_bot_once(api, spawned):
    from cinema import runs

    cinema = make_cinema()
    assert api.get("/api/v1/cinema/collect/").json() == {"running": None, "last": None}
    resp = api.post("/api/v1/cinema/collect/", {}, content_type="application/json")
    assert resp.status_code == 202
    assert spawned[-1][1:5] == ["manage.py", "cinema_collect", "--locked", "--by"] and "--cinema" not in spawned[-1]
    assert api.get("/api/v1/cinema/collect/").json()["running"]["by"] == "api:editor"
    assert api.post("/api/v1/cinema/collect/", {}, content_type="application/json").status_code == 409
    runs.release()

    resp = api.post("/api/v1/cinema/collect/", {"cinemas": ["net-takogo"]}, content_type="application/json")
    assert resp.status_code == 400 and not runs.running()
    resp = api.post("/api/v1/cinema/collect/", {"cinemas": [cinema.slug]}, content_type="application/json")
    assert resp.status_code == 202
    cmd = spawned[-1]
    assert cmd[cmd.index("--cinema") + 1] == str(cinema.pk) and "--no-search" in cmd


def test_api_collect_staff_only(client, spawned):
    assert client.post("/api/v1/cinema/collect/", {}, content_type="application/json").status_code in (401, 403)
    assert not spawned


def test_admin_collect_button_and_action(admin_client, spawned):
    from cinema import runs

    cinema = make_cinema()
    resp = admin_client.get("/admin/cinema/cinema/")
    assert "Сверить все сейчас" in resp.content.decode()
    resp = admin_client.post("/admin/cinema/cinema/collect-now/", {"mode": "check"})
    assert resp.status_code == 302 and "--no-search" in spawned[-1] and runs.running()
    assert "Бот работает" in admin_client.get("/admin/cinema/cinema/").content.decode()
    runs.release()

    admin_client.post("/admin/cinema/cinema/", {"action": "check_now", "_selected_action": [cinema.pk]})
    cmd = spawned[-1]
    assert cmd[cmd.index("--cinema") + 1] == str(cinema.pk)


def test_command_lock_and_last_result(monkeypatch, spawned):
    from django.core.management import call_command

    from cinema import runs

    seen = {}

    def fake_run(**kw):
        seen.update(kw)
        kw["say"]("Test Cinema 12: репертуар с сайта")
        return collector.Report()

    monkeypatch.setattr("cinema.management.commands.cinema_collect.run", fake_run)
    runs.acquire({"started_at": "x", "by": "admin:a"})
    call_command("cinema_collect")  # занято — проход пропущен
    assert not seen and runs.running()
    runs.release()

    call_command("cinema_collect", "--cinema", "5", "--by", "admin:a")
    assert seen["only"] == [5] and seen["search"] is False
    last = runs.last()
    assert last["success"] and last["by"] == "admin:a" and "репертуар с сайта" in last["log"][0]
    assert runs.running() is None  # замок отпущен


def test_check_only_rechecks_today(monkeypatch):
    checked = []
    monkeypatch.setattr(collector, "check_cinema", lambda cinema, *a: checked.append(cinema.pk))
    monkeypatch.setattr(collector, "budget_left", lambda: True)
    done = make_cinema(last_checked_at=TODAY)
    fresh = make_cinema("Second Cinema")
    collector.check_cinemas(collector.Report(), TODAY)
    assert checked == [fresh.pk]  # утренний проход сегодня сверенные пропускает
    checked.clear()
    collector.check_cinemas(collector.Report(), TODAY, only=[done.pk])
    assert checked == [done.pk]  # ручная проверка — сверяет


def test_discover_by_cities(monkeypatch):
    import json

    import social.collectors as sc

    asked = []

    def fake_search_web(*, instructions, query, purpose, first):
        asked.append((query, instructions))
        return {"output_text": json.dumps({"cinemas": [
            {"name": "AMC Disney Springs 24", "chain": "AMC", "city": "Lake Buena Vista",  # пригород — к Орландо
             "website": "https://www.amctheatres.com/movie-theatres/orlando/amc-disney-springs-24"},
            {"name": "Enzian Theater", "city": "Maitland", "website": "https://enzian.org/"},
            {"name": "Fandango", "city": "Orlando", "website": "https://www.fandango.com/x"},  # не сайт кинотеатра
        ]})}

    monkeypatch.setattr(sc, "search_web", fake_search_web)
    monkeypatch.setattr(collector, "budget_left", lambda: True)
    report = collector.Report()
    cities = collector.resolve_cities(["orlando"])
    collector.discover(report, TODAY, cities=cities, mode="all", say=lambda *_: None)
    found = {c.name: c.city.slug for c in report.new_cinemas}
    assert found == {"AMC Disney Springs 24": "orlando", "Enzian Theater": "maitland"}
    assert "Orlando" in asked[0][0] and "Не больше 20" in asked[0][1]
    collector.discover(report, TODAY, cities=cities, mode="major", say=lambda *_: None)
    assert "largest" in asked[1][0] and "Не больше 6" in asked[1][1]
    assert len(report.new_cinemas) == 2  # повтор не заводит дубли

    north = collector.resolve_cities(["sever"])
    assert north and all(c.region == "sever" for c in north)
    with pytest.raises(ValueError):
        collector.resolve_cities(["atlantida"])


def test_api_collect_discover(api, spawned):
    resp = api.post("/api/v1/cinema/collect/", {"discover": ["atlantida"]}, content_type="application/json")
    assert resp.status_code == 400 and not spawned
    resp = api.post("/api/v1/cinema/collect/", {"discover": ["orlando", "sever"], "mode": "major"},
                    content_type="application/json")
    assert resp.status_code == 202
    cmd = spawned[-1]
    assert cmd[cmd.index("--discover") + 1:] == ["orlando", "sever", "--mode", "major"]
    from cinema import runs
    runs.release()
    api.post("/api/v1/cinema/collect/", {"recheck_media": True}, content_type="application/json")
    assert "--recheck-media" in spawned[-1]


# --- Постеры и трейлеры -------------------------------------------------------

class FakeResp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data = status, data or {}

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


class FakeSession:
    """oEmbed: живые видео — из множества alive; Википедия — заданные страницы."""

    def __init__(self, alive=(), pages=()):
        self.alive, self.pages, self.calls = set(alive), list(pages), []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        if "oembed" in url:
            video = params["url"].rsplit("=", 1)[-1]
            return FakeResp(200 if video in self.alive else 404)
        return FakeResp(200, {"query": {"pages": self.pages}})


def wiki_page(title, description, index=1, thumb="https://upload.wikimedia.org/x/poster.jpg"):
    return {"title": title, "description": description, "index": index, "thumbnail": {"source": thumb}}


def test_youtube_id_and_trailer_check():
    from cinema.media import verify_trailer, youtube_id

    assert youtube_id("https://youtu.be/s1-pfiVMKAs?t=3") == "s1-pfiVMKAs"
    assert youtube_id("https://m.youtube.com/watch?v=s1-pfiVMKAs&x=1") == "s1-pfiVMKAs"
    assert youtube_id("https://www.youtube.com/embed/s1-pfiVMKAs") == "s1-pfiVMKAs"
    assert youtube_id("https://www.youtube.com/watch?v=...") == ""
    assert youtube_id("https://vimeo.com/123") == ""
    session = FakeSession(alive={"s1-pfiVMKAs"})
    assert verify_trailer("https://youtu.be/s1-pfiVMKAs", session) == "https://www.youtube.com/watch?v=s1-pfiVMKAs"
    assert verify_trailer("https://www.youtube.com/watch?v=gC37e02iu4x", session) == ""  # видео нет


def test_poster_from_wikipedia():
    from cinema.media import find_poster

    film = make_film("Супергёрл", "Supergirl", year=2026)
    pages = [wiki_page("Supergirl (1984 film)", "1984 superhero film", 1, "https://w/1984.jpg"),
             wiki_page("Supergirl (2026 film)", "2026 American superhero film", 2, "https://w/2026.jpg"),
             wiki_page("Supergirl (TV series)", "American television series", 3, "https://w/tv.jpg")]
    assert find_poster(film, FakeSession(pages=pages)) == "https://w/2026.jpg"  # того же года
    other = [wiki_page("Superman (2025 film)", "2025 superhero film")]
    assert find_poster(film, FakeSession(pages=other)) == ""  # другое название — не берём
    twins = [wiki_page("Supergirl (1984 film)", "1984 film", 1, "https://w/a.jpg"),
             wiki_page("Supergirl (1960 film)", "1960 film", 2, "https://w/b.jpg")]
    assert find_poster(film, FakeSession(pages=twins)) == ""  # одноимённые, ни один не 2026 — не гадаем


def test_update_media_and_card(client):
    from cinema import media

    good = make_film("Супергёрл", "Supergirl", year=2026, trailer_url="https://www.youtube.com/watch?v=s1-pfiVMKAs")
    bad = make_film("Другой", "Other Film", trailer_url="https://www.youtube.com/watch?v=PLACEHOLDER")
    kept = make_film("Третий", "Third Film", trailer_url="https://www.youtube.com/watch?v=zzzzzzzzzzz", reviewed=True)
    cinema = make_cinema()
    for film in (good, bad, kept):
        show(film, cinema)
    session = FakeSession(alive={"s1-pfiVMKAs"}, pages=[wiki_page("Supergirl (2026 film)", "2026 film")])
    report = collector.Report()
    media.update_media(report, TODAY, session)
    good.refresh_from_db(), bad.refresh_from_db(), kept.refresh_from_db()
    assert good.poster_url == "https://upload.wikimedia.org/x/poster.jpg" and good.media_checked_at == TODAY
    assert bad.trailer_url == "" and report.trailers_dropped == [bad] and report.posters == [good]
    assert kept.trailer_url.endswith("zzzzzzzzzzz")  # проверенное редакцией бот не трогает
    n = len(session.calls)
    media.update_media(collector.Report(), TODAY, session)
    assert len(session.calls) == n  # сегодня уже проверяли — не ходим снова
    media.update_media(collector.Report(), TODAY, session, force=True)
    assert len(session.calls) > n  # ручная перепроверка — фильмы без постера ищутся снова
    assert session.calls[-1][1]["pilicense"] == "any"  # постеры несвободные

    html = page(client)
    assert 'alt="Постер фильма «Супергёрл»"' in html
    assert "youtube.com/results?search_query=Other+Film+official+trailer" in html  # нет трейлера — поиск


def test_same_cinema_found_in_other_city_is_not_duplicated():
    epic = make_cinema("Epic Theatres at Lee Vista with Epic XL", website="https://www.epictheatres.com/lee-vista")
    sanford = City.objects.get(slug="sanford")
    assert collector.find_existing("Epic Theatres at Lee Vista", sanford, "") == epic  # другой город, без приписки
    assert collector.find_existing("Lee Vista Cinema", sanford, "https://epictheatres.com/lee-vista/") == epic
    assert collector.find_existing("Universal Cinemark at CityWalk and XD", sanford, "") is None
    # главная сети — не признак того же кинотеатра
    make_cinema("CMX Brickell City Centre", website="https://www.cmxcinemas.com")
    assert collector.find_existing("CMX Cinemas Daytona & IMAX", sanford, "https://www.cmxcinemas.com/") is None
    # одна страница сети на все кинотеатры — разные кинотеатры не склеиваются
    epic.website = "https://www.epictheatres.com/our-theatres"
    epic.save()
    assert collector.find_existing("Epic Theatres of Clermont", sanford, "https://www.epictheatres.com/our-theatres") is None


def test_morning_check_every_three_days(monkeypatch):
    from datetime import timedelta as td

    from django.utils import timezone

    from cinema.models import RepertoireCheck

    checked = []
    monkeypatch.setattr(collector, "check_cinema", lambda cinema, *a: checked.append(cinema.name))
    monkeypatch.setattr(collector, "budget_left", lambda: True)
    make_cinema("Two Days", last_checked_at=TODAY - td(days=2))
    make_cinema("Three Days", last_checked_at=TODAY - td(days=3))
    failed = make_cinema("Failed Yesterday")  # сверить не вышло — дата сверки пустая, но попытка была
    RepertoireCheck.objects.filter(pk=RepertoireCheck.objects.create(cinema=failed, result="failed").pk).update(
        created_at=timezone.now() - td(days=1))
    old = make_cinema("Failed Long Ago")
    RepertoireCheck.objects.filter(pk=RepertoireCheck.objects.create(cinema=old, result="failed").pk).update(
        created_at=timezone.now() - td(days=3))
    make_cinema("Brand New")
    collector.check_cinemas(collector.Report(), TODAY)
    assert sorted(checked) == ["Brand New", "Failed Long Ago", "Three Days"]
