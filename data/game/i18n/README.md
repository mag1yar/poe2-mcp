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
