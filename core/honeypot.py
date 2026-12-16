"""Ловушка для ботов в публичных формах: скрытое поле, которое человек не видит и не заполняет.

Поле раньше называлось company («Компания»), и Chrome подставлял туда название организации из
автозаполнения, несмотря на autocomplete="off". Настоящие организаторы получали «спасибо», а заявка
молча пропадала. Имя и подпись теперь не похожи ни на одно поле автозаполнения, а каждое
срабатывание пишется в журнал — так пропажу видно.
"""

from __future__ import annotations

import logging

from django import forms

log = logging.getLogger(__name__)

FIELD = "leave_blank"


def field() -> forms.CharField:
    return forms.CharField(required=False, widget=forms.TextInput(attrs={
        "autocomplete": "off", "tabindex": "-1",
    }))


def tripped(form: forms.Form) -> bool:
    """True, если скрытое поле заполнено — значит, бот. Срабатывание пишется в журнал."""
    value = (form.cleaned_data.get(FIELD) or "").strip()
    if value:
        log.warning("Ловушка для ботов: %s, в скрытом поле %r", type(form).__name__, value[:80])
    return bool(value)
