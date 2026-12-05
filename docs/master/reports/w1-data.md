# w1-data — задача 2.1: адаптер `repoe-fork/poe2` → `data/game/*`

Статус: **НУЖЕН КОНТЕКСТ.** Разведка формата закончена, код не написан. Сессия остановилась по
правилу брифа: контекст дошёл до 37% (около 18% из них — системные инструменты и MCP ещё до начала работы).

## Что установлено

### Источник
- Официальный путь публикации — **GitHub Pages**: `https://repoe-fork.github.io/poe2/<файл>`. Корень Pages =
  папка `data/` репозитория. `version.txt` лежит в корне (`0.5.5.10`), там же `exported-version.txt`.
  У каждого файла есть вариант `*.min.json`, он примерно на 30% меньше. Releases нет (0).
  Ветка репозитория `master`, последний push 2026-11-29. Pages отдаёт `ETag` и `Last-Modified`, их можно хранить в кеше.
- Кеш: `data/extracted/repoe/<version>/` (папка уже в `.gitignore:247`). Уже скачано (UA
  `poe2-mcp/1.0.0 (+https://github.com/mag1yar/poe2-mcp)`, версия из `src/__init__.py`):
  `version.txt`, `mods.min.json` 9.2 МБ, `base_items.min.json` 3.1, `skill_gems.min.json` 1.0,
  `skills.min.json` 14.5, `stats_by_file.min.json` 9.5, `item_classes.min.json`. Повторно качать не нужно.

### Соответствие наборов (дамп 0.5.5.10 → наше 0.5 r12)

| Наш набор | Наше число | Файл дампа | Число в дампе | Перевод |
|---|---|---|---|---|
| `mods` | 16 788 | `mods.json` (dict по mod_id) | 16 911 | прямой, см. ниже |
| `mods/spawn_tags.json` | 7 466 | из `mods.spawn_weights` | — | прямой; брать только теги с весом > 0 (наш старый файл включал теги с весом 0, отсюда ложное «мод доступен») |
| `base_items` | 5 382 | `base_items.json` | 5 496 | прямой: `id`, `name`, `item_class` есть; `item_class_name` берётся из `item_classes.json[cls].name`; `row_index` в дампе нет |
| `support_gems` | 680 | `skills.json`, записи с ключом `support_gem` | **680** | прямой: ключ = id эффекта (`SupportAbidingHexPlayer`), совпадает с нашими ключами. У нас `effects`, `tags`, `max_level` пусты во всех 680 записях, `compatible_with` везде `[spell, attack]`. В дампе есть настоящие `allowed_types`/`excluded_types`/`added_types` и статы в `stat_sets[].static.stats` |
| `skill_gems` | 965 (из PoB2) | `skill_gems.json` 1 191 (support 642 / active 505 / spirit 44) + `skills.json` | 1 191 | частичный: `gem_id`=`base_item.id`, `name`=`base_item.display_name`, `requirements` из `requirement_weights`, `tier`=`crafting_level`, `tags`, `effect_id`=`grants_skills[0]`, `skill_types`=`active_skill.types`, `cast_time`=мс/1000, `spirit` из `static.reservations`. **Нет** `level_requirement` по уровням, `natural_max_level`, `tag_string`, наших категорий `gem_type` (Attack/Spell/Buff…). В дампе только active/support/spirit |
| `stats` | 27 013 (`row_index`→`stat_id`) | **нет `stats.json`** | — | не прямой: `row_index` в дампе нет. Можно собрать только список `stat_id` (из `mods.stats[].id` + `stats_by_file` tokens). `game_data.load_stats()` упадёт на `entry["row_index"]` (KeyError). `mod_data.load_stat_lookup` такие записи пропускает и не падает |

Остальные файлы дампа (`augments`, `tags`, `tag_details`, `item_classes`, `mods_by_base`, `uniques`,
`keywords`, `ascendancies`, `passive_skill_trees/`, `stat_translations/`) по формату к нашим наборам не подходят,
переводить их не стоит. Для крафта их лучше хранить в дампе как есть.

### Перевод модов (обратно совместимый)
Запись дампа (пример `Strength1`): `name, domain:"item", generation_type:"suffix", required_level,
stats:[{id,min,max}], groups, type, spawn_weights:[{tag,weight}] (порядок важен), generation_weights,
implicit_tags, adds_tags, is_essence_only, grants_effects, grants_skill_gems, text`.

Предлагаемая наша запись:
- старые поля: `mod_id`, `display_name`=name, `level_requirement`=required_level,
  `generation_type_name`=upper(generation_type), `generation_type` (int), `domain` (int),
  `stats:[{stat_id, min_value, max_value, is_empty:false}]`, `active_stat_count`;
- int-коды `domain` и `generation_type` вывести эмпирически по пересечению mod_id со старым `mods.json`.
  У нас 30 разных int-доменов, в дампе строки. Если строку сопоставить нельзя, ставить `null` и сохранять `domain_name`;
- новые поля для крафта: `domain_name`, `type`, `groups`, `spawn_weights` (упорядоченный список),
  `generation_weights`, `implicit_tags`, `adds_tags`, `is_essence_only`, `grants_effects`, `text`;
- потерянные поля: `stat_key`/`stat_key_high` (индекс строки в Stats), `hash`, `type_key`, `row_index`
  (можно взять порядок в дампе, но это не индекс строки таблицы), пустые «слоты» статов.

Читатели модов (`mod_data.py`, `stat_source_index.py`, `game_data.find_mods_*`, `mcp_server.py` ~7140–7900)
берут `mod_id`, `display_name`, `generation_type_name`, `level_requirement`, `domain`, `stats[].stat_id/min_value/max_value/is_empty`.
Всё это сохраняется.

### Версионирование (решение, сервер не трогает)
Многие читатели **зашивают пути** `data/game/<набор>/...` прямо в код (`mcp_server.py` 5157, 5359, 5920;
`fresh_data_provider.py:22-23`; `support_validation.py:101`; `mod_data.py:123,180`), а не через константы
`game_data.py`. Поэтому активная версия остаётся на старых путях. Новая кладётся рядом:
`data/game/versions/0.5.5.10/<набор>/<файл>.json` + `metadata.json`, в `version.json` добавляется ключ
`available_versions: {"0.5.5.10": {...}}`. Переключение = копирование в канонические пути (отдельный шаг,
только при зелёных тестах). Как сервер выбирает данные, эта схема не меняет, поэтому спрашивать мастера не нужно.

Объём: старые файлы с отступами (`mods.json` 20 МБ). Если писать компактный JSON, по оценке выйдет около 25 МБ на 0.5.5,
это меньше порога в 50 МБ. Проверить после генерации.

### Что сломается при переключении (предварительно)
- `tests/test_game_data.py::test_load_stats_*`: в дампе нет `row_index`.
- `tests/test_skill_gems_dataset.py`: проверяет `metadata["filename"]`, поля PoB (`natural_max_level`,
  уровни с `level_requirement`) и конкретные гемы. Нужен сравнительный прогон.
- `tests/test_fresh_provider_base_items.py`, `test_mod_spawn_tags.py` (реальные данные): числа записей.
- `stat_descriptions`, `passive_tree`, `ascendancies` дамп не заменяет. Они остаются от 0.5.

**Рекомендация:** не переключать. Положить 0.5.5 рядом, к 1.0 переписать читателей на поля дампа (в первую очередь `stats`→`stat_id`).

## Передача дел (следующей сессии)
1. Окружение: `venv` в worktree ставился в фоне (`pip install -e . pytest pytest-asyncio black==25.11.0 isort==9.0.2`),
   установка завершилась успешно (pytest запускается).
2. Написать `src/data/repoe_adapter.py`: чистые функции `convert_mods`, `spawn_tags_from_mods`,
   `convert_base_items`, `convert_support_gems`, `convert_skill_gems`, `stat_ids` по таблице выше.
   Код из repoe-fork не копировать.
3. `scripts/fetch_repoe_data.py`: `urllib.request` с UA, base `https://repoe-fork.github.io/poe2/`.
   Сначала `version.txt`. Если `data/extracted/repoe/<v>/` уже полон, не качать. Затем конвертация в
   `data/game/versions/<v>/` и запись `available_versions` в `version.json`. Ключ `--offline`/`--force`.
4. `tests/fixtures/repoe_mini/*.json` (2–3 записи на файл, например `Strength1`, `SupportAbidingHexPlayer`,
   Alchemist's Boon) + `tests/test_repoe_adapter.py`.
5. Сравнение: числа (таблица выше), потерянные/новые поля, выборочно смысл (например, `Strength1` в 0.5.5
   получил теги `spear/flail/crossbow/talisman`, а у тега `default` вес 0). Прогон тестов с подменой на 0.5.5 во временной копии.
6. Проверки: `POE2_MCP_NO_DATA_FETCH=1 pytest` (база 1051 passed / 12 failed / 12 errors), black, isort.

Коммитов кода нет. Есть только этот отчёт.

---

## Исполнение (вторая сессия, 2026-12-05)

Статус: **ГОТОВО С ОГОВОРКАМИ.** Пункты 2–6 «Передачи дел» выполнены, активные данные остались 0.5 r12.

### Сделано
- `src/data/repoe_adapter.py` — чистые функции конвертации.
- `scripts/fetch_repoe_data.py` — `version.txt` → кеш `data/extracted/repoe/<v>/` → `data/game/versions/<v>/`
  → `available_versions` в `version.json`; `--offline`, `--force`.
- `tests/fixtures/repoe_mini/`, `tests/test_repoe_adapter.py` (10 тестов).

Выгрузка 0.5.5.10 — 15 МБ. **Она не закоммичена** (`data/game/versions/` добавлена в `.gitignore`, изменение
`version.json` откачено): `data_policy` в `version.json` обещает, что сторонние извлечения в репозиторий не кладутся.
Это решение мастера/владельца. Восстановить: `python scripts/fetch_repoe_data.py`.

Скрипт в этой сессии запускался по кешу прошлой сессии: шесть файлов уже лежали, из сети брался только
`version.txt`. Ветка скачивания файлов (в том числе `--force`) на живой сети **не прогонялась**.

### Отличия от плана выше
- `generation_type` `unique` пишется как `generation_type_name: "IMPLICIT"` (10 308 модов): так называет код 3
  наш 0.5 r12, и это значение публичного фильтра сервера (`mcp_server.py:1461`). `upper()` его ломал бы.
- Имена саппортов — `"<display_name> Support"`, как в 0.5 r12 (без этого не находится `Wildfire Support`).
  Четыре эффекта без предмета-гема названы своим id.
- Base items: строки `[DNT]…` отброшены; пустое `name` заменяется на id (так было в 0.5 r12).
- Коды `domain`/`generation_type` зашиты таблицами (выведены по общим mod_id): после переключения выводить их
  из канонических данных было бы нельзя.
- `compatible_with` оставлен прежней заглушкой `["spell","attack"]`; настоящие правила — `allowed_types`,
  `excluded_types`, `added_types`.
- `ETag` не хранится: если дамп переопубликуют под той же версией, нужен `--force`.

### Сравнение 0.5 r12 → 0.5.5.10

| Набор | 0.5 r12 | 0.5.5.10 | общих | убрано / добавлено | потерянные поля | новые поля |
|---|---|---|---|---|---|---|
| mods | 16 788 | 16 911 | 16 564 | 224 / 347 | `hash`, `row_index`, `type_key` (и `stat_key*` внутри stats, пустые слоты) | `domain_name`, `type`, `groups`, `spawn_weights`, `generation_weights`, `adds_tags`, `implicit_tags`, `is_essence_only`, `grants_effects`, `text` |
| spawn_tags | 7 466 | 5 487 | 5 401 | 2 065 / 86 | — | — |
| base_items | 5 382 | 5 409 | 5 382 | 0 / 27 | `row_index` | `domain`, `tags`, `drop_level`, `implicits`, `release_state` |
| support_gems | 680 | 680 | 680 | 0 / 0 | `row_index` | `allowed_types`, `excluded_types`, `added_types`, `supports_gems_only` |
| skill_gems | 965 | 1 191 | 183 по `gem_id` (958 по имени) | см. ниже | `additional_stat_sets`, `base_type_name`, `tag_string`, `variant_id`, уровни, `stat_sets` | `grants_skills`, `release_state`, `granted_effect.spirit_reservation` |
| stats | 27 013 | 14 841 | 14 691 | 12 322 / 150 | `row_index` | — |

По общим модам: `display_name` отличается у 12, `level_requirement` у 12, `domain` у 0, `generation_type` у 3
(суффиксы стали unique), `stats` у 950 (856 — другое число статов, 75 — значения, 19 — id);
`generation_type_name` у 977 (бывшие `UNKNOWN(n)` получили настоящие имена).
`Strength1`: добавились `spear/flail/crossbow/talisman`; ушли `sanctum_monster`, `trap`, `sanctum_key`,
`armour_divination`, `default`. У spawn_tags убыль в основном ожидаемая (теги с весом 0 больше не пишутся),
поштучно это не проверялось.
`gem_id` в дампе другие (`…/Items/Gem/SkillGem…`, у PoB2 `…/Items/Gems/SkillGem…Support`); по имени из старых
пропали только `Morrigan's Insight` и `Oisin's Oath`. Имена саппортов отличаются у 445 из 680
(напр. старое `Fist Of War Three Support`, новое `Fist of War III Support`).

### Проверки
- `POE2_MCP_NO_DATA_FETCH=1 pytest`, текущие данные: **1061 passed, 12 failed, 12 errors, 40 skipped**
  (база 1051/12/12 + 10 новых тестов).
- То же с временной подменой на 0.5.5.10 (после возвращено): 1036 passed, **37 failed**, 12 errors —
  25 новых падений: skill_gems_dataset 9, inspect_support_gem_wildfire 3, spirit_reservation 3,
  token_optimization 3, game_data (stats) 2, mcp_integration 2, ещё три файла по одному.
- `black==25.11.0 --check src tests scripts` и `isort==9.0.2 --check-only --profile black` — чисто.

### До переключения (к 1.0)
1. Читатели skill_gems фильтруют по категориям PoB (`gem_type` `Spell`/`Attack`/`Buff`…), ждут `levels`
   и `matched_effect_count`; с дампом `list_all_spells` получает 0 заклинаний.
2. `game_data.load_stats()` требует `row_index`.
3. Поиск саппортов и их `inspect` опираются на старые имена и форму метаданных.
4. `stat_descriptions`, `passive_tree`, `ascendancies`, `skill_gems_v2` дамп не заменяет.
