"""Типографика при выводе: неразрывный пробел (U+00A0) там, где перенос строки недопустим.

Правила русской (и украинской) типографики: предлог, союз или частица не остаются в конце строки,
число не отрывается от единицы («10 км», «5 %», «$ 100», «15 января»), инициалы — от фамилии,
тире не начинает строку.

Тексты в базе не меняются: фильтр {{ text|nbsp_ru }} ставится в шаблонах только на видимый текст
(заголовки, анонсы, абзацы, «Что это значит для вас»). В <title>, meta, alt/title и JSON-LD фильтра нет —
там обычные пробелы.

Готовый HTML (гайды: **жирный**, [ссылки]) тоже можно: меняются только пробелы в тексте между тегами;
теги, атрибуты, ссылки и содержимое <code>/<pre>/<script>/<style> не трогаются. Функция только заменяет
обычные пробелы на неразрывные и ничего не добавляет — экранирование и разметка остаются какими были.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.utils import translation

NBSP = "\u00a0"

# --- слова, после которых перенос строки недопустим: «в\u00a0Майами», «и\u00a0в\u00a0Тампе» ---------------------
RU_SHORT_WORDS = (
    # предлоги
    "в", "во", "без", "до", "для", "за", "из", "из-за", "из-под", "к", "ко", "на", "над", "о", "об", "обо",
    "от", "перед", "по", "под", "при", "про", "с", "со", "у", "через", "между",
    # союзы
    "а", "и", "но", "или", "что", "как",
    # отрицания
    "не", "ни",
)
UK_SHORT_WORDS = (
    # прийменники
    "в", "у", "з", "із", "зі", "зо", "о", "об", "на", "над", "до", "по", "під", "при", "про", "для", "без",
    "за", "від", "через", "перед", "між",
    # сполучники
    "а", "і", "й", "та", "але", "чи", "що", "як", "щоб",
    # заперечення
    "не", "ні",
)

# --- частицы, которые не начинают строку: неразрывный пробел ПЕРЕД ними — «он\u00a0же», «если\u00a0бы» -----------
RU_PARTICLES = ("же", "ли", "бы")
UK_PARTICLES = ("же", "ж", "би")

# --- единицы и слова, которые не отрываются от числа перед ними: «10\u00a0км», «15\u00a0января» ----------------
_COMMON_UNITS = (r"%", r"‰", r"°[CFС]?", r"\$", r"€", r"₽", r"₴", r"км/ч", r"км", r"м", r"см", r"мм", r"кг",
                 r"г", r"т", r"л", r"мл", r"га", r"млн", r"млрд", r"трлн", r"цент\w*", r"дюйм\w*", r"фунт\w*",
                 r"фут\w*", r"акр\w*", r"грн")
RU_UNITS = _COMMON_UNITS + (
    r"мил[ьияюе]\w*", r"галлон\w*", r"тыс\w*", r"долл\w*", r"евро", r"руб\w*", r"лет", r"год\w*", r"мес\w*",
    r"недел\w*", r"дн[еяи]\w*", r"день", r"час\w*", r"мин\w*", r"сек\w*", r"челов\w*", r"раз\w*",
    r"январ\w*", r"феврал\w*", r"март\w*", r"апрел\w*", r"ма[йяю]", r"июн\w*", r"июл\w*", r"август\w*",
    r"сентябр\w*", r"октябр\w*", r"ноябр\w*", r"декабр\w*",
)
UK_UNITS = _COMMON_UNITS + (
    r"мил[ьіяю]\w*", r"галон\w*", r"тис\w*", r"дол\w*", r"євро", r"рок\w*", r"рік", r"міс\w*", r"тиж\w*",
    r"дн\w*", r"день", r"доб\w*", r"год\w*", r"хв\w*", r"сек\w*", r"осіб", r"особ\w*", r"люд\w*", r"раз\w*",
    r"січ\w*", r"лют\w*", r"берез\w*", r"квіт\w*", r"трав\w*", r"черв\w*", r"лип\w*", r"серп\w*",
    r"верес\w*", r"жовт\w*", r"листопад\w*", r"груд\w*",
)

# Сокращения перед названием (с большой буквы) или числом:
# «г.\u00a0Майами», «ул.\u00a0Коллинз», «м.\u00a0Маямі», «вул.\u00a0…».
RU_ABBR = ("г", "ул", "им", "св", "стр", "рис", "тел")
UK_ABBR = ("м", "вул", "ім", "св", "стор", "рис", "тел")

_UPPER = "A-ZА-ЯЁІЇЄҐ"
_LOWER = "a-zа-яёіїєґ"
# Слева от короткого слова не буква, не дефис и не апостроф: «кто-то в», «сім'ї» не считаются началом слова.
_WORD_START = r"(?<![\w\-'’ʼ])"


def _alternatives(words) -> str:
    """Длинные варианты первыми: «из-за» раньше «из», «во» раньше «в»."""
    return "|".join(sorted(words, key=len, reverse=True))


@dataclass(frozen=True)
class Rules:
    short_words: re.Pattern
    particles: re.Pattern
    units: re.Pattern
    abbr: re.Pattern


def _escaped(words) -> str:
    return _alternatives(map(re.escape, words))


def _rules(short_words, particles, units, abbr) -> Rules:
    return Rules(
        short_words=re.compile(rf"{_WORD_START}({_escaped(short_words)}) +(?=\S)", re.I),
        particles=re.compile(rf"(?<=\w) +(?=(?:{_escaped(particles)})(?![\w\-]))", re.I),
        units=re.compile(rf"(?<=\d) +(?=(?:{_alternatives(units)})(?!\w))", re.I),
        # «г.» перед названием — город, после числа («2026 г. в …») — год: тогда со следующим словом не склеиваем
        abbr=re.compile(rf"{_WORD_START}((?:{_escaped(abbr)})\.) +(?=(?-i:[{_UPPER}\d]))", re.I),
    )


RULES = {
    "ru": _rules(RU_SHORT_WORDS, RU_PARTICLES, RU_UNITS, RU_ABBR),
    "uk": _rules(UK_SHORT_WORDS, UK_PARTICLES, UK_UNITS, UK_ABBR),
}

# общие для обоих языков
_THOUSANDS = re.compile(r"(?<=\d) (?=\d{3}(?!\d))")                        # «25\u00a0000»
_SIGN_BEFORE_NUMBER = re.compile(r"(?<!\w)([$€£₽₴№§]) +(?=\d)")            # «$\u00a0100», «№\u00a05»
_INITIAL = re.compile(rf"(?<![\w.])([{_UPPER}]\.) +(?=[{_UPPER}])")         # «А.\u00a0С.\u00a0Пушкин»
# Фамилия перед инициалами — только когда за инициалами нет фамилии:
# «Пушкин\u00a0А.\u00a0С.», но не «Мэр\u00a0А.\u00a0С.\u00a0Петров».
_SURNAME_BEFORE_INITIALS = re.compile(rf"(?<=\w\w) +(?=[{_UPPER}]\.\s?[{_UPPER}]\.(?!\s?[{_UPPER}]))")
_ABBR_PAIR = re.compile(rf"(?<![\w.])([{_LOWER}]\.) +(?=[{_LOWER}]\.)")     # «т.\u00a0е.», «т.\u00a0д.»
_DASH = re.compile(r"(?<=\S) +(?=[—–-](?: |$))")                           # «Майами\u00a0— город»

_RU_LETTERS = re.compile(r"[ыэъё]", re.I)
_UK_LETTERS = re.compile(r"[іїєґ]", re.I)

_SENTINEL = "\ue000"  # непробельный знак в конце куска текста перед встроенным тегом: «на <a>сайте</a>»


def language_for(text: str, lang: str | None = None) -> str:
    """Язык правил: заданный явно (|nbsp_ru:"uk") или язык страницы. Для языка страницы текст, написанный
    явно на другом языке, побеждает: на /uk/ без перевода показан русский текст — для него русские правила."""
    if lang:
        code = lang[:2].lower()
        return code if code in RULES else "ru"
    code = (translation.get_language() or "ru")[:2].lower()
    code = code if code in RULES else "ru"
    if code == "uk" and _RU_LETTERS.search(text) and not _UK_LETTERS.search(text):
        return "ru"
    if code == "ru" and _UK_LETTERS.search(text) and not _RU_LETTERS.search(text):
        return "uk"
    return code


def typograf_text(text: str, lang: str | None = None) -> str:
    """Неразрывные пробелы в обычном тексте (без тегов). Меняются только пробелы U+0020."""
    if " " not in text:
        return text
    return _apply(text, RULES[language_for(text, lang)])


def _apply(text: str, rules: Rules) -> str:
    if " " not in text:
        return text
    text = _THOUSANDS.sub(NBSP, text)
    text = _SIGN_BEFORE_NUMBER.sub(rf"\1{NBSP}", text)
    text = rules.units.sub(NBSP, text)
    text = _SURNAME_BEFORE_INITIALS.sub(NBSP, text)
    text = _INITIAL.sub(rf"\1{NBSP}", text)
    text = _ABBR_PAIR.sub(rf"\1{NBSP}", text)
    text = rules.abbr.sub(rf"\1{NBSP}", text)
    text = _DASH.sub(NBSP, text)
    text = rules.short_words.sub(rf"\1{NBSP}", text)
    return rules.particles.sub(NBSP, text)


_TAG = re.compile(r"(<!--.*?-->|<[^>]*>)", re.S)
_TAG_NAME = re.compile(r"^<\s*(/?)\s*([a-zA-Z][a-zA-Z0-9]*)")
# Внутри этих тегов текст не трогаем: код, предформатированный текст, скрипты (JSON-LD), стили, поля ввода.
RAW_TAGS = frozenset({"code", "pre", "kbd", "samp", "script", "style", "textarea"})
# Встроенные теги: пробел перед ними — обычный пробел в тексте («читайте на <a>сайте</a>»).
INLINE_TAGS = frozenset({"a", "abbr", "b", "em", "i", "mark", "q", "s", "small", "span", "strong", "sub", "sup",
                         "time", "u"})


def typograf_html(html: str, lang: str | None = None) -> str:
    """Неразрывные пробелы в HTML: только в тексте между тегами, вне <code>, <pre>, <script> и т. п."""
    if " " not in html:
        return html
    if "<" not in html:
        return typograf_text(html, lang)
    rules = RULES[language_for(_TAG.sub(" ", html), lang)]  # один язык на весь кусок, а не на каждый обрывок
    parts = _TAG.split(html)  # текст, тег, текст, тег, …, текст
    raw_depth = 0
    for i in range(0, len(parts), 2):
        text = parts[i]
        next_tag = parts[i + 1] if i + 1 < len(parts) else ""
        if text and raw_depth == 0:
            match = _TAG_NAME.match(next_tag)
            before_inline = bool(match and not match[1] and match[2].lower() in INLINE_TAGS)
            if before_inline and text.endswith(" "):
                parts[i] = _apply(text + _SENTINEL, rules)[:-1]
            else:
                parts[i] = _apply(text, rules)
        if match := _TAG_NAME.match(next_tag):
            closing, name = match[1], match[2].lower()
            if name in RAW_TAGS and not next_tag.rstrip().endswith("/>"):
                raw_depth = max(0, raw_depth - 1) if closing else raw_depth + 1
    return "".join(parts)
