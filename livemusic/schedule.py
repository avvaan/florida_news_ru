"""Время начала музыки в нужный день — из текста расписания.

В текстах расписание по дням: «пт 18:00–21:00, сб 13:00–16:00 и 18:00–21:00, вс 13:00–16:00» или
«по пятницам дуэльные пианисты 19:00–22:00; по субботам кавер-группы примерно с 18:30». Для блока
«Сегодня вечером» достаём время начала именно для сегодняшнего дня; если в тексте его нет — пусто
(тогда на странице показывается сам текст расписания). Ничего не додумываем: время берётся только
из части текста, где назван этот день, или — если дни в тексте не названы вовсе — из первого времени
в нём (часы работы заведения не в счёт).
"""

from __future__ import annotations

import re
from datetime import time

from .models import DAY_CODES

# Формы дней в тексте: короткие («пт»), полные и «по пятницам», «каждую пятницу», «в пятницу».
DAY_PATTERNS = [
    ("mon", r"(?<![а-яё])пн(?![а-яё])|понедельн"),
    ("tue", r"(?<![а-яё])вт(?![а-яё])|вторн"),
    ("wed", r"(?<![а-яё])ср(?![а-яё])|сред[уаы](?![а-яё])|средам"),
    ("thu", r"(?<![а-яё])чт(?![а-яё])|четверг"),
    ("fri", r"(?<![а-яё])пт(?![а-яё])|пятниц"),
    ("sat", r"(?<![а-яё])сб(?![а-яё])|суббот"),
    ("sun", r"(?<![а-яё])вс(?![а-яё])|воскрес"),
]
DAY_RE = re.compile("|".join(f"(?P<{code}>{pattern})" for code, pattern in DAY_PATTERNS))
WEEKEND_RE = re.compile(r"выходн")
EVERY_DAY_RE = re.compile(r"каждый (?:вечер|день)|ежедневно|без выходных")
TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:.]([0-5]\d)(?!\d)")
# Часы работы заведения — не время музыки.
OPENING_RE = re.compile(r"(?<![а-яё])(?:открыто|открывается|закрыто|работает)(?![а-яё])|часы работы")


def _days_in(segment: str) -> tuple[set[str], bool]:
    """Дни, названные в куске текста, с диапазонами («вт–чт», «со вторника по субботу»).

    Второе значение — дни названы явно (а не «каждый вечер»).
    """
    tokens = [(m.start(), m.end(), m.lastgroup) for m in DAY_RE.finditer(segment)]
    days: set[str] = set()
    for n, (start, end, code) in enumerate(tokens):
        days.add(code)
        if n + 1 < len(tokens):
            between = segment[end:tokens[n + 1][0]]
            # окончание слова («пятницы», «вторника») и связка: «-», «по»
            joint = re.sub(r"^[а-яё]*", "", between)
            is_range = re.fullmatch(r"\s*-\s*", joint) or (
                re.fullmatch(r"\s+по\s+", joint) and re.search(r"(?:^|\s)со?\s+$", segment[:start]))
            if is_range:
                first, last = DAY_CODES.index(code), DAY_CODES.index(tokens[n + 1][2])
                while first != last:
                    days.add(DAY_CODES[first])
                    first = (first + 1) % 7
    if WEEKEND_RE.search(segment):
        days |= {"sat", "sun"}
    if days:
        return days, True
    if EVERY_DAY_RE.search(segment):
        return set(DAY_CODES), False
    return set(), False


def start_on(text: str, code: str) -> time | None:
    """Время начала музыки в день code (mon…sun) по тексту расписания или None."""
    text = (text or "").lower().replace("–", "-").replace("—", "-")
    segments = [s for s in re.split(r"[;,]", text) if s.strip()]
    parsed = [(segment, _days_in(segment)[0]) for segment in segments]
    # Дни в тексте не названы вовсе — время относится к любому дню, когда играет музыка.
    current: set[str] = set() if any(days for _s, days in parsed) else set(DAY_CODES)
    for segment, days in parsed:
        if days:  # день назван — действует до следующего упоминания дней («по пятницам, 18:30–21:30»)
            current = days
        if code not in current or OPENING_RE.search(segment):
            continue
        if match := TIME_RE.search(segment):
            return time(int(match.group(1)), int(match.group(2)))
    return None
