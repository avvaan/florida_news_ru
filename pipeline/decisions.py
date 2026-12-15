"""Решение «опубликовать сразу или отправить на проверку»."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

PUBLISH = "publish"
REVIEW = "review"


@dataclass
class Decision:
    action: str
    reason: str

    @property
    def publish(self) -> bool:
        return self.action == PUBLISH


def decide(*, score: int, is_urgent: bool, is_sensitive: bool, has_official_source: bool,
           verified_ok: bool, verifier_confidence: float, issues: list[str],
           insufficient_facts: bool, auto_publish_enabled: bool, auto_publish_min_score: int,
           min_confidence: Decimal | float, publish_without_review: bool = False,
           has_trusted_source: bool = True, source_conflicts: list[str] | None = None,
           word_count: int | None = None, min_words: int = 0, is_buzz: bool = False) -> Decision:
    # Правила сильнее любых настроек (даже «публиковать всё без проверки»):
    # без записи от СМИ или официального источника не публикуем (одного поста из соцсетей недостаточно);
    # если источники противоречат друг другу (место, жертвы, имена…) — решает человек.
    if not has_trusted_source:
        return Decision(REVIEW, "Нет подтверждения от СМИ или официального источника")
    if source_conflicts:
        return Decision(REVIEW, "Источники противоречат друг другу: " + "; ".join(source_conflicts[:3]))
    # Скандал с неточностью в фактах — риск клеветы: резонансную историю с замечаниями проверки смотрит человек.
    if is_buzz and (not verified_ok or issues):
        details = "; ".join(issues[:3]) or "проверка не подтвердила заметку"
        return Decision(REVIEW, f"Резонансная история, а проверка сомневается: {details}")
    # Короткий пересказ — слабая страница, которая тянет вниз весь сайт в Google. Срочное (ураган,
    # эвакуация) выходит и коротким: оно закрыто от поисковиков, но читатели должны узнать сразу.
    if word_count is not None and word_count < min_words and not is_urgent:
        return Decision(REVIEW, f"Короткая заметка: {word_count} слов при минимуме {min_words} — допишите или отклоните")
    # Автор сам сказал, что фактов мало: выйдет заметка «X случилось, подробностей нет» — пересказ заголовка,
    # который ничего не даёт читателю. Ждёт человека даже с «публиковать всё без проверки» (кроме срочного).
    if insufficient_facts and not is_urgent:
        return Decision(REVIEW, "Автор сообщил, что фактов в источниках мало — дождитесь подробностей или допишите")
    decision = _decide(
        score=score, is_urgent=is_urgent, is_sensitive=is_sensitive, has_official_source=has_official_source,
        verified_ok=verified_ok, verifier_confidence=verifier_confidence, issues=issues,
        insufficient_facts=insufficient_facts, auto_publish_enabled=auto_publish_enabled,
        auto_publish_min_score=auto_publish_min_score, min_confidence=min_confidence,
    )
    if publish_without_review and not decision.publish:
        return Decision(PUBLISH, f"Опубликовано без проверки. Обычно ушло бы в очередь: {decision.reason}")
    return decision


def _decide(*, score, is_urgent, is_sensitive, has_official_source, verified_ok, verifier_confidence,
            issues, insufficient_facts, auto_publish_enabled, auto_publish_min_score, min_confidence) -> Decision:
    if is_sensitive:
        return Decision(REVIEW, "Чувствительная тема (криминал, частные лица, дети или обвинения)")
    if insufficient_facts:
        return Decision(REVIEW, "Автор сообщил, что фактов в источниках мало")
    if not verified_ok or issues:
        details = "; ".join(issues[:3]) or "проверка не подтвердила заметку"
        return Decision(REVIEW, f"Проверка сомневается: {details}")
    if verifier_confidence < float(min_confidence):
        return Decision(REVIEW, f"Низкая уверенность проверки ({verifier_confidence:.2f})")
    if not auto_publish_enabled:
        return Decision(REVIEW, "Автопубликация выключена в настройках")
    if is_urgent and has_official_source:
        return Decision(PUBLISH, "Срочно, официальный источник, проверка пройдена")
    if score >= auto_publish_min_score:
        return Decision(PUBLISH, f"Важность {score} ≥ {auto_publish_min_score}, проверка пройдена")
    return Decision(REVIEW, f"Важность {score} ниже порога автопубликации ({auto_publish_min_score})")
