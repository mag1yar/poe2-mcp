# w2-data — задача 2.1b: новая версия данных включается одной командой

Статус: **ГОТОВО С ОГОВОРКАМИ** (оговорки внизу). Ветка `claude/w2-data-c0ffc6`, от `2c6a427`.
Активной после слияния остаётся 0.5 r12. Как сервер выбирает активную версию, не менялось:
он по-прежнему читает `data/game/<набор>/`. Поэтому мастеру не писала.
`src/api/` и `src/mcp_server.py` не трогала.

## Проверки

| Активные данные | `POE2_MCP_NO_DATA_FETCH=1 pytest` |
|---|---|
| 0.5 r12 | **1076 passed, 63 skipped, 3 xfailed, 0 failed** |
| 0.5.5.10 (`--activate 0.5.5.10`) | **1070 passed, 69 skipped, 3 xfailed, 0 failed** |

При 0.5.5 добавляется 6 пропусков, у каждого указана причина: 3 теста Tier-2 в `inspect_support_gem` (на дампе Fire Attunement
есть в основном `support_gems`, и Tier 2 не достигается), 2 теста `load_stats` и 1 тест `load_stat_lookup`
(в дампе нет `row_index`).
`black==25.11.0 --check` и `PYTHONUTF8=1 isort==9.0.2 --check-only --profile black` по `src tests scripts` — чисто.
Цикл переключения и отката прогнан на кеше без сети: `--activate 0.5.5.10` → `--rollback`. После отката `git status data/` пуст,
файлы вернулись байт в байт. Цикл покрыт тестом `test_offline_run_writes_version_beside_active_data`.
Кеш 0.5.5.10 скачан в этой сессии с `repoe-fork.github.io`, других обращений к сети не было.

## Пять важных замечаний ревью

| # | Подтвердилось? | Что сделано |
|---|---|---|
| 1 spawn_tags теряет порядок | да, в плоском списке порядок не выразить | **Спорное, без молчаливой починки.** Формат файла не менялся: для запроса по одному тегу, как в `get_available_mods`, он верен. Добавлены `repoe_adapter.spawn_weight(spawn_weights, item_tags)` (решает первый совпавший тег) и тест на пример из ревью (`gloves:0, str_armour:1`). В докстринге `spawn_tags_from_mods` написано, что для реальной базы (3.5.2, 3.5.4) нужен `mods.json → spawn_weights` через `spawn_weight`. Фраза отчёта w1 «фильтр убирает ложное "доступен"» верна только для одного тега |
| 2 `register()` пачкает `version.json` | да (`git status` после запуска) | список версий перенесён в `data/game/versions/index.json` (в ignore). Без `--activate` скрипт не меняет отслеживаемые файлы |
| 3 нет переключения, версия врёт | да | `--activate [V]`, `--rollback`, `--test` (см. ниже). Верх `version.json` переписывается: `patch_version`, `released_as: repoe-<v>`, `extracted_at`, `datasets.*` (путь, файлы, `record_count`, `source`). `provenance` и `inspect_*` показывают `repoe-0.5.5.10` |
| 4 поломки читателей | да, все воспроизведены | разбор ниже |
| 5 `gem_type` с другим смыслом | да | категория дампа перенесена в новое поле `gem_kind`. `gem_type` выводится по правилам PoB2 (`_CATEGORY_RULES`: теги и типы навыка). Сверка с 0.5 r12 по именам: 913 из 958 совпадают. `Spell` ни разу не присвоен не-заклинанию, но 18 заклинаний PoB попадают в Buff или Minion. `list_all_spells` на 0.5.5 видит 95 заклинаний |

Мелочи: п. 9 (`_get` теперь читает не больше 200 МБ) закрыт. П. 7 (`grants_skill_gems`), 8 (число в старом отчёте) и 10 (ETag) не делала, нужен `--force`.
П. 6 (`data_policy` и фикстуры) остаётся решением владельца.

## Разбор 25 падений при активной 0.5.5

| Тесты | Причина | Исправление |
|---|---|---|
| `test_mcp_integration` ×2, `test_token_optimization` ×3 (`list_all_spells`, `inspect_spell_gem`) | адаптер: `gem_type` = Active/Support/Spirit, ноль заклинаний | адаптер: `gem_type` по категориям PoB2 (п. 5) |
| `test_spirit_reservation_surface` ×3 | адаптер: пустые `levels`; читатель берёт spirit и стоимость из уровней | адаптер: `levels` из `per_level` + `static` в старой форме (`cost {type,value}`, `cooldown` в секундах, `spirit_reservation_flat`) |
| `test_skill_gems_dataset`: required_fields, metadata, join_rate | адаптер: не было полей `additional_stat_sets`, `variant_id`, `tag_string`, `base_type_name`, `extracted_at`/`source_repo`/`source_commit`/`matched_effect_count` | адаптер и `convert()` пишут их. `additional_stat_sets` взяты из id наборов статов навыка (у Ice Nova совпадает с PoB). `natural_max_level` выводится: 40 строк уровней дают 20, иначе 1 (совпадает для 401 из 411) |
| `test_skill_gems_dataset`: gem_types, ice_nova | адаптер (п. 5) | п. 5 |
| `test_skill_gems_dataset`: metadata_prefix, wildfire gem_id, spell_count=99 | тест привязан к PoB2 или числам 0.5: в игре есть `Metadata/Items/Gem/` и `Metadata/items/`, id Wildfire `SupportGemWildfire` | тест: любой `metadata/items/` без учёта регистра; оба id Wildfire; точное 99 только для PoB2-источника, для дампа ≥ 80 |
| `test_fresh_provider_canonical_support_gems::tempestuous_tempo` | читатель и данные: в 0.5.5 гем переименован в **Rising Tempest**, id эффекта прежний | `get_support_gem_by_name` сравнивает и с именем, выведенным из id (`name_from_effect_id`). Эффекты без предмета-гема тоже получают читаемое имя и `has_gem_item: false` |
| `test_validation_tools_integration::test_trace_dps_invalid_combination` | читатель: в 0.5.5 ступени саппортов пишутся римскими цифрами (`Projectile Acceleration I`, `Fist of War III`), а в 0.5 r12 словами | общий `normalize_gem_name` в `fresh_data_provider`: `Three`=`III`, `I`=без номера. Его использует и `gem_synergy_calculator` (там, где раньше был `_normalize_gem_name`) |
| `test_inspect_support_gem_wildfire` Tier-2 ×3 | тест привязан к 0.5: Fire Attunement теперь в Tier 1, к тому же с `tier` и `requirements` (адаптер добавил их в `support_gems`) | тест пропускается с причиной, если Fire Attunement есть в основном `support_gems` |
| `test_game_data` load_stats ×2, `test_mod_inline_stat_id` ×1 | читатель: `load_stats` падал с KeyError на `row_index` | `load_stats` пропускает записи без `row_index`. Тесты пропускаются, если у активных статов нет `row_index` (моды дампа несут `stat_id` прямо в записи) |
| `test_repoe_adapter` offline | мой перенос `available_versions` | тест теперь проверяет `index.json`, `--activate` и `--rollback` |

## Команда (описана в `data/game/README.md`)

```
python scripts/fetch_repoe_data.py --activate --test    # скачать latest, конвертировать, сделать активной, прогнать pytest, откатить при красных
python scripts/fetch_repoe_data.py --activate 0.5.5.10  # активировать версию из кеша, без сети
python scripts/fetch_repoe_data.py --rollback           # вернуть то, что было до последнего --activate
```

Перед заменой текущие файлы копируются в `data/game/versions/_previous/` (один шаг отката). После `--activate`
отслеживаемые файлы `data/game/` изменены. Чтобы выпустить новые данные, их надо закоммитить, иначе — `--rollback`.

## Оговорки и что не проверено

- `--activate` без версии (скачивание latest) на живой сети не прогоняла: кеш уже был. Ветка скачивания
  та же, что в w1, её проверил запуск в начале сессии.
- Дамп не заменяет `passive_tree`, `ascendancies`, `stat_descriptions`, `skill_gems_v2` (задачи 2.2 и 2.4).
  `check_tree_freshness` сравнит дерево 0.5 с `patch_version` новой версии.
- В `mcp_server.py` (не трогала) остались зашитые подписи: `inspect_spell_gem` печатает «Gem Metadata (PoB2 Gems.lua)»
  и «PoB2 origin/dev @ …» при любом источнике. `search_mods` ловит KeyError на `row_index` и идёт дальше
  без таблицы статов, моды при этом ищутся по `stat_id` из записи. Это косметика, но на 1.0 стоит поправить.
- Если закоммитить 0.5.5 как активную, `mods.json` из 20 МБ с отступами станет компактным (11 МБ): дифф большой.
  Это решение владельца вместе с `data_policy` (п. 6).
- `gem_type` выведен эвристикой (95% совпадений с PoB2). Для точных категорий на 1.0 нужен PoB2 `Gems.lua`.

## Передача дел
Делать больше нечего. Если владелец решит включить 0.5.5 или 1.0 по умолчанию: `--activate <v> --test`, затем
закоммитить `data/game/` и обновить строку «Current status» в README.

## Правки по ревью (`docs/master/reviews/w2-data.md`)

| # | Подтвердилось? | Что сделано |
|---|---|---|
| 1 важно: второй `--activate` затирает снимок | да | снимок больше не перезаписывается: следующий `--activate` досохраняет только файлы, которых в снимке ещё нет. `--rollback` всегда ведёт к состоянию до первого `--activate`. Проверено: `--activate 0.5.5.10` ×2 → `--rollback` → `patch_version "0.5"`, `git status data/` пуст. В тест добавлен повторный `--activate` |
| 2 важно: 18 заклинаний PoB2 ушли в Buff/Minion | да | правило `Spell` поставлено раньше `minion`/`persistent`/`buff`. Сверка с r12 по именам: 925 из 958 совпадают, ни одно заклинание PoB2 не теряется. Обратная цена: 5 баффов PoB2 и 1 саппорт теперь `Spell`. Порог `≥ 80` в тесте заменён списком имён (Unearth, Skyfall, Encase in Jade, Fireball, Ice Nova), добавлена проверка «нет `[DNT]`». 44 гема с `Active` не трогала: это гемы без типов навыка, для них категории PoB2 не вывести |
| 3 важно: 71 служебный `[DNT]` гем | да | `convert_skill_gems` отбрасывает имена на `[DNT` (так же, как `convert_base_items`). Теперь в `skill_gems` 1120 записей, `gem_type == "Spell"` у 117 (включая новые заклинания 0.5.5) |

Мелочи 4–9 не делала, ни одна не однострочная. № 7 (удалять `.part` при ошибке) требует `try/finally`.
Для дня 1.0 подойдёт команда `--force --activate --test`: без ETag перевыпущенный дамп иначе не скачается (№ 8).

Проверки после правок: 0.5 r12 — 1076 passed / 63 skipped / 0 failed; 0.5.5.10 — 1070 passed / 69 skipped / 0 failed;
black и isort чисто.
