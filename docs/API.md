# API сайта — инструкция для агента

Этот файл можно целиком отдать ИИ-агенту как описание инструмента. Машиночитаемая схема
OpenAPI — `GET /api/schema/` (с тем же ключом), интерактивная документация — `/api/docs/`.

## Доступ

- Адрес: `https://<домен сайта>/api/v1/` (например `https://tutflorida.com/api/v1/`).
- Каждый запрос с заголовком `Authorization: Token <ключ>`.
- JSON: `Content-Type: application/json`. Загрузка файлов: `multipart/form-data`.
- Лимит: 3000 запросов в час на ключ (переменная `API_RATE_LIMIT`). Превышение — `429`.
- Ошибки: `400` — в ответе поле → текст ошибки; `401` — нет ключа; `403` — ключ не сотрудника;
  `404` — нет объекта; `409` — конвейер уже работает.
- Списки постраничные: `{"count", "next", "previous", "results"}`, по 50, `?page=2`.
- Удаление — `DELETE`, ответ `204`. Частичная правка — `PATCH` (только изменённые поля).
- Регионы: `miami`, `orlando`, `tampa`, `jacksonville`, `florida` (весь штат) — `GET /regions/`. Темы: `weather`, `safety`, `laws`, `housing`, `roads`, `money`, `education`, `health`, `events`, `incidents`, `business` — `GET /topics/`.

## Фото и видео (медиатека) — `/media/`

Всё, что показывается на сайте как фото или видео, сначала попадает в медиатеку. Можно в два
шага (добавить → подключить по `id`) или в один: у заметок, событий и бизнесов есть поля
`*_url` / `*_file`, которые добавляют в медиатеку сами.

| Действие | Запрос |
|---|---|
| Фото или видео файлом | `POST /media/` multipart: `file`, необязательно `title`, `caption`, `credit`, `alt` |
| По ссылке | `POST /media/` JSON `{"source": "https://…", "caption": "…", "credit": "Фото: …"}` |
| Список / поиск | `GET /media/?kind=photo&q=пляж` |
| Поправить подпись | `PATCH /media/{id}/` `{"caption": "…"}` |
| Удалить (и файл) | `DELETE /media/{id}/` |

- Ссылка на YouTube, Vimeo, Rutube или VK → видео со встроенным плеером (`embed_url`).
- Ссылка на картинку → скачиваем, сжимаем до 2000 px (JPEG) и храним у себя.
- Ссылка на mp4/webm/mov → видеофайл (с ImageKit — копия у нас, без него — играем по ссылке).
- Фото до 20 МБ (JPG/PNG/WebP/GIF), видео до 100 МБ. Большие видео лучше выкладывать на YouTube.
- Всегда указывайте `credit` (чьё фото) — это требование к чужим материалам.

## Новости — `/articles/`

| Действие | Запрос |
|---|---|
| Список | `GET /articles/?status=published&region=miami&topic=weather&q=ураган` |
| Создать | `POST /articles/` |
| Изменить | `PATCH /articles/{id}/` |
| Опубликовать (и в Telegram, если включён) | `POST /articles/{id}/publish/` |
| Снять / отклонить | `POST /articles/{id}/reject/` |
| Отправить в Telegram | `POST /articles/{id}/telegram/` |
| Отправить в Facebook (публикация отправляет сама; `dry-run` — на сервере нет ключей страницы) | `POST /articles/{id}/facebook/` |
| Удалить | `DELETE /articles/{id}/` |

Поля: `title` (до 120), `teaser` (анонс до 300), `body` (абзацы через пустую строку), `for_you`
(«Что это значит для вас», пункт на строку), `region`, `topic`, `tags` (список строк),
`sources` (`[{"name", "url", "title"}]`), `is_urgent`, `status` (`draft` по умолчанию, `published`
— сразу на сайте), `guide` (slug гайда).

Украинская версия (`/uk/…`): `title_uk`, `teaser_uk`, `body_uk`, `for_you_uk`. Не прислали — после
публикации переведёт ИИ. Прислали — показывается как есть, ИИ её не трогает, пока не поправят русский
текст (правите русский — присылайте и украинский, иначе ИИ переведёт заново). Пустые строки — перевод снова за ИИ.

Фото и видео заметки:
- `photo` — id фото (своё фото вместо иллюстрации: на странице, в ленте, в соцсетях); `null` — убрать.
- Фото внутри текста: отдельный абзац `[[photo:<id>|Подпись]]` в `body` (id из медиатеки, подпись необязательна —
  без неё берётся `caption` фото; под фото — подпись и `credit`). В `body_uk` — те же id, подпись по-украински.
- `photo_url` / `photo_file` + `photo_caption`, `photo_credit` — добавить фото одним запросом.
- `video` — id видео, или `video_url` (например ссылка YouTube) / `video_file`. Показывается под текстом.
- `gallery` — список id фото (заменяет галерею); `gallery_urls` — ссылки, добавляются в конец.
- Без своего фото у заметки обложка-иллюстрация рубрики: `cover_image` (список — `GET /covers/`).

Пример — новость с фото и видео сразу на сайт:

```json
POST /api/v1/articles/
{
  "title": "В Майами открылся новый пляжный парк",
  "teaser": "Парк на 8 гектаров с бесплатной парковкой открылся в субботу.",
  "body": "Первый абзац.\n\nВторой абзац.",
  "region": "miami", "topic": "events", "tags": ["Майами", "парки"],
  "sources": [{"name": "Miami Herald", "url": "https://…", "title": "…"}],
  "photo_url": "https://…/park.jpg", "photo_credit": "Фото: City of Miami",
  "video_url": "https://www.youtube.com/watch?v=…",
  "status": "published"
}
```

## Афиша — `/events/`

| Действие | Запрос |
|---|---|
| Список | `GET /events/?upcoming=1&region=orlando&date_from=2026-12-01&date_to=2026-12-31&q=концерт&language=uk` |
| Добавить (сразу на сайте) | `POST /events/` |
| Изменить | `PATCH /events/{id}/` |
| Опубликовать | `POST /events/{id}/approve/` |
| Снять | `POST /events/{id}/reject/` `{"reason": "…"}` |
| Проверить заявку ИИ | `POST /events/{id}/remoderate/` (только `pending`) |
| Удалить | `DELETE /events/{id}/` |

Поля: `title`, `description` (до 2000), `starts_on` (ГГГГ-ММ-ДД), `starts_at` (ЧЧ:ММ, можно
пусто), `ends_on` (для многодневных), `venue`, `address`, `city`, `region`, `price` («от $45»,
«бесплатно»), `url` (билеты), `organizer`. Картинка: `image_url` (ссылка — скачаем), `image_file`
(файл), `image` (id из медиатеки), `image_remove: true` — убрать. `status`: `approved` по умолчанию,
`pending` — отдать на проверку ИИ. Адрес страницы события — `page_url` в ответе.

`language` — для какой версии сайта событие: `""` (по умолчанию) — обе, `"ru"` — только русская,
`"uk"` — только украинская (`/uk/…`). На другой версии события нет ни в афише, ни в sitemap, его
страница отдаёт 404. Событие для одной версии пишите сразу на её языке в обычные поля `title`,
`description`, `price` — ИИ его не переводит. Публикуйте сразу (`approved`): проверка ИИ (`pending`)
переписывает описание по-русски. Фильтр списка: `?language=uk` / `ru` / `all` (для обеих версий).

```json
{"title": "Різдвяний ярмарок", "description": "Громада запрошує на різдвяний ярмарок…",
 "starts_on": "2026-12-13", "starts_at": "11:00", "venue": "Парафіяльна зала", "city": "Орландо",
 "region": "orlando", "price": "Вхід вільний", "language": "uk"}
```

## Справочник

| Что | Запрос |
|---|---|
| Разделы (категории) | `GET/POST /directory/categories/`, `PATCH/DELETE /directory/categories/{slug}/` |
| Записи (бизнесы и ссылки) | `GET/POST /directory/listings/`, `PATCH/DELETE /directory/listings/{id}/` |
| Заявки бизнесов с сайта | `GET /directory/submissions/?status=pending` |
| Одобрить / отклонить заявку | `POST /directory/submissions/{id}/approve/` `{"category": "…", "region": "…"}`, `…/reject/` |

Раздел: `name`, `kind` (`business` — бизнесы, `links` — полезные ссылки), `description`, `slug`
(латиница; если не указать — из названия), `schema_type` (`Dentist`, `Restaurant`, …), `order`.
Запись: `category` (slug), `name`, `description`, `url`, `phone`, `address`, `city`, `region`,
`languages`, `hours`, `is_recommended`, `is_partner` (платное размещение — обязательно `true`),
`is_active`, `order`, `editor_note` (видно только редакции). Фото: `photo` (id) / `photo_url` /
`photo_file`. Фильтры: `?category=…&kind=business&city=…&q=…&active=1`.

## Гайды — `/guides/`

`GET/POST /guides/`, `PATCH/DELETE /guides/{slug}/`. Поля: `title`, `slug`, `teaser`, `body`
(разметка: `## Заголовок`, абзацы, списки «- », ссылки `[текст](url)`), `section`
(`docs`, `car`, `housing`, `hurricanes`, `money`, `health`, `kids`, `everyday`), `order`, `topics`
(slug тем), `sources` (`[{"name", "url", "title"}]`). Публикация: сначала
`PATCH {"human_reviewed": true}` (факты сверены), затем `POST /guides/{slug}/publish/`;
снять — `POST /guides/{slug}/unpublish/`.

## Объявления — `/classifieds/`

| Что | Запрос |
|---|---|
| Рубрикатор | `GET/POST /classifieds/categories/`, `PATCH/DELETE /classifieds/categories/{slug}/` |
| Объявления | `GET/POST /classifieds/ads/`, `PATCH/DELETE /classifieds/ads/{id}/` |
| Снять / вернуть / продлить | `POST /classifieds/ads/{id}/close/`, `…/restore/`, `…/renew/` |
| Отклонить (фото удаляются) | `POST /classifieds/ads/{id}/reject/` |
| Удалить одно фото | `DELETE /classifieds/ads/{id}/photos/{photo_id}/` |

Объявление: `category` (slug рубрики, не раздела), `title`, `description`, `price` (целое, $),
`price_unit` (`""`, `month`, `week`, `day`, `hour`), `city`, `zip_code`, `contact_name`, `phone`
(`+13055551234`), `has_whatsapp`, `telegram`. Фото: `add_photos` (id из медиатеки) или
`add_photo_urls` (ссылки), до 5. От API объявление сразу публикуется на 30 дней.
Фильтры: `?status=…&category=…&active=1&q=…`.

## Живая музыка — `/livemusic/venues/`

Рестораны, бары и кафе по всей Флориде, где живая музыка играет регулярно (разовые концерты — в афише,
`/events/`). Страница на сайте — `/zhivaya-muzyka/`; своих страниц у заведений пока нет, `page_url` ведёт
к карточке в списке.

| Действие | Запрос |
|---|---|
| Список | `GET /livemusic/venues/?status=published&city=orlando&q=jazz` |
| Пора проверить (не проверялось больше 30 дней или ни разу) | `GET /livemusic/venues/?due=1` |
| Добавить (черновик) | `POST /livemusic/venues/` |
| Изменить | `PATCH /livemusic/venues/{id}/` |
| Отметить «расписание проверено» | `POST /livemusic/venues/{id}/verify/` `{"date": "2026-12-03", "source_url": "https://…"}` (оба поля необязательны; без даты — сегодня) |
| Опубликовать | `POST /livemusic/venues/{id}/publish/` |
| Снять (в черновики) / в архив | `POST /livemusic/venues/{id}/unpublish/`, `…/archive/` |
| Удалить | `DELETE /livemusic/venues/{id}/` |

Поля: `name`, `kind` (`restoran`, `bar`, `kafe`, `pivovarnya`, `lounge`, `drugoe`), `genre` (`dzhaz`, `blyuz`,
`rok`, `kavery`, `latino`, `akustika`, `kantri`, `fortepiano`, `folk`, `raznoe`, `drugoe`; `""` — не указано),
`ru_uk_music` (бывает музыка на русском или украинском), `days` (список: `mon` … `sun`; `[]` — неизвестно),
`starts_at` (ЧЧ:ММ, если в разные дни по-разному — пусто), `schedule_text` (расписание свободным текстом:
«пт–сб с 19:00, по воскресеньям бранч с гитаристом»), `cover_text` (плата за вход, только если известна),
`description`, `city` (slug: `miami`, `orlando`, `tampa`, `jacksonville`, `kissimmee`… — 49 городов по всему штату,
список в админке «Живая музыка → Города»),
`address`, `lat`, `lng`, `phone`, `website`, `instagram`, `facebook`, `source_url` (где расписание можно
перепроверить), `editor_note` (видно только редакции). Украинская версия: `schedule_text_uk`, `description_uk`,
`cover_text_uk` — не прислали, переведёт ИИ.

Только для чтения: `status` (`draft` у новой записи — меняется действиями), `last_verified_at` (меняется
действием `verify`), `verified_by` (`editor` или `bot`), `is_fresh` (проверено не больше 30 дней назад), `is_visible` (видно на сайте), `origin`.

Правила свежести (пороги — `STALE_DAYS` и `HIDE_DAYS` в `livemusic/models.py`):
- проверено больше 30 дней назад — на карточке пометка «расписание могло измениться», в блок «Сегодня вечером»
  заведение не попадает;
- больше 90 дней или ни разу — заведение не видно на сайте; `publish` такую запись не публикует (`400`):
  сначала `verify`.

Бот сайта (`livemusic_collect`, каждое утро) сам сверяет заведения, у которых в `source_url` или `website` —
обычный сайт: совпало — обновляет `last_verified_at` с `verified_by: "bot"` («сверено с сайтом заведения»),
не совпало — запись в админке «Проверки бота» для редакции. Instagram и Facebook бот не читает. Он же каждый
день ищет новые места (встроенный веб-поиск DeepSeek Flash, запасные — Claude и Perplexity) и создаёт черновики
с `origin: "bot"`. Поэтому помощнику остаются
в основном заведения только с соцсетями и находки бота.

Еженедельный проход помощника: `GET /livemusic/venues/?due=1&status=published` → сверить расписание с
`source_url` → `PATCH` изменившиеся поля → `POST …/verify/` (ставит `verified_by: "editor"`). Заведение
закрылось или музыки больше нет — `POST …/archive/`. Не выдумывайте: неизвестное оставляйте пустым, на сайте
будет «не указано».

```json
POST /api/v1/livemusic/venues/
{"name": "…", "kind": "bar", "genre": "dzhaz", "city": "orlando", "address": "…",
 "days": ["fri", "sat"], "starts_at": "19:00", "schedule_text": "Пт и сб с 19:00 — джазовое трио",
 "website": "https://…", "source_url": "https://…/music"}
```

## Где поесть — `/food/restaurants/`

Рестораны и кафе по всей Флориде с подбором по поводу. Страница — `/gde-poest/`; своих страниц у ресторанов пока
нет, `page_url` ведёт к карточке в списке. Устроено как «Живая музыка».

| Действие | Запрос |
|---|---|
| Список | `GET /food/restaurants/?status=published&city=miami&occasion=svidanie&q=…` |
| Пора проверить (больше 180 дней или ни разу) | `GET /food/restaurants/?due=1` |
| Добавить (черновик) / изменить | `POST /food/restaurants/`, `PATCH /food/restaurants/{id}/` |
| Отметить «проверено» | `POST /food/restaurants/{id}/verify/` `{"date": "…", "source_url": "…"}` (необязательно) |
| Опубликовать / снять / в архив | `POST …/{id}/publish/`, `…/unpublish/`, `…/archive/` |

Поля: `name`, `description` (по-русски, своими словами, 2–4 предложения — обязательно для публикации),
`occasions` (список: `perekusit`, `zavtrak`, `delovaya-vstrecha`, `svidanie`, `s-detmi`, `kompaniya`, `prazdnik`),
`cuisine` (`vostochnaya-evropa`, `kavkazskaya`, `amerikanskaya`, `italyanskaya`, `latinskaya`, `aziatskaya`,
`moreprodukty`, `steyki`, `kofe`, `drugaya`; `""` — не указано), `price` (`"1"`…`"4"` = $…$$$$; `""` — не
указано), `speaks_ru_uk`, `hours_text`, `city` (slug, как у «Живой музыки»), `address`, `lat`, `lng`, `phone`,
`website`, `instagram`, `facebook`, `source_url`, `editor_note`. Украинский: `description_uk`, `hours_text_uk` —
не прислали, переведёт ИИ.

Свежесть (`STALE_DAYS`, `HIDE_DAYS` в `food/models.py`): больше 180 дней без проверки — пометка «информация могла
устареть», больше 365 — ресторан не виден на сайте; `publish` такую запись не публикует (сначала `verify`).
Не выдумывайте цены, часы и поводы: неизвестное — пусто, на сайте будет «не указано».

## Что посмотреть — `/cinema/films/`, `/cinema/cinemas/`, `/cinema/showings/`, `/cinema/collect/`

Фильмы в прокате Флориды: страница `/chto-posmotret/`, `page_url` ведёт к карточке в списке. Репертуар и описания
фильмов ведёт бот (`cinema_collect`, каждое утро; репертуар каждого кинотеатра — раз в три дня, `CHECK_EVERY_DAYS`): читает страницы сеансов на сайтах кинотеатров (не прочитал —
берёт репертуар из поиска, `method: "search"`), заводит новые фильмы и собирает о них описание и факты с
источниками. Фильм с описанием и не меньше 2 фактов публикуется сам (`CINEMA_AUTOPUBLISH_FILMS`). Помощнику
остаётся проверять то, что собрал бот, и добавлять кинотеатры.

| Действие | Запрос |
|---|---|
| Фильмы в прокате, ещё не проверенные | `GET /cinema/films/?now_showing=1&reviewed=0` |
| Изменить фильм | `PATCH /cinema/films/{id}/` |
| Отметить «проверено редакцией» | `POST /cinema/films/{id}/review/` (после этого бот карточку не переписывает) |
| Собрать описание заново ботом | `POST /cinema/films/{id}/re_enrich/` |
| Опубликовать / снять / скрыть | `POST …/{id}/publish/`, `…/unpublish/`, `…/archive/` (у фильмов и кинотеатров) |
| Кинотеатры | `GET /cinema/cinemas/?status=draft&city=orlando&q=…`, `POST`, `PATCH /cinema/cinemas/{id}/` |
| Репертуар | `GET /cinema/showings/?cinema=<slug>&current=1`; добавить показ — `POST /cinema/showings/` `{"cinema": "<slug>", "film": "<slug>", "times_text": "…"}` (та же пара обновляет показ, `method: "editor"`) |
| Запустить бота вручную | `POST /cinema/collect/` `{}` — весь утренний проход; `{"cinemas": ["<slug>", …]}` — сверить только эти кинотеатры (даже если сегодня уже сверяли), `"search": false` — без поиска новых кинотеатров. Ответ 202; пока идёт прошлый проход (в том числе утренний) — 409 |
| Найти кинотеатры в городах | `POST /cinema/collect/` `{"discover": ["orlando", "sever"], "mode": "all"}` — slug городов (как у «Живой музыки») или части штата (`yug`, `tsentr`, `zapad`, `sever`); `mode: "major"` — только крупные. Найденные заводятся черновиками и в том же проходе сверяются (до 40 за проход) |
| Постеры заново | `POST /cinema/collect/` `{"recheck_media": true}` — найти постеры всем фильмам в прокате без постера (обычно бот ищет раз в неделю). Постер бот берёт из статьи Википедии о фильме, трейлер проверяет на YouTube; без проверенного трейлера на карточке — поиск трейлера на YouTube |
| Состояние бота | `GET /cinema/collect/` → `{"running": {…} или null, "last": {"started_at", "finished_at", "by", "success", "summary", "log"}}`. Проход идёт минуты |

Поля фильма: `title` (название в русском прокате, иначе перевод), `original_title` (как в американском прокате —
по нему бот узнаёт фильм в репертуаре), `year`, `runtime_min`, `rating` (`G`, `PG`, `PG-13`, `R`, `NC-17`, `NR`),
`genres` (`boevik`, `priklyucheniya`, `multfilm`, `komediya`, `drama`, `semeynyy`, `fentezi`, `fantastika`,
`uzhasy`, `triller`, `kriminal`, `melodrama`, `myuzikl`, `dokumentalnyy`, `istoriya`, `sport`, `drugoe`),
`director`, `cast`, `countries`, `language` (код языка оригинала: `en`, `ru`, `uk`…), `description` (3–4
предложения без спойлеров; для `publish` — от 100 знаков), `facts` (`[{"text": "…", "source": "https://…"}]`,
у каждого факта — источник; для `publish` — не меньше 2), `trailer_url`, `poster_url` (только с правом на
использование). Украинский: `title_uk`, `description_uk`, `facts_text_uk` (факты по одному на строку, в том же
порядке) — не прислали, переведёт ИИ.

Поля кинотеатра: `name`, `chain`, `description`, `shows_ru_uk`, `city` (slug, как у «Живой музыки»), `address`,
`lat`, `lng`, `phone`, `website`, `showtimes_url` (страница сеансов — её читает бот), `editor_note`. Для `publish`
нужен город. Только для чтения: `last_checked_at`, `checked_on_site`.

Фильм виден в кинотеатре, пока его видели в репертуаре за последние 7 дней (`SHOWING_DAYS` в `cinema/models.py`).
Не выдумывайте факты: факт без источника не нужен.

## Комментарии и отзывы — `/comments/`

`GET /comments/?status=pending&article=12&listing=5&reported=1`. Ответ от редакции:
`POST /comments/` `{"article": 12, "text": "…"}` (или `"listing": 5`; автор «Редакция»).
Опубликовать — `POST /comments/{id}/publish/`, скрыть — `POST /comments/{id}/hide/`,
правка — `PATCH`, удалить — `DELETE`.

## Очередь блогов — `/lenta/queue/`

Записи блога, написанные заранее (дневник): лежат в очереди и выходят в блог по одной в сутки — с 19:00 по
времени Флориды, по возрастанию `position`, постом от имени владельца блога и без проверки ИИ.

| Что | Запрос |
|---|---|
| Очередь | `GET /lenta/queue/?blog=egor&published=0` (`published=1` — уже вышедшие) |
| Добавить запись или пачку | `POST /lenta/queue/` — объект или массив объектов |
| Поправить / удалить, пока не вышла | `PATCH/PUT/DELETE /lenta/queue/{id}/` (вышедшая — `400`) |
| Выпустить следующую сейчас | `POST /lenta/queue/publish/` `{"blog": "egor", "force": true}` |

Запись: `blog` (адрес блога — последняя часть `/blogi/<адрес>/`; обязательно), `text` (обязательно, до 5000
знаков, абзацы разделяйте пустой строкой), `title` (до 120, можно пусто), `region` (slug), `position` (не указан
или 0 — в конец очереди блога). Только для чтения: `blog_name`, `created_at`, `published_at`, `post` (id поста),
`post_url`. Пачка — массив в теле `POST`: записи встают в очередь в порядке массива, ответ — массив; при ошибке
в любой записи не добавляется ничего (ошибки — по номеру записи в массиве: `{"1": {"blog": ["…"]}}`).

`publish` делает то же, что cron каждый час: без `force` — только с 19:00 по Флориде и если сегодня из очереди
блога ещё ничего не выходило; `"force": true` — сразу. Без `blog` — все блоги; за вызов не больше одной записи
на блог. Ответ: `{"published": [{"id", "blog", "title", "url"}], "left": {"egor": 12}}`; `left` — сколько
записей ещё ждёт. Когда там 0, блог перестанет обновляться — пора пополнить очередь.

## Остальное

| Что | Запрос |
|---|---|
| Сводка по всему сайту | `GET /stats/` |
| Посещаемость: по дням, страницы, источники, гайды | `GET /traffic/?days=28` (1–365) |
| Теги | `GET/POST /tags/`, `PATCH/DELETE /tags/{slug}/` |
| Страницы «О проекте», «Контакты», … | `GET/POST /pages/`, `PATCH /pages/{slug}/` |
| Авторы и редакторы | `GET/POST /authors/`, `PATCH/DELETE /authors/{slug}/` (фото — multipart `photo`) |
| Реклама (баннеры) | `GET/POST /ads/`, `PATCH/DELETE /ads/{id}/` (картинка — multipart `image`, в multipart передавайте и `is_active=true`); `language`: `""` — обе версии, `ru` / `uk` — только одна; фильтр `?language=uk` |
| Источники новостей | `/sources/`, `POST /sources/{id}/check/?activate=1`, `…/fetch/`, `…/reset/` |
| Источники соцсигналов | `/signal-sources/`, `POST /signal-sources/{id}/reset/` |
| Подсказки из соцсетей | `GET /hints/?status=open`, `PATCH /hints/{id}/` `{"status": "dismissed"}` |
| Погодные предупреждения | `GET /alerts/`, `PATCH /alerts/{id}/` `{"is_hidden": true}` |
| Настройки сайта | `GET/PATCH /settings/` |
| Материал справа от главной темы | `PATCH /settings/` `{"featured_article": <id заметки>, "featured_until": "2026-12-05T23:59:00-05:00"}` (`null` — убрать) |
| Запустить сбор новостей сейчас | `POST /pipeline/run/` `{"fetch": true, "write": true}`, ход — `GET /pipeline/{id}/` |
| Обложки-иллюстрации | `GET /covers/`; ИИ подберёт: `POST /articles/{id}/pick-cover/` |

## Правила для агента

1. Перед созданием проверьте дубль: `GET /articles/?q=…`, `GET /events/?q=…`, `GET /directory/listings/?q=…`,
   `GET /livemusic/venues/?q=…`, `GET /food/restaurants/?q=…`, `GET /cinema/films/?q=…`, `GET /cinema/cinemas/?q=…`.
2. Новости пишите своими словами, со ссылкой на первоисточник в `sources`.
3. У чужих фото и видео всегда указывайте `credit`; не берите фото с водяными знаками фотостоков.
4. Платное размещение в справочнике — только с `is_partner: true`.
5. После изменения откройте `page_url` / `url` из ответа, чтобы убедиться, что всё на сайте.
