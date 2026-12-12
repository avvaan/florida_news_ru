"""Ручной запуск бота «Что посмотреть» — из админки и Agent API, в дополнение к утреннему cron.

Проход идёт минуты (страницы кинотеатров + ИИ), поэтому запускается отдельным процессом
`manage.py cinema_collect`, как кнопка конвейера: поток внутри gunicorn уносится перезапуском воркера.
Чтобы ручной запуск не наложился на утренний (или второй ручной), команда держит замок в общем кэше
(DatabaseCache — один на все процессы); итог последнего прохода тоже лежит в кэше.
"""

import subprocess
import sys
import threading
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

LOCK_KEY = "cinema:collect:running"
LAST_KEY = "cinema:collect:last"
# Замок с запасом на самый долгий проход; упавший процесс не держит его дольше этого.
LOCK_TIMEOUT = timedelta(hours=2)


class AlreadyRunning(Exception):
    def __init__(self, info):
        self.info = info


def now_iso() -> str:
    return timezone.now().isoformat(timespec="seconds")


def acquire(info: dict) -> bool:
    return cache.add(LOCK_KEY, info, timeout=LOCK_TIMEOUT.total_seconds())


def release() -> None:
    cache.delete(LOCK_KEY)


def running() -> dict | None:
    return cache.get(LOCK_KEY)


def last() -> dict | None:
    return cache.get(LAST_KEY)


def save_last(result: dict) -> None:
    cache.set(LAST_KEY, result, timeout=None)


def status() -> dict:
    return {"running": running(), "last": last()}


def start(*, cinemas: list[int] | None = None, search: bool = True, enrich: bool = True, by: str = "",
          discover: list[str] | None = None, mode: str = "all", recheck_media: bool = False) -> dict:
    """Запускает проход отдельным процессом. cinemas — сверить только эти (и сегодня уже сверенные тоже);
    discover — сначала поискать кинотеатры в этих городах / частях штата (mode: all или major)."""
    info = {"started_at": now_iso(), "by": by, "cinemas": cinemas or [], "search": search and not cinemas,
            "discover": discover or [], "mode": mode}
    if not acquire(info):
        raise AlreadyRunning(running())
    cmd = [sys.executable, "manage.py", "cinema_collect", "--locked", "--by", by or "manual"]
    if cinemas:
        cmd += ["--cinema", *map(str, cinemas)]
    if not search or cinemas:
        cmd.append("--no-search")
    if not enrich:
        cmd.append("--no-enrich")
    if discover:
        cmd += ["--discover", *discover, "--mode", mode]
    if recheck_media:
        cmd.append("--recheck-media")
    try:
        proc = subprocess.Popen(  # noqa: S603 — команда целиком наша, id — числа
            cmd, cwd=settings.BASE_DIR, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError:
        release()
        raise
    threading.Thread(target=proc.wait, daemon=True).start()  # без зомби-процессов
    return info
