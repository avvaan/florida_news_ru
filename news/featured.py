"""Избранные события для блока «Куда сходить» на главной и в рубрике «Афиша и события».

Список ведётся вручную: новое событие — новая запись, картинки — в static/events/
({image}-960.webp, {image}-480.webp и {image}.jpg 1200×630 для страницы события и соцсетей).
Само событие с разметкой Event — в афише (приложение events), карточки ведут на его страницу.
Событие показывается до конца дня окончания, потом скрывается само.
Тексты карточек — через gettext_lazy: на украинской версии их перевод берётся из locale/uk.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


@dataclass(frozen=True)
class FeaturedEvent:
    key: str
    title: str
    teaser: str
    day: date
    starts: time | None  # None — время не объявлено
    ends: time | None
    venue: str
    address: str
    city: str
    price: str
    url: str
    tickets_url: str  # пусто — билетов нет, кнопка ведёт на сайт события
    image: str
    image_alt: str
    tag: str
    slug: str  # событие в афише /afisha/<slug>/ (events/migrations/0003_festivals_2027.py)
    recommended: bool = False  # плашка «Рекомендуем»; такие события стоят в блоке первыми
    cta: str = ""  # подпись кнопки, если «Билеты и программа» / «Программа» не подходят

    @property
    def page_url(self) -> str:
        return reverse("events:detail", args=[self.slug])

    @property
    def image_static(self) -> str:
        return f"events/{self.image}"


EVENTS = [
    FeaturedEvent(
        key="slavic-food-fest-2027",
        title=_("Фестиваль славянской еды"),
        teaser=_("Борщ, блины, шашлык, квас и чай из самовара, живая народная музыка и танцы — "
                 "семейный праздник на целый день."),
        day=date(2027, 2, 27), starts=time(10), ends=time(20),
        venue="Reiter Park", address="311 W Warren Ave", city=_("Лонгвуд"),
        price=_("Вход бесплатный"),
        url="https://slavicfoodfestival.com/ru/", tickets_url="",  # вход бесплатный, билетов нет
        image="slavic-food-fest", image_alt=_("Танцоры в народных костюмах на Slavic Food Festival"),
        tag=_("Еда и музыка"), slug="festival-slavyanskoy-edy-2027-02-27",
    ),
    FeaturedEvent(
        key="georgian-festival-2027",
        title=_("Фестиваль грузинской культуры"),
        teaser=_("Хачапури, хинкали, мцвади и грузинское вино, многоголосие и народные танцы, "
                 "концерт Trio Mandili."),
        day=date(2027, 5, 8), starts=time(10), ends=time(20),
        venue="German American Society", address="381 Orange Lane", city=_("Касселберри"),
        price=_("Вход $20, дети 5–12 лет — $10, до 5 лет — бесплатно"),
        url="https://georgianfestival.com/ru/", tickets_url="https://georgianfestival.com/ru/tickets/",
        image="georgian-festival", image_alt=_("Trio Mandili в грузинских костюмах"),
        tag=_("Концерт Trio Mandili"), slug="festival-gruzinskoy-kultury-2027-05-08",
    ),
    FeaturedEvent(
        key="po-shchuchemu-veleniyu-2026",
        title=_("«По щучьему велению» — новогодний спектакль для всей семьи"),
        teaser=_("Музыкальная сказка от Musical Traditions: Емеля, волшебная щука, живая музыка и костюмы "
                 "ручной работы, а после спектакля — Дед Мороз, Снегурочка, игры и подарки для детей."),
        day=date(2026, 12, 19), starts=None, ends=None,
        venue="William Beardall Senior Center", address="800 S Delaney Ave", city=_("Орландо"),
        price=_("Детский билет $35, взрослый $25, подарок $20; есть семейные пакеты"),
        url="https://www.canva.com/design/DAHXLSxyx8U/uendstZqgOEvkhzameiYdg/view",
        tickets_url="https://www.canva.com/design/DAHXLSxyx8U/uendstZqgOEvkhzameiYdg/view",
        image="po-shchuchemu-veleniyu", image_alt=_("Актёры в костюмах героев сказки «По щучьему велению»"),
        tag=_("Детям и семьям"), slug="po-shchuchemu-veleniyu-muzykalnyy-novogodniy-spektakl-dlya-vsey-semi-2026-12-19",
    ),
    FeaturedEvent(
        key="elka-piknik-2026",
        title=_("Новогодняя ёлка-пикник"),
        teaser=_("Дед Мороз, Снегурочка и развлечения для детей, бесплатные подарки и пицца, шахматы и спортивные "
                 "площадки в парке. Подарки — по предварительной регистрации, их количество ограничено."),
        day=date(2026, 12, 26), starts=time(11), ends=time(14),
        venue="Sanlando Park", address="401 W Highland St", city=_("Алтамонте-Спрингс"),
        price=_("Вход бесплатный"),
        url="https://newyear.51stateinsurance.com/", tickets_url="",  # вход свободный, регистрация — за подарками
        image="novogodniy-ekspress-chudes",
        image_alt=_("Афиша «Новогодний экспресс чудес 2027»: поезд Деда Мороза с подарками"),
        tag=_("Детям и семьям"), slug="novogodnyaya-yolka-piknik-altamonte-springs-2026-12-26",
        recommended=True, cta=_("Регистрация на подарки"),
    ),
]

# Порядок в блоке: сначала рекомендуемые, потом фестивали (по дате), потом остальное (по дате).
FESTIVAL_KEYS = {"slavic-food-fest-2027", "georgian-festival-2027"}


def slugs() -> set[str]:
    return {e.slug for e in EVENTS}


def upcoming(today: date | None = None) -> list[FeaturedEvent]:
    today = today or timezone.localdate()
    return sorted((e for e in EVENTS if e.day >= today), key=lambda e: (not e.recommended, e.key not in FESTIVAL_KEYS, e.day))
