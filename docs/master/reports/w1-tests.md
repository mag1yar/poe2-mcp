# Задача 1.5: 24 падения `pytest tests/`

## Итог (вторая сессия, ветка `claude/w1-tests-2-a26667`)

Статус: **ГОТОВО С ОГОВОРКАМИ**. Таблица решений ниже применена, менялись только `tests/` (кроме `conftest.py`) и этот отчёт. Разделы ниже до «Передачи дел» включительно описывают состояние до правок.

| `pytest tests/`, `POE2_MCP_NO_DATA_FETCH=1` | passed | failed | errors | skipped | xfailed |
|---|---|---|---|---|---|
| До | 1051 | 12 | 12 | 40 | 0 |
| После (252 с, rc=0) | 1050 | 0 | 0 | 62 | 3 |

`black==25.11.0 --check` и `isort==9.0.2 --check-only --profile black` по `src/ tests/ scripts/`: чисто.

- **22 новых skip** (все из таблицы), причина печатается в `-rs`:
  - нет `data/pob_complete_skills.json` (внешняя выгрузка, генератора и копии в бандле нет) или `data/merged_passive_tree.json` (только в data-бандле, нужна сеть): проверка в JSON-фикстуре;
  - пуста `skill_gems` / `support_gems` (наполняет только `populate_database.py`, нужна сеть) или `passive_nodes` (наполнять нечем, дефект 2): `require_rows` в самом тесте. Там, где тест сначала проверяет исходный JSON, skip стоит после этих проверок.
  - Хелперы в новом `tests/data_requirements.py`. Сами проверки не менялись.
- **3 xfail** (`strict=True`, `raises=AssertionError`, только когда нет `data/poe2_mods_extracted.json`): `filters_by_wand`, `no_filter_unchanged`, `excludes_wrong_class`. Причина: `src/mcp_server.py:7611, 7824`, волна 2.
- `excludes_wrong_class` раньше проходил впустую: добавлен `assert "Available PREFIX Mods"`. Отсюда passed 1051 → 1050.
- **Удалений нет**, поэтому grep на мёртвый путь не требуется: все три файла упоминаются в `src/`.
- **Новая находка: зависание на выходе.** Четыре изменённых файла, запущенные отдельно, печатали итог за 9 с, а процесс не завершался (убит по `timeout 240`). Фикстуры не закрывали движок БД (`aiosqlite` 0.22.1). Добавил `db.close()` в три фикстуры `db` и `instance.cleanup()` в фикстуру `mcp` из `test_mod_spawn_tags.py`; после этого тот же набор выходит сам (rc=0). Полный прогон вышел сам.
  - Не проверено: другие тестовые файлы тоже создают сервер без `cleanup()`; запуск их по отдельности может так же зависать.

Оговорки:
- Прогон с файлами из data-бандла и наполненной БД не делался: ветки без skip и xfail не проверены.
- Замечания из «Замечено попутно» про проверки, проходящие на пустых таблицах, и про дату в `data_freshness_metadata` остаются открытыми.
- `tests/conftest.py` из `main` здесь отсутствует и не менялся.

Статус: **ГОТОВО С ОГОВОРКАМИ** (сдан анализ; правки тестов переданы новой сессии). Причины разобраны, `tests/` и `src/` **не менялись**: контекст сессии 38% при лимите 30% (на первой проверке уже было 26%).

## Числа
| | passed | failed | errors | skipped |
|---|---|---|---|---|
| До (свой worktree, `POE2_MCP_NO_DATA_FETCH=1`, 423 с) | 1051 | 12 | 12 | 40 |
| После | не менялось | | | |

`black` и `isort` в этом worktree не запускались.

## Откуда берутся файлы и таблицы
| Что | Генератор в репо | Есть в data-бандле (релиз, нужна сеть) | Кто читает в `src/` |
|---|---|---|---|
| `merged_passive_tree.json` | в `scripts/` не найден | да (`publish_data_release.py:64`); в основном checkout лежит, 6506 узлов | `optimizer/passive_optimizer.py:43`, есть fallback |
| `pob_complete_skills.json` | в `scripts/` не найден | **нет** (в бандле другой `pob_active_skills.json`); в основном checkout тоже нет | `mcp_server.py:5451, 5973` (Tier-2 fallback), `gem_synergy_calculator.py:568`, `skill_optimizer.py:51` |
| `poe2_mods_extracted.json` | не нужен | да; **побайтно равен** `data/game/mods/mods.json` из git | `mcp_server.py:7611, 7824` (только этот путь) |
| БД `passive_nodes` | никто не наполняет | нет | ресурс `poe2://game-data/passives` |
| БД `skill_gems`, `support_gems` | только `populate_database.py` (скрейпер, сеть; не пишет `per_level_stats` и `modifiers`) | нет | ресурс `poe2://game-data/skills`, `gem_synergy_calculator` (при пустой БД берёт FreshDataProvider) |

## Дефекты кода, пункт (в), мастеру
1. `validate_item_mods` и `get_available_mods` читают только legacy `data/poe2_mods_extracted.json`. На чистом клоне без бандла отвечают «Mod database not found», хотя `data/game/mods/mods.json` есть в git. Правка: в `mcp_server.py:7611` и `:7824` использовать canonical путь с legacy fallback, как в `:7396-7399`. Файл был под запретом, не трогал.
2. Ресурсы `poe2://game-data/passives` и `/skills` читают таблицы БД, которые на свежей установке пусты. Репозиторий не даёт способа заполнить `passive_nodes`.

Расхождение из baseline объяснено: `get_available_mods` там отвечал ok, потому что бандл скачал legacy-файл при запуске сервера (вывод по коду и файлам на диске).

## Решения по 24 падениям (не применены)
Удалять ничего не предлагаю: все пути сервер читает.

| Тесты | Причина | Решение |
|---|---|---|
| `skill_data_validation`: total_skill_count, arc_exists_and_has_levels, support_gems_have_tags, per_level_stat_progression, support_gem_modifiers_exist | БД скиллов пуста | skip, если таблица пуста (внешний источник) |
| `passive_tree_validation`: total_passive_node_count, keystone_nodes_have_stats, resolute_technique_exists, passive_stats_are_parseable | `passive_nodes` пуста, наполнять нечем | skip, если таблица пуста; причина: дефект 2 |
| `data_consistency`: data_completeness_summary | деление на 0 на пустой БД | тот же skip |
| `data_consistency`: cross_reference_sample_skills, data_freshness_metadata, skill_counts_match_metadata; `skill_data_validation`: plasma_blast_base_multiplier, arc_conversion_in_source, skill_metadata_consistency, sample_skills_cross_reference | нет `pob_complete_skills.json` | skip в фикстуре, если файла нет; тем, что берут и `db`, нужен ещё skip по пустой БД |
| `passive_tree_validation`: keystone_stats_from_merged_data, notable_stats_from_merged_data, overall_stats_coverage, sample_keystones_cross_reference; `data_consistency`: cross_reference_sample_passives | нет `merged_passive_tree.json` | skip в фикстуре, если файла нет; sample_keystones_cross_reference нужен ещё skip по пустой БД |
| `mod_spawn_tags`: filters_by_wand, no_filter_unchanged | дефект 1 | **решено мастером:** `xfail(condition=нет legacy-файла, strict=True)`, в reason ссылка на `mcp_server.py:7611/7824`; не копировать `mods.json` в фикстуре, это спрячет дефект |

Проверки внутри тестов не ослаблять.

## Замечено попутно
- `test_get_available_mods_excludes_wrong_class` проходит впустую: в тексте ошибки нет `### Strength`. Добавить `assert "Available PREFIX Mods" in text` и тот же xfail.
- Часть DB-тестов (`no_null_*`, `no_duplicate_*`, `*_valid_json`, `required_level`, `positions`) проходит на пустых таблицах и ничего не проверяет.
- `data_freshness_metadata` требует дату извлечения 2025-11/12: на новых данных упадёт.
- С файлами из бандла тесты не прогонялись.

## Передача дел

**Сделано:** прогон до правок (числа выше), причины всех 24 падений, таблица решений выше, этот отчёт. `tests/` и `src/` не менялись; критерий «0 failed, 0 errors» **не достигнут**.

**Решение мастера по (в):** `src/mcp_server.py` не трогать (его меняет задача 1.1, `validate_item_mods` переделывается в 3.5.2). Тесты модов получают xfail с причиной и ссылкой на `mcp_server.py:7611/7824`; починка уходит в волну 2.

**Не подтверждено мастером:** skip для остальных 22 тестов и отказ от удаления (предложение из таблицы).

**Следующий шаг (новая сессия):**
1. `tests/test_skill_data_validation.py`, `test_passive_tree_validation.py`, `test_data_consistency.py`: `pytest.skip` в JSON-фикстурах при отсутствии файла; хелпер «нужна непустая таблица» только для тестов из таблицы.
2. `tests/test_mod_spawn_tags.py`: xfail для filters_by_wand и no_filter_unchanged; туда же excludes_wrong_class вместе с `assert "Available PREFIX Mods" in text` (см. «Замечено попутно»).
3. `pytest tests/` с `POE2_MCP_NO_DATA_FETCH=1` (ожидание: 0 failed, 0 errors; около 7 минут, запускать в фоне), `black==25.11.0 --check` и `PYTHONUTF8=1 isort --check-only --profile black` по `src/ tests/ scripts/`.
4. Дописать в отчёт числа после и закоммитить. `venv/` в worktree `w1-tests-1a45d1` готов.
