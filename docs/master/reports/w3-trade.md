# 1.3 Безопасный трейд-поиск PoE2 — отчёт

**Статус: ГОТОВО С ОГОВОРКАМИ** (оговорки — в конце: что не проверено вживую).
Ветка `claude/w3-trade-f99964`, коммиты `87288e8..HEAD`.

## Как это работает для владельца (простыми словами)

- **Без cookie (по умолчанию).** Вы просите Claude найти предмет. Инструмент `search_trade_items`
  собирает поиск и отдаёт **ссылку на pathofexile.com**. Вы открываете её в своём браузере, где уже
  вошли в аккаунт, и видите результаты. Программа в этом случае **не делает ни одного запроса** к трейду.
- **С cookie (только если вы сами включили).** Если в `.env` есть строка `POESESSID=...`, то кроме
  ссылки Claude сам делает **один поиск и одну загрузку цен** (до 10 самых дешёвых лотов) и показывает их.
  Никаких фоновых запросов, только когда вы спросили.
- **Если сайт попросил притормозить (HTTP 429)** — запрос сразу останавливается, повтора нет, следующие
  вызовы не идут на сайт, пока не пройдёт указанная сайтом пауза. Вы видите сообщение «Stopped… retry in
  ~N s» и ссылку.
- **Если cookie устарела или неверна (401/403)** — сообщение «POESESSID is missing, expired or rejected»,
  плюс ссылка.
- **Риск:** с cookie запросы идут от вашего основного аккаунта; trade2 — внутренний API сайта, GGG его
  для программ не разрешал. Блок трейда или санкции лягут на аккаунт; утечка `.env` = доступ к аккаунту
  на сайте. Без cookie риск нулевой.
- **Включить:** `python scripts/setup_trade_auth.py` (или инструмент `setup_trade_auth`) печатает
  инструкцию: войти на сайте → F12 → Cookies → скопировать `POESESSID` → вписать в `.env` → перезапустить.
  **Выключить:** удалить строку из `.env` (или выйти из аккаунта на сайте — cookie станет недействительной).

## Что сделано

| Что | Где |
|---|---|
| `build_search_query(filters)` — JSON trade2 из `term/type/name/stats/max_price/price_currency/item_filters`; `build_search_url(league, query)` — ссылка `…/trade2/search/poe2/<league>?q=<json>` | `src/api/trade_api.py` |
| `TradeAPI.search()` — без cookie возвращает `None` без запроса; с cookie ровно POST search + GET fetch (≤10 id) | `src/api/trade_api.py` |
| Убраны `search_for_upgrades` (до 3 поисков + 3 fetch), `search_with_analysis`, три модульных хелпера (нигде не вызывались), `asyncio.sleep(0.5)` | `src/api/trade_api.py` |
| `search_trade_items`: новая схема (параметры запроса вместо `character_needs`), ссылка всегда; 429 → «Stopped», ошибки → короткий текст без cookie | `src/mcp_server.py` |
| `setup_trade_auth`: без Playwright, ничего не читает и не пишет; текст-инструкция с предупреждением (`TRADE_AUTH_HELP`) | `src/mcp_server.py`, `scripts/setup_trade_auth.py` |
| Удалён `_format_trade_search_results`; `health_check` больше не считает отсутствие POESESSID предупреждением | `src/mcp_server.py` |
| `.env.example`, комментарий в `config.py`, строка README: POESESSID — «опционально, с риском» | вне списка файлов задачи, но описывали удалённое поведение (по 1–20 строк) |

## Заголовки (замечание №9 ревью w1-http)

Оставлены только: `User-Agent` из `http_client` (честный `poe2-mcp/<версия> (+github)`), `Accept: application/json`,
`Content-Type: application/json` (ставит httpx для POST с JSON), cookie `POESESSID`.

Убраны: `Origin`, `Referer`, `X-Requested-With`, `Sec-Fetch-Dest/Mode/Site`, `DNT`, `Accept-Language`.
Почему: это заголовки, которые сам ставит браузер; сервер их не требует. Основание — **по памяти, вживую не
проверено** (реальные запросы запрещены задачей): открытые клиенты, которые ходят в trade API не из браузера
(Python/Node-обёртки, боты прайс-чека), шлют только UA + JSON; GGG в документации для разработчиков просит
лишь осмысленный User-Agent. Awakened PoE Trade / Exiled Exchange 2 не показатель: они Electron, заголовки
у них браузерные сами по себе. Если без этих заголовков сервер ответит 403/400 — это будет видно как
«Automatic search failed: HTTP 403…», и тогда мастеру надо решать, а не тихо возвращать маскировку.

## Ограничения скорости

Своих задержек в трейде нет. Работает общий слой `http_client` (не менялся): бакет 6/мин для
`www.pathofexile.com`, пауза хоста по `X-Rate-Limit-*`, 429 → `RateLimitedError` и блок на `Retry-After`,
breaker после 2 подряд 429/403. Повтор есть только у GET при 5xx (политика слоя, до 2 повторов) — то есть
при ошибке сервера fetch может уйти до 3 раз; POST search не повторяется.

## Cookie не утекает

Cookie живёт только в cookie-jar клиента; `repr(TradeAPI)` = `TradeAPI(enabled=…)`; `TradeError` содержит
только шаг и HTTP-код; для `httpx`-ошибок в ответ инструмента и лог идёт лишь имя класса; тело ответа
не логируется. Старый `setup_trade_auth` печатал первые 20 символов cookie в ответ — удалено.

## Тесты

`tests/test_trade_api.py` (6 тестов, транспорт `httpx.MockTransport`, сети нет):
ссылка и JSON (лига с пробелами, stats, цена); без cookie — 0 запросов (и в инструменте тоже);
с cookie — ровно POST+GET, честный UA, нет браузерных заголовков; 429 — 1 запрос, следующий вызов
ничего не шлёт; cookie нет в ответах инструмента, логах (DEBUG), `repr`, тексте ошибок (пути 200/403/404/429).

Полный прогон: **1078 passed, 63 skipped, 3 xfailed, 0 failed, 0 errors**.
`black==25.11.0 --check` и `isort==9.0.2 --check-only --profile black` по `src/ tests/ scripts/` — чисто.

## Оговорки / для мастера

1. Не проверено вживую: принимает ли trade2 запрос без браузерных заголовков; формат цены
   `trade_filters.filters.price = {max, option: "exalted"}` (id валюты для PoE2 взят по аналогии с PoE1);
   открывается ли ссылка `?q=<json>` на trade2 (так работает trade PoE1). Проверка — владельцу
   открыть одну ссылку из `search_trade_items` в браузере.
2. `status: securable` (только мгновенный выкуп) оставлен как было.
3. Схема `search_trade_items` изменилась (несовместимо): `character_needs` больше нет — подбор
   «апгрейдов по нуждам» делал до 6 запросов и фильтровал моды по подстрокам; при необходимости
   вернуть как построение одной ссылки из нужд персонажа.
4. `.env.example`, `config.py`, `README.md` поправлены вне списка файлов задачи (мелко, только тексты).

## Доработка по ревью (`docs/master/reviews/w3-trade.md`)

Коммиты `140530e..HEAD`. Оба важных замечания подтверждены по коду и исправлены.

| № | Что сделано |
|---|---|
| 2 | `http_client`: число повторов задаётся на запрос, `extensions={"retries": n}`, по умолчанию `RETRIES`, как раньше. trade2 ставит 0 и на POST, и на GET. Один вызов — максимум 1 POST + 1 GET, даже при 5xx. Тест `Recorder(fetch_status=503)` → ровно `["POST", "GET"]`. Другие хосты не затронуты |
| 1 | С cookie ответ всегда содержит ссылку на поиск по id: `/trade2/search/poe2/<лига>/<id>`. Она есть и при сбое fetch: ошибка несёт `search_url`. Ссылка `?q=` и JSON запроса с припиской «если фильтры не подставились — вставьте этот JSON вручную» есть в каждом ответе: и без cookie, и с ней. Так ответ полезен, даже если сам POST упал (429) |
| 3 | 403 с `Cf-Mitigated: challenge` → «Cloudflare bot check, not a cookie problem» |
| 4 | `max_price` при `trade_filters` без `filters` — без `KeyError`; входные фильтры не меняются (`deepcopy`) |
| 5 | Нечисловой `limit` → 10, ссылка не теряется |
| 6 | Без `league` — понятное сообщение, `Standard` молча не подставляется |
| 8 | `health_check` пишет «POESESSID configured» без длины |
| 7 | **Отложено:** Playwright в `pyproject.toml`/`requirements.txt` и неиспользуемый `TRADE_API_URL` в `config.py`. Правка зависимостей выходит за рамки задачи |

### Проверка для владельца — откройте в браузере

Ссылка для `build_search_url("Standard", build_search_query({"type": "Sapphire Ring", "max_price": 10}))`:

https://www.pathofexile.com/trade2/search/poe2/Standard?q=%7B%22query%22%3A%7B%22status%22%3A%7B%22option%22%3A%22securable%22%7D%2C%22type%22%3A%22Sapphire%20Ring%22%2C%22stats%22%3A%5B%7B%22type%22%3A%22and%22%2C%22filters%22%3A%5B%5D%7D%5D%2C%22filters%22%3A%7B%22trade_filters%22%3A%7B%22filters%22%3A%7B%22price%22%3A%7B%22max%22%3A10%2C%22option%22%3A%22exalted%22%7D%7D%7D%7D%7D%2C%22sort%22%3A%7B%22price%22%3A%22asc%22%7D%7D

Ожидаемый результат: поиск по лиге Standard, тип «Sapphire Ring», цена до 10 exalted. Если открылся пустой поиск без фильтров, то `?q=` на trade2 не работает. Тогда без cookie остаётся вставка JSON вручную, а с cookie — ссылка по id, она уже выводится.

Прогон: **1082 passed, 63 skipped, 3 xfailed, 0 failed, 0 errors**; black и isort чистые.
