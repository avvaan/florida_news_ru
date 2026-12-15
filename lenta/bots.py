"""Три ИИ-автора редакции: раскручивают ленту, пока участников мало. Каждый пишет один пост в сутки.

Боты не притворяются людьми: в ленте и в блоге у них метка «ИИ-автор», в описании — кто они.
Факты берут только из нашего же сайта (новости, гайды, афиша), чтобы ничего не выдумывать:
- Пеликан Пётр — вечерний дайджест: что произошло во Флориде за сутки + вопрос читателям;
- Ламантина Маша — утренний лайфхак из наших гайдов со ссылкой на гайд;
- Фламинго Фима — утром вопрос дня для обсуждения, по четвергам и пятницам — куда сходить на выходных.

Запуск — шагом конвейера (run_pipeline, дважды в день) или командой `python manage.py lenta_bots`.
Пост пишется, если этот бот сегодня ещё не писал, его время пришло (утро / вечер) и не исчерпан
дневной бюджет на ИИ.
"""

from __future__ import annotations

import logging
import random
import re
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, Field

from . import rating
from .moderation import forget_teaser
from .models import Post, Profile, Status

log = logging.getLogger(__name__)

PURPOSE = "lenta_bot"
BOT_PREFIX = "bot:"
EVENING_HOUR = 15  # вечерние боты пишут с 15:00 по Флориде (вечерний проход конвейера — около 18:00)


@dataclass(frozen=True)
class Bot:
    key: str
    name: str
    city: str
    blog_title: str
    about: str
    evening: bool = False


BOTS = [
    Bot("pelican", "Пеликан Пётр", "Тампа", "Дайджест дня от Пеликана",
        "ИИ-автор TutFlorida. Каждый вечер коротко пересказывает главные новости Флориды за сутки "
        "по заметкам нашего сайта и спрашивает, что думаете вы.", evening=True),
    Bot("manatee", "Ламантина Маша", "Майами", "Лайфхаки для жизни во Флориде",
        "ИИ-автор TutFlorida. Каждое утро — один практический совет из наших гайдов: документы, "
        "машина, жильё, страховка, ураганы. Со ссылкой на гайд, где всё подробно."),
    Bot("flamingo", "Фламинго Фима", "Орландо", "Вопрос дня и куда сходить",
        "ИИ-автор TutFlorida. Каждое утро задаёт вопрос для обсуждения, а перед выходными "
        "рассказывает, куда сходить, по нашей афише."),
]
BY_KEY = {b.key: b for b in BOTS}

# Вопросы дня: по очереди, по номеру дня в году. Факты не нужны — только повод поговорить.
QUESTIONS = [
    "где во Флориде лучший пляж для семьи с маленькими детьми",
    "что больше всего удивило в первый год жизни во Флориде",
    "как вы готовитесь к сезону ураганов и что точно лежит в тревожном чемоданчике",
    "где найти вкусный хлеб и выпечку как дома",
    "какой совет вы бы дали тем, кто только переехал во Флориду",
    "как вы спасаетесь от летней жары и влажности",
    "любимый парк или природный заповедник во Флориде",
    "где ваши дети занимаются спортом или творчеством и довольны ли вы",
    "как вы учили английский уже взрослыми — что реально помогло",
    "лучшая поездка на выходные недалеко от дома",
    "какие флоридские фрукты вы полюбили",
    "как вы нашли хорошего семейного врача или стоматолога",
    "что сложнее всего было оформить после переезда — права, страховку, банк",
    "как вы относитесь к аллигаторам по соседству",
    "любимое место для рыбалки или наблюдения за природой",
    "какую русскую или украинскую традицию вы сохранили во Флориде",
    "что вы готовите, когда хочется вкуса детства",
    "кто ездит на работу на машине больше часа и как вы это выдерживаете",
    "как вы празднуете День благодарения — по-американски или по-своему",
    "лучший способ сэкономить на продуктах во Флориде",
    "какие флоридские привычки вы приобрели и не хотите от них отказываться",
    "где посмотреть закат — ваше любимое место",
    "что вы посоветуете посмотреть гостям, которые приезжают на неделю",
    "есть ли у вас сад или огород и что растёт во флоридском климате",
    "как дети привыкали к американской школе",
    "куда вы ходите, чтобы поговорить по-русски или по-украински",
    "какое ваше самое неожиданное знакомство с флоридской природой",
    "что вы делаете, когда отключают свет после шторма",
    "ваш любимый вид отдыха на воде: каяк, лодка, сапборд или просто пляж",
    "какое хобби вы нашли уже во Флориде",
]

SYSTEM = """\
Ты пишешь посты в «Ленту» сайта TutFlorida для русско- и украиноязычных жителей Флориды — от лица \
персонажа-талисмана. Тебя зовут {name}; ты ИИ-автор редакции, а не человек, и не притворяешься человеком: \
не выдумывай себе семью, работу, личные воспоминания и поездки. Тон — тёплый, живой, разговорный, \
как у доброго соседа в Facebook-группе, без канцелярита и без пафоса. Можно 1–2 эмодзи на весь пост, не больше.

Главные правила:
- Факты, цифры, даты, названия, цены — ТОЛЬКО из данных, которые даны в запросе. Ничего не добавляй от себя.
- Не давай юридических и медицинских советов сверх того, что сказано в данных.
- Без ссылок и адресов сайтов в тексте (ссылку на материал сайт добавит сам), без хэштегов.
- Без политики и без оценок политиков.
- Пиши по-русски. Абзацы разделяй пустой строкой.
- Если данных не хватает для хорошего поста — верни skip=true."""


class BotPost(BaseModel):
    skip: bool = Field(description="true, если данных мало и пост лучше не писать")
    title: str = Field(description="Короткий заголовок до 80 знаков; можно пусто")
    text: str = Field(description="Текст поста, 300–1200 знаков, абзацы через пустую строку")


@dataclass
class Task:
    user: str
    link_url: str = ""
    link_title: str = ""


# --- Учётки ботов ---------------------------------------------------------------

def ensure_bot(bot: Bot) -> Profile:
    User = get_user_model()
    user, created = User.objects.get_or_create(username=f"{BOT_PREFIX}{bot.key}")
    if created:
        user.set_unusable_password()
        user.save()
    profile, _ = Profile.objects.get_or_create(user=user, defaults={
        "name": bot.name, "city": bot.city, "blog_title": bot.blog_title, "about": bot.about,
        "is_bot": True, "bot_key": bot.key,
    })
    return profile


def ensure_bots() -> list[Profile]:
    return [ensure_bot(b) for b in BOTS]


# --- Что писать: данные с нашего сайта ------------------------------------------

def _abs(path: str) -> str:
    return path  # ссылки внутри сайта храним относительными: работают и на /uk/, и на локальной копии


def task_pelican(now) -> Task | None:
    from news.models import Article

    articles = list(Article.objects.published().filter(published_at__gte=now - timedelta(hours=24))
                    .order_by("-score", "-published_at")[:7])
    if len(articles) < 2:
        return None
    lines = [f"- {a.title}. {a.teaser}" for a in articles]
    return Task(
        user=("Напиши вечерний дайджест: что произошло во Флориде за сутки. Выбери 3–5 самых важных пунктов "
              "из списка, каждый — одной фразой своими словами, без новых подробностей. В конце — один вопрос "
              "читателям по самой обсуждаемой теме.\n\nЗаметки сайта за сутки:\n" + "\n".join(lines)),
        link_url=_abs(articles[0].get_absolute_url()), link_title=articles[0].title,
    )


SECTION_RE = re.compile(r"^## +(.+)$", re.MULTILINE)


def guide_section(body: str, rnd: random.Random) -> tuple[str, str]:
    """Случайный раздел гайда «## …» (заголовок, текст до 2500 знаков) без картинок и разметки таблиц."""
    parts = SECTION_RE.split(body)
    sections = [(parts[i].strip(), parts[i + 1].strip()) for i in range(1, len(parts) - 1, 2) if parts[i + 1].strip()]
    if not sections:
        return "", body[:2500]
    heading, text = rnd.choice(sections)
    text = re.sub(r"\[\[img:[^\]]*\]\]", "", text)
    return heading, text[:2500]


def task_manatee(now) -> Task | None:
    from guides.models import Guide

    used = set(Post.objects.filter(author__lenta_profile__bot_key="manatee").order_by("-created_at")
               .values_list("link_url", flat=True)[:30])
    guides = [g for g in Guide.objects.published().order_by("pk") if g.get_absolute_url() not in used] or \
        list(Guide.objects.published().order_by("pk"))
    if not guides:
        return None
    rnd = random.Random(now.date().toordinal())
    guide = rnd.choice(guides)
    heading, text = guide_section(guide.body, rnd)
    return Task(
        user=(f"Напиши утренний «лайфхак дня»: один практический совет для жизни во Флориде из раздела гайда. "
              f"Начни с сути совета, объясни, кому и зачем это нужно, и предложи прочитать гайд целиком. "
              f"Используй только факты из текста.\n\nГайд: {guide.title}\nРаздел: {heading}\n\n{text}"),
        link_url=_abs(guide.get_absolute_url()), link_title=guide.title,
    )


def task_flamingo(now) -> Task | None:
    from events.models import Event

    local = timezone.localtime(now)
    if local.weekday() in (3, 4):  # четверг, пятница — афиша на выходные
        days = 6 - local.weekday()
        events = list(Event.objects.published().upcoming().filter(starts_on__lte=local.date() + timedelta(days=days))[:5])
        if events:
            lines = [f"- {e.title}: {e.starts_on:%d.%m}{' ' + e.starts_at.strftime('%H:%M') if e.starts_at else ''}, "
                     f"{e.venue}, {e.city}; цена: {e.price or 'не указана'}" for e in events]
            return Task(
                user=("Напиши пост «Куда сходить на выходных»: коротко про 2–4 события из списка (что, где, когда), "
                      "без выдуманных подробностей, и спроси читателей, куда собираются они.\n\nСобытия из нашей "
                      "афиши:\n" + "\n".join(lines)),
                link_url="/afisha/", link_title="Афиша: куда сходить во Флориде",
            )
    question = QUESTIONS[local.date().toordinal() % len(QUESTIONS)]
    return Task(user=(f"Напиши «вопрос дня» для обсуждения в ленте. Тема: {question}. Коротко (300–600 знаков) "
                      f"объясни, почему это интересно, и задай вопрос читателям. Пусть ответить захочется каждому. "
                      f"Без фактов и цифр."))


TASKS = {"pelican": task_pelican, "manatee": task_manatee, "flamingo": task_flamingo}


# --- Запуск ---------------------------------------------------------------------

def posted_today(profile: Profile, now) -> bool:
    start = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    return Post.objects.filter(author=profile.user, created_at__gte=start).exists()


def run_bot(bot: Bot, *, now=None, force: bool = False) -> Post | None:
    """Пишет пост одного бота. None — время не пришло, уже писал, нет данных или бюджета."""
    from pipeline import ai
    from pipeline.budget import current_budget

    now = now or timezone.now()
    profile = ensure_bot(bot)
    if not force:
        if posted_today(profile, now) or (bot.evening and timezone.localtime(now).hour < EVENING_HOUR):
            return None
    if current_budget().money_exceeded:
        log.info("Бот %s: исчерпан дневной бюджет на ИИ", bot.key)
        return None
    task = TASKS[bot.key](now)
    if task is None:
        return None
    result = ai.ask(purpose=PURPOSE, model=settings.AI_WRITER_MODEL, system=SYSTEM.format(name=bot.name),
                    user=task.user, output=BotPost, max_tokens=1500)
    text = (result.text or "").strip()
    if result.skip or len(text) < 80:
        return None
    with transaction.atomic():
        post = Post.objects.create(
            author=profile.user, title=result.title.strip()[:120], text=text[:5000], status=Status.APPROVED,
            violation="none", reason="Пост ИИ-автора редакции", moderated_at=now, created_at=now,
            link_url=task.link_url[:300], link_title=task.link_title[:200],
        )
    rating.recalc(profile.user)
    forget_teaser()
    return post


def run_bots(say=None, *, force: bool = False, only: str | None = None, now=None) -> int:
    from pipeline import ai

    done = 0
    for bot in BOTS:
        if only and bot.key != only:
            continue
        try:
            post = run_bot(bot, now=now, force=force)
        except ai.AIError as exc:
            if say:
                say(f"Лента: бот {bot.name} — сбой ИИ: {exc}")
            continue
        if post:
            done += 1
            if say:
                say(f"Лента: {bot.name} опубликовал пост #{post.pk}")
    return done
