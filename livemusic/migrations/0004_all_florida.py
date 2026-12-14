"""«Живая музыка» — по всей Флориде: часть штата у города, новые города, жанр «фолк и этническая».

Заведений здесь нет: только справочник городов (центр города — для «Рядом со мной» у мест без координат).
"""

import hashlib

from django.db import migrations, models

# slug, по-русски, по-английски, «где?», по-украински, «де?» (укр.), широта, долгота, часть штата.
CITIES = [
    # Центральная Флорида (первые 15 городов уже есть — им только часть штата)
    ("maitland", "Мейтленд", "Maitland", "в Мейтленде", "Мейтленд", "у Мейтленді", 28.6278, -81.3631, "tsentr"),
    ("casselberry", "Кассельберри", "Casselberry", "в Кассельберри", "Кассельберрі", "у Кассельберрі", 28.6778, -81.3279,
     "tsentr"),
    ("windermere", "Уиндермир", "Windermere", "в Уиндермире", "Віндермір", "у Віндермірі", 28.4956, -81.5348, "tsentr"),
    ("celebration", "Селебрейшн", "Celebration", "в Селебрейшне", "Селебрейшн", "у Селебрейшні", 28.3253, -81.5334,
     "tsentr"),
    ("mount-dora", "Маунт-Дора", "Mount Dora", "в Маунт-Доре", "Маунт-Дора", "у Маунт-Дорі", 28.8025, -81.6445, "tsentr"),
    ("melbourne", "Мельбурн", "Melbourne", "в Мельбурне", "Мельбурн", "у Мельбурні", 28.0836, -80.6081, "tsentr"),
    ("cocoa-beach", "Коко-Бич", "Cocoa Beach", "в Коко-Бич", "Коко-Біч", "у Коко-Біч", 28.3200, -80.6076, "tsentr"),
    # Южная Флорида
    ("miami", "Майами", "Miami", "в Майами", "Маямі", "у Маямі", 25.7617, -80.1918, "yug"),
    ("miami-beach", "Майами-Бич", "Miami Beach", "в Майами-Бич", "Маямі-Біч", "у Маямі-Біч", 25.7907, -80.1300, "yug"),
    ("sunny-isles-beach", "Санни-Айлс-Бич", "Sunny Isles Beach", "в Санни-Айлс-Бич", "Санні-Айлс-Біч",
     "у Санні-Айлс-Біч", 25.9429, -80.1234, "yug"),
    ("aventura", "Авентура", "Aventura", "в Авентуре", "Авентура", "в Авентурі", 25.9565, -80.1392, "yug"),
    ("hallandale-beach", "Халландейл-Бич", "Hallandale Beach", "в Халландейл-Бич", "Галландейл-Біч",
     "у Галландейл-Біч", 25.9812, -80.1484, "yug"),
    ("hollywood", "Голливуд", "Hollywood", "в Голливуде", "Голлівуд", "у Голлівуді", 26.0112, -80.1495, "yug"),
    ("fort-lauderdale", "Форт-Лодердейл", "Fort Lauderdale", "в Форт-Лодердейле", "Форт-Лодердейл", "у Форт-Лодердейлі",
     26.1224, -80.1373, "yug"),
    ("boca-raton", "Бока-Ратон", "Boca Raton", "в Бока-Ратоне", "Бока-Ратон", "у Бока-Ратоні", 26.3683, -80.1289, "yug"),
    ("delray-beach", "Делрей-Бич", "Delray Beach", "в Делрей-Бич", "Делрей-Біч", "у Делрей-Біч", 26.4615, -80.0728, "yug"),
    ("west-palm-beach", "Уэст-Палм-Бич", "West Palm Beach", "в Уэст-Палм-Бич", "Вест-Палм-Біч", "у Вест-Палм-Біч",
     26.7153, -80.0534, "yug"),
    ("key-west", "Ки-Уэст", "Key West", "в Ки-Уэсте", "Кі-Вест", "у Кі-Весті", 24.5551, -81.7800, "yug"),
    # Тампа и западное побережье
    ("tampa", "Тампа", "Tampa", "в Тампе", "Тампа", "у Тампі", 27.9506, -82.4572, "zapad"),
    ("st-petersburg", "Сент-Питерсберг", "St. Petersburg", "в Сент-Питерсберге", "Сент-Пітерсберг",
     "у Сент-Пітерсберзі", 27.7676, -82.6403, "zapad"),
    ("clearwater", "Клируотер", "Clearwater", "в Клируотере", "Клірвотер", "у Клірвотері", 27.9659, -82.8001, "zapad"),
    ("lakeland", "Лейкленд", "Lakeland", "в Лейкленде", "Лейкленд", "у Лейкленді", 28.0395, -81.9498, "zapad"),
    ("sarasota", "Сарасота", "Sarasota", "в Сарасоте", "Сарасота", "у Сарасоті", 27.3364, -82.5307, "zapad"),
    ("fort-myers", "Форт-Майерс", "Fort Myers", "в Форт-Майерсе", "Форт-Маєрс", "у Форт-Маєрсі", 26.6406, -81.8723,
     "zapad"),
    ("naples", "Нейплс", "Naples", "в Нейплсе", "Нейплс", "у Нейплсі", 26.1420, -81.7948, "zapad"),
    # Северная Флорида
    ("jacksonville", "Джексонвилл", "Jacksonville", "в Джексонвилле", "Джексонвілл", "у Джексонвіллі", 30.3322, -81.6557,
     "sever"),
    ("jacksonville-beach", "Джексонвилл-Бич", "Jacksonville Beach", "в Джексонвилл-Бич", "Джексонвілл-Біч",
     "у Джексонвілл-Біч", 30.2947, -81.3931, "sever"),
    ("st-augustine", "Сент-Огастин", "St. Augustine", "в Сент-Огастине", "Сент-Огастін", "у Сент-Огастіні", 29.9012,
     -81.3124, "sever"),
    ("gainesville", "Гейнсвилл", "Gainesville", "в Гейнсвилле", "Гейнсвілл", "у Гейнсвіллі", 29.6516, -82.3248, "sever"),
    ("ocala", "Окала", "Ocala", "в Окале", "Окала", "в Окалі", 29.1872, -82.1401, "sever"),
    ("tallahassee", "Таллахасси", "Tallahassee", "в Таллахасси", "Таллахассі", "у Таллахассі", 30.4383, -84.2807, "sever"),
    ("pensacola", "Пенсакола", "Pensacola", "в Пенсаколе", "Пенсакола", "у Пенсаколі", 30.4213, -87.2169, "sever"),
    ("destin", "Дестин", "Destin", "в Дестине", "Дестін", "у Дестіні", 30.3935, -86.4958, "sever"),
    ("panama-city-beach", "Панама-Сити-Бич", "Panama City Beach", "в Панама-Сити-Бич", "Панама-Сіті-Біч",
     "у Панама-Сіті-Біч", 30.1766, -85.8055, "sever"),
]
# Порядок в списках: Центральная (уже 10…150, новые — с 160), Южная — с 300, западное побережье — с 500, север — с 700.
ORDER_START = {"tsentr": 160, "yug": 300, "zapad": 500, "sever": 700}


def source_hash(*values) -> str:
    return hashlib.sha1("\x00".join(values).encode()).hexdigest()[:16]


def seed(apps, schema_editor):
    City = apps.get_model("livemusic", "City")
    counters = dict(ORDER_START)
    for slug, name, name_en, where, name_uk, where_uk, lat, lng, region in CITIES:
        City.objects.update_or_create(slug=slug, defaults={
            "name": name, "name_en": name_en, "name_locative": where, "name_uk": name_uk,
            "name_locative_uk": where_uk, "lat": lat, "lng": lng, "region": region, "order": counters[region],
            "uk_hash": source_hash(name, where),  # перевод уже есть — translate_content его не трогает
        })
        counters[region] += 10
    # Дейтона-Бич — на побережье, но ближе к Орландо: остаётся в Центральной (значение по умолчанию).


class Migration(migrations.Migration):

    dependencies = [
        ('livemusic', '0003_bot'),
    ]

    operations = [
        migrations.AddField(
            model_name='city',
            name='region',
            field=models.CharField(choices=[('yug', 'Южная Флорида'), ('tsentr', 'Центральная Флорида'), ('zapad', 'Тампа и западное побережье'), ('sever', 'Северная Флорида')], db_index=True, default='tsentr', max_length=8, verbose_name='часть штата'),
        ),
        migrations.AlterField(
            model_name='venue',
            name='genre',
            field=models.CharField(blank=True, choices=[('dzhaz', 'Джаз'), ('blyuz', 'Блюз'), ('rok', 'Рок'), ('kavery', 'Каверы и поп'), ('latino', 'Латиноамериканская'), ('akustika', 'Акустика'), ('kantri', 'Кантри'), ('fortepiano', 'Фортепиано'), ('folk', 'Фолк и этническая'), ('raznoe', 'Разные жанры'), ('drugoe', 'Другое')], db_index=True, help_text='Основной жанр. Неизвестно — оставьте пустым («не указано»)', max_length=12, verbose_name='жанр'),
        ),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
