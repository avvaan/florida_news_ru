"""Гайды из файлов: разметка, импорт import_guides, страницы гайда и списка, проверка реальных файлов."""

from io import StringIO
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from guides import importer, markup
from guides.models import Guide

pytestmark = pytest.mark.django_db

SECTION = "## Раздел {n}\n\n" + "Обычный абзац про документы и сроки. " * 110


def guide_text(slug="test-guide", title="Тестовый гайд", extra=""):
    body = "Вступление с **важным** и [ссылкой](https://www.flhsmv.gov/).\n\n"
    body += "\n\n".join(SECTION.format(n=n) for n in range(1, 7))
    body += ("\n\n[[img:2|Очередь в офисе]]\n\n- первый пункт\n- второй пункт\n\n1. шаг\n2. шаг\n\n"
             "> **Важно.** Сроки короткие.\n\n| Что | Сколько |\n|---|---|\n| Пошлина | $48 |\n\n"
             "## Вопросы и ответы\n\n### Вопрос?\n\nОтвет.\n\n[[img:3|Документы на столе]]" + extra)
    return (f"---\nslug: {slug}\ntitle: {title}\nteaser: Коротко о главном\nsection: docs\norder: 2\n"
            "topics: laws, roads\nsource: FLHSMV | https://www.flhsmv.gov/a/ | Страница A\n"
            "source: USCIS | https://www.uscis.gov/b | Страница B\nsource: SSA | https://www.ssa.gov/c | C\n"
            f"---\n{body}\n")


@pytest.fixture
def content_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(importer, "CONTENT_DIR", tmp_path)
    return tmp_path


def run(*args):
    out = StringIO()
    call_command("import_guides", *args, stdout=out)
    return out.getvalue()


def review_and_publish(slug="test-guide"):
    """Как редактор в админке: «проверено человеком» → публикация."""
    from guides.services import publish_guide

    guide = Guide.objects.get(slug=slug)
    guide.human_reviewed = True
    guide.save()
    with mock.patch("guides.services.post_guide", return_value="dry-run"):
        publish_guide(guide)
    return Guide.objects.get(slug=slug)


def test_markup_blocks_and_escaping():
    blocks = markup.parse(
        "## Права и <script>\n\nТекст **жирный** [тут](https://a.gov/x) и [плохо](javascript:alert(1)).\n\n"
        "## Права и <script>\n\n- a\n- b\n\n> врезка\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n[[img:2|Подпись]]"
    )
    kinds = [b.kind for b in blocks]
    assert kinds == ["h2", "p", "h2", "ul", "note", "table", "img"]
    assert "&lt;script&gt;" in blocks[0].text and blocks[0].anchor != blocks[2].anchor  # якоря уникальны
    assert '<strong>жирный</strong>' in blocks[1].text
    assert '<a href="https://a.gov/x"' in blocks[1].text and 'href="javascript' not in blocks[1].text
    assert blocks[5].head == ["A", "B"] and blocks[5].items == [["1", "2"]]
    assert blocks[6].number == 2 and blocks[6].caption == "Подпись"


def test_old_plain_body_still_renders():
    blocks = markup.parse("Текст гайда.\n\n## Набор на случай ЧС\nВода и фонарик.")
    assert [b.kind for b in blocks] == ["p", "h2", "p"]


def test_check_reports_errors_without_touching_db(content_dir):
    (content_dir / "short-guide.md").write_text(
        "---\nslug: short-guide\ntitle: Т\nteaser: А\nsection: nope\ntopics: laws\n---\nМало текста.\n"
    )
    with pytest.raises(CommandError):
        run("--check", "--no-images")
    assert not Guide.objects.filter(slug="short-guide").exists()


def test_import_creates_drafts_and_is_idempotent(content_dir, client):
    (content_dir / "test-guide.md").write_text(guide_text())
    assert "Новых: 1" in run("--no-images")
    guide = Guide.objects.get(slug="test-guide")
    assert not guide.is_published and not guide.human_reviewed  # публикует только редактор после проверки
    assert client.get(guide.get_absolute_url()).status_code == 404
    guide = review_and_publish()
    assert guide.is_published and guide.section == "docs" and guide.cover == "guides/test-guide-1"
    assert set(guide.topics.values_list("slug", flat=True)) == {"laws", "roads"}
    assert guide.sources.count() == 3 and guide.revised_at is None

    assert "без изменений: 1" in run("--no-images")  # файл не менялся — правки в админке не затираются

    (content_dir / "test-guide.md").write_text(guide_text(title="Новый заголовок", extra="\n\nДописали абзац."))
    assert "обновлено: 1" in run("--no-images")
    guide.refresh_from_db()
    assert guide.title == "Новый заголовок" and guide.revised_at is not None
    # текст изменился после проверки — снова черновик, нужна повторная проверка
    assert not guide.is_published and not guide.human_reviewed and "проверьте заново" in guide.review_notes
    guide = review_and_publish()

    page = client.get(guide.get_absolute_url()).content.decode()
    assert 'class="toc"' in page and 'href="#razdel-1"' in page and 'id="razdel-1"' in page
    assert "<table>" in page and "guide__note" in page and "<strong>важным</strong>" in page
    assert "guides/test-guide-2.webp" in page and "Очередь в офисе" in page
    assert "guides/test-guide-1.jpg" in page  # og:image

    listing = client.get("/guides/").content.decode()
    assert 'id="docs"' in listing and "Новый заголовок" in listing and "test-guide-1-640.webp" in listing


def test_home_page_links_all_guides_by_section(content_dir, client):
    (content_dir / "test-guide.md").write_text(guide_text(title="Florida ID во Флориде: как получить"))
    run("--no-images")
    review_and_publish()
    home = client.get("/").content.decode()
    assert 'class="home-guides"' in home and 'href="/guides/test-guide/"' in home
    assert ">Florida ID</a>" in home and 'href="/guides/#docs"' in home  # короткое название и раздел


def test_import_existing_starter_draft_keeps_url(content_dir):
    (content_dir / "homestead-exemption.md").write_text(guide_text(slug="homestead-exemption"))
    run("--no-images")
    assert Guide.objects.filter(slug="homestead-exemption").count() == 1
    assert review_and_publish("homestead-exemption").is_published


def test_real_guide_files_are_valid():
    """Все гайды в репозитории проходят проверку: объём, разделы, источники, картинки на месте."""
    files = importer.content_files()
    assert files, "в guides/content/ нет гайдов"
    problems = {}
    for path in files:
        errors = importer.validate(importer.parse_file(path))
        if errors:
            problems[path.name] = errors
    assert not problems


SPONSOR_IMAGES = "[[img:2|Красные розы. Фото: Флорист Тест]]\n\n[[img:3|Пионы]]\n\n[[img:4|Корсаж]]"


def sponsor_text(slug="sponsor-test", extra_header="", images=SPONSOR_IMAGES, sections=4):
    body = "Гайд редакции, у которого есть спонсор: [каталог](https://florist.example/bouquets/?utm_source=x&utm_medium=y).\n\n"
    body += "\n\n".join(SECTION.format(n=n) for n in range(1, sections + 1)) + "\n\n" + images
    return (f"---\nslug: {slug}\ntitle: Какие цветы дарят\nteaser: Коротко\nsection: everyday\norder: 5\n"
            "topics: events\nsponsor: Флорист Тест | https://florist.example/\n"
            "sponsor_about: флорист из Орландо\n"
            "sponsor_contact: https://florist.example/bouquets/?utm_source=tutflorida\n"
            "sponsor_details: Телефон (407) 000-0000\ncover_credit: Фото: Флорист Тест\n"
            "source: SAF | https://safnow.org/a | A\nsource: NRF | https://nrf.com/b | B\n"
            "source: ASPCA | https://www.aspca.org/c | C\n"
            f"{extra_header}---\n{body}\n")


def test_sponsored_guide_rules(content_dir):
    path = content_dir / "sponsor-test.md"
    path.write_text(sponsor_text())
    data = importer.parse_file(path)
    assert data.is_sponsored and not data.is_partner and data.cover == "guides/sponsor-test-1"
    assert importer.validate(data, check_images=False) == []
    # картинки нужны все: обложка и каждая [[img:N]] из текста
    missing = importer.validate(data)
    assert any("sponsor-test-1.webp" in e for e in missing) and any("sponsor-test-4.jpg" in e for e in missing)
    # короче обычного гайда можно, но не как памятка; картинки — подряд от второй
    path.write_text(sponsor_text(sections=1, images="[[img:2|Розы]]\n\n[[img:5|Пионы]]"))
    errors = importer.validate(importer.parse_file(path), check_images=False)
    assert any("объём" in e for e in errors) and any("разделов" in e for e in errors)
    assert any("подряд" in e for e in errors)
    # компания либо автор памятки, либо спонсор
    path.write_text(sponsor_text(extra_header="author: Клиника | https://clinic.example/\n"))
    with pytest.raises(ValueError, match="не оба"):
        importer.parse_file(path)


def test_sponsored_guide_page_labels_sponsor_and_keeps_editorial_byline(content_dir, client):
    (content_dir / "sponsor-test.md").write_text(sponsor_text(extra_header="home: yes\n"))
    run("--no-images")
    guide = review_and_publish("sponsor-test")
    assert guide.is_sponsored and not guide.is_partner and guide.cover_credit == "Фото: Флорист Тест"

    page = client.get(guide.get_absolute_url()).content.decode()
    head = page.split('class="story__head"', 1)[1].split("</header>", 1)[0]
    assert 'Спонсор гайда — <a href="https://florist.example/" target="_blank" rel="sponsored noopener">' in head
    assert "Редакция" in head and "Памятка от" not in page and "подготовила команда" not in page
    assert "<figcaption>Фото: Флорист Тест</figcaption>" in page  # своя подпись вместо «Иллюстрация …»
    assert "guides/sponsor-test-4.webp" in page and "Красные розы. Фото: Флорист Тест" in page
    card = page.split('class="memo-author"', 1)[1].split("</aside>", 1)[0]
    assert "при поддержке" in card and "флорист из Орландо" in card and "(407) 000-0000" in card
    assert 'href="https://florist.example/bouquets/?utm_source=tutflorida" target="_blank" rel="sponsored noopener"' in card
    # ссылка в тексте — с двумя параметрами, без потери «&»
    assert 'href="https://florist.example/bouquets/?utm_source=x&amp;utm_medium=y"' in page
    article = ld_types(page)["Article"]
    assert article["sponsor"] == {"@type": "Organization", "name": "Флорист Тест", "url": "https://florist.example/"}
    assert article["author"].get("name") != "Флорист Тест" and len(article["image"]) == 4

    home = client.get("/").content.decode()
    assert "Спонсор гайда — Флорист Тест" in home and "Памятка от" not in home
    assert "Новый гайд · Спонсор гайда — Флорист Тест" in home  # баннер нового гайда тоже с меткой

    from pipeline.telegram import build_guide_post

    assert "Спонсор гайда — Флорист Тест" in build_guide_post(guide)

    # картинки подобраны вручную — ночной подбор стоковых фото их не трогает
    with mock.patch("news.stock.enabled", return_value=True), mock.patch("news.stock.setup_summary", return_value=""), \
            mock.patch("news.stock.find_photo") as finder:
        call_command("guide_photos", "--slug", "sponsor-test", stdout=StringIO())
    assert not finder.called


def ld_types(html: str) -> dict:
    import json
    import re

    found = {}
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S):
        data = json.loads(block)
        found[data["@type"]] = data
    return found


def test_guide_seo_markup(content_dir, client):
    (content_dir / "test-guide.md").write_text(guide_text())
    run("--no-images")
    review_and_publish()
    html = client.get("/guides/test-guide/").content.decode()
    ld = ld_types(html)
    assert ld["FAQPage"]["mainEntity"][0]["name"] == "Вопрос?"
    assert ld["FAQPage"]["mainEntity"][0]["acceptedAnswer"]["text"] == "Ответ."
    crumbs = [i["name"] for i in ld["BreadcrumbList"]["itemListElement"]]
    assert crumbs == ["Главная", "Гайды", "Тестовый гайд"]
    assert ld["Article"]["articleSection"] == "Документы и статус" and len(ld["Article"]["image"]) == 3
    assert 'content="index, follow, max-image-preview:large' in html
    assert 'property="og:image" content="' in html and "guides/test-guide-1.jpg" in html
    assert 'property="article:section" content="Документы и статус"' in html

    listing = ld_types(client.get("/guides/").content.decode())
    assert listing["CollectionPage"]["mainEntity"]["itemListElement"][0]["url"].endswith("/guides/test-guide/")


def test_sitemap_lists_guide_images_and_404_is_noindex(content_dir, client):
    (content_dir / "test-guide.md").write_text(guide_text())
    run("--no-images")
    review_and_publish()
    from django.core.cache import cache

    cache.clear()  # sitemap кэшируется на 10 минут
    sitemap = client.get("/sitemap.xml").content.decode()
    assert "xmlns:image" in sitemap and "/static/guides/test-guide-3.jpg</image:loc>" in sitemap
    assert "/p/about/" not in sitemap  # 301 в sitemap не нужен
    assert 'content="noindex, follow"' in client.get("/net-takoj-stranicy/").content.decode()
    assert 'content="index, follow' in client.get("/").content.decode()
    assert ld_types(client.get("/").content.decode()).get("WebSite")


MEMO_BODY = (
    "Вступление памятки про первый визит.\n\n"
    ">> Can I schedule an exam?\n\n"
    "## Первый раздел\n\n" + "Обычный абзац про снимки и выписки. " * 25 + "\n\n"
    "## Второй раздел\n\n" + "Ещё абзац про документы клиники. " * 25
)


def memo_text(slug="memo-test", extra_header="", body=MEMO_BODY):
    return (f"---\nslug: {slug}\ntitle: Памятка клиники\nteaser: Коротко\nsection: health\norder: 5\n"
            "topics: health\nauthor: Клиника Тест | https://clinic.example/\n"
            "author_about: стоматологическая клиника\n"
            "author_contact: https://clinic.example/contact/?utm_source=tutflorida\n"
            "author_details: Телефон (954) 000-0000\nhome: yes\n"
            "source: FDA | https://www.fda.gov/x | Страница\n"
            f"{extra_header}---\n{body}\n")


def test_partner_memo_short_format_and_strict_rules(content_dir):
    (content_dir / "memo-test.md").write_text(memo_text())
    assert importer.validate(importer.parse_file(content_dir / "memo-test.md")) == []
    # без author те же поля — ошибка, а короткий текст — не гайд
    (content_dir / "memo-bad.md").write_text(memo_text("memo-bad").replace(
        "author: Клиника Тест | https://clinic.example/\n", ""))
    errors = importer.validate(importer.parse_file(content_dir / "memo-bad.md"))
    assert any("author_about" in e for e in errors) and any("объём" in e for e in errors)
    # also_in должен указывать на существующий раздел существующего гайда
    (content_dir / "test-guide.md").write_text(guide_text())
    (content_dir / "memo-x.md").write_text(memo_text("memo-x", "also_in: test-guide | Нет такого\n"))
    assert any("нет раздела" in e for e in importer.validate(importer.parse_file(content_dir / "memo-x.md")))


def test_partner_memo_byline_home_card_and_link_from_guide(content_dir, client):
    (content_dir / "test-guide.md").write_text(guide_text())
    (content_dir / "memo-test.md").write_text(memo_text(extra_header="also_in: test-guide | Раздел 2\n"))
    run("--no-images")
    review_and_publish("test-guide")
    memo = Guide.objects.get(slug="memo-test")
    assert memo.status == Guide.Status.DRAFT and memo.is_partner and memo.cover == ""
    assert "Памятка от Клиника Тест" not in client.get("/").content.decode()  # черновик не на главной
    memo = review_and_publish("memo-test")

    page = client.get(memo.get_absolute_url()).content.decode()
    assert 'подготовила команда <a href="https://clinic.example/"' in page
    assert 'href="https://clinic.example/contact/?utm_source=tutflorida"' in page
    assert '<blockquote lang="en"><p>Can I schedule an exam?</p></blockquote>' in page
    assert "Редакция" not in page.split("story__byline", 1)[1][:200]
    assert '"author": {"@type": "Organization", "name": "Клиника Тест"' in page

    home = client.get("/").content.decode()
    assert 'class="memo-card"' in home and memo.get_absolute_url() in home

    guide_page = client.get("/guides/test-guide/").content.decode()
    section = guide_page.split('id="razdel-2"', 1)[1].split('id="razdel-3"', 1)[0]
    assert "guide__memo" in section and memo.get_absolute_url() in section
