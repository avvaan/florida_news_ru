"""Настройки проекта «TutFlorida».

Все секреты и всё, что отличается между локальной машиной и продом,
читается из переменных окружения (см. .env.example).
"""

import os
import sys
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


# В тестах (pytest) по умолчанию включаем DEBUG: dev-ключ и обычное хранилище статики.
TESTING = "pytest" in sys.modules
DEBUG = env_bool("DJANGO_DEBUG", TESTING)
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or (
    "dev-insecure-key-change-me" if DEBUG else None
)
if not SECRET_KEY:
    raise RuntimeError("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is off")

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
if render_host := os.environ.get("RENDER_EXTERNAL_HOSTNAME"):
    ALLOWED_HOSTS.append(render_host)
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")
CSRF_FAILURE_VIEW = "core.views.csrf_failure"

# Публичный адрес сайта — нужен для ссылок в Telegram, sitemap и canonical.
# Канонический адрес сайта: canonical, og:url, JSON-LD, sitemap, RSS, robots.txt, ссылки в Telegram.
SITE_URL = os.environ.get("SITE_URL", "http://localhost:8000" if DEBUG else "https://tutflorida.com").rstrip("/")
if ".onrender.com" in SITE_URL:  # служебный адрес Render никогда не бывает каноническим
    SITE_URL = "https://tutflorida.com"
CANONICAL_HOST = SITE_URL.split("://", 1)[-1].split("/", 1)[0]
# Запросы на эти хосты получают 301 на SITE_URL с тем же путём (кроме проверки здоровья):
# служебный адрес Render, www-вариант и прежний домен florida-ru.com (оставлен на год после переезда на
# tutflorida.com в ноябре 2026, чтобы старые ссылки и рейтинг перешли на новый адрес).
REDIRECT_TO_CANONICAL_SUFFIXES = (".onrender.com", "florida-ru.com", f"www.{CANONICAL_HOST}")
HEALTHCHECK_PATH = "/healthz"
SITE_NAME = "TutFlorida"
# Мета-тег подтверждения сайта в Google Search Console (только значение content="…").
# Search Console выдаёт для DNS строку «google-site-verification=КОД», а мета-тегу нужен только КОД:
# приставку срезаем, иначе подтверждение через HTML-тег не проходит.
GOOGLE_SITE_VERIFICATION = os.environ.get("GOOGLE_SITE_VERIFICATION", "").strip().removeprefix(
    "google-site-verification=").strip()
# Подтверждение домена для официального реестра MCP: строка «v=MCPv1; k=ed25519; p=…» (docs/AI_AGENTS.md).
MCP_REGISTRY_AUTH = os.environ.get("MCP_REGISTRY_AUTH", "").strip()

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sitemaps",
    "django.contrib.humanize",
    "core",
    "news",
    "sources",
    "pipeline",
    "social",
    "guides",
    "places",
    "ads",
    "stats",
    "directory",
    "events",
    "classifieds",
    "comments",
    "gallery",
    "hubs",
    "kids",
    "livemusic",
    "food",
    "cinema",
    "immigration",
    "agents",
    "lenta",
    "experts",
    "inbox",
    "outreach",
    "newsletter",
    "rest_framework",
    "rest_framework.authtoken",
    "drf_spectacular",
    "api",
]

# Заявки бизнесов в справочник: True — проверять ИИ прямо в запросе (тесты), иначе в фоновом потоке.
DIRECTORY_MODERATION_SYNC = env_bool("DIRECTORY_MODERATION_SYNC")

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "core.middleware.CanonicalHostMiddleware",  # florida-ru.com, www, *.onrender.com → 301 на tutflorida.com
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # Сжатие HTML/XML/JSON до отправки в Cloudflare: канал домашнего сервера узкий. Ниже WhiteNoise — статику
    # тот отдаёт сам, уже сжатой при сборке, и сюда она не доходит. Выше всех, кто меняет ответ: сжимает готовый.
    "core.middleware.TextGZipMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",  # /uk/… — украинская версия, без префикса — русская
    "core.middleware.PreferredLanguageMiddleware",  # украинский браузер → та же страница на /uk/
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.site",
                "lenta.context_processors.member",
                "experts.context_processors.experts",
                "core.context_processors.languages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600,
    )
}

# Кэш — таблица django_cache в той же базе (создаёт миграция core 0021). Он общий для всех процессов
# gunicorn и для команд, запущенных через docker compose exec/run: на нём держатся лимиты (показы контактов
# и правки объявлений, сигналы статистики), редкие задачи («не чаще раза в час») и кэш sitemap. Кэш в памяти
# процесса (по умолчанию в Django) тут не годится: у каждого из шести процессов он свой, и лимит
# «10 в час» превращался бы в «до 60 в час». Redis не нужен: записей мало, база рядом.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "django_cache",
        "OPTIONS": {"MAX_ENTRIES": 20000},
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "ru"
# Русский — основной язык (адреса без префикса), украинский — /uk/… Строки интерфейса пишутся
# по-русски, перевод — в locale/uk/LC_MESSAGES/django.po; контент — поля *_uk (см. core/i18n.py).
LANGUAGES = [("ru", "Русский"), ("uk", "Українська")]
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = "America/New_York"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(os.environ.get("MEDIA_ROOT", BASE_DIR / "media"))

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "core.storage.ForgivingManifestStorage"
        )
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", True)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
}

# --- Сбор новостей -----------------------------------------------------------

FETCH_USER_AGENT = os.environ.get(
    "FETCH_USER_AGENT",
    f"TutFloridaBot/1.0 (+{SITE_URL}/about/)",
)
FETCH_TIMEOUT = int(os.environ.get("FETCH_TIMEOUT", "20"))
# После скольких ошибок подряд источник помечается как сломанный.
SOURCE_MAX_FAILURES = 3

# --- ИИ ----------------------------------------------------------------------

# Провайдер: "deepseek" (по умолчанию) или "anthropic".
AI_PROVIDER = os.environ.get("AI_PROVIDER", "deepseek").strip().lower()

DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")

# Модели по умолчанию для каждого провайдера. Названия моделей DeepSeek меняются —
# сверьте их командой `python manage.py check_ai` и при необходимости задайте через env.
_DEFAULT_MODELS = {
    "deepseek": {"classifier": "deepseek-flash", "writer": "deepseek-v4-pro"},
    "anthropic": {"classifier": "claude-haiku-4-5", "writer": "claude-sonnet-5"},
}.get(AI_PROVIDER, {"classifier": "", "writer": ""})
AI_CLASSIFIER_MODEL = os.environ.get("AI_CLASSIFIER_MODEL") or _DEFAULT_MODELS["classifier"]
# Проверка дублей перед публикацией: Claude Haiku, если есть ключ Anthropic, иначе модель отбора.
AI_DEDUP_PROVIDER = (os.environ.get("AI_DEDUP_PROVIDER") or ("anthropic" if ANTHROPIC_API_KEY else AI_PROVIDER)).lower()
AI_DEDUP_MODEL = os.environ.get("AI_DEDUP_MODEL") or (
    "claude-haiku-5-5" if AI_DEDUP_PROVIDER == "anthropic" else AI_CLASSIFIER_MODEL
)
AI_WRITER_MODEL = os.environ.get("AI_WRITER_MODEL") or _DEFAULT_MODELS["writer"]
AI_VERIFIER_MODEL = os.environ.get("AI_VERIFIER_MODEL") or AI_CLASSIFIER_MODEL
# Иммиграционный помощник (/immigration/): дешёвая модель для разбора вопроса и ответа по найденным фрагментам.
IMMIGRATION_AI_MODEL = os.environ.get("IMMIGRATION_AI_MODEL") or AI_CLASSIFIER_MODEL
# Перевод контента на украинский (core/translation.py). Пусто — модель отбора: перевод ru→uk ей по силам.
AI_TRANSLATOR_MODEL = os.environ.get("AI_TRANSLATOR_MODEL") or AI_CLASSIFIER_MODEL
# Сколько долларов в день можно потратить на перевод (кроме срочного перевода свежих заметок).
AI_TRANSLATE_BUDGET_PER_DAY = os.environ.get("AI_TRANSLATE_BUDGET_PER_DAY", "1.00")
# Бот «Живой музыки» (livemusic_collect, раз в день утром): сколько долларов в день он может потратить
# на чтение сайтов заведений ИИ и поиск новых мест в Perplexity.
LIVEMUSIC_BUDGET_PER_DAY = os.environ.get("LIVEMUSIC_BUDGET_PER_DAY", "0.50")
# Поиск новых мест: первый поисковик (см. SIGNALS_SEARCH_PROVIDER ниже): "deepseek" (по умолчанию), "anthropic",
# "perplexity"; остальные — запасные.
LIVEMUSIC_SEARCH_PROVIDER = os.environ.get("LIVEMUSIC_SEARCH_PROVIDER", "deepseek").strip().lower()
# Бот «Что посмотреть» (cinema_collect, раз в день утром): репертуар кинотеатров, описания и факты о фильмах.
CINEMA_BUDGET_PER_DAY = os.environ.get("CINEMA_BUDGET_PER_DAY", "0.50")
CINEMA_SEARCH_PROVIDER = os.environ.get("CINEMA_SEARCH_PROVIDER", "deepseek").strip().lower()
# Фильм с описанием и фактами (у каждого — источник) публикуется без редактора. "0" — только после проверки.
CINEMA_AUTOPUBLISH_FILMS = os.environ.get("CINEMA_AUTOPUBLISH_FILMS", "1") == "1"
# Проверка картинок из форм (афиши, фото бизнесов): нужна модель со зрением — Claude через ключ Anthropic.
# Без ключа картинки из форм не публикуются, текст проверяется как обычно.
AI_VISION_MODEL = os.environ.get("AI_VISION_MODEL") or ("claude-haiku-5-5" if ANTHROPIC_API_KEY else "")
# /ask — вопросы чужих ИИ-агентов (agents/ask.py): модель разбора и ответа и сколько вопросов одновременно идут в
# модель. Каждый вопрос держит рабочий поток на время ответа модели; при 6 процессах × 4 потока два места — это
# 22 потока, которые всегда остаются читателям. Остальным агентам — «попробуйте через минуту».
AGENT_ASK_MODEL = os.environ.get("AGENT_ASK_MODEL") or AI_CLASSIFIER_MODEL
AGENT_ASK_CONCURRENCY = int(os.environ.get("AGENT_ASK_CONCURRENCY") or "2")

# ImageKit: хранилище и CDN для картинок из форм. Загружаем только то, что одобрила модерация.
IMAGEKIT_PRIVATE_KEY = os.environ.get("IMAGEKIT_PRIVATE_KEY", "")
IMAGEKIT_PUBLIC_KEY = os.environ.get("IMAGEKIT_PUBLIC_KEY", "")
IMAGEKIT_URL_ENDPOINT = os.environ.get("IMAGEKIT_URL_ENDPOINT", "").rstrip("/")
IMAGEKIT_FOLDER = os.environ.get("IMAGEKIT_FOLDER", "/florida-ru")

# Стоковые фото к заметкам (news/stock.py): ИИ подбирает фото по смыслу при публикации. Openverse (Wikimedia
# Commons, Flickr) и NASA работают без ключей; Pexels и Pixabay — бесплатные ключи, дают больше хороших фото.
STOCK_PHOTOS_ENABLED = os.environ.get("STOCK_PHOTOS_ENABLED", "1") == "1"
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "")    # https://www.pexels.com/api/
PIXABAY_API_KEY = os.environ.get("PIXABAY_API_KEY", "")  # https://pixabay.com/api/docs/
# Unsplash: фото показываются с их сервера (так требуют правила API), подпись — со ссылками на автора и Unsplash.
UNSPLASH_ACCESS_KEY = os.environ.get("UNSPLASH_ACCESS_KEY", "")  # https://unsplash.com/developers
UNSPLASH_APP_NAME = os.environ.get("UNSPLASH_APP_NAME", "tutflorida")  # utm_source в ссылках на Unsplash

# Уровень усилий для модели-автора Anthropic (low/medium/high). Пусто — не передавать.
AI_WRITER_EFFORT = os.environ.get("AI_WRITER_EFFORT", "medium")

# Цены в долларах за 1 млн токенов. input — вход без попадания в кэш, cache_read — вход
# из кэша, cache_write — запись в кэш (только Anthropic). Это оценка для лимита бюджета:
# сверяйте с официальными тарифами и правьте здесь или через AI_PRICING_JSON.
# Для DeepSeek взяты пиковые (более высокие) цены: вне пика реальный счёт будет ниже.
AI_PRICING = {
    "deepseek-v4-flash": {"input": "0.30", "cache_read": "0.03", "output": "1.20"},
    "deepseek-flash": {"input": "0.30", "cache_read": "0.03", "output": "1.20"},
    "deepseek-v4-pro": {"input": "1.32", "cache_read": "0.13", "output": "3.96"},
    "deepseek-pro": {"input": "1.32", "cache_read": "0.13", "output": "3.96"},
    "claude-haiku-4-5": {"input": "1.00", "cache_read": "0.10", "cache_write": "1.25", "output": "5.00"},
    "claude-haiku-5-5": {"input": "0.10", "cache_read": "0.01", "cache_write": "0.125", "output": "0.50"},
    "claude-sonnet-5": {"input": "2.00", "cache_read": "0.20", "cache_write": "2.50", "output": "10.00"},
    "claude-sonnet-5-5": {"input": "2.00", "cache_read": "0.20", "cache_write": "2.50", "output": "10.00"},
    # Сигналы из соцсетей: "request" — плата за один запрос с поиском, сверх токенов.
    # Оценка с запасом; сверьте с тарифами Perplexity и xAI и поправьте через AI_PRICING_JSON.
    "perplexity/sonar": {"input": "1.00", "output": "1.00", "request": "0.012"},
    "grok-4.7": {"input": "3.00", "output": "15.00", "request": "0.05"},
}
# Пример: AI_PRICING_JSON='{"deepseek-flash": {"input": "0.14", "cache_read": "0.014", "output": "0.28"}}'
if pricing_json := os.environ.get("AI_PRICING_JSON"):
    import json

    AI_PRICING.update(json.loads(pricing_json))

# --- Сигналы из соцсетей -----------------------------------------------------
# Соцсети — только подсказки: заметки пишутся и публикуются по подтверждению от СМИ
# или официального источника. Каждый сборщик включается галочкой в настройках сайта.
PERPLEXITY_API_KEY = os.environ.get("PERPLEXITY_API_KEY", "")
PERPLEXITY_API_URL = os.environ.get("PERPLEXITY_API_URL", "https://api.perplexity.ai/v1/responses")
PERPLEXITY_MODEL = os.environ.get("PERPLEXITY_MODEL", "perplexity/sonar")
# Поиск по сети (сигналы и бот «Живой музыки»): "deepseek" — встроенный веб-поиск DeepSeek Flash (по умолчанию:
# поиски бесплатны, платим только токены), "anthropic" — веб-поиск Claude ($0.01 за поиск), "perplexity" — API
# только с оплаченными кредитами. Заданный — первым, остальные (у кого есть ключ) — запасные.
SIGNALS_SEARCH_PROVIDER = os.environ.get("SIGNALS_SEARCH_PROVIDER", "deepseek").strip().lower()
DEEPSEEK_SEARCH_MODEL = os.environ.get("DEEPSEEK_SEARCH_MODEL", "deepseek-flash")
CLAUDE_SEARCH_MODEL = os.environ.get("CLAUDE_SEARCH_MODEL", "claude-haiku-5-5")
XAI_API_KEY = os.environ.get("XAI_API_KEY", "")
XAI_API_URL = os.environ.get("XAI_API_URL", "https://api.x.ai/v1/responses")
XAI_MODEL = os.environ.get("XAI_MODEL", "grok-4.7")
TG_API_ID = os.environ.get("TG_API_ID", "")
TG_API_HASH = os.environ.get("TG_API_HASH", "")
TG_SESSION = os.environ.get("TG_SESSION", "")  # строка сессии от `manage.py telegram_login`
# Сбор сигналов останавливается, когда потрачена эта доля дневного бюджета на ИИ:
# остаток остаётся на отбор и написание заметок.
SIGNALS_BUDGET_SHARE = float(os.environ.get("SIGNALS_BUDGET_SHARE", "0.7"))

# --- Telegram ----------------------------------------------------------------

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHANNEL_ID = os.environ.get("TELEGRAM_CHANNEL_ID", "")
# Ссылка на канал для кнопок «Подписаться». Пусто — кнопки не показываются.
TELEGRAM_CHANNEL_URL = os.environ.get("TELEGRAM_CHANNEL_URL", "").strip()

# --- Facebook ----------------------------------------------------------------

# Страница Facebook для автопостинга заметок (pipeline/facebook.py). Пусто — только лог.
FACEBOOK_PAGE_ID = os.environ.get("FACEBOOK_PAGE_ID", "").strip()
FACEBOOK_PAGE_TOKEN = os.environ.get("FACEBOOK_PAGE_TOKEN", "").strip()

# Демо-режим: показывает плашку «демо-данные» (для локального просмотра с seed_demo).
DEMO_MODE = env_bool("DEMO_MODE", False)
FORMS_URLFIELD_ASSUME_HTTPS = True
SERVE_MEDIA = env_bool("SERVE_MEDIA", False)

# --- Почта (коды входа в иммиграционный помощник) -------------------------------------------------
# Без EMAIL_HOST письма сайта идут через ящик из админки, а без ящика вход читателей «пока не настроен».
# Resend: EMAIL_HOST=smtp.resend.com EMAIL_PORT=587 EMAIL_HOST_USER=resend EMAIL_HOST_PASSWORD=<ключ>
# EMAIL_USE_TLS=1. Ключ вписывает deploy/set-mail-key.sh, см. README → «Почта редакции в админке».
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", False)
EMAIL_TIMEOUT = 20
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "TutFlorida <no-reply@tutflorida.com>")
# Письма сайта: EMAIL_HOST, без него — ящик из админки («Почта» → «Настройки почты»), иначе консоль.
EMAIL_BACKEND = "inbox.backend.EmailBackend"
# Почта в админке и приглашения бизнесам: только ящик из админки, сервис писем сайта их не касается.
MAILBOX_EMAIL_BACKEND = "inbox.backend.MailboxBackend"
# Готова ли почта по окружению. Полная проверка (с настройками из админки) — inbox.conf.email_ready().
EMAIL_CONFIGURED = bool(EMAIL_HOST) or DEBUG

# --- API для удалённого управления ----------------------------------------------
# Доступ — только сотрудникам (is_staff) по токену: заголовок «Authorization: Token <ключ>».
# Токен создаётся командой `python manage.py drf_create_token <логин>` или в админке.
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.TokenAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAdminUser"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 50,
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.UserRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {"user": os.environ.get("API_RATE_LIMIT", "3000/hour")},
}
SPECTACULAR_SETTINGS = {
    "TITLE": "TutFlorida — API управления",
    "DESCRIPTION": "Всё управление сайтом: заметки, фото и видео (медиатека), афиша, справочник, гайды, "
                   "объявления, комментарии, реклама, страницы, источники, настройки, запуск конвейера и статистика. "
                   "Авторизация: заголовок `Authorization: Token <ключ>` (ключ сотрудника). "
                   "Подробное описание для агента: docs/API.md в репозитории.",
    "VERSION": "2.0.0",
    "COMPONENT_SPLIT_REQUEST": True,
    "SERVE_PERMISSIONS": ["rest_framework.permissions.IsAdminUser"],
}
