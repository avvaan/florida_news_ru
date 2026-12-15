"""«Новогодняя ёлка-пикник» в Sanlando Park (Алтамонте-Спрингс), 26.12.2026, по событию организаторов в Facebook.

Картинка — афиша организаторов «Новогодний экспресс чудес 2027», лежит в static/events/.

Заявка организаторов через форму в афишу не попала (вероятно, её съела ловушка для ботов — поле «Компания»,
которое заполнял автозаполнитель Chrome). Добавляет редакция. Если ёлка на эту дату уже есть в афише
(организатор подал заявку ещё раз), второй раз не добавляем.
"""

from datetime import date, time

from django.db import migrations
from django.utils import timezone

from core.text import make_slug

DAY = date(2026, 12, 26)
TITLE = "Новогодняя ёлка-пикник"
CITY = "Алтамонте-Спрингс"
IMAGE = "https://tutflorida.com/static/events/novogodniy-ekspress-chudes.jpg"
SLUG = make_slug(f"{TITLE} {CITY} {DAY:%Y-%m-%d}", max_length=110)

DESCRIPTION = (
    "Новогодний праздник в парке для русскоязычных жителей Орландо и окрестностей. Будут Дед Мороз, Снегурочка "
    "и их друзья, развлечения для детей, бесплатные подарки и пицца, можно поиграть в шахматы; в парке есть "
    "баскетбольные, теннисные и волейбольная площадки. С 11:00 до 14:00, павильон № 3.\n\n"
    "Вход бесплатный. Подарков ограниченное количество: чтобы получить подарок, заранее зарегистрируйтесь "
    "и заполните waiver на сайте организаторов.\n\n"
    "Организаторы — 51 State Insurance вместе с NEO Surgical Group, «ДТП Америка» и CFL Diagnostic."
)


def add_event(apps, schema_editor):
    Event = apps.get_model("events", "Event")
    if Event.objects.filter(starts_on=DAY, title__icontains="ёлк").exclude(slug=SLUG).exists():
        return
    Event.objects.update_or_create(slug=SLUG, defaults={
        "status": "approved", "title": TITLE, "description": DESCRIPTION,
        "starts_on": DAY, "starts_at": time(11), "ends_on": None,
        "venue": "Sanlando Park, Pavilion #3", "address": "401 W Highland St, Altamonte Springs, FL 32714",
        "city": CITY, "region": apps.get_model("news", "Region").objects.filter(slug="orlando").first(),
        "price": "Бесплатно, нужна регистрация", "url": "https://newyear.51stateinsurance.com/",
        "organizer": "51 State Insurance",
        "contact_name": "51 State Insurance", "contact_email": "russianflorida@yahoo.com",
        "violation": "none", "reason": "Добавлено редакцией по событию в Facebook (facebook.com/events/2750787895362133)",
        "moderated_at": timezone.now(),
        "image_url": IMAGE, "image_status": "published",
        "image_note": "Афиша организаторов «Новогодний экспресс чудес 2027», добавила редакция",
    })


def remove_event(apps, schema_editor):
    apps.get_model("events", "Event").objects.filter(slug=SLUG).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("events", "0010_event_from_agent"),
        ("news", "0012_article_cover_manual"),
    ]

    operations = [migrations.RunPython(add_event, remove_event)]
