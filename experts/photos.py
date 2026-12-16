"""Фото специалиста в ImageKit. Загружает сам специалист или редакция — оба доверенные, поэтому без проверки ИИ."""

from __future__ import annotations

from core import images

from .models import Expert


def replace(expert: Expert, data: bytes) -> None:
    """Загружает новое фото и удаляет старое. ImageError — если ImageKit не ответил (старое фото остаётся)."""
    old = expert.photo_file_id
    expert.photo_url, expert.photo_file_id = images.upload(data, f"expert-{expert.pk}", "experts")
    expert.save(update_fields=["photo_url", "photo_file_id"])
    if old:
        images.delete(old)
