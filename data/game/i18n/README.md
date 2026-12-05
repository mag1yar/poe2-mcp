# `data/game/i18n/` — Russian client support

`trade_stats_ru.json`: `{trade_id: {ru, en, ids}}`, made once by
`scripts/fetch_trade_stats_ru.py` (date and URLs in its `source` / `fetched_at`).

- `ru`, `en`: stat texts from the official trade API
  (`ru.pathofexile.com` and `www.pathofexile.com`, `/api/trade2/data/stats`).
  The wording is Grinding Gear Games' game text.
- `ids`: trade id -> stat ids, from the community dump
  [repoe-fork/poe2](https://github.com/repoe-fork/poe2)
  (`stat_translations/stat_descriptions.json`, `trade_stats` field), the same
  source as `scripts/fetch_repoe_data.py`. The repository declares no license
  (GitHub: none detected); only this id mapping is kept, no dump is committed.

Read by `src/parsers/item_text_parser.py`; the server never fetches it.

`trade_categories.json`: `{category id: {ru, en}}` — trade item categories
(`weapon.crossbow`, …) with their labels, from the `category` filter of the official
`/api/trade2/data/filters` (ru and en), made once by `scripts/fetch_trade_categories.py`.
Read by `src/api/item_value.py`: a Russian rare is searched within its item class.
A ru -> en base type map is not kept: `/api/trade2/data/items` orders bases
differently per language and has no id to join on.
