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
   результат не проверен. Проверить `venv/Scripts/python -m pytest --version`.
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
