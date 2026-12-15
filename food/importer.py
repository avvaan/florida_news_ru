"""Импорт ресторанов из CSV (команда import_restaurants). Колонки — COLUMNS (другие названия — COLUMN_ALIASES).

Как у «Живой музыки»: повторный запуск не плодит дубли (поиск по slug, сайту, Instagram в том же городе, затем по
названию в городе), пустая ячейка не стирает заполненное, новые записи — черновики, статус найденных не меняется.
Поводы — через «;» или «,»: коды (svidanie) или подписи («Свидание»), английские слова тоже понимаем.
"""

from __future__ import annotations

import csv
import io
import re

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction

from core.text import make_slug
from livemusic.importer import BOOL_FALSE, BOOL_TRUE, Report, RowError, _city, _date, _float, normalize_url

from .models import OCCASIONS, Cuisine, Price, Restaurant

TEXT = ["name", "address", "description", "hours_text", "phone", "editor_note"]
URLS = ["website", "instagram", "facebook", "source_url"]
COLUMNS = ["name", "slug", "cuisine", "price", "city", "address", "lat", "lng", "occasions", "description", "hours_text",
           "speaks_ru_uk", "phone", "website", "instagram", "facebook", "source_url", "last_verified_at", "editor_note"]
COLUMN_ALIASES = {"occasion": "occasions", "good_for": "occasions", "price_level": "price", "hours": "hours_text",
                  "russian": "speaks_ru_uk", "ru_uk": "speaks_ru_uk", "note": "editor_note", "notes": "editor_note"}
OCCASION_ALIASES = {
    "snack": "perekusit", "quick bite": "perekusit", "перекусить": "perekusit", "просто перекусить": "perekusit",
    "breakfast": "zavtrak", "brunch": "zavtrak", "завтрак": "zavtrak", "бранч": "zavtrak",
    "business": "delovaya-vstrecha", "business meeting": "delovaya-vstrecha", "деловая встреча": "delovaya-vstrecha",
    "date": "svidanie", "romantic": "svidanie", "свидание": "svidanie",
    "kids": "s-detmi", "family": "s-detmi", "с детьми": "s-detmi",
    "group": "kompaniya", "friends": "kompaniya", "большой компанией": "kompaniya", "компания": "kompaniya",
    "party": "prazdnik", "celebration": "prazdnik", "banquet": "prazdnik", "праздник": "prazdnik", "банкет": "prazdnik",
}
CUISINE_ALIASES = {"eastern european": "vostochnaya-evropa", "ukrainian": "vostochnaya-evropa",
                   "russian": "vostochnaya-evropa", "georgian": "kavkazskaya", "american": "amerikanskaya",
                   "italian": "italyanskaya", "latin": "latinskaya", "cuban": "latinskaya", "mexican": "latinskaya",
                   "asian": "aziatskaya", "japanese": "aziatskaya", "sushi": "aziatskaya", "seafood": "moreprodukty",
                   "steakhouse": "steyki", "steak": "steyki", "cafe": "kofe", "coffee": "kofe", "bakery": "kofe",
                   "other": "drugaya"}
PRICE_ALIASES = {"$": "1", "$$": "2", "$$$": "3", "$$$$": "4"}


def _occasions(value: str) -> set[str]:
    labels = {str(label).lower(): code for code, _f, label in OCCASIONS}
    codes = set()
    for part in re.split(r"[;,/]+", value):
        key = part.strip().lower()
        if not key:
            continue
        code = key if key in {c for c, _f, _l in OCCASIONS} else OCCASION_ALIASES.get(key) or labels.get(key)
        if not code:
            raise RowError(f"occasions: непонятный повод «{part.strip()}»")
        codes.add(code)
    return codes


def _cuisine(value: str) -> str:
    key = value.strip().lower()
    if key in Cuisine.values:
        return key
    if key in CUISINE_ALIASES:
        return CUISINE_ALIASES[key]
    for code, label in Cuisine.choices:
        if key == str(label).lower():
            return code
    raise RowError(f"cuisine: непонятная кухня «{value}»")


def parse_row(row: dict) -> dict:
    if None in row:
        raise RowError("в строке больше ячеек, чем колонок в заголовке — проверьте кавычки")
    row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
    values: dict = {name: row[name] for name in TEXT if row.get(name)}
    for name in URLS:
        if url := row.get(name):
            try:
                URLValidator()(url)
            except ValidationError as exc:
                raise RowError(f"{name}: неверная ссылка «{url}»") from exc
            values[name] = url
    if row.get("slug"):
        values["slug"] = make_slug(row["slug"], 120)
    if row.get("cuisine"):
        values["cuisine"] = _cuisine(row["cuisine"])
    if price := row.get("price"):
        price = PRICE_ALIASES.get(price, price)
        if price not in Price.values:
            raise RowError(f"price: «{row['price']}» — нужно $, $$, $$$ или $$$$")
        values["price"] = price
    if row.get("city"):
        values["city"] = _city(row["city"])
    for column in ("lat", "lng"):
        if row.get(column):
            values[column] = _float(row[column], column)
    if row.get("occasions"):
        codes = _occasions(row["occasions"])
        for code, field, _label in OCCASIONS:
            values[field] = code in codes
    if flag := row.get("speaks_ru_uk", "").lower():
        if flag not in BOOL_TRUE | BOOL_FALSE:
            raise RowError(f"speaks_ru_uk: «{row['speaks_ru_uk']}» — нужно да/нет")
        values["speaks_ru_uk"] = flag in BOOL_TRUE
    if row.get("last_verified_at"):
        values["last_verified_at"] = _date(row["last_verified_at"])
    return values


def find_existing(values: dict) -> Restaurant | None:
    if slug := values.get("slug"):
        if item := Restaurant.objects.filter(slug=slug).first():
            return item
    city = values.get("city")
    for name in ("website", "instagram"):
        if url := values.get(name):
            target = normalize_url(url)
            for item in Restaurant.objects.exclude(**{name: ""}):
                same_place = city is None or item.city_id is None or item.city_id == city.pk  # сеть — филиалы отдельно
                if normalize_url(getattr(item, name)) == target and same_place:
                    return item
    if (name := values.get("name")) and not any(values.get(k) for k in ("slug", "website", "instagram")):
        return Restaurant.objects.filter(name__iexact=name, city=city).first()
    return None


def import_rows(rows, *, dry_run: bool = False) -> Report:
    report = Report()
    with transaction.atomic():
        for line, row in enumerate(rows, start=2):
            if not any(str(v or "").strip() for v in row.values()):
                continue
            try:
                values = parse_row(row)
                item = find_existing(values)
                if item is None:
                    if not values.get("name"):
                        raise RowError("для новой записи нужно name")
                    item = Restaurant(origin=Restaurant.Origin.IMPORT, status=Restaurant.Status.DRAFT, **values)
                    item.save()
                    report.created.append(item)
                    continue
                for name in URLS:
                    if name in values and normalize_url(values[name]) == normalize_url(getattr(item, name)):
                        values.pop(name)
                changed = {k: v for k, v in values.items() if getattr(item, k) != v}
                if not changed:
                    report.unchanged.append(item)
                    continue
                for k, v in changed.items():
                    setattr(item, k, v)
                try:
                    item.clean()
                except ValidationError as exc:
                    raise RowError("; ".join(m for msgs in exc.message_dict.values() for m in msgs)) from exc
                item.save()
                report.updated.append(item)
            except RowError as exc:
                report.errors.append((line, f"{(row.get('name') or '').strip() or '—'}: {exc}"))
        if dry_run:
            transaction.set_rollback(True)
    return report


def import_csv(source, *, dry_run: bool = False) -> Report:
    if hasattr(source, "read"):
        text = source.read()
    else:
        with open(source, encoding="utf-8-sig", newline="") as fh:
            text = fh.read()
    text = text.lstrip("﻿")
    header = text.split("\n", 1)[0]
    delimiter = ";" if header.count(";") > header.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    reader.fieldnames = [COLUMN_ALIASES.get((n or "").strip().lower(), (n or "").strip()) for n in reader.fieldnames or []]
    unknown = set(reader.fieldnames or []) - set(COLUMNS)
    if unknown:
        raise ValueError(f"Неизвестные колонки: {', '.join(sorted(unknown))}. Допустимые: {', '.join(COLUMNS)}")
    return import_rows(reader, dry_run=dry_run)
