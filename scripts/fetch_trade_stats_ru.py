"""One-off: Russian <-> English stat texts from the official trade API.

Three GET requests (ru and en ``/api/trade2/data/stats``, plus the repoe-fork
stat translations for trade id -> stat ids), no cookies, the
project's honest User-Agent via ``src.api.http_client``. The result is joined by
trade id into ``data/game/i18n/trade_stats_ru.json`` ({trade_id: {ru, en, ids}}),
which the item text parser reads at runtime; the server itself never fetches it.

    python scripts/fetch_trade_stats_ru.py
    python scripts/fetch_trade_stats_ru.py --rarities  # ru rarity names, printed
"""

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.api.http_client import make_client  # noqa: E402

REPOE = "https://repoe-fork.github.io/poe2/stat_translations/stat_descriptions.json"
URLS = {
    "ru": "https://ru.pathofexile.com/api/trade2/data/stats",
    "en": "https://www.pathofexile.com/api/trade2/data/stats",
}
OUT = ROOT / "data" / "game" / "i18n" / "trade_stats_ru.json"


async def _texts(client, url: str) -> dict:
    response = await client.get(url, follow_redirects=False)
    if response.status_code != 200:
        raise SystemExit(f"{url}: HTTP {response.status_code}, stopping")
    return {
        entry["id"]: entry["text"]
        for group in response.json()["result"]
        for entry in group["entries"]
    }


async def _stat_ids(client) -> dict:
    """trade id -> stat id lists; one trade id can stand for local and global."""
    response = await client.get(REPOE, follow_redirects=False)
    if response.status_code != 200:
        raise SystemExit(f"{REPOE}: HTTP {response.status_code}, stopping")
    found: dict = {}
    for record in response.json():
        for trade in record.get("trade_stats") or []:
            found.setdefault(trade["id"], []).append(record["ids"])
    return found


async def _rarities() -> None:
    """``--rarities``: print the ru -> en rarity names (one request per language)."""
    names = {}
    async with make_client(timeout=60) as client:
        for lang, url in URLS.items():
            response = await client.get(url.replace("/stats", "/filters"), follow_redirects=False)
            if response.status_code != 200:
                raise SystemExit(f"{url}: HTTP {response.status_code}, stopping")
            for group in response.json()["result"]:
                for flt in group.get("filters", []):
                    if flt["id"] == "rarity":
                        opts = flt["option"]["options"]
                        names[lang] = {o["id"]: o["text"] for o in opts if o["id"]}
    for rarity_id, ru in names["ru"].items():
        print(f"{rarity_id}: {ru} -> {names['en'].get(rarity_id)}")


async def main() -> None:
    async with make_client(timeout=60) as client:
        ru = await _texts(client, URLS["ru"])
        en = await _texts(client, URLS["en"])
        ids = await _stat_ids(client)
    stats = {
        tid: {"ru": ru[tid], "en": en[tid], "ids": ids.get(tid, [])}
        for tid in sorted(ru)
        if tid in en
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source": " + ".join([*URLS.values(), REPOE]),
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "stats": stats,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"{len(stats)} stats ({len(ru)} ru, {len(en)} en) -> {OUT}")


if __name__ == "__main__":
    asyncio.run(_rarities() if "--rarities" in sys.argv else main())
