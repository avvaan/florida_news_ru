"""Гайды из файлов guides/content/<slug>.md → база.

Файл: шапка между строками «---» и текст гайда в разметке guides/markup.py.

    ---
    slug: florida-id
    title: Florida ID для тех, кто не водит
    teaser: Анонс до 300 знаков
    section: docs
    order: 2
    topics: laws
    source: FLHSMV | https://www.flhsmv.gov/... | Название страницы
    source: …
    ---
    Текст…

Памятка компании-партнёра (короче обычного гайда, подпись компании вместо редакции):

    author: MD Dental | https://md.dental/
    author_about: стоматологическая клиника в Форт-Лодердейле
    author_contact: https://md.dental/contact/
    author_details: Форт-Лодердейл · (954) 998-3527
    home: yes                                  — карточка на главной
    also_in: kak-najti-vracha | Педиатр, стоматолог и окулист   — ссылка из раздела другого гайда

Гайд со спонсором (текст редакции, компания — спонсор; свои фото с подписями):

    sponsor: Lucky Lady Bloom | https://luckyladybloom.com/
    sponsor_about: флорист из Орландо
    sponsor_contact: https://luckyladybloom.com/bouquets/
    sponsor_details: Орландо · (407) 000-0000
    cover_credit: Фото: Lucky Lady Bloom       — подпись под обложкой; картинки подобраны вручную

Импорт (import_guides) создаёт или обновляет гайд, только если файл изменился с прошлого импорта
(хеш в content_hash), поэтому правки в админке не затираются при каждом деплое.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings

from . import markup
from .models import Guide

CONTENT_DIR = Path(__file__).resolve().parent / "content"
SECTIONS = dict(Guide.Section.choices)
TOPICS = {"weather", "safety", "laws", "housing", "roads", "money", "education", "health", "events", "incidents"}
MIN_CHARS, MAX_CHARS = 20_000, 30_000
INLINE_IMAGES = (2, 3)
PARTNER_MIN_CHARS, PARTNER_MIN_SECTIONS = 1_500, 2
SPONSOR_MIN_CHARS, SPONSOR_MIN_SECTIONS, SPONSOR_MAX_IMAGES = 8_000, 4, 8


@dataclass
class GuideFile:
    path: Path
    slug: str = ""
    title: str = ""
    teaser: str = ""
    section: str = ""
    order: int = 0
    topics: list[str] = field(default_factory=list)
    sources: list[tuple[str, str, str]] = field(default_factory=list)
    status: str = "published"
    author_name: str = ""
    author_url: str = ""
    author_about: str = ""
    author_contact_url: str = ""
    author_details: str = ""
    sponsored: bool = False
    cover_credit: str = ""
    on_home: bool = False
    also_in: str = ""
    body: str = ""
    raw: str = ""

    @property
    def is_partner(self) -> bool:
        """Памятка, которую написала компания."""
        return bool(self.author_name) and not self.sponsored

    @property
    def is_sponsored(self) -> bool:
        """Гайд редакции, у которого есть спонсор."""
        return bool(self.author_name) and self.sponsored

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.raw.encode()).hexdigest()

    @property
    def cover(self) -> str:
        cover = f"guides/{self.slug}-1"
        if self.is_partner and not (Path(settings.BASE_DIR) / "static" / f"{cover}.webp").exists():
            return ""  # памятке партнёра обложка не обязательна
        return cover


def parse_file(path: Path) -> GuideFile:
    raw = path.read_text(encoding="utf-8")
    guide = GuideFile(path=path, raw=raw)
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", raw.replace("\r\n", "\n"), re.S)
    if not match:
        raise ValueError(f"{path.name}: нет шапки между строками ---")
    header, guide.body = match.group(1), match.group(2).strip()
    for line in header.split("\n"):
        if not line.strip():
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key == "source":
            parts = [p.strip() for p in value.split("|")]
            guide.sources.append((parts[0], parts[1] if len(parts) > 1 else "", parts[2] if len(parts) > 2 else ""))
        elif key == "topics":
            guide.topics = [t.strip() for t in value.split(",") if t.strip()]
        elif key == "order":
            guide.order = int(value or 0)
        elif key in {"author", "sponsor"}:
            if guide.author_name:
                raise ValueError(f"{path.name}: в шапке либо author (памятка компании), либо sponsor — не оба")
            name, _, url = value.partition("|")
            guide.author_name, guide.author_url = name.strip(), url.strip()
            guide.sponsored = key == "sponsor"
        elif key in {"author_about", "sponsor_about"}:
            guide.author_about = value
        elif key in {"author_contact", "sponsor_contact"}:
            guide.author_contact_url = value
        elif key in {"author_details", "sponsor_details"}:
            guide.author_details = value
        elif key == "home":
            guide.on_home = value.lower() in {"yes", "true", "1", "да"}
        elif key in {"slug", "title", "teaser", "section", "status", "also_in", "cover_credit"}:
            setattr(guide, key, value)
        else:
            raise ValueError(f"{path.name}: неизвестное поле шапки «{key}»")
    return guide


def validate(guide: GuideFile, check_images: bool = True) -> list[str]:
    """Список проблем; пустой — файл годится к публикации."""
    errors = []
    if guide.slug != guide.path.stem:
        errors.append(f"slug «{guide.slug}» не совпадает с именем файла")
    if not re.fullmatch(r"[a-z0-9-]{3,110}", guide.slug or ""):
        errors.append("slug: только латиница, цифры и дефис")
    if not guide.title or len(guide.title) > 160:
        errors.append("title: обязателен, до 160 знаков")
    if not guide.teaser or len(guide.teaser) > 300:
        errors.append(f"teaser: обязателен, до 300 знаков (сейчас {len(guide.teaser)})")
    if guide.section not in SECTIONS:
        errors.append(f"section: одно из {', '.join(SECTIONS)}")
    if unknown := set(guide.topics) - TOPICS:
        errors.append(f"topics: неизвестные {', '.join(sorted(unknown))}")
    if not guide.topics:
        errors.append("topics: хотя бы одна тема")
    partner, sponsored = guide.is_partner, guide.is_sponsored
    if len(guide.sources) < (1 if partner else 3):
        errors.append("source: нужно минимум 3 официальных источника" if not partner else "source: хотя бы один")
    for name, url, _title in guide.sources:
        if not name or not url.startswith("https://"):
            errors.append(f"source «{name}»: нужно «Название | https://… | заголовок страницы»")
    if guide.status not in {"published", "draft"}:
        errors.append("status: published или draft")
    who = "sponsor" if sponsored else "author"
    for label, url in ((who, guide.author_url), (f"{who}_contact", guide.author_contact_url)):
        if url and not url.startswith("https://"):
            errors.append(f"{label}: ссылка должна начинаться с https://")
    if (partner or sponsored) and not guide.author_url:
        errors.append(f"{who}: нужно «Название | https://сайт»")
    if (guide.author_contact_url or guide.author_details or guide.author_about or guide.on_home) and not (
            partner or sponsored):
        errors.append("author_about, author_contact, author_details и home — только для памятки партнёра (нужен author)"
                      " или гайда со спонсором (нужен sponsor)")
    if len(guide.cover_credit) > 200:
        errors.append("cover_credit: до 200 знаков")
    if guide.also_in:
        target, _, heading = guide.also_in.partition("|")
        if not target.strip() or not heading.strip():
            errors.append("also_in: нужно «slug гайда | заголовок раздела»")
        elif not (CONTENT_DIR / f"{target.strip()}.md").exists():
            errors.append(f"also_in: нет гайда {target.strip()}.md")
        elif f"\n## {heading.strip()}\n" not in (CONTENT_DIR / f"{target.strip()}.md").read_text(encoding="utf-8"):
            errors.append(f"also_in: в {target.strip()}.md нет раздела «## {heading.strip()}»")

    length = markup.plain_length(guide.body)
    min_chars = PARTNER_MIN_CHARS if partner else SPONSOR_MIN_CHARS if sponsored else MIN_CHARS
    if not min_chars <= length <= MAX_CHARS:
        errors.append(f"объём {length} знаков, нужно {min_chars}–{MAX_CHARS}")
    blocks = markup.parse(guide.body)
    min_sections = PARTNER_MIN_SECTIONS if partner else SPONSOR_MIN_SECTIONS if sponsored else 6
    if sum(b.kind == "h2" for b in blocks) < min_sections:
        errors.append(f"нужно минимум {min_sections} разделов «## »")
    if re.search(r"^# ", guide.body, re.M):
        errors.append("заголовок «# » не нужен — заголовок гайда берётся из title")
    images = [b.number for b in blocks if b.kind == "img"]
    if partner and not guide.cover:
        check_images = False
        if images:
            errors.append("иллюстрации в тексте памятки — только вместе с обложкой static/guides/<slug>-1")
    elif partner and sorted(images) not in ([], list(INLINE_IMAGES)):
        errors.append(f"иллюстрации: либо без них, либо [[img:2|…]] и [[img:3|…]], сейчас {images}")
    elif sponsored and not (2 <= len(images) <= SPONSOR_MAX_IMAGES - 1
                            and sorted(images) == list(range(2, 2 + len(images)))):
        errors.append(f"иллюстрации гайда со спонсором: подряд от [[img:2|…]] до [[img:{SPONSOR_MAX_IMAGES}|…]], "
                      f"минимум две, сейчас {images}")
    elif not (partner or sponsored) and sorted(images) != list(INLINE_IMAGES):
        errors.append(f"иллюстрации: нужно ровно по одной [[img:2|…]] и [[img:3|…]], сейчас {images}")
    if any(b.kind == "img" and not b.caption for b in blocks):
        errors.append("у иллюстрации нужна подпись: [[img:2|Подпись]]")
    if re.search(r"<[a-zA-Z/][^>]*>", guide.body):
        errors.append("HTML-теги в тексте не допускаются")
    if check_images:
        static = Path(settings.BASE_DIR) / "static"
        for n in (1, *sorted(images)) if partner or sponsored else (1, *INLINE_IMAGES):
            base = static / "guides" / f"{guide.slug}-{n}"
            for suffix in (".webp", "-640.webp", ".jpg"):
                if not Path(f"{base}{suffix}").exists():
                    errors.append(f"нет картинки static/guides/{guide.slug}-{n}{suffix}")
    return errors


def content_files(slugs: list[str] | None = None) -> list[Path]:
    files = sorted(p for p in CONTENT_DIR.glob("*.md") if p.name != "README.md")
    if slugs:
        files = [p for p in files if p.stem in slugs]
    return files
