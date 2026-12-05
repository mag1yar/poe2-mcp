# 3.5.3: разбор текста предмета из буфера обмена

Статус: **ГОТОВО С ОГОВОРКАМИ**

## Сделано

- `src/parsers/item_text_parser.py`: `parse_item_text(text) -> dict` (шапка, свойства, требования, качество, сокеты, моды с типом/тиром/названием, флаги, `flavour_text`, `description`, `note`, `unparsed`).
- Типы модов: `prefix`, `suffix`, `implicit`, `enchant`, `rune`, `unique`; `explicit` для краткого Ctrl+C (префикс/суффикс там не виден и не угадывается). `fractured` / `desecrated` / `crafted`: булевы поля мода.
- MCP-инструмент `parse_item_text`, ответ в JSON. В `src/mcp_server.py` только регистрация, ветка диспетчера и обработчик.
- Корпус: 21 образец в `tests/fixtures/item_text/`, тесты в `tests/test_item_text_parser.py`.

## Проверки

- 32 теста парсера пройдены, включая `list_tools` и `call_tool` через обработчики MCP-сервера.
- Весь набор: 1104 passed, 63 skipped, 3 xfailed, 0 failed, 0 errors (`POE2_MCP_NO_DATA_FETCH=1`).
- `black --check` и `isort --check-only` по `src/ tests/ scripts/` чистые.
- Дополнительно 65 блоков из тех же двух репозиториев прогнаны через парсер: исключений нет, `unparsed` пуст. Это проверка «ничего не упало», а не проверка правильности каждого поля.

## Источники образцов

Тестовые данные открытых проектов под MIT; взяты только тексты предметов, не код.

- EE2: [Kvan7/Exiled-Exchange-2](https://github.com/Kvan7/Exiled-Exchange-2) @ `cca3066`, `renderer/specs/Parser/items.ts`.
- SK: [Sidekick-Poe/Sidekick](https://github.com/Sidekick-Poe/Sidekick) @ `ce0cd17`, `tests/Sidekick.Game.Parser.Tests/Poe2/Parser/*Parsing.cs`.

| Файл | Источник |
|---|---|
| normal_helmet, magic_mace_advanced, rare_bow_advanced, unique_focus_advanced, uncut_skill_gem | EE2: NormalItem, MagicItem, RareItem, UniqueItem, UncutSkillGem |
| rare_bow_fractured_advanced, rare_crossbow_all_mod_types_advanced | EE2: FracturedItem, ItemAllTheModifierTypes |
| magic_ring_unidentified_advanced, magic_charm_advanced | EE2: UnidentifiedTier, CharmQuality |
| rare_belt_note_advanced, rare_crossbow_sanctified_advanced, unique_jewel_corrupted_advanced | SK: Accessory GloomLash, Weapon GloomCore, Jewel Megalomaniac |
| rare_boots_runes_desecrated, unique_boots_corrupted_enchant, unique_boots_no_mods | SK: Boot VictoryHoof, AtzirisStep, TheKnightErrant |
| magic_life_flask, normal_quiver_unusable | SK: Flask SimmeringUltimateLifeFlask..., Offhand FireQuiver |
| rare_waystone_corrupted_advanced, gem_meta_corrupted | SK: Waystone BarrenResolve, Gem CastonCritical |
| currency_alloy, currency_rune | SK: Currency SwiftAlloy, Augment VoranasCarnage |

## Оговорки

1. **Живой игрой не проверено.** Формат известен только по чужим тестам. `Allocates Incendiary()` в образце Megalomaniac похож на артефакт самого образца.
2. **Mirrored**: открытого образца не нашла; тест синтетический (дописанная строка `Mirrored`).
3. **Краткий Ctrl+C** не размечает блоки: первый непомеченный блок после `Item Level` считается явными модами. Новый неизвестный блок 1.0, стоящий раньше модов, попадёт в моды с `match: null`, а не в `unparsed`. В расширенном формате неизвестное уходит в `unparsed`.
4. **Сопоставление** на корпусе: 81 мод, `match` есть у 61, из них `mod_id` у 25. `mod_id` ставится только префиксу/суффиксу из расширенного формата, когда название и все диапазоны дают ровно один мод. Остальное: `stat_ids` по тексту описания статов, только если формулировка принадлежит одной записи. Локальные и глобальные статы с одинаковым текстом (физический урон, броня, уклонение на предмете) дают `null`. Разрешать это по классу предмета: после перестройки данных модов.
5. Совпадение `stat_ids` по тексту не значит, что это id для trade API; перевод в trade stat id не делался.
6. Базу у магического/обычного предмета берём как самое длинное имя из `base_items.json` внутри названия; нет в данных: `base_type: null`.
7. Значения свойств (`properties`) остаются строками. Только английский клиент.
8. `PoBImporter._parse_item_text` для буфера игры не подходит (формат PoB), не менялся.

## После ревью (`docs/master/reviews/w3-itemtext.md`)

Сделано:

- №1 (важно): `parse_item_text` отклоняет текст длиннее 20 000 символов (лимит в самом парсере, так он действует и для инструмента); обе регулярки в `_skeleton` (`[…]` и `{…}`) линейные.
- №2: в кратком формате строка-пояснение `(…)` уходит в `reminder` предыдущего мода; без мода перед ней — в `unparsed`.
- №3: строка без префикса в блоке `Grants Skill:` уходит в `unparsed`.
- №4: `tests/fixtures/item_text/README.md` с источниками и MIT-уведомлением.

Отложено:

- №5: пометка `base_type_guessed` для базы, найденной по названию. Нужна при разработке запросов к trade.

Проверки: 37 тестов парсера; весь набор 1109 passed, 63 skipped, 3 xfailed.
