"""ИИ-перевод контента на украинский: заполняет поля <поле>_uk у моделей Translatable (см. core/i18n.py).

Что переводим — TARGETS: рубрики и регионы целиком, из остального — только то, что видно на сайте.
Короткие записи идут пачками (одна модель — один запрос на 20 записей), длинные — по одной.
Перевод считается актуальным, пока uk_hash совпадает с хешем русских полей; поправили оригинал —
запись переведётся заново при следующем проходе.

Длинные поля (гайды, большие заметки) переводятся кусками по абзацам, чтобы ответ модели не обрезался.

Запись не остаётся без перевода молча. Поле (или кусок длинного текста), которое ИИ вернул пустым или
по-русски без изменений, запрашивается ещё раз отдельно; не помогло — запись целиком ждёт следующего прохода,
а в журнале прохода (say) — её id, поле и причина. Так же названы записи, до которых не дошла очередь
из-за дневного бюджета или лимита, а итоговая строка говорит, сколько записей ждало перевода.

Запуск: run_pipeline (после новых заметок) и команда `python manage.py translate_content`.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable

from django.conf import settings
from django.db import models
from pydantic import BaseModel, Field, create_model

from .i18n import Translatable

log = logging.getLogger(__name__)

BATCH_SIZE = 20
BATCH_CHARS = 8_000        # пачка коротких записей — не больше стольких знаков оригинала
SINGLE_MAX_TOKENS = 16_000
# Обычно перевод — около 0,6 токена на знак, но DeepSeek иногда пишет кириллицу в JSON как \uXXXX — тогда
# в 3–4 раза больше. Лимит — с запасом на этот случай: платим только за то, что модель реально выдала.
TOKENS_PER_CHAR = 4
CHUNK_CHARS = 3_000       # поле длиннее — переводится кусками по абзацам
# На длинных кусках модель иногда зацикливается и упирается в max_tokens; такой кусок делим пополам.
SPLIT_DEPTH = 3
PIECE_TRIES = 2           # столько раз просим один кусок, если ИИ вернул его пустым или без перевода
# Перевод слово в слово как оригинал — не перевод, если в тексте есть буквы, которых нет в украинском алфавите.
# Короткое (название, «Тампа», «$20») может совпадать законно — его не трогаем.
SAME_TEXT_MIN = 60
RU_ONLY = re.compile("[ыэъё]", re.I)
REPORT_MAX = 10           # столько строк о сбоях перевода за проход пишем в журнал, остальные — в журнал сервера

SYSTEM = """Ты — редактор-переводчик русскоязычного новостного сайта TutFlorida о жизни во Флориде (США).
Переводишь материалы сайта с русского на украинский для украиноязычной версии сайта.

Правила:
- Современная литературная украинская мова, без суржика и калек с русского; тон и стиль оригинала, новостной язык.
- Смысл, факты, цифры, суммы, даты, время, адреса, телефоны, ссылки — без изменений. Ничего не добавляй и не сокращай.
- Сохраняй разметку один в один: пустые строки между абзацами, «## » и «### » в начале строк, списки «- » и «1. »,
  врезки «> », таблицы «| … |», **жирный**, [текст](ссылка), [[img:2|подпись]] и [[photo:15|подпись]] (номер не меняй,
  подпись переведи), HTML-теги.
- Английские названия (законы, ведомства, программы, компании, улицы) оставляй как в оригинале; русские названия
  американских мест пиши по-украински: Майами → Маямі, Джексонвилл → Джексонвілл, Южная Флорида → Південна Флорида,
  Тампа, Орландо, Флорида — без изменений. Кавычки — «ялинки», как в оригинале.
- Если текст говорит о языке самого сайта («по-русски», «на русском»), в переводе пиши «українською».
  Факты о других (русскоязычная община, бизнес говорит по-русски) переводи точно: «російськомовна громада», «російською».
- Пустое поле оставляй пустым.
"""


@dataclass
class Target:
    model: type[Translatable]
    queryset: Callable[[], models.QuerySet]
    note: str = ""  # подсказка переводчику о том, что это за записи


def _targets() -> list[Target]:
    from core.models import Author, Page
    from classifieds.models import Category as AdCategory
    from directory.models import Category, Listing
    from events.models import Event
    from experts.models import Topic as ExpertTopic
    from guides.models import Guide
    from hubs.models import Program
    from kids.models import City as KidsCity, Club
    from cinema.models import Cinema, Film
    from food.models import Restaurant
    from livemusic.models import City as MusicCity, Venue
    from news.models import Article, Region, Tag, Topic

    return [
        Target(Region, lambda: Region.objects.all(),
               "регионы Флориды: name — название, name_locative — «где?» для заголовков (в Майами → у Маямі)"),
        Target(Topic, lambda: Topic.objects.all(), "рубрики новостей: name, short_name — короткое для меню"),
        Target(AdCategory, lambda: AdCategory.objects.all(),
               "рубрики доски объявлений; price_label — подпись к цене («Цена», «Зарплата», «Аренда»)"),
        Target(Category, lambda: Category.objects.all(), "разделы справочника бизнесов и полезных ссылок"),
        Target(ExpertTopic, lambda: ExpertTopic.objects.all(),
               "темы вопросов специалистам (адвокатам, страховым агентам): name — название, description — о чём спрашивают"),
        Target(Page, lambda: Page.objects.all(), "служебные страницы сайта; body может содержать простой HTML"),
        Target(Author, lambda: Author.objects.filter(is_active=True), "автор: role — должность, bio — о себе"),
        Target(Article, lambda: Article.objects.published().order_by("-published_at"),
               "новостные заметки: title — заголовок (до 120 знаков), teaser — анонс, body — текст, "
               "for_you — пункты «что это значит для вас», по одному на строку"),
        # События только для одной версии сайта уже написаны на её языке — их не переводим.
        Target(Event, lambda: Event.objects.upcoming().filter(language=""),
               "афиша событий: title, description, price — цена («Бесплатно», «$20»)"),
        Target(Guide, lambda: Guide.objects.published(),
               "гайды для приезжих во Флориду в облегчённом Markdown: title, teaser — анонс, body — текст"),
        Target(Listing, lambda: Listing.objects.active(),
               "справочник бизнесов: description — описание, hours — часы работы, languages — языки обслуживания"),
        Target(Tag, lambda: Tag.objects.filter(article__status="published").distinct(), "теги заметок"),
        Target(KidsCity, lambda: KidsCity.objects.all(),
               "города Центральной Флориды: name — название, name_locative — «где?» (в Лонгвуде → у Лонгвуді)"),
        Target(Club, lambda: Club.objects.published(),
               "каталог детских кружков: description — описание, schedule_text — расписание, price_text — стоимость, "
               "esa_note — примечание о стипендиях. Названия программ (PEP, FES-UA, FES-EO, FTC, Step Up For "
               "Students) и суммы в долларах не переводить и не менять"),
        Target(MusicCity, lambda: MusicCity.objects.all(),
               "города Флориды: name — название, name_locative — «где?» (в Майами → у Маямі)"),
        Target(Venue, lambda: Venue.objects.published(),
               "рестораны и бары с живой музыкой: schedule_text — расписание музыки, description — описание, "
               "cover_text — плата за вход. Дни, время, суммы в долларах, названия заведений, групп и музыкантов "
               "не менять"),
        Target(Restaurant, lambda: Restaurant.objects.published(),
               "рестораны и кафе: description — описание места, hours_text — часы работы. Названия ресторанов и блюд, "
               "время, дни и суммы в долларах не менять"),
        Target(Film, lambda: Film.objects.published(),
               "фильмы в прокате: title — название (официальное украинское название проката, если оно есть, иначе "
               "перевод), description — описание, facts_text — интересные факты по одному на строку: сохраните "
               "число строк и их порядок. Имена режиссёров и актёров, годы и суммы не менять"),
        Target(Cinema, lambda: Cinema.objects.published(), "кинотеатры: description — описание кинотеатра"),
        Target(Program, lambda: Program.objects.published(),
               "иммиграционные программы США: title — название, summary — текущее положение, what_to_do — что делать. "
               "Названия программ и форм (TPS, U4U, USCIS, I-765) не переводить"),
    ]


def _label(model) -> str:
    return model._meta.label_lower


def pending(model_labels: list[str] | None = None) -> list[tuple[Target, list[Translatable]]]:
    """Записи без перевода или с устаревшим переводом, по моделям в порядке TARGETS."""
    result = []
    for target in _targets():
        if model_labels and _label(target.model) not in model_labels and target.model.__name__.lower() not in model_labels:
            continue
        todo = [obj for obj in target.queryset() if obj.uk_outdated and any(getattr(obj, f) for f in obj.TRANSLATED)]
        if todo:
            result.append((target, todo))
    return result


def _schema(model: type[Translatable], *, batch: bool) -> type[BaseModel]:
    fields = {name: (str, Field(default="")) for name in model.TRANSLATED}
    item = create_model(f"{model.__name__}Uk", id=(int, ...), **fields)
    if not batch:
        return item
    return create_model(f"{model.__name__}UkBatch", items=(list[item], ...))


def _payload(obj: Translatable) -> dict:
    return {"id": obj.pk, **{name: getattr(obj, name) or "" for name in obj.TRANSLATED}}


def _length(obj: Translatable) -> int:
    return sum(len(str(getattr(obj, name) or "")) for name in obj.TRANSLATED)


def _batches(objs: list[Translatable]):
    batch, size = [], 0
    for obj in objs:
        n = _length(obj)
        if batch and (len(batch) >= BATCH_SIZE or size + n > BATCH_CHARS):
            yield batch
            batch, size = [], 0
        batch.append(obj)
        size += n
    if batch:
        yield batch


def _limit(model: type[Translatable], name: str) -> int | None:
    return getattr(model._meta.get_field(f"{name}_uk"), "max_length", None)


class Untranslated(Exception):
    """ИИ не дал перевода поля: пустой ответ, русский текст без изменений или сбой запроса."""

    def __init__(self, field: str, reason: str):
        super().__init__(f"поле {field}: {reason}")
        self.field, self.reason = field, reason


def _defect(source: str, value: str) -> str:
    """Чем value не годится как перевод непустого source; пустая строка — годится."""
    if not value.strip():
        return "ИИ вернул пустой перевод"
    if len(source) >= SAME_TEXT_MIN and RU_ONLY.search(source) and value.split() == source.split():
        return "ИИ вернул русский текст без перевода"
    return ""


def _apply(obj: Translatable, data: dict) -> None:
    """Записывает перевод. Непустое поле осталось без перевода — Untranslated, запись не меняется."""
    values = {}
    for name in obj.TRANSLATED:
        source, value = str(getattr(obj, name) or ""), str(data.get(name) or "").strip()
        if not source.strip():
            value = ""  # пустое поле остаётся пустым, даже если ИИ что-то в него дописал
        elif why := _defect(source, value):
            raise Untranslated(name, why)
        if (limit := _limit(type(obj), name)) and len(value) > limit:
            value = value[:limit].rstrip()
        values[f"{name}_uk"] = value
    for field, value in values.items():
        setattr(obj, field, value)
    obj.uk_hash = obj.source_hash()
    obj.save(update_fields=[*values, "uk_hash"])


def _ask(model: type[Translatable], payload, note: str, out_chars: int, *, fields=None, many=False, nudge=""):
    import json

    from pipeline.ai import ask
    from pipeline.models import AICall

    hint = f"Записи: {note}.\n" if note else ""
    shape = '{"items": [{"id": …, поля…}, …]}' if many else '{"id": …, поля…}'
    user = (hint + f"Переведи на украинский поля каждой записи, id не меняй. Ответ — JSON {shape}.{nudge}\n\n"
            + json.dumps(payload, ensure_ascii=False, indent=1))
    schema = _schema(model, batch=many) if fields is None else create_model(
        f"{model.__name__}UkPart", id=(int, ...), **{n: (str, Field(default="")) for n in fields})
    return ask(purpose=AICall.Purpose.TRANSLATE, model=settings.AI_TRANSLATOR_MODEL, system=SYSTEM, user=user,
               output=schema, max_tokens=min(SINGLE_MAX_TOKENS, max(1500, int(out_chars * TOKENS_PER_CHAR))))


def _chunks(text: str, size: int = CHUNK_CHARS) -> list[str]:
    """Длинный текст — кусками по абзацам, по возможности с границей на подзаголовке «## »."""
    parts, current = [], []
    for para in text.replace("\r\n", "\n").split("\n\n"):
        length = sum(len(p) + 2 for p in current)
        if current and (length + len(para) > size or (para.startswith("## ") and length > size // 2)):
            parts.append("\n\n".join(current))
            current = []
        current.append(para)
    if current:
        parts.append("\n\n".join(current))
    return parts


def _translate_long(target: Target, obj: Translatable) -> dict:
    """Запись отдельно от пачки (гайд, большая заметка): короткие поля одним запросом, длинные — кусками."""
    short = [n for n in obj.TRANSLATED if len(str(getattr(obj, n) or "")) <= CHUNK_CHARS]
    data = {}
    if any(getattr(obj, n) for n in short):
        payload = {"id": obj.pk, **{n: getattr(obj, n) or "" for n in short}}
        data.update(_ask(target.model, payload, target.note, sum(len(v) for v in map(str, payload.values())),
                         fields=short).model_dump())
    for name in obj.TRANSLATED:
        if name not in short:
            data[name] = _translate_field(target, obj, name)
    return data


def _translate_field(target: Target, obj: Translatable, name: str) -> str:
    """Одно поле отдельным запросом; длинное — кусками по абзацам."""
    pieces = _chunks(str(getattr(obj, name)))
    return "\n\n".join(
        _translate_piece(target, obj, name, piece, f" (кусок {i} из {len(pieces)})" if len(pieces) > 1 else "")
        for i, piece in enumerate(pieces, 1))


def _fill(target: Target, obj: Translatable, data: dict) -> dict:
    """Поля, которые ИИ в общем ответе не перевёл, запрашивает ещё раз — каждое отдельно."""
    for name in obj.TRANSLATED:
        source = str(getattr(obj, name) or "")
        if source.strip() and (why := _defect(source, str(data.get(name) or ""))):
            log.info("Перевод %s #%s, поле %s: %s — запрашиваю поле отдельно", _label(target.model), obj.pk, name, why)
            data[name] = _translate_field(target, obj, name)
    return data


def _translate_piece(target: Target, obj: Translatable, name: str, piece: str, where: str = "",
                     depth: int = 0) -> str:
    """Один кусок поля. Ответ обрезан (модель зациклилась) — делим кусок по абзацам пополам.

    Кусок вернулся пустым или по-русски — просим ещё раз; раньше такой кусок молча выпадал из перевода.
    Перевода так и нет — Untranslated с названием поля: запись целиком остаётся ждать перевода.
    """
    from pipeline.ai import AIError

    why = nudge = ""
    for _ in range(PIECE_TRIES):
        try:
            result = _ask(target.model, {"id": obj.pk, name: piece}, target.note, len(piece), fields=[name], nudge=nudge)
        except AIError as exc:
            split = _halves(piece)
            if "обрезан" not in str(exc) or depth >= SPLIT_DEPTH or split is None:
                raise Untranslated(name, f"сбой запроса к ИИ — {exc}{where}") from exc
            (first, second), sep = split
            log.info("Перевод %s #%s: кусок %s знаков обрезан, делю пополам", _label(target.model), obj.pk, len(piece))
            return sep.join(_translate_piece(target, obj, name, half, where, depth + 1) for half in (first, second))
        value = getattr(result, name).strip()
        if not (why := _defect(piece, value)):
            return value
        log.info("Перевод %s #%s, поле %s%s: %s", _label(target.model), obj.pk, name, where, why)
        nudge = (f" В прошлом ответе поле {name} пришло пустым или без перевода —"
                 " верни в нём украинский перевод всего текста.")
    raise Untranslated(name, f"{why} и после повтора{where}")


def _halves(text: str) -> tuple[tuple[str, str], str] | None:
    """Делит текст примерно пополам: по абзацам, иначе по строкам, иначе по предложениям."""
    import re

    for parts, sep in ((text.split("\n\n"), "\n\n"), (text.split("\n"), "\n"),
                       (re.split(r"(?<=[.!?…])\s+", text), " ")):
        if len(parts) < 2:
            continue
        acc = 0
        for i, part in enumerate(parts[:-1]):
            acc += len(part) + len(sep)
            if acc >= len(text) / 2:
                break
        return (sep.join(parts[: i + 1]), sep.join(parts[i + 1:])), sep
    return None


def _name(obj: Translatable) -> str:
    title = " ".join(str(obj).split())
    return f"{obj._meta.verbose_name} #{obj.pk} «{title[:60]}{'…' if len(title) > 60 else ''}»"


def _ids(objs: list[Translatable], show: int = 5) -> str:
    more = f" и ещё {len(objs) - show}" if len(objs) > show else ""
    return f"{objs[0]._meta.verbose_name_plural} " + ", ".join(f"#{o.pk}" for o in objs[:show]) + more


def translate_objects(target: Target, objs: list[Translatable],
                      fail: Callable[[list[Translatable], str], None] | None = None) -> int:
    """Переводит записи одной модели; возвращает число переведённых.

    О записях, оставшихся без перевода, — fail(записи, причина) и строка в журнале сервера.
    Сбой на одной записи не мешает остальным.
    """
    from pipeline.ai import AIError

    def report(group: list[Translatable], why: str) -> None:
        log.warning("Перевод не удался: %s — %s", _name(group[0]) if len(group) == 1 else _ids(group, len(group)), why)
        if fail:
            fail(group, why)

    def one(obj: Translatable, data: dict | None = None) -> int:
        """data — ответ ИИ на запись из пачки; None — запись запрашиваем отдельно."""
        try:
            _apply(obj, _fill(target, obj, _translate_long(target, obj) if data is None else data))
        except Untranslated as exc:
            report([obj], str(exc))
        except AIError as exc:
            report([obj], f"сбой запроса к ИИ: {exc}")
        else:
            return 1
        return 0

    done = 0
    long_ = [o for o in objs if any(len(str(getattr(o, n) or "")) > CHUNK_CHARS for n in o.TRANSLATED)]
    for obj in long_:
        done += one(obj)
    for batch in _batches([o for o in objs if o not in long_]):
        many = len(batch) > 1
        source = [_payload(o) for o in batch]
        try:
            result = _ask(target.model, source if many else source[0], target.note, sum(map(_length, batch)), many=many)
        except AIError as exc:
            report(batch, f"сбой запроса к ИИ: {exc}")
            continue
        # Запись одна — ответ её, какой бы id ни вернул ИИ. В пачке ищем по id; пропущенную запросим отдельно.
        answers = {item.id: item.model_dump() for item in result.items} if many else {batch[0].pk: result.model_dump()}
        for obj in batch:
            done += one(obj, answers.get(obj.pk))
    return done


def spent_today() -> Decimal:
    from pipeline.models import AICall

    return AICall.objects.today().filter(purpose=AICall.Purpose.TRANSLATE).total_cost()


def translate_pending(say=print, *, models_: list[str] | None = None, limit: int | None = None,
                      budget: Decimal | None = None) -> int:
    """Проход по всему, что ждёт перевода. Останавливается по limit записей или дневному бюджету на перевод.

    Всё, что ждало перевода и не переведено, названо в журнале: сбои — сразу, с id записи и полем,
    записи, до которых не дошла очередь, — перед итоговой строкой.
    """
    budget = Decimal(settings.AI_TRANSLATE_BUDGET_PER_DAY) if budget is None else budget
    queue = pending(models_)
    total, stop, failed, lines = 0, "", [], 0

    def fail(group: list[Translatable], why: str) -> None:
        nonlocal lines
        failed.extend(group)
        lines += 1
        if lines <= REPORT_MAX:
            say(f"Перевод не удался: {_name(group[0]) if len(group) == 1 else _ids(group)} — {why}")

    for target, objs in queue:
        if limit is not None:
            objs = objs[: max(0, limit - total)]
        if not objs:
            break
        for chunk in _batches(objs):
            if spent_today() >= budget:
                stop = f"дневной бюджет ${budget} исчерпан, продолжу в следующий раз"
                break
            total += translate_objects(target, chunk, fail)
        if stop:
            break
    if lines > REPORT_MAX:
        say(f"Перевод не удался и у других записей (сбоев за проход: {lines}) — причины в журнале сервера")
    # _apply ставит uk_hash прямо этим объектам: кто всё ещё устарел и не в failed — до того не дошла очередь.
    tried = {(type(o), o.pk) for o in failed}
    left = [[o for o in objs if o.uk_outdated and (type(o), o.pk) not in tried] for _, objs in queue]
    if left := [group for group in left if group]:
        stop = stop or (f"лимит записей за запуск — {limit}" if limit is not None else "очередь не дошла")
        say(f"Перевод: {stop}. Без перевода остались {'; '.join(map(_ids, left))}")
    waiting = sum(len(objs) for _, objs in queue)
    say(f"Перевод на украинский: переведено записей {total} из {waiting}, "
        + (f"не удалось {len(failed)}, " if failed else "") + f"потрачено сегодня ${spent_today()}")
    return total


def spawn_translation(*, models_: tuple[str, ...] = ("article",), limit: int = 20) -> bool:
    """Перевести только что опубликованное в фоне, отдельным процессом `manage.py translate_content`.

    Конвейер переводит в конце своего прохода, а заметку, опубликованную руками из админки или API,
    читатели /uk/ увидели бы по-русски до следующего прохода. Перевод идёт от новых к старым, так что
    свежая заметка попадает в первые `limit`. Сбой запуска не мешает публикации — подхватит конвейер.
    """
    cmd = [sys.executable, "manage.py", "translate_content", "--limit", str(limit)]
    for name in models_:
        cmd += ["--model", name]
    try:
        proc = subprocess.Popen(  # noqa: S603 — команда целиком наша
            cmd, cwd=settings.BASE_DIR, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError as exc:
        log.warning("Не удалось запустить фоновый перевод: %s", exc)
        return False
    import threading

    threading.Thread(target=proc.wait, daemon=True).start()  # не копим зомби-процессы
    return True
