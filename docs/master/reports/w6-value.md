# w6-value — задача 3.5.10, инструмент `evaluate_item(text, league?)`

Статус: **ГОТОВО С ОГОВОРКАМИ** (оговорки — в конце).

## Что сделано
- `src/api/item_value.py` — `rare_filters(item)`: фильтры трейда для редкого предмета
  (тип базы, ilvl, ценные моды). Перевод game stat id → trade stat id `explicit.*`
  по `data/game/i18n/trade_stats_ru.json` (там же лежат trade id и id статов игры).
- `src/mcp_server.py` — инструмент `evaluate_item` в `_register_tools()`, ветка в
  диспетчере и обработчик `_handle_evaluate_item`. Он **ничего не дублирует**: вызывает
  готовые обработчики `unique_price`, `currency_price`, `search_trade_items`,
  `validate_item_mods`, `get_mod_pool` и склеивает их текст. Чужие обработчики не
  тронуты; из `get_mod_pool` берутся только строки `Free slots…`/`Error…`, поэтому
  правки другой сессии в этом обработчике на `evaluate_item` не влияют (если формат
  строки «Free slots (rare): prefixes N, suffixes M» сохранится).
- `tests/test_evaluate_item.py` — 6 тестов на настоящих образцах, сеть замокана
  (poe.ninja и обмен — заглушки, трейд — `MockTransport` из `test_trade_api`).

## Маршрут по типу предмета
| Тип | Источник цены |
|---|---|
| Unique | `unique_price` (poe.ninja) по имени + строка «ваш экземпляр: база X, corrupted/нет» — отчёт ninja уже выводит варианты по базе (Runemastered — отдельная база) и порче |
| Currency (валюта, руны, эссенции, аугменты) | `currency_price` (обмен GGG) |
| Rare | ссылка на трейд с фильтрами; с POESESSID — один поиск + цены до 10 листингов (через `search_trade_items`, 1 POST + 1 GET); без него — «цену редкого без трейда не оценить, вот ссылка» |
| прочее (Magic, Normal, Gem…) | «источника цены нет», только проверка модов |

Плюс: `validate_item_mods` для Rare/Magic (по сопоставленным mod id, `allow_essence` и
`allow_desecrated` включены — предмет реальный, проверяем разбор, а не «законность»);
для Rare — свободные слоты из `get_mod_pool` и «можно докрафтить», если не коррапт.
В конце — «Known from the item text» (точно), «Price» (с источником и временем снимка
из отчёта источника), «How sure» (оценка / нет цены / почему).

## Правило «ценных модов» для фильтра
1. Берём только явные аффиксы (prefix / suffix / explicit из простого Ctrl+C), которые
   парсер сопоставил со статами игры и у которых есть trade id `explicit.*`.
   Импликиты, руны, моды без trade id — не берём (последние перечисляются в Note).
2. Сортируем по тиру: T1 лучше; мод без тира (простой Ctrl+C, крафт) — в конец.
3. Берём все моды T1–T2, но не меньше 3 и не больше 6.
4. Минимум = 90% от значения (для «Adds X to Y» — 90% от среднего, так сравнивает сайт;
   ≥10 — округление вниз до целого, меньше — до десятых).
5. Тип базы — только для английского текста; ilvl — `min = ilvl предмета`.

Ограничение эвристики: тир не равен ценности. «+3 к уровню умений атак» (крафт, без
тира) не попадёт в фильтр, а «Gain 74 Life per enemy killed» T1 попадёт.

## Примеры ответа (league подставлен, poe.ninja замокан, POESESSID нет)

### Alpha's Howl (уник, коррапт)
```
# Evaluate: Alpha's Howl (Forbidden Rites)
## Known from the item text
- Rarity: Unique; class: Helmets; base: Armoured Cap
- Item level: 82; quality: 20%
- Modifiers read: 5 (0 explicit), 4 matched to game data
- Flags: corrupted
## Price
<отчёт unique_price: цены по вариантам, снимок, источник>
**Your copy:** base `Armoured Cap`, corrupted. Compare with the line of the same base
and corruption above (a 'Runemastered' base is its own line).
## Mod check
Corrupted: it cannot be crafted further.
## How sure
- Estimate: poe.ninja aggregates asking prices, not sales; the rolls of your copy are
  not taken into account.
- Sources and freshness are in the price section above (...)
```

### Apocalypse Knot, Amethyst Ring (редкое)
```
## Known from the item text
- Rarity: Rare; class: Rings; base: Amethyst Ring
- Item level: 82; quality: 0%
- Modifiers read: 7 (6 explicit), 7 matched to game data
- Flags: desecrated
## Price
Filters: 30% increased Lightning Damage (T1); +114 to maximum Life (T1); +24% to Chaos
Resistance (T1); +13% to Lightning and Chaos Resistances (T1); minimum = 90% of your roll.
# Trade search (Forbidden Rites)
**Open in your browser:** https://www.pathofexile.com/trade2/search/poe2/Forbidden%20Rites?q=...
  (type Amethyst Ring, ilvl ≥ 82, 4 стата с min 27 / 102 / 21 / 11) + JSON запроса
Automatic search is off (no POESESSID). ...
## Mod check
**Verdict:** NOT CONFIRMED ... Prefixes: 3/3, Suffixes: 3/3
Error: the mod pool needs groups, spawn weights and base tags (...). No data.
## How sure
- No price: a rare cannot be priced without trade listings. Open the link; it searches
  for similar items.
```
С POESESSID вместо «Automatic search is off» — «Found N listings, cheapest 10» и цены.

### Тяжёлое чистилище, русский самострел (редкое)
```
- Rarity: Rare; class: Самострелы; base: Двойной самострел
- Modifiers read: 9 (6 explicit), 9 matched to game data
- Flags: fractured, desecrated
## Price
Filters: Adds # to # Cold Damage (T1); #% increased Attack Speed (T1); Gain # Life per
enemy killed (T1); #% increased Elemental Damage with Attacks (T2); minimum = 90% of your roll.
- Note: base 'Двойной самострел' is not in English: set the base type on the site by hand
<ссылка: 4 стата (min 130 / 16 / 66 / 93), ilvl ≥ 82, без типа базы>
## Mod check
... Prefixes: 3/3, Suffixes: 2/3
```

## Проверки
- `pytest`: 1239 passed, 64 skipped (весь набор) + новые 6 в `test_evaluate_item.py`.
- `black --check src tests`, `isort --check-only src tests` — чисто (venv основной папки;
  isort под `PYTHONUTF8=1`, иначе он спотыкается о кодировку двух чужих тестов).

## Оговорки
1. **Свободные слоты в этом worktree не считаются**: нет дампа repoe (`get_mod_pool`
   отвечает «No data»). `evaluate_item` честно показывает эту строку. С дампом
   (`scripts/fetch_repoe_data.py`) будет «Free slots (rare): …» и подсказка про крафт.
2. **Русский клиент**: базы нет на английском → фильтр без типа базы (с пометкой);
   уник по русскому имени poe.ninja не найдёт — инструмент так и говорит; русское
   имя валюты обмен, скорее всего, не найдёт (тоже сказано).
3. **Крафт-мод без тира** у русского самострела в `validate_item_mods` не попал
   (нет mod id) — отсюда «Suffixes 2/3» при трёх суффиксах.
4. Вывод для редкого длинный: `search_trade_items` печатает JSON запроса. Оставлено как
   есть ради переиспользования; для оверлея можно будет добавить короткий режим.
5. Фильтр `explicit.*` — фрактурные и осквернённые моды на сайте ищутся как явные
   (так в PoE1; в PoE2 вживую не проверено).

## Доработка по ревью 6.2 (`docs/master/reviews/w6-value.md`)

**№1 — русский редкий искался по всем классам.** Подтверждено. Согласованный путь
«карта баз ru→en из `/api/trade2/data/items`» **невозможен честно**: в ответах нет id,
а порядок баз в ru и en разный. Пример (погрешность не в конце списка): ru «Лук стража»
стоит напротив en «Recurve Bow», у рунных вариантов щитов порядок свой; в `armour`
у ru на одну запись больше. Склейка по позиции даёт неверные пары, поэтому карта баз
не закоммичена, и критерий `type: "Gemini Crossbow"` не выполнен.
Сделан запасной вариант из задачи: **категория по item_class**.
- `scripts/fetch_trade_categories.py` — 2 GET (`{ru,www}.pathofexile.com/api/trade2/data/filters`)
  через `http_client`, стоп на любом не-200. Результат: `data/game/i18n/trade_categories.json`
  (63 категории, `{id: {ru, en}}`, source + fetched_at). В рантайме сети нет.
- Подписи категорий в единственном числе, классы — во множественном: сравнение по основам
  слов, число слов должно совпасть, совпадение одно. «Самострелы» → `weapon.crossbow`,
  «Кольца» → `accessory.ring`, «Боевые посохи» → `weapon.warstaff`, «Посохи» → `weapon.staff`.
- Русский самострел теперь ищется так: 4 стата, ilvl ≥ 82, `category: weapon.crossbow`
  (+ подсказка выставить базу на сайте).
- Запросов к сайту в ходе работы: 2 (items, неудачная склейка) + 2 (items, сохранены
  для анализа) + 2 (filters) = 6, все 200, без cookie.

**№2 — поиск без сопоставимых фильтров.** Подтверждено. Если выбрано меньше
`MIN_STATS` статов или нет ни базы, ни категории — поиска нет, только ссылка и
«No price: no comparable filters …». Тест: cookie включён, 0 запросов.

Мелочи: №3 (строка «How sure» с cookie — по факту листингов), №4 («Fairly sure» у валюты
только при найденном курсе), №6 (без ilvl сказано, что проверка взяла 83) — сделаны.
№5 (минимум для отрицательных значений) и №7 (русская база в `get_mod_pool`) — нет:
для №7 нужна та самая карта баз, которой нет.

Проверки: pytest 1241 passed, 64 skipped; black и isort чисто.
