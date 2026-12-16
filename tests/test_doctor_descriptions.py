"""Развёрнутые описания врачей: абзацы на странице карточки, короткая выдержка в списке, индексация от 80 слов."""
import json
from pathlib import Path

import pytest

from directory.models import INDEX_MIN_WORDS, Category, Listing
from news.templatetags.news_extras import paragraphs

DATA_DIR = Path(__file__).resolve().parent.parent / "directory" / "data"
DATA_FILES = sorted(DATA_DIR.glob("businesses_2026_12_vrachi_opisaniya*.json"))


def test_paragraphs_filter():
    assert paragraphs("Первый.\n\nВторой.\r\n\r\nТретий.\n") == ["Первый.", "Второй.", "Третий."]
    assert paragraphs("") == []
    assert paragraphs(None) == []


def long_description():
    lede = "Терапевт в Майами, говорит по-русски. " + " ".join(["лид"] * 40)
    rest = " ".join(["подробно"] * 60)
    return f"{lede}\n\n{rest}"


@pytest.mark.django_db
def test_doctor_card_shows_paragraphs_and_opens_for_search(client):
    # своя категория: в «vrachi» после миграций сотни записей, и тестовая не попадёт на первую страницу
    cat = Category.objects.create(slug="test-vrachi", name="Тестовые врачи", kind="business")
    doc = Listing.objects.create(category=cat, name="Test Doctor, MD", description=long_description())
    assert doc.is_indexable
    html = client.get(doc.get_absolute_url()).content.decode()
    assert '<p class="story__lede">Терапевт в Майами' in html
    assert "biz-page__about" in html and "подробно" in html
    assert 'content="noindex' not in html

    listing_page = client.get(cat.get_absolute_url()).content.decode()
    assert "Терапевт в Майами" in listing_page
    assert "подробно" not in listing_page  # в списке только выдержка из первого абзаца


@pytest.mark.parametrize("path", DATA_FILES, ids=lambda p: p.name)
def test_description_file_is_complete(path):
    rows = json.loads(path.read_text(encoding="utf-8"))
    assert rows
    for row in rows:
        assert row["match"] and row["description"], row
        words = len(row["description"].split())
        assert INDEX_MIN_WORDS <= words <= 220, (row["match"], words)
        parts = paragraphs(row["description"])
        assert 2 <= len(parts) <= 4, row["match"]
        assert len(parts[0].split()) <= 45, row["match"]  # первый абзац — короткий, он же выдержка в списке
