# Сайт для чужих ИИ-агентов: llms.txt, RSS, MCP

Читатели всё чаще спрашивают ИИ-помощника, а не поисковик. Чтобы на вопросы о Флориде отвечали по нашим
материалам, со ссылкой на нас и с правильной датой, сайт отдаёт агентам три вещи. Главное правило для всех:
**источник, дата и честность о проверке** — у каждого результата адрес страницы, дата и статус проверки;
черновики, отклонённое, скрытое и прошедшее наружу не отдаётся никогда.

| Слой | Адрес | Код |
|---|---|---|
| Путеводитель | `/llms.txt` | `core/llms.py` |
| RSS | `/rss/`, `/rss/region/<slug>/`, `/rss/topic/<slug>/` и то же под `/uk/` | `news/feeds.py` |
| MCP-сервер | `/mcp` | `agents/mcp.py`, `agents/data.py`, `agents/actions.py` |

`/api/` — закрытый Agent API владельца (токен). Новые входы живут вне него и не делят с ним авторизацию.

## MCP-сервер `/mcp`

Публичный, без входа, только чтение плюс одно действие. Транспорт Streamable HTTP в варианте «запрос — ответ
без состояния» (сайт — WSGI под gunicorn, долгие соединения здесь неуместны): только `POST` с одним JSON-RPC
сообщением, ответ всегда `application/json`, сессий нет, `GET`/`DELETE` — 405.

Поддержаны обе эпохи протокола:
- **2026-07-28** (текущая): без рукопожатия; версия и возможности клиента в `_meta` каждого запроса, заголовки
  `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name` (для `tools/call`) обязательны и сверяются с телом
  (иначе 400, `-32020`); неизвестная версия — 400, `-32022` со списком поддерживаемых; метод `server/discover`.
- **2025-11-25 и раньше**: `initialize` — отвечаем, ничего не запоминая (каждый запрос и так самодостаточен).

| Инструмент | Что делает |
|---|---|
| `search_site` | поиск по сайту целиком или по разделу |
| `latest_news`, `get_article` | свежие новости по региону, теме и периоду; заметка целиком с первоисточниками |
| `weather_alerts` | действующие предупреждения NWS по региону (по округам из `hubs/data/hurricane.json`) |
| `upcoming_events` | афиша по региону и датам; прошедшие не отдаются |
| `list_guides`, `get_guide` | гайды; длинный гайд — по разделам |
| `search_directory` | справочник по рубрике, региону, городу; порядок по названию, без оценок |
| `kids_clubs`, `live_music`, `where_to_eat`, `places_to_visit` | каталоги разделов |
| `site_info` | кто мы, как готовятся материалы, куда писать об ошибке, ссылки на формы |
| `submit_event` | предложить событие в афишу (единственная запись) |

У всех инструментов параметр `lang` (`ru` | `uk`): тексты и ссылки на этом языке, без перевода — по-русски
с пометкой `language: "ru"`.

### Статус проверки (`verification`)

| Раздел | `status` | Откуда |
|---|---|---|
| Заметки | `auto_checked`, `auto_checked_doubts`, `no_record` | `Article.verification` (автопроверка ИИ; при сомнениях — первые замечания) |
| Гайды | `editor_verified` + дата | `Guide.reviewed_at` (публикуются только проверенные) |
| Кружки | `editor_verified` + дата или `unverified` | `Club.last_verified_at` |
| Живая музыка, рестораны | `editor_verified` / `bot_verified` + дата, `fresh` | `last_verified_at`, `verified_by` |
| «Что посетить» | `editor_written` + дата проверки цен | `Destination.checked_on` |
| Афиша | `moderated` + дата | `Event.moderated_at` (прислал организатор, проверила модерация) |
| Справочник | `directory` + дата изменения | даты проверки у записей нет; «это не рекомендация» |
| Предупреждения | `official_feed` + время обновления копии | NWS; наша копия обновляется дважды в день |

Свежесть как на страницах: живая музыка на конкретный день — только проверенные не больше `STALE_DAYS`
дней назад; заведения старше `HIDE_DAYS` не отдаются вовсе (как на сайте).

### Предложить событие

`submit_event` идёт через ту же форму (`events.forms.EventForm`), тот же лимит заявок с адреса и ту же фоновую
модерацию, что и форма на сайте. Заявка помечается «от ИИ-агента» (`Event.from_agent`, фильтр в админке).
Сверху — 3 заявки в сутки с адреса по заголовку Cloudflare и 10 в сутки на всех агентов. Остальное (бизнес,
кружок, заведение, ошибка) — ссылки на формы из `site_info`.

### Лимиты и журнал

- 120 запросов в минуту и 3000 в сутки с адреса (`agents/views.py`), дальше 429. Адрес — `CF-Connecting-IP`,
  в кэше только хэш.
- Каждый вызов инструмента — запись «Обращения ИИ-агентов» в админке: время, инструмент, параметры, итог,
  что нашлось, User-Agent, клиент. Фильтр «ответа не нашлось» — какие материалы просят, а их нет. Записи старше
  180 дней удаляются сами. IP не хранится; e-mail и имя из заявки на событие в журнал не пишутся.
- Ответы JSON без скрипта счётчика — в статистику читателей агенты не попадают.

### Проверка

`tests/test_mcp.py` (без сети). Вживую — официальным клиентом (`pip install mcp`):

```python
from mcp.client import Client
async with Client("https://tutflorida.com/mcp") as client:          # mode="legacy" — старое рукопожатие
    print(await client.list_tools())
    print(await client.call_tool("weather_alerts", {"region": "tampa"}))
```

### Каталоги MCP-серверов

Регистрирует владелец, когда сервер проверен на проде. Шаги сверены с документацией реестра (декабрь 2026,
реестр в статусе preview).

**Официальный реестр MCP** (registry.modelcontextprotocol.io), CLI `mcp-publisher` (`brew install mcp-publisher`):

1. Ключ: `openssl genpkey -algorithm Ed25519 -out key.pem`, публичная часть —
   `openssl pkey -in key.pem -pubout -outform DER | tail -c 32 | base64`.
2. Подтвердить домен — один из двух способов:
   - **без правки DNS**: в `deploy/.env.prod` задать `MCP_REGISTRY_AUTH="v=MCPv1; k=ed25519; p=<публичный ключ>"`
     и перезапустить web — сайт отдаст строку по `https://tutflorida.com/.well-known/mcp-registry-auth`; затем
     `mcp-publisher login http --domain=tutflorida.com --private-key-file=<файл с ключом>`;
   - или TXT-запись в Cloudflare DNS `tutflorida.com. TXT "v=MCPv1; k=ed25519; p=<публичный ключ>"` и
     `mcp-publisher login dns --domain=tutflorida.com --private-key-file=<файл>`.
3. `mcp-publisher init` и в `server.json` заменить `packages` на
   `"remotes": [{"type": "streamable-http", "url": "https://tutflorida.com/mcp"}]`; имя — в пространстве домена,
   например `"name": "com.tutflorida/news"`; `description` до 100 знаков; `version` `1.0.0`.
4. `mcp-publisher validate`, `mcp-publisher publish`; проверить:
   `curl "https://registry.modelcontextprotocol.io/v0.1/servers?search=tutflorida"`.

**Другие каталоги**: mcp.so — форма https://mcp.so/submit (адрес сервера, после проверки). Glama — кнопка
«Add Server» на https://glama.ai/mcp/servers. PulseMCP — приём заявок на паузе (https://www.pulsemcp.com/submit).
Smithery вошла в Arcade, формы добавления не видно.
