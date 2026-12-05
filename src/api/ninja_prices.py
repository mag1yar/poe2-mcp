"""
Prices of uniques from poe.ninja's documented PoE2 economy API.

``GET https://poe.ninja/poe2/api/economy/stash/current/item/overview?league=&type=``,
no login. Each category of a league is asked at most once an hour; every download
is kept in SQLite (next to the Currency Exchange snapshots), so history builds up.
Nothing runs in the background: requests happen only while a tool call asks.
"""

import asyncio
import json
import logging
import time
import zlib
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import aiosqlite
import httpx

try:
    from ..config import CACHE_DIR
    from .http_client import RateLimitedError, make_client
except ImportError:
    from src.api.http_client import RateLimitedError, make_client
    from src.config import CACHE_DIR

logger = logging.getLogger(__name__)

URL = "https://poe.ninja/poe2/api/economy/stash/current/item/overview"
# Only UniqueWeapons is confirmed by a live request (2026-12-05); the API docs answer
# 403 to scripts, so the other names are unverified. A wrong one just finds nothing.
CATEGORIES = (
    "UniqueWeapons",
    "UniqueArmours",
    "UniqueAccessories",
    "UniqueJewels",
    "UniqueFlasks",
    "UniqueCharms",
)
CACHE_SECONDS = 3600
FEW_LISTINGS = 5  # below this one seller can set the "price"


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _clean(data) -> dict:
    """The external response is a trust boundary: keep only what we can read."""
    core = data.get("core") if isinstance(data, dict) else None
    lines = data.get("lines") if isinstance(data, dict) else None
    if not (isinstance(core, dict) and isinstance(lines, list)):
        raise ValueError("unexpected response format")
    primary, rates = core.get("primary"), core.get("rates")
    if not (isinstance(primary, str) and isinstance(rates, dict)):
        raise ValueError("unexpected response format")
    good = [
        {k: line.get(k) for k in ("name", "baseType", "primaryValue", "listingCount", "corrupted")}
        for line in lines
        if isinstance(line, dict)
        and isinstance(line.get("name"), str)
        and _number(line.get("primaryValue"))
        and _number(line.get("listingCount"))
    ]
    if lines and not good:  # a format change: do not store an empty snapshot
        raise ValueError("unexpected response format")
    return {
        "primary": primary,
        "rates": {k: v for k, v in rates.items() if _number(v)},
        "lines": good,
    }


def _price(value: float) -> str:
    return f"{value:,.2f}" if value >= 1 else f"{value:.4g}"


def _when(ts: float) -> str:
    return f"{datetime.fromtimestamp(ts, timezone.utc):%Y-%m-%d %H:%M} UTC"


def _footer(notes: List[str]) -> str:
    lines = [
        "",
        "Source: poe.ninja economy API (third-party aggregate of trade listings, no SLA). "
        "Asking prices, not completed sales; data is delayed: cached here for up to 1 hour "
        "on top of poe.ninja's own delay.",
    ]
    lines += [f"Note: {note}" for note in notes]
    return "\n".join(lines)


class NinjaPrices:
    def __init__(
        self,
        db_path: Optional[Path] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        clock: Callable[[], float] = time.time,
    ):
        self.db_path = Path(db_path or CACHE_DIR / "cache.db")
        self.transport = transport
        self.clock = clock
        self._lock = asyncio.Lock()  # two tool calls must not fetch the same page
        self._failed = {}  # (league, category) -> (when, why)

    async def _table(self, db) -> None:
        await db.execute(
            "CREATE TABLE IF NOT EXISTS ninja_snapshot "
            "(league TEXT, category TEXT, ts REAL, body BLOB, PRIMARY KEY (league, category, ts))"
        )

    async def snapshot_count(self, league: str, category: str) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            await self._table(db)
            async with db.execute(
                "SELECT COUNT(*) FROM ninja_snapshot WHERE league = ? AND category = ?",
                (league.lower(), category),
            ) as cursor:
                return (await cursor.fetchone())[0]

    async def load(self, league: str, category: str) -> Tuple[Optional[float], dict, str]:
        """(snapshot time, data, problem). A download that fails leaves the old snapshot."""
        key = (league.lower(), category)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with self._lock, aiosqlite.connect(self.db_path) as db:
            await self._table(db)
            async with db.execute(
                "SELECT ts, body FROM ninja_snapshot WHERE league = ? AND category = ? "
                "ORDER BY ts DESC LIMIT 1",
                key,
            ) as cursor:
                row = await cursor.fetchone()
            ts, data = (row[0], json.loads(zlib.decompress(row[1]))) if row else (None, {})
            now = self.clock()
            if ts is not None and now - ts < CACHE_SECONDS:
                return ts, data, ""
            failed_at, why = self._failed.get(key, (float("-inf"), ""))
            if now - failed_at < CACHE_SECONDS:
                return ts, data, why
            try:
                async with make_client(transport=self.transport, timeout=30) as client:
                    response = await client.get(URL, params={"league": league, "type": category})
                response.raise_for_status()
                data = _clean(response.json())
            except RateLimitedError as e:  # http_client holds the pause itself
                return ts, data, f"download failed: {e}"
            except (httpx.HTTPError, ValueError) as e:
                logger.warning(f"poe.ninja {category} for {league}: {e}")
                why = f"download of {category} failed: {e}"
                self._failed[key] = (now, why)
                return ts, data, why
            body = zlib.compress(json.dumps(data).encode())
            await db.execute("INSERT INTO ninja_snapshot VALUES (?, ?, ?, ?)", (*key, now, body))
            await db.commit()
            return now, data, ""

    async def report(self, item: str, league: str, category: Optional[str] = None) -> str:
        wanted = str(item).strip().lower()
        if not wanted:
            return "Give the unique's name."
        categories = CATEGORIES
        if category:
            categories = [c for c in CATEGORIES if c.lower() == str(category).lower()]
            if not categories:
                return f"Unknown category '{category}'. Use one of: {', '.join(CATEGORIES)}."

        notes: List[str] = []
        searched: List[str] = []
        for name in categories:
            ts, data, problem = await self.load(league, name)
            if problem:
                notes.append(problem)
            lines = data.get("lines", [])
            found = [x for x in lines if x["name"].lower() == wanted]
            found = found or [x for x in lines if wanted in x["name"].lower()]
            if found:
                return self._describe(found, league, name, ts, data, notes)
            if ts is not None:
                searched.append(name)
                # every league has unique weapons: an empty list means no data at all
                if name == "UniqueWeapons" and not lines and not category:
                    return f"poe.ninja has no data for league '{league}'." + _footer(notes)
            if problem and "paused" in problem:
                break
        where = ", ".join(searched) or "nothing (no data)"
        return f"No unique matching '{item}' in {league}; searched: {where}." + _footer(notes)

    def _describe(self, found, league, category, ts, data, notes) -> str:
        names = sorted({x["name"] for x in found})
        if len(names) > 1:
            listed = "\n".join(f"- {n}" for n in names[:15])
            return (
                f"'{names[0]}' and {len(names) - 1} more match in {category}, name one:\n{listed}"
                + _footer(notes)
            )
        unit = data["primary"].title()
        lines = [f"# {names[0]} - {league}", f"Snapshot: {_when(ts)} ({category})", ""]
        for x in sorted(found, key=lambda x: -x["listingCount"]):
            value, count = x["primaryValue"], x["listingCount"]
            text = f"- {x['name']} ({x['baseType']}{', corrupted' if x['corrupted'] else ''}): "
            text += f"{_price(value)} {unit}"
            other = [f"{_price(value * rate)} {k.title()}" for k, rate in data["rates"].items()]
            if other:
                text += f" (~{' / '.join(other)})"
            text += f"; {count:,} listing{'' if count == 1 else 's'}"
            if count < FEW_LISTINGS:
                text += " - few listings, the price is unreliable"
            lines.append(text)
        return "\n".join(lines) + "\n" + _footer(notes)


@lru_cache(maxsize=1)
def default_prices() -> NinjaPrices:
    return NinjaPrices()
