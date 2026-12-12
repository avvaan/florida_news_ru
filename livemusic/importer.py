"""Импорт заведений с живой музыкой из CSV. Колонки — см. COLUMNS (и их другие названия в COLUMN_ALIASES),
несколько значений — через «;» или «,».

Повторный запуск того же файла ничего не дублирует: запись ищется по slug, затем по сайту, затем по Instagram
(без протокола, www и слеша в конце; филиал сети в другом городе — отдельная запись), а если их нет — по
названию в том же городе. Пустая ячейка не стирает уже
заполненное поле. Новые записи всегда черновики: публикует только редактор (колонки status нет). У найденных
записей статус не меняется. Никакого скачивания с сайтов и из соцсетей: только то, что в файле.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction

from core.text import make_slug

from .models import DAY_CODES, DAYS, City, Genre, Kind, Venue

TEXT = ["name", "address", "schedule_text", "cover_text", "description", "phone", "editor_note"]
URLS = ["website", "instagram", "facebook", "source_url"]
COLUMNS = ["name", "slug", "kind", "genre", "city", "address", "lat", "lng", "days", "starts_at", "schedule_text",
           "cover_text", "ru_uk_music", "description", "phone", "website", "instagram", "facebook", "source_url",
           "last_verified_at", "editor_note"]

# Другие названия колонок (как в выгрузках ресёрча) → наши.
COLUMN_ALIASES = {"venue_type": "kind", "type": "kind", "genres": "genre", "music_ru_uk": "ru_uk_music",
                  "cover_charge": "cover_text", "cover": "cover_text", "note": "editor_note", "notes": "editor_note",
                  "schedule": "schedule_text", "start_time": "starts_at"}
KIND_ALIASES = {"restaurant": "restoran", "bar": "bar", "pub": "bar", "wine bar": "bar", "cocktail bar": "bar",
                "cafe": "kafe", "café": "kafe", "coffee shop": "kafe", "brewery": "pivovarnya", "taproom": "pivovarnya",
                "lounge": "lounge", "food park": "drugoe", "food hall": "drugoe", "other": "drugoe"}
GENRE_ALIASES = {"jazz": "dzhaz", "blues": "blyuz", "rock": "rok", "covers": "kavery", "pop": "kavery",
                 "latin": "latino", "acoustic": "akustika", "country": "kantri", "piano": "fortepiano", "folk": "folk",
                 "world": "folk", "mixed": "raznoe", "other": "drugoe"}

DAY_ALIASES = {
    **{code: code for code in DAY_CODES},
    "пн": "mon", "вт": "tue", "ср": "wed", "чт": "thu", "пт": "fri", "сб": "sat", "вс": "sun",
    "понедельник": "mon", "вторник": "tue", "среда": "wed", "четверг": "thu", "пятница": "fri", "суббота": "sat",
    "воскресенье": "sun", "monday": "mon", "tuesday": "tue", "wednesday": "wed", "thursday": "thu", "friday": "fri",
    "saturday": "sat", "sunday": "sun",
}
BOOL_TRUE = {"1", "true", "yes", "да"}
BOOL_FALSE = {"0", "false", "no", "нет"}


class RowError(Exception):
    pass


@dataclass
class Report:
    created: list = field(default_factory=list)
    updated: list = field(default_factory=list)
    unchanged: list = field(default_factory=list)
    errors: list = field(default_factory=list)  # (номер строки, текст)

    def summary(self) -> str:
        return (f"создано: {len(self.created)}, обновлено: {len(self.updated)}, без изменений: {len(self.unchanged)}, "
                f"ошибок: {len(self.errors)}")


def normalize_url(url: str) -> str:
    value = url.strip().lower().split("://", 1)[-1].removeprefix("www.").split("#", 1)[0].split("?", 1)[0]
    return value.rstrip("/")


def _choice(value: str, choices, what: str, aliases: dict | None = None) -> str:
    key = value.strip().lower()
    if aliases and key in aliases:
        return aliases[key]
    for code, label in choices:
        if key in (code, str(label).lower()):
            return code
    raise RowError(f"{what}: непонятное значение «{value}» (можно: {', '.join(code for code, _l in choices)})")


def _genre(value: str) -> str:
    """Один жанр — он; несколько разных («rock,piano») — «разные жанры»: в карточке один основной жанр."""
    codes = []
    for part in re.split(r"[;,/]+", value):
        if part.strip():
            code = _choice(part, Genre.choices, "genre", GENRE_ALIASES)
            if code not in codes:
                codes.append(code)
    if not codes:
        return ""
    return codes[0] if len(codes) == 1 else Genre.MIXED


def _city(value: str) -> City:
    key = value.strip().lower()
    for city in City.objects.all():
        if key in (city.slug, city.name.lower(), city.name_en.lower()):
            return city
    raise RowError(f"city: город «{value}» не найден — добавьте его в админке (Живая музыка → Города)")


def parse_days(value: str) -> set[str]:
    """«пт;сб», «fri, sat», «чт-сб», «пт–пн» (через выходные), «каждый день» → коды дней."""
    text = value.strip().lower()
    if text in ("каждый день", "ежедневно", "daily", "every day"):
        return set(DAY_CODES)
    codes: set[str] = set()
    for part in re.split(r"[;,/]+", text):
        part = part.strip()
        if not part:
            continue
        ends = [p.strip() for p in re.split(r"\s*[-–—]\s*", part)]
        if any(end not in DAY_ALIASES for end in ends) or len(ends) > 2:
            raise RowError(f"days: непонятный день «{part}» (пн…вс или mon…sun, диапазон — «чт-сб»)")
        if len(ends) == 1:
            codes.add(DAY_ALIASES[ends[0]])
            continue
        start, stop = DAY_CODES.index(DAY_ALIASES[ends[0]]), DAY_CODES.index(DAY_ALIASES[ends[1]])
        n = start
        while True:
            codes.add(DAY_CODES[n])
            if n == stop:
                break
            n = (n + 1) % 7
    return codes


def _time(value: str) -> time:
    for fmt in ("%H:%M", "%H.%M", "%I:%M %p", "%I %p", "%I%p"):
        try:
            return datetime.strptime(value.strip().upper(), fmt).time()
        except ValueError:
            continue
    raise RowError(f"starts_at: время «{value}» — нужен формат ЧЧ:ММ (19:30) или 7:30 PM")


def _float(value: str, column: str) -> float:
    try:
        return float(value.replace(",", "."))
    except ValueError as exc:
        raise RowError(f"{column}: не число «{value}»") from exc


def _date(value: str) -> date:
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            continue
    raise RowError(f"last_verified_at: дата «{value}» — нужен формат ГГГГ-ММ-ДД или ДД.ММ.ГГГГ")


def parse_row(row: dict) -> dict:
    """Строка CSV → значения полей модели. Пустые ячейки в результат не попадают."""
    if None in row:  # в строке больше ячеек, чем колонок (лишняя запятая без кавычек)
        raise RowError("в строке больше ячеек, чем колонок в заголовке — проверьте кавычки")
    row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
    values: dict = {}
    for name in TEXT:
        if row.get(name):
            values[name] = row[name]
    for name in URLS:
        if url := row.get(name):
            try:
                URLValidator()(url)
            except ValidationError as exc:
                raise RowError(f"{name}: неверная ссылка «{url}»") from exc
            values[name] = url
    if row.get("slug"):
        values["slug"] = make_slug(row["slug"], 120)
    if row.get("kind"):
        values["kind"] = _choice(row["kind"], Kind.choices, "kind", KIND_ALIASES)
    if row.get("genre"):
        values["genre"] = _genre(row["genre"])
    if row.get("city"):
        values["city"] = _city(row["city"])
    for column in ("lat", "lng"):
        if row.get(column):
            values[column] = _float(row[column], column)
    if row.get("days"):
        codes = parse_days(row["days"])
        for code, name, _short, _label in DAYS:
            values[name] = code in codes
    if row.get("starts_at"):
        values["starts_at"] = _time(row["starts_at"])
    if flag := row.get("ru_uk_music", "").lower():
        if flag not in BOOL_TRUE | BOOL_FALSE:
            raise RowError(f"ru_uk_music: «{row['ru_uk_music']}» — нужно да/нет")
        values["ru_uk_music"] = flag in BOOL_TRUE
    if row.get("last_verified_at"):
        values["last_verified_at"] = _date(row["last_verified_at"])
    return values


def find_existing(values: dict) -> Venue | None:
    if slug := values.get("slug"):
        if venue := Venue.objects.filter(slug=slug).first():
            return venue
    city = values.get("city")
    for name in ("website", "instagram"):
        if url := values.get(name):
            target = normalize_url(url)
            for venue in Venue.objects.exclude(**{name: ""}):
                # У сети общий сайт и Instagram: филиал в другом городе — отдельное заведение.
                same_place = city is None or venue.city_id is None or venue.city_id == city.pk
                if normalize_url(getattr(venue, name)) == target and same_place:
                    return venue
    if (name := values.get("name")) and not any(values.get(k) for k in ("slug", "website", "instagram")):
        return Venue.objects.filter(name__iexact=name, city=values.get("city")).first()
    return None


def import_rows(rows, *, dry_run: bool = False) -> Report:
    report = Report()
    with transaction.atomic():
        for line, row in enumerate(rows, start=2):  # строка 1 — заголовки
            if not any(str(v or "").strip() for v in row.values()):
                continue
            try:
                values = parse_row(row)
                venue = find_existing(values)
                if venue is None:
                    if not values.get("name") or not values.get("kind"):
                        raise RowError("для новой записи нужны name и kind")
                    venue = Venue(origin=Venue.Origin.IMPORT, status=Venue.Status.DRAFT, **values)
                    venue.save()
                    report.created.append(venue)
                    continue
                for name in URLS:  # та же ссылка в другом написании (http/www/слеш) — не трогаем
                    if name in values and normalize_url(values[name]) == normalize_url(getattr(venue, name)):
                        values.pop(name)
                changed = {name: value for name, value in values.items() if getattr(venue, name) != value}
                if not changed:
                    report.unchanged.append(venue)
                    continue
                for name, value in changed.items():
                    setattr(venue, name, value)
                try:
                    venue.clean()
                except ValidationError as exc:
                    raise RowError("; ".join(m for msgs in exc.message_dict.values() for m in msgs)) from exc
                venue.save()
                report.updated.append(venue)
            except RowError as exc:
                report.errors.append((line, f"{(row.get('name') or '').strip() or '—'}: {exc}"))
        if dry_run:
            transaction.set_rollback(True)
    return report


def import_csv(source, *, dry_run: bool = False) -> Report:
    """source — путь к файлу или открытый текстовый файл. Разделитель «,» или «;» определяется сам."""
    if hasattr(source, "read"):
        text = source.read()
    else:
        with open(source, encoding="utf-8-sig", newline="") as fh:
            text = fh.read()
    text = text.lstrip("﻿")
    header = text.split("\n", 1)[0]
    delimiter = ";" if header.count(";") > header.count(",") else ","  # Excel в русской локали сохраняет с «;»
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    reader.fieldnames = [COLUMN_ALIASES.get((name or "").strip().lower(), (name or "").strip())
                         for name in reader.fieldnames or []]
    unknown = set(reader.fieldnames or []) - set(COLUMNS)
    if unknown:
        raise ValueError(f"Неизвестные колонки: {', '.join(sorted(unknown))}. Допустимые: {', '.join(COLUMNS)}")
    return import_rows(reader, dry_run=dry_run)
