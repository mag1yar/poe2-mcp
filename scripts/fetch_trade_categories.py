"""One-off: trade item categories with their Russian and English labels.

Two GET requests (ru and en ``/api/trade2/data/filters``), no cookies, the
project's honest User-Agent via ``src.api.http_client``; any non-200 stops it.
Writes ``data/game/i18n/trade_categories.json`` ({category id: {ru, en}}), read by
``src/api/item_value.py`` to narrow a trade search by item class when the base
type cannot be given in English. The server itself never fetches it.

A Russian -> English base type map is not made: ``/api/trade2/data/items`` lists
bases in a different order per language (checked 2026-12-05), with no id to join on.

    python scripts/fetch_trade_categories.py
"""

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.api.http_client import make_client  # noqa: E402

URLS = {
    "ru": "https://ru.pathofexile.com/api/trade2/data/filters",
    "en": "https://www.pathofexile.com/api/trade2/data/filters",
}
OUT = ROOT / "data" / "game" / "i18n" / "trade_categories.json"


async def _categories(client, url: str) -> dict:
    response = await client.get(url, follow_redirects=False)
    if response.status_code != 200:
        raise SystemExit(f"{url}: HTTP {response.status_code}, stopping")
    for group in response.json()["result"]:
        for flt in group.get("filters", []):
            if flt["id"] == "category":
                return {o["id"]: o["text"] for o in flt["option"]["options"] if o["id"]}
    raise SystemExit(f"{url}: no category filter, stopping")


async def main() -> None:
    async with make_client(timeout=60) as client:
        ru = await _categories(client, URLS["ru"])
        en = await _categories(client, URLS["en"])
    payload = {
        "source": " + ".join(URLS.values()),
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "categories": {cid: {"ru": ru[cid], "en": en[cid]} for cid in sorted(ru) if cid in en},
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(payload['categories'])} categories -> {OUT}")


if __name__ == "__main__":
    asyncio.run(main())
