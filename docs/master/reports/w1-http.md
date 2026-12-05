# Задача 1.1 — единый безопасный HTTP-слой

Ветка: `claude/w1-http-0470d9`. Реальных сетевых запросов не было.

## Что сделано

1. **`src/api/http_client.py`** — один слой на `httpx`:
   - `USER_AGENT = "poe2-mcp/<версия> (+https://github.com/mag1yar/poe2-mcp)"`, версия из метаданных пакета, при их отсутствии — из `pyproject.toml`.
   - `make_client(**kwargs)` — `httpx.AsyncClient` с честным UA и `SafeTransport`. Свой `User-Agent` из `headers` перезаписывается.
   - `SafeTransport` — обёртка над транспортом, поэтому существующие вызовы `client.get/post/stream` (включая SSE) работают без изменений, и каждый редирект проходит через лимитер своего хоста.
   - Лимитер по хосту (token bucket, состояние общее для всех клиентов процесса): poe.ninja 10/мин всплеск 3; www.pathofexile.com и web.poecdn.com 6/мин всплеск 2; прочие хосты — 10/мин всплеск 3, у каждого своя корзина. Лока нет вообще: учёт делается без `await`, слот резервируется до `sleep`, поэтому параллельные запросы спят одновременно, а не по очереди.
   - Разбор `X-Rate-Limit-Rules` / `X-Rate-Limit-<rule>` / `-State` (`parse_rate_limit_wait`): активная restriction → пауза на неё; до лимита осталось ≤1 попадания → пауза на весь период правила. Битые значения пропускаются.
   - 429 → хост на паузе на `Retry-After` (нет заголовка — 60 с), сразу `RateLimitedError` с понятным текстом («retry in ~N s, other sources were not tried»). Пауза > 60 с (`MAX_WAIT`) не ждётся внутри вызова: следующий запрос к хосту сразу падает с той же ошибкой, без сети.
   - Повторы только на 5xx и `httpx.TransportError`: 2 повтора, паузы 1 с и 2 с.
   - Circuit-breaker: 2 подряд ответа 429/403 от хоста → хост закрыт на 15 мин. Любой другой ответ сбрасывает счётчик.
2. **Переведены на слой**: `poe_ninja_api`, `poe_ninja_ladder`, `character_fetcher`, `trade_api`, `poe_api`, `check_tree_freshness` в `mcp_server.py`, а также `src/utils/scraper.py` (там тоже был Mozilla). Вызовы `rate_limiter.acquire()` из клиентов `src/api/` убраны, общий `RateLimiter()` в `mcp_server.py` больше не создаётся.
3. **429 не уводит в запасные пути**: в `character_fetcher.py` перед каждым `except Exception` цепочки `get_character` стоит `except RateLimitedError: raise`. Ошибка доходит до обработчика инструмента и показывается как `Error: poe.ninja is rate-limiting requests (HTTP 429); retry in ~N s…`. Сами запасные пути не удалялись (это 1.2).
4. **Тест** `tests/test_http_client.py` (MockTransport, без сети): разбор заголовков лимитов; 429 с `Retry-After` → ошибка, второй запрос не уходит в сеть, UA честный, другой хост не задет; два 403 → circuit open, третий запрос не уходит.

## Решения (мелкие, мои)

- Параметр `rate_limiter=` в конструкторах клиентов оставлен, но игнорируется: его передают `TopPlayerFetcher` и существующие тесты, а трогать их запрещено. Класс `RateLimiter` не удалён — им пользуются `scraper.py`, `top_player_fetcher.py`, тесты.
- Трейд: убран только поддельный Firefox UA. Остальные «браузерные» заголовки (`Sec-Fetch-*`, `DNT`, `Origin`, `X-Requested-With`) и `asyncio.sleep(0.5)` оставлены — «работает как есть», решать в 1.3.
- 503 не считается в circuit-breaker (в задании только 429/403).
- Числа лимитов по хостам — консервативная догадка; реальные правила подтягиваются из заголовков, где хост их шлёт (GGG).

## Проверки

- `grep -rn "Mozilla\|Firefox" src/` — пусто. `httpx.AsyncClient(` в `src/` остался только внутри `make_client`.
- `tests/test_http_client.py` — 3 passed.
- Полный прогон (`POE2_MCP_NO_DATA_FETCH=1 pytest`): **1053 passed, 13 failed, 12 errors, 40 skipped**. База: 1051 / 12 / 12. Все 12 старых падений и все 12 ошибок те же (нет файлов данных). Новое падение одно: `test_enhancements.py::TestEnhancements::test_character_fetcher`, см. ниже.

## Важная находка: Cloudflare-челлендж на HTML poe.ninja

`test_enhancements::test_character_fetcher` — **живой сетевой тест**: он был в базовой линии и ходит в сеть при каждом прогоне всего набора, поэтому реальные запросы при прогоне всё-таки ушли. Тест берёт выдуманных персонажей (`TestAccount/TestCharacter`). Что показал лог:
- `GET poe.ninja/poe2/profile/.../character/...` (HTML) → **403, `Cf-Mitigated: challenge`, `Server: cloudflare`**. Это бот-челлендж Cloudflare, а не «персонаж не найден».
- ладдер GGG → 200 (не JSON);
- `poe.ninja/poe2/builds/character/...` (HTML) → снова 403 challenge → **circuit-breaker poe.ninja открылся на 15 мин** → `RateLimitedError` → цепочка остановлена, следующий `pathofexile.com/account/view-profile` тоже 403.

Новый слой сработал как задумано. Тест ждал, что `get_character` вернёт `None` без исключения, поэтому он упал.

Последствия:
1. HTML-запрос `get_character_from_poe_ninja` при 403 возвращает `None` и **не доходит** до рабочего SSE/model API: тот вызывается только после ответа 200 на HTML. Значит, при таком ответе Cloudflare основной путь к персонажам был сломан ещё в базовой линии. Был ли челлендж и со старым `Mozilla`-UA, не проверено: дополнительных сетевых запросов я не делала.
2. Пока HTML-запросы к poe.ninja остаются в цепочке, два таких 403 закрывают **весь** poe.ninja на 15 мин, включая рабочие JSON-API (список персонажей, ладдер). **Задача 1.2 (убрать HTML-запросы и сразу идти SSE → model) теперь обязательна**, иначе breaker будет срабатывать на каждом `analyze_character`.
3. Если владелец хочет мягче до 1.2: не считать в breaker 403 с `Cf-Mitigated: challenge` — это одна строка в `SafeTransport`. Я её не делала: задание прямо требует breaker на 403.
- `black==25.11.0 --check src/ tests/ scripts/` — чисто; `PYTHONUTF8=1 isort==9.0.2 --check-only --profile black` — чисто.

## Не сделано / вне задания

- `src/data/update_manager.py` (GitHub API) и `data_distributor.py` ходят напрямую через свой `httpx`, с честным UA; `data_distributor` трогать было запрещено, `update_manager` вне `src/api/`.
- Контакт в UA — ссылка на GitHub (по заданию); формат GGG `OAuth {clientId}/…` — после OAuth.
- Отрицательный кеш, общий `LadderClient`, удаление запасных путей — шаги 1.2/5 плана.

## Доработка по ревью (`docs/master/reviews/w1-http.md`)

Все 9 замечаний проверены по коду и подтвердились. Спорных нет.

| № | Итог |
|---|---|
| 1 | Исправлено. После `sleep` в `_acquire` блокировка хоста проверяется снова: при паузе > 60 с запрос падает с `RateLimitedError`, иначе дожидается конца паузы. Тест `test_queued_requests_recheck_block_after_sleep`: 5 параллельных GET, первый получает 429 → в сеть уходят только 3, которые уже были в полёте. Остальные 2 и сам первый получают ошибку |
| 2 | Выбран вариант (б): 403 с `Cf-Mitigated: challenge` в breaker не считается и счётчик не сбрасывает. Тест `test_cloudflare_challenge_does_not_trip_breaker`. Обычные 403 (приватный профиль GGG, трейд без cookie) по-прежнему считаются, как требует задание: два таких ответа подряд закрывают www.pathofexile.com на 15 мин. Если это мешает, решать в 1.2/1.3 |
| 3 | Исправлено: `except RateLimitedError: raise` перед всеми 10 `except Exception` в `PoeNinjaAPI`. Отдельный тест не писала: правка механическая, та же, что в `CharacterFetcher` |
| 4 | Исправлено: 503 после последнего повтора идёт в breaker. Промежуточные 5xx и любые 4xx счётчик больше не сбрасывают, его сбрасывает только успешный ответ (< 400). Тест `test_503_after_retries_trips_breaker`: 2 вызова × 3 попытки → третий вызов падает с «circuit open» без запроса |
| 5 | Исправлено: `scripts/scrape_poe2db_supports.py` переведён на `make_client`. `grep -rn "Mozilla\|Firefox\|httpx.AsyncClient(" src scripts` находит только `make_client` |
| 6 | `test_poe_ninja_api` и `test_character_fetcher` в `test_enhancements.py` помечены существующим маркером `network`. Новый `tests/conftest.py` пропускает такие тесты, пока не задано `POE2_MCP_NETWORK_TESTS=1`: иначе каждый `pytest` ходил бы на poe.ninja и GGG с IP владельца. Там же общая autouse-фикстура сбрасывает `http_client._HOSTS` между тестами; локальная фикстура из моего теста убрана |
| 7 | Дёшево: текст ошибки теперь «`<host>: requests paused (<причина>)`», для пауз по заголовкам причина — «local pause: X-Rate-Limit near its limit», так что её не спутать с 429. Ограничивать саму паузу не стала: GGG требует уважать окно |
| 8 | Исправлено: POST (поиск трейда) повторяется только при `ConnectError`, то есть когда запрос не дошёл до сервера. На 5xx и таймаут POST не повторяется. Тест `test_post_not_retried_on_5xx` |
| 9 | Отложено в 1.3, как и предлагает ревью |

Для тестов добавлена константа `RETRY_BASE` (база паузы между повторами), чтобы тест 503 не ждал секунды.

### Проверки после доработки

- `tests/test_http_client.py`: 7 passed.
- black и isort по `src/ tests/ scripts/` чистые.
- Полный прогон **без сети** (`HTTP(S)_PROXY=http://127.0.0.1:9`, все HTTP-запросы упираются в мёртвый порт): **1056 passed, 12 failed, 12 errors, 42 skipped** (2 мин 34 с). База: 1051 / 12 / 12. Падения и ошибки поимённо те же, что в базе (нет файлов игровых данных). +5 passed = 7 новых тестов слоя − 2 сетевых теста, которые теперь пропускаются (отсюда +2 skipped).

## Статус

ГОТОВО. Открыто только №9 (заголовки трейда), он уходит в 1.3. Задача 1.2 больше не блокирует вливание: Cloudflare-челлендж в breaker не считается. Но HTML-запросы к poe.ninja по-прежнему впустую тратят лимит и не доходят до SSE API.

