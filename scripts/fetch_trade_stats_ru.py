"""One-off: Russian <-> English stat texts from the official trade API.

Two GET requests (ru and en ``/api/trade2/data/stats``), no cookies, the
project's honest User-Agent via ``src.api.http_client``. The result is joined by
trade id into ``data/game/i18n/trade_stats_ru.json`` ({trade_id: {ru, en}}),
which the item text parser reads at runtime; the server itself never fetches it.

    python scripts/fetch_trade_stats_ru.py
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


async def main() -> None:
    async with make_client(timeout=60) as client:
        ru = await _texts(client, URLS["ru"])
        en = await _texts(client, URLS["en"])
    stats = {tid: {"ru": ru[tid], "en": en[tid]} for tid in sorted(ru) if tid in en}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source": " + ".join(URLS.values()),
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "stats": stats,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"{len(stats)} stats ({len(ru)} ru, {len(en)} en) -> {OUT}")


if __name__ == "__main__":
    asyncio.run(main())
