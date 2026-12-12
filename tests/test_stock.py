"""Стоковые фото к заметкам (news/stock.py): запросы, кандидаты, выбор ИИ, медиатека, публикация."""

import io
from unittest import mock

import pytest
from django.core.management import call_command
from django.utils import timezone
from PIL import Image

from gallery import services as gallery
from gallery.models import MediaItem
from news import stock
from news.models import Article, Topic
from pipeline import services

pytestmark = [pytest.mark.django_db, pytest.mark.stock_photos]


def jpeg(size=(2000, 1000)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "teal").save(out, "JPEG")
    return out.getvalue()


def candidate(n: int, provider="pexels", text="Yellow school bus parked in front of a school") -> stock.Candidate:
    return stock.Candidate(provider, str(n), f"https://img.test/{n}-s.jpg", f"https://img.test/{n}.jpg",
                           f"https://stock.test/photo/{n}", f"Author {n}", "Pexels", text=text)


def make_article(topic="education", **kw) -> Article:
    defaults = dict(title="Школьные автобусы в Майами", teaser="Округ меняет маршруты", body="Текст " * 50,
                    topic=Topic.objects.get(slug=topic), status=Article.Status.PUBLISHED, published_at=timezone.now())
    return Article.objects.create(**{**defaults, **kw})


class FakeAsk:
    """Подмена pipeline.ai.ask: отвечает по типу ответа и запоминает запросы."""

    def __init__(self, number=1):
        self.number, self.calls = number, []

    def __call__(self, **kw):
        self.calls.append(kw)
        if kw["output"] is stock.PhotoQueries:
            return stock.PhotoQueries(queries=["school bus", "school bus", "florida school"])
        return stock.PhotoPick(number=self.number, alt="Жёлтый школьный автобус у школы", reason="точно по теме")


@pytest.fixture
def env(settings):
    settings.STOCK_PHOTOS_ENABLED = True
    settings.ANTHROPIC_API_KEY = ""
    settings.AI_VISION_MODEL = ""
    settings.IMAGEKIT_PRIVATE_KEY = ""
    fake = FakeAsk()
    found = [candidate(1), candidate(2), candidate(3, text="")]
    with mock.patch("pipeline.ai.ask", fake), \
         mock.patch.object(stock, "providers_for", return_value=[lambda q: list(found)]), \
         mock.patch.object(gallery, "download", return_value=(jpeg(), "image/jpeg")) as download, \
         mock.patch.object(gallery, "_store", return_value=("https://ik.test/news/a.jpg", "imagekit", "f1", "")):
        yield fake, found, download


def test_attach_picks_photo_and_stores_it_with_credit(env):
    fake, found, download = env
    article = make_article()
    assert stock.attach(article)
    article.refresh_from_db()
    photo = article.photo
    assert photo.source_url == "https://stock.test/photo/1" and photo.provider == "pexels"
    assert photo.credit == "Фото: Author 1 / Pexels (иллюстративное)"
    assert photo.alt == "Жёлтый школьный автобус у школы"
    assert (photo.width, photo.height) == (1600, 900)  # обрезано под 16:9
    download.assert_called_once_with("https://img.test/1.jpg", gallery.MAX_PHOTO_BYTES)
    # Без модели со зрением выбирают по описаниям; кандидат без описания в выбор не попадает.
    pick = fake.calls[-1]
    assert "provider" not in pick and "1. [Pexels] Yellow school bus" in pick["user"] and "3." not in pick["user"]


def test_photo_already_used_on_site_is_not_offered_again(env):
    fake, found, _ = env
    MediaItem.objects.create(kind="photo", url="https://ik.test/old.jpg", storage="imagekit",
                             source_url="https://stock.test/photo/1")
    assert stock.attach(make_article())
    assert "Author 1" not in fake.calls[-1]["user"]
    assert Article.objects.get().photo.source_url == "https://stock.test/photo/2"


def test_nothing_fits_keeps_rubric_cover(env):
    fake, _, download = env
    fake.number = 0
    article = make_article()
    assert not stock.attach(article)
    article.refresh_from_db()
    assert article.photo is None and article.cover.startswith("covers/")
    download.assert_not_called()


def test_manual_cover_and_existing_photo_are_left_alone(env):
    fake, _, _ = env
    assert not stock.attach(make_article(cover_manual=True))
    assert not fake.calls


def test_incidents_forbid_recognisable_people(env):
    fake, _, _ = env
    stock.attach(make_article(topic="incidents", title="Перестрелка в Орландо"))
    assert stock.NO_PEOPLE in fake.calls[-1]["system"]
    fake.calls.clear()
    stock.attach(make_article(title="Ярмарка в Тампе", topic="events"))
    assert stock.NO_PEOPLE not in fake.calls[-1]["system"]


def test_vision_model_sees_thumbnails(env, settings):
    fake, _, _ = env
    settings.ANTHROPIC_API_KEY, settings.AI_VISION_MODEL = "test", "claude-haiku-5-5"
    with mock.patch.object(stock, "_thumb", return_value=jpeg((350, 200))):
        assert stock.attach(make_article())
    pick = fake.calls[-1]
    assert pick["provider"] == "anthropic" and pick["model"] == "claude-haiku-5-5"
    assert sum(1 for block in pick["user"] if block["type"] == "image") == 3  # зрению и без описания видно


def test_publish_attaches_photo_before_social_and_survives_failure(env):
    order = []
    with mock.patch.object(services, "post_article", side_effect=lambda a: order.append(("tg", a.photo_id))), \
         mock.patch.object(services.facebook, "post_article", return_value="ok"):
        article = make_article(status=Article.Status.REVIEW, published_at=None)
        services.publish_article(article)
        assert order == [("tg", article.photo_id)] and article.photo_id
        broken = make_article(status=Article.Status.REVIEW, published_at=None, title="Другая")
        with mock.patch.object(stock, "attach", side_effect=RuntimeError("сток лёг")):
            services.publish_article(broken)
    assert Article.objects.get(pk=broken.pk).status == Article.Status.PUBLISHED


def test_command_fills_recent_articles_only(env):
    fresh = make_article()
    old = make_article(title="Старая", published_at=timezone.now() - timezone.timedelta(days=30))
    call_command("stock_photos", "--days", "7", stdout=io.StringIO())
    assert Article.objects.get(pk=fresh.pk).photo_id and not Article.objects.get(pk=old.pk).photo_id


def test_article_page_links_photo_credit(env, client):
    article = make_article()
    stock.attach(article)
    html = client.get(article.get_absolute_url()).content.decode()
    assert '<a href="https://stock.test/photo/1" target="_blank" rel="noopener nofollow">Фото: Author 1 / Pexels' in html
    assert "ik.test/news/a.jpg" in html


def test_openverse_credit_and_wikimedia_copy():
    item = stock.Candidate("openverse", "x", "t", "f", "p", "Jane", "Wikimedia Commons", "CC BY-SA 4.0")
    assert item.credit == "Фото: Jane / Wikimedia Commons, CC BY-SA 4.0 (иллюстративное)"
    assert stock.Candidate("nasa", "x", "t", "f", "p", "NASA", "NASA").credit == "Фото: NASA (иллюстративное)"
    url = "https://upload.wikimedia.org/wikipedia/commons/a/ab/Bus.jpg"
    assert stock.wikimedia_sized(url, 4000) == "https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/Bus.jpg/1920px-Bus.jpg"
    assert stock.wikimedia_sized(url, 1500) == url


def test_crop_is_16x9():
    for size in ((3000, 1000), (1200, 1200), (1600, 900)):
        width, height = stock.crop_16x9(Image.new("RGB", size)).size
        assert abs(width / height - 16 / 9) < 0.01


def test_search_parsers(settings):
    settings.PEXELS_API_KEY = "k"
    pexels = {"photos": [
        {"id": 7, "width": 4000, "height": 2600, "url": "https://www.pexels.com/photo/7/", "photographer": "Ann",
         "alt": "Bus", "src": {"medium": "m", "large2x": "l"}},
        {"id": 8, "width": 2000, "height": 3000, "url": "u", "src": {"medium": "m", "large2x": "l"}},  # вертикальное
    ]}
    with mock.patch.object(stock, "_get", return_value=pexels):
        assert [c.key for c in stock.search_pexels("bus")] == ["7"]
    settings.PEXELS_API_KEY = ""
    assert stock.search_pexels("bus") == []
    openverse = {"results": [
        {"id": "a", "url": "https://live.staticflickr.com/1_b.jpg", "width": 1024, "height": 683, "license": "by",
         "license_version": "2.0", "source": "flickr", "creator": "Bob", "foreign_landing_url": "https://flickr/1",
         "title": "Bus", "tags": [{"name": "school"}]},
        {"id": "b", "url": "u", "width": 1024, "height": 683, "license": "by-nc", "source": "flickr"},  # не коммерческая
        {"id": "c", "url": "u", "width": 640, "height": 400, "license": "cc0", "source": "flickr"},     # маленькое
    ]}
    with mock.patch.object(stock, "_get", return_value=openverse):
        found = stock.search_openverse("bus")
    assert [c.key for c in found] == ["a"] and found[0].credit == "Фото: Bob / Flickr, CC BY 2.0 (иллюстративное)"
    assert "weather" in stock.NASA_TOPICS and stock.search_nasa in stock.providers_for("weather")
    assert stock.search_nasa not in stock.providers_for("education")


# --- гайды ---------------------------------------------------------------------------------------------

GUIDE_BODY = """## Как подать документы

Текст раздела.

[[img:2|В офисе документы сканируют и сразу возвращают]]

## В аэропорту

[[img:3|На досмотре ID со звездой заменяет паспорт]]
"""


def make_guide(cover="guides/florida-id-1"):
    from guides.models import Guide

    return Guide.objects.create(title="Florida ID", slug="florida-id-photo-test", teaser="Удостоверение личности",
                                body=GUIDE_BODY, cover=cover, status=Guide.Status.PUBLISHED, human_reviewed=True,
                                published_at=timezone.now())


def test_guide_photos_replace_illustrations_and_remember_misses(env):
    from guides.models import GuidePhoto

    fake, found, _ = env
    found += [candidate(n) for n in range(4, 9)]
    guide = make_guide()
    with mock.patch.object(stock, "find_photo", wraps=stock.find_photo) as finder:
        call_command("guide_photos", "--slug", guide.slug, stdout=io.StringIO())
    briefs = [c.args[0] for c in finder.call_args_list]
    assert [b.kind for b in briefs] == ["гайд"] * 3
    assert "раздел «Как подать документы»" in briefs[1].text and "сканируют" in briefs[1].text
    assert [p.number for p in GuidePhoto.objects.filter(photo__isnull=False)] == [1, 2, 3]
    assert len({p.photo.source_url for p in GuidePhoto.objects.all()}) == 3  # без повторов

    # Второй запуск ничего не ищет; без подходящего фото строка остаётся пустой и ждёт месяц.
    GuidePhoto.objects.filter(number=3).delete()
    fake.number = 0
    call_command("guide_photos", "--slug", guide.slug, stdout=io.StringIO())
    assert GuidePhoto.objects.get(number=3).photo is None
    calls = len(fake.calls)
    call_command("guide_photos", "--slug", guide.slug, stdout=io.StringIO())
    assert len(fake.calls) == calls


def test_guide_pages_show_photo_with_credit(env, client):
    from gallery.models import MediaItem
    from guides.models import GuidePhoto

    guide = make_guide()
    photo = MediaItem.objects.create(kind="photo", url="https://ik.test/g1.jpg", storage="imagekit",
                                     credit="Фото: Ann / Pexels (иллюстративное)", source_url="https://pexels.test/1",
                                     alt="Офис DMV")
    GuidePhoto.objects.create(guide=guide, number=1, photo=photo)
    GuidePhoto.objects.create(guide=guide, number=2, photo=None)  # не нашлось — рисунок
    html = client.get(guide.get_absolute_url()).content.decode()
    assert 'src="https://ik.test/g1.jpg?tr=w-1200,q-80"' in html and 'alt="Офис DMV"' in html
    assert '<meta property="og:image" content="https://ik.test/g1.jpg?tr=w-1200,q-80">' in html
    assert 'href="https://pexels.test/1" target="_blank" rel="noopener nofollow">Фото: Ann / Pexels' in html
    assert "guides/florida-id-photo-test-2.webp" in html  # картинка 2 осталась иллюстрацией
    listing = client.get("/guides/").content.decode()
    assert "https://ik.test/g1.jpg?tr=w-640,q-80" in listing
    assert guide.image_urls[0] == "https://ik.test/g1.jpg?tr=w-1200,q-80"


def test_guide_without_static_cover_gets_photo_cover(env):
    from gallery.models import MediaItem
    from guides.models import Guide, GuidePhoto

    guide = make_guide(cover="")
    assert not guide.has_cover and guide.image_urls == []
    GuidePhoto.objects.create(guide=guide, number=1, photo=MediaItem.objects.create(
        kind="photo", url="https://ik.test/g.jpg", storage="imagekit"))
    guide = Guide.objects.cards().get(pk=guide.pk)
    assert guide.has_cover and Guide.objects.of_the_day() == guide


# --- Unsplash ------------------------------------------------------------------------------------------

UNSPLASH_RESULT = {"results": [
    {"id": "abc", "width": 5000, "height": 3000, "alt_description": "yellow school bus on a street",
     "urls": {"raw": "https://images.unsplash.com/photo-1?ixid=x", "small": "https://images.unsplash.com/photo-1?w=400"},
     "links": {"html": "https://unsplash.com/photos/abc", "download_location": "https://api.unsplash.com/photos/abc/download?ixid=x"},
     "user": {"name": "Jane Roe", "links": {"html": "https://unsplash.com/@jane"}}},
    {"id": "tall", "width": 3000, "height": 5000, "urls": {"raw": "r", "small": "s"}, "links": {"html": "h"}, "user": {}},
]}


def test_unsplash_search_parses_and_builds_attribution_links(settings):
    settings.UNSPLASH_ACCESS_KEY, settings.UNSPLASH_APP_NAME = "key", "tutflorida"
    with mock.patch.object(stock, "_get", return_value=UNSPLASH_RESULT) as get:
        found = stock.search_unsplash("school bus")
    assert get.call_args.kwargs["headers"]["Authorization"] == "Client-ID key"
    [photo] = found  # вертикальное отсеяно
    assert photo.full == "https://images.unsplash.com/photo-1?ixid=x&w=1600&h=900&fit=crop&crop=entropy&auto=format&q=80"
    assert photo.page == "https://unsplash.com/photos/abc?utm_source=tutflorida&utm_medium=referral"
    assert photo.author_url == "https://unsplash.com/@jane?utm_source=tutflorida&utm_medium=referral"
    assert photo.credit == "Фото: Jane Roe / Unsplash (иллюстративное)"
    assert stock.search_unsplash in stock.providers_for("education")
    settings.UNSPLASH_ACCESS_KEY = ""
    assert stock.search_unsplash("bus") == []


def test_unsplash_photo_is_hotlinked_tracked_and_credited(env, settings, client):
    fake, found, download = env
    settings.UNSPLASH_ACCESS_KEY, settings.UNSPLASH_APP_NAME = "key", "tutflorida"
    with mock.patch.object(stock, "_get", return_value=UNSPLASH_RESULT):
        found[:] = stock.search_unsplash("school bus")
    article = make_article()
    with mock.patch.object(stock.requests, "get") as track:
        assert stock.attach(article)
    track.assert_called_once()
    assert track.call_args.args[0] == "https://api.unsplash.com/photos/abc/download?ixid=x"  # отметка скачивания
    download.assert_not_called()  # к себе не копируем
    photo = Article.objects.get(pk=article.pk).photo
    assert photo.storage == MediaItem.Storage.EXTERNAL and photo.provider == "unsplash"
    assert photo.sized(640).endswith("&w=640&h=360&fit=crop&crop=entropy&auto=format&q=80")
    html = client.get(article.get_absolute_url()).content.decode()
    assert ('Фото: <a href="https://unsplash.com/@jane?utm_source=tutflorida&amp;utm_medium=referral" target="_blank" '
            'rel="noopener nofollow">Jane Roe</a> / <a href="https://unsplash.com/photos/abc?utm_source=tutflorida'
            '&amp;utm_medium=referral" target="_blank" rel="noopener nofollow">Unsplash</a> (иллюстративное)') in html
    assert "images.unsplash.com/photo-1?ixid=x&amp;w=1200&amp;h=675" in html


def test_credit_html_variants():
    plain = MediaItem(credit="Фото: NOAA")
    assert plain.credit_html == "Фото: NOAA"
    linked = MediaItem(credit="Фото: Bob / Flickr, CC BY 2.0 (иллюстративное)", source_url="https://flickr/1")
    assert linked.credit_html == ('<a href="https://flickr/1" target="_blank" rel="noopener nofollow">'
                                  'Фото: Bob / Flickr, CC BY 2.0 (иллюстративное)</a>')
    both = MediaItem(credit="Фото: <b>Bob</b> / Unsplash", source_url="https://u/p", author_url="https://u/@b")
    assert "&lt;b&gt;Bob&lt;/b&gt;</a> / <a href=\"https://u/p\"" in both.credit_html  # имя экранируется


def test_flickr_403_falls_back_to_openverse_copy(env):
    fake, found, download = env
    found[:] = [stock.Candidate("openverse", "ov1", "t", "https://live.staticflickr.com/1_b.jpg", "https://flickr/1",
                                "Bob", "Flickr", "CC BY 2.0", text="School bus on a Florida road",
                                mirror="https://api.openverse.org/v1/images/ov1/thumb/?full_size=true")]
    download.side_effect = [gallery.MediaError("HTTPError: 403 Client Error: Forbidden"), (jpeg(), "image/jpeg")]
    assert stock.attach(make_article())
    assert [c.args[0] for c in download.call_args_list] == [
        "https://live.staticflickr.com/1_b.jpg", "https://api.openverse.org/v1/images/ov1/thumb/?full_size=true"]


def test_openverse_candidates_carry_mirror():
    data = {"results": [{"id": "a", "url": "https://live.staticflickr.com/1_b.jpg", "width": 1024, "height": 683,
                         "license": "cc0", "source": "flickr", "foreign_landing_url": "https://flickr/1"}]}
    with mock.patch.object(stock, "_get", return_value=data):
        [found] = stock.search_openverse("bus")
    assert found.mirror == "https://api.openverse.org/v1/images/a/thumb/?full_size=true"


def test_pick_has_room_for_long_answer_and_commands_print_setup(env, settings):
    fake, _, _ = env
    settings.UNSPLASH_ACCESS_KEY, settings.PIXABAY_API_KEY, settings.PEXELS_API_KEY = "u", "", ""
    make_article()
    out = io.StringIO()
    call_command("stock_photos", stdout=out)
    assert fake.calls[-1]["max_tokens"] >= 1500
    first = out.getvalue().splitlines()[0]
    assert first == ("Стоки: Unsplash, Openverse, NASA (погода); без ключа: Pexels, Pixabay. "
                     "Выбор фото: по описаниям со стока.")
