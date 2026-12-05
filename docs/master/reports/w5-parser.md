# w5-parser — два хвоста parse_item_text

Изменены `src/parsers/item_text_parser.py` и `tests/test_item_text_parser.py`. `mcp_server.py` не трогал.

## 1. Неопознанный редкий / уникальный

При флаге unidentified и одной строке имени: `base_type` = эта строка (без «Superior »), `name` = `null`.

- Русский «Парящая маска» — по настоящему образцу. Английский и уникальный варианты — синтетика: живого неопознанного английского редкого в корпусе нет.
- Волшебный не менялся: `name` — полная строка, `base_type` ищется внутри неё. У неопознанного волшебного обе равны базе («Sapphire Ring»), это проверено тестом.

## 2. Несопоставленные моды

Две новые вещи:

- **Trade-тексты для английского.** Если в `stat_descriptions` нет формулировки, берутся stat id из `data/game/i18n/trade_stats_ru.json` (там есть и `en`). `quality_display_*` отбрасываются.
- **local против global по свойству предмета.** Если формулировка даёт и `local_*`, и глобальный стат, а у предмета есть соответствующее свойство (Armour / Evasion Rating / Energy Shield; для урона — Attacks per Second), берётся `local_*`. Без свойства ничего не выбирается.

| Мод | Было | Стало | Почему |
|---|---|---|---|
| Alpha's Howl «92% increased Evasion Rating» | null | `local_evasion_rating_+%` | local или global; у шлема есть Evasion Rating |
| Alpha's Howl «+100 to Spirit» | null | **null** | у шлема нет Spirit, значит не local, но остаются `base_spirit` и `base_spirit_from_equipment`. Второй вероятнее (первый в данных только у самоцвета), но это догадка |
| кольцо «Adds 2 to 41 Lightning damage to Attacks» | null | `AddedLightningDamage7`, `attack_min/max_added_lightning_damage` | формулировки не было в `stat_descriptions`; по имени и диапазонам подходили два мода (ещё NearbyAllies), формулировка из trade оставляет один |
| амулет «Allocates Grace of the Ancestors» | null | **null** | stat id не существует: в trade `ids: []`, у нода в дереве `stats: []`. Формат `match` не умеет ссылаться на нод |
| самострел «Adds 2 to 60 Lightning Damage (rune)» (en и ru) | null | `local_min/max_added_lightning_damage` | trade даёт local и global; предмет — оружие |
| самострел «Loads an additional bolt» (en) | null | `base_number_of_crossbow_bolts` | формулировка есть только в trade; по-русски уже сопоставлялось |

`mod_id` у unique, rune и implicit остаётся `null`, как и раньше: он определяется только для prefix/suffix с диапазонами.

### Побочные изменения на корпусе (сравнил весь вывод до и после)

Ничего ранее сопоставленного не потерялось и stat id не поменялись. Добавилось:

- `mod_id` у части суффиксов и префиксов (резисты, «of Ulaman», Kurgal и др.): по имени и диапазонам подходил ещё гибрид HandWraps и т. п., теперь формулировка его отсекает. Для «of the Maelstrom», «of Ulaman», «of Bameth» отсеянные кандидаты проверил вручную.
- stat id по тем же правилам: «+# to Armour / Evasion Rating», «#% increased Physical Damage (rune)», «Adds # to # … Damage» на оружии, «394% / 18% increased Armour, Evasion and Energy Shield», «Adds 3 to 5 Fire damage to Attacks».

### Остались null

- «+# to Accuracy Rating» + «Light Radius», «+4.4% to Critical Hit Chance» на луке: local или global, а свойства-признака в правиле нет (точность на предмете не печатается; крит не добавлял — вне списка задачи).
- «26% reduced Charges per use»: trade хранит только «increased».
- «Allocates …», «Socket-bound», «Forged by the Passion of Aldur»: нет stat id.
- «Adds # to # … Damage» prefix на оружии: stat id есть, `mod_id` — null (диапазоны «Crackling» Tier 7 не нашлись среди записей `mods.json`; причину по остальным не проверял).

## Ограничения

- Правило local опирается на конвенцию игры (свойство на предмете → мод локальный), а не на поле данных.
- Свойство «Броня» не переведено в `_RU_LINES` (нет живого образца), поэтому на русских предметах с бронёй local не выбирается: остаётся null.
- Старые тесты изменены в трёх местах под новое поведение: общий прогон корпуса допускает `name = null` при наличии базы; ru/en пар модов стало 9 вместо 7; ru-руна больше не null.

## Проверки

- `pytest tests`: 1200 passed, 64 skipped.
- `black --check src tests scripts`: чисто. `isort --check-only --profile black src tests scripts`: чисто.
