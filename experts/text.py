"""Текст специалиста → HTML. Разметка та же, что у гайдов (guides/markup.py), но прощает обычный ввод:
один перенос строки — новый абзац, адрес без разметки — ссылка. HTML из текста не пропускается."""

from __future__ import annotations

import re

from guides import markup

ALLOWED = {"h2", "h3", "p", "ul", "ol", "note", "table"}
# Адрес, который ещё не внутри [подписи](…).
BARE_URL_RE = re.compile(r"(?<![(\[\w/])(https?://[^\s<>()\[\]]+[^\s<>()\[\].,;:!?»\"'])")


def _kind(line: str) -> str:
    if line.startswith(("## ", "### ")):
        return "heading"
    if markup.BULLET_RE.match(line):
        return "ul"
    if markup.NUMBER_RE.match(line):
        return "ol"
    if line.startswith(">"):
        return "note"
    if line.startswith("|"):
        return "table"
    return "p"


def normalize(text: str) -> str:
    """Строки одного списка, врезки или таблицы остаются вместе, всё остальное разделяется пустой строкой."""
    chunks: list[list[str]] = []
    previous = ""
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line:
            previous = ""
            continue
        kind = _kind(line)
        if kind == "note":
            line = "> " + line.lstrip(">").strip()
        if kind == previous and kind not in ("p", "heading"):
            chunks[-1].append(line)
        else:
            chunks.append([line])
        previous = kind
    return "\n\n".join("\n".join(chunk) for chunk in chunks)


def _short(url: str) -> str:
    label = re.sub(r"^https?://(www\.)?", "", url).rstrip("/")
    return label if len(label) <= 50 else label[:49] + "…"


def blocks(text: str) -> list[markup.Block]:
    linked = BARE_URL_RE.sub(lambda m: f"[{_short(m.group(1))}]({m.group(1)})", text or "")
    return [b for b in markup.parse(normalize(linked)) if b.kind in ALLOWED]


def plain(text: str) -> str:
    """Одна строка без разметки: описание страницы, анонс в списке."""
    text = markup.LINK_RE.sub(r"\1", text or "").replace("**", "")
    text = re.sub(r"^\s*(#{2,3} |[-•] |\d{1,2}[.)] |>{1,2} ?)", "", text, flags=re.M)
    return " ".join(text.split())
