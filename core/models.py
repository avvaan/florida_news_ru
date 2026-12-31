from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse

from core.i18n import Translatable, uk_field


class SiteSettings(models.Model):
    """Единственная запись с порогами, лимитами и переключателями."""

    min_score_to_write = models.PositiveSmallIntegerField(
        "порог важности для заметки", default=4,
        help_text="Сюжеты с оценкой ниже не идут в работу (0–10)",
    )
    publish_without_review = models.BooleanField(
        "публиковать всё без проверки", default=True,
        help_text="Все написанные заметки сразу идут на сайт и в Telegram, очередь «На проверку» не используется. "
        "Причина, по которой заметка попала бы в очередь, сохраняется в её карточке",
    )
    auto_publish_enabled = models.BooleanField(
        "автопубликация включена", default=True,
        help_text="Если выключить, всё идёт в очередь «На проверку»",
    )
    auto_publish_min_score = models.PositiveSmallIntegerField(
        "порог автопубликации", default=7,
        help_text="Обычные заметки с оценкой не ниже и чистой проверкой публикуются сами",
    )
    min_verifier_confidence = models.DecimalField(
        "мин. уверенность проверки", max_digits=3, decimal_places=2, default=Decimal("0.80"),
    )
    max_articles_per_day = models.PositiveSmallIntegerField(
        "публикаций в день", default=4,
        help_text="Пишем и публикуем самые важные; остальное отклоняется. Утренний проход берёт не больше "
        "половины, вечерний — остаток. Срочное (ураган, эвакуация) публикуется сверх лимита",
    )
    max_business_per_day = models.PositiveSmallIntegerField(
        "бизнес-заметок в день", default=1,
        help_text="Свой лимит раздела «Бизнес: акции и сделки», не входит в «публикаций в день». "
        "Утром — не больше половины, вечером — остаток",
    )
    max_per_topic_per_day = models.PositiveSmallIntegerField(
        "заметок одной темы в день", default=2,
        help_text="Чтобы лента была разноплановой: несрочных заметок одной темы в день не больше этого числа "
        "(погода и ЧП считаются одной темой). Освободившиеся места занимают другие темы",
    )
    max_buzz_per_day = models.PositiveSmallIntegerField(
        "резонансных историй в день", default=2,
        help_text="Сверх «публикаций в день» и лимита темы: скандалы, громкие расследования и необычные случаи, "
        "которые обсуждает Флорида, даже если по важности они не прошли бы отбор. Утром — не больше половины, "
        "вечером — остаток. 0 — не брать",
    )
    min_buzz_score = models.PositiveSmallIntegerField(
        "порог резонанса", default=7, validators=[MaxValueValidator(10)],
        help_text="Резонансной считается история, которой ИИ поставил резонанс (0–10) не ниже этого",
    )
    urgent_per_topic_12h = models.PositiveSmallIntegerField(
        "срочных одной темы за 12 часов", default=3,
        help_text="Затяжное событие (наводнение, шторм) не заполняет ленту: следующие срочные заметки "
        "той же темы идут как обычные — в общий лимит и лимит темы",
    )
    min_article_words = models.PositiveSmallIntegerField(
        "минимум слов в заметке", default=400,
        help_text="Несрочная заметка короче этого не публикуется сама, даже с «публиковать всё без проверки», — "
        "уходит на проверку: допишите или отклоните. Короткие заметки закрыты от поисковиков",
    )
    default_author = models.ForeignKey(
        "Author", verbose_name="редактор по умолчанию", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+",
        help_text="Ставится автором новых заметок: имя в подписи и в разметке NewsArticle. "
        "Работает, только если у автора отмечено «показывать на сайте»",
    )
    ai_budget_per_day_usd = models.DecimalField(
        "бюджет на ИИ в день, $", max_digits=7, decimal_places=2, default=Decimal("3.00"),
        help_text="При превышении пишем только срочное",
    )
    max_items_per_source = models.PositiveSmallIntegerField(
        "макс. новостей с одного фида за проход", default=30,
    )
    cluster_window_hours = models.PositiveSmallIntegerField(
        "окно склейки сюжетов, часов", default=48,
    )
    cluster_similarity = models.DecimalField(
        "порог похожести заголовков", max_digits=3, decimal_places=2, default=Decimal("0.45"),
        help_text="Коэффициент Жаккара по словам заголовка: 0.45 — разумно, выше — строже",
    )

    telegram_enabled = models.BooleanField(
        "отправлять в Telegram", default=False,
        help_text="Пока выключено — посты только пишутся в лог (dry-run)",
    )
    telegram_channel_url = models.URLField(
        "ссылка на канал", blank=True, help_text="Для кнопки «Подписаться» на сайте"
    )

    adsense_enabled = models.BooleanField("Google AdSense", default=False)
    adsense_client = models.CharField("AdSense client id", max_length=60, blank=True)

    contact_email = models.EmailField("e-mail редакции", blank=True, default="info@tutflorida.com")
    newsletter_postal_address = models.CharField(
        "почтовый адрес для рассылки", max_length=200, blank=True, db_default="",
        help_text="Стоит в подвале каждого письма подписчикам — этого требует закон CAN-SPAM. "
        "Например: CITRUSTACK LLC, 123 Main St, Miami, FL 33101. Пусто — в письме только название компании",
    )

    signals_perplexity_enabled = models.BooleanField(
        "сигналы: Perplexity", default=False, help_text="Поиск по сети. Нужен PERPLEXITY_API_KEY")
    signals_grok_enabled = models.BooleanField(
        "сигналы: Grok (X)", default=False, help_text="Поиск по X. Нужен XAI_API_KEY")
    signals_telegram_enabled = models.BooleanField(
        "сигналы: Telegram", default=False,
        help_text="Публичные каналы из «Источников сигналов». Нужны TG_API_ID, TG_API_HASH, TG_SESSION")
    signals_max_per_source = models.PositiveSmallIntegerField(
        "сигналов с источника за раз", default=15, validators=[MinValueValidator(1), MaxValueValidator(50)])

    # Уполномоченный агент по DMCA (17 U.S.C. §512(c)) — точно как в записи в Copyright Office.
    dmca_agent_name = models.CharField("агент DMCA: имя", max_length=120, blank=True, default="John Suvorov")
    dmca_agent_address = models.TextField("агент DMCA: почтовый адрес", blank=True,
                                          help_text="Точно как в записи агента в Copyright Office")
    dmca_agent_phone = models.CharField("агент DMCA: телефон", max_length=40, blank=True)
    dmca_agent_email = models.EmailField("агент DMCA: e-mail", blank=True)

    featured_article = models.ForeignKey(
        "news.Article", verbose_name="материал справа от главной темы", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
        help_text="Карточка с картинкой над «Самым важным за сутки» на главной. Показывается, пока заметка "
                  "опубликована и не наступил срок ниже; пусто — карточки нет",
    )
    featured_until = models.DateTimeField(
        "показывать до", null=True, blank=True, help_text="Пусто — пока не уберут вручную",
    )

    # Вопросы чужих ИИ-агентов к /ask (agents/ask.py): свой выключатель и свой дневной потолок, отдельно от
    # бюджета конвейера новостей.
    ask_enabled = models.BooleanField(
        "/ask: отвечать ИИ-агентам", default=False, db_default=False,
        help_text="Ответы на вопросы обычным языком (/ask и инструмент ask в MCP) с помощью модели. Выключено — "
                  "агенты получают «временно недоступно», остальные инструменты MCP работают",
    )
    ask_budget_per_day_usd = models.DecimalField(
        "/ask: потолок расходов в день, $", max_digits=6, decimal_places=2, default=Decimal("1.00"),
        db_default=Decimal("1.00"),
        help_text="Дальше — «попробуйте завтра». В бюджет конвейера новостей эти расходы не входят",
    )
    ask_per_ip_per_day = models.PositiveSmallIntegerField(
        "/ask: вопросов в день с одного адреса", default=60, db_default=60,
    )

    class Meta:
        verbose_name = "настройки"
        verbose_name_plural = "настройки"

    def __str__(self):
        return "Настройки сайта и конвейера"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls) -> "SiteSettings":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class Page(Translatable):
    """Статические страницы: «О проекте», «Реклама», «Контакты» и т.п."""

    slug = models.SlugField("адрес", unique=True)
    title = models.CharField("заголовок", max_length=120)
    body = models.TextField("текст", help_text="Абзацы через пустую строку. Можно простой HTML.")
    in_footer = models.BooleanField("в подвале", default=True)
    order = models.PositiveSmallIntegerField("порядок", default=0)
    updated_at = models.DateTimeField(auto_now=True)

    # Украинский перевод (см. core/i18n.py)
    TRANSLATED = ("title", "body")
    title_uk = uk_field(title)
    body_uk = uk_field(body)

    class Meta:
        ordering = ["order"]
        verbose_name = "страница"
        verbose_name_plural = "страницы"

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        if self.slug == "about":
            return reverse("core-about")
        return reverse("core-page", args=[self.slug])


class Author(Translatable):
    """Автор или редактор. Заполняется в админке; на сайте видны только включённые."""

    name = models.CharField("имя", max_length=120)
    slug = models.SlugField("адрес (латиница)", unique=True)
    role = models.CharField("должность", max_length=120, blank=True)
    bio = models.TextField("коротко о себе", blank=True)
    photo = models.ImageField("фото", upload_to="authors/", blank=True)
    email = models.EmailField("e-mail для читателей", blank=True)
    links = models.TextField(
        "профили", blank=True,
        help_text="Ссылки на профили в соцсетях, LinkedIn, другие публикации — по одной в строке. "
        "Видны на странице автора и в разметке (sameAs)",
    )
    is_active = models.BooleanField("показывать на сайте", default=False)
    order = models.PositiveSmallIntegerField("порядок", default=0)

    # Украинский перевод (см. core/i18n.py)
    TRANSLATED = ("role", "bio")
    role_uk = uk_field(role)
    bio_uk = uk_field(bio)

    class Meta:
        ordering = ["order", "name"]
        verbose_name = "автор / редактор"
        verbose_name_plural = "авторы и редакторы"

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("core-author", args=[self.slug])

    @property
    def photo_url(self) -> str:
        """Адрес фото, если файл действительно лежит в хранилище, иначе пусто.

        Запись о фото переживает сам файл: его загрузили на прежнем хостинге, а на новый диск не перенесли —
        и на «О проекте» и на странице автора висела битая картинка (404). Шаблон в этом случае показывает
        запасную (static/img/author.svg), а в разметку фото не попадает.
        """
        if not self.photo:
            return ""
        try:
            return self.photo.url if self.photo.storage.exists(self.photo.name) else ""
        except Exception:  # хранилище недоступно — страница всё равно должна открыться
            return ""

    @property
    def link_list(self) -> list[str]:
        return [line.strip() for line in self.links.splitlines() if line.strip().startswith(("http://", "https://"))]
