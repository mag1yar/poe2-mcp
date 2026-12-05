"""
Prices of uniques from poe.ninja's PoE2 economy API, documented at
https://poe.ninja/docs/api (no login, no SLA; excessive use gets blocked):

- ``GET /poe2/api/economy/leagues``
- ``GET /poe2/api/economy/stash/current/item/overview?league=&type=``

Each page is asked at most once an hour (PoE2 data updates hourly), with
``If-None-Match`` when an ETag is known. Downloads are kept in SQLite (next to the
Currency Exchange snapshots) as history, and deleted once poe.ninja has not confirmed
them for 30 days. Nothing runs in the background: requests happen only while a tool
call asks.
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
LEAGUES_URL = "https://poe.ninja/poe2/api/economy/leagues"
LEAGUES = ("", "league_pairs")  # (league, category) key of the league list in the table
# the `type` values the API docs list for this endpoint
CATEGORIES = (
    "UniqueWeapons",
    "UniqueArmours",
    "UniqueAccessories",
    "UniqueJewels",
    "UniqueFlasks",
    "UniqueCharms",
    "UniqueSanctumRelics",
    "UniqueTablets",
    "PrecursorTablets",
)
CACHE_SECONDS = 3600
KEEP_SECONDS = 30 * 86400  # older snapshots are deleted when a new one is saved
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


def _clean_leagues(data) -> list:
    if not isinstance(data, list):
        raise ValueError("unexpected response format")
    # [id, display name]: the exchange data names a league the display way
    good = [
        [x["id"], x["name"] if isinstance(x.get("name"), str) else x["id"]]
        for x in data
        if isinstance(x, dict) and isinstance(x.get("id"), str)
    ]
    if not good:
        raise ValueError("unexpected response format")
    return good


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
        # ts: when the body was downloaded; checked: when poe.ninja last confirmed it
        await db.execute(
            "CREATE TABLE IF NOT EXISTS ninja_snapshot (league TEXT, category TEXT, ts REAL, "
            "checked REAL, etag TEXT, body BLOB, PRIMARY KEY (league, category, ts))"
        )
        # a table made by older code lacks these; its rows keep NULL in them
        async with db.execute("PRAGMA table_info(ninja_snapshot)") as cursor:
            columns = {row[1] for row in await cursor.fetchall()}
        for name, kind in (("checked", "REAL"), ("etag", "TEXT")):
            if name not in columns:
                await db.execute(f"ALTER TABLE ninja_snapshot ADD COLUMN {name} {kind}")

    async def snapshot_count(self, league: str, category: str) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            await self._table(db)
            async with db.execute(
                "SELECT COUNT(*) FROM ninja_snapshot WHERE league = ? AND category = ?",
                (league.lower(), category),
            ) as cursor:
                return (await cursor.fetchone())[0]

    async def _cached(self, key, url: str, params: dict, clean: Callable, ask: bool = True):
        """(time of the data, data or None, problem). A failed download keeps the old data.

        ``ask=False`` reads the table only.
        """
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with self._lock, aiosqlite.connect(self.db_path) as db:
            await self._table(db)
            async with db.execute(
                "SELECT ts, COALESCE(checked, ts), etag, body FROM ninja_snapshot "
                "WHERE league = ? AND category = ? ORDER BY ts DESC LIMIT 1",
                key,
            ) as cursor:
                row = await cursor.fetchone()
            ts, checked, etag, body = row or (None, None, None, None)
            data = json.loads(zlib.decompress(body)) if body else None
            now = self.clock()
            if not ask or (checked is not None and now - checked < CACHE_SECONDS):
                return checked, data, ""
            failed_at, why = self._failed.get(key, (float("-inf"), ""))
            if now - failed_at < CACHE_SECONDS:
                return checked, data, why
            try:
                headers = {"If-None-Match": etag} if etag else {}
                async with make_client(transport=self.transport, timeout=30) as client:
                    response = await client.get(url, params=params, headers=headers)
                if response.status_code == 304 and etag:
                    await db.execute(
                        "UPDATE ninja_snapshot SET checked = ? "
                        "WHERE league = ? AND category = ? AND ts = ?",
                        (now, *key, ts),
                    )
                    await db.commit()
                    return now, data, ""
                response.raise_for_status()
                data = clean(response.json())
            except RateLimitedError as e:  # http_client holds the pause itself
                return checked, data, f"download failed: {e}"
            except (httpx.HTTPError, ValueError) as e:
                logger.warning(f"poe.ninja {url} {params}: {e}")
                status = getattr(getattr(e, "response", None), "status_code", None)
                reason = f"HTTP {status}" if status else str(e) or type(e).__name__
                why = f"download of {key[1]} failed: {reason}"
                self._failed[key] = (now, why)
                return checked, data, why
            # by the last confirmation, not the download: a 304 keeps old data current
            await db.execute(
                "DELETE FROM ninja_snapshot WHERE COALESCE(checked, ts) < ?",
                (now - KEEP_SECONDS,),
            )
            await db.execute(
                "INSERT INTO ninja_snapshot (league, category, ts, checked, etag, body) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    *key,
                    now,
                    now,
                    response.headers.get("ETag"),
                    zlib.compress(json.dumps(data).encode()),
                ),
            )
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

        # check the league first: a typo must not cost a request per category
        _, leagues, problem = await self._cached(LEAGUES, LEAGUES_URL, {}, _clean_leagues)
        if leagues is None:
            return "Could not get poe.ninja's league list; no prices were asked." + _footer(
                [problem]
            )
        notes: List[str] = [problem] if problem else []
        ask = not problem  # a failing source is not asked again: cached prices only
        asked = str(league).lower()
        known = next((i for i, n in leagues if asked in (i.lower(), n.lower())), None)
        if known is None:
            names = ", ".join(n for _, n in leagues)
            return f"Unknown league '{league}'. poe.ninja has: {names}." + _footer(notes)

        searched: List[str] = []
        partial = None  # the first one; an exact name in any category beats it
        for name in categories:
            ts, data, problem = await self._cached(
                (known.lower(), name), URL, {"league": known, "type": name}, _clean, ask
            )
            if problem:
                notes.append(problem)
            lines = data["lines"] if data else []
            exact = [x for x in lines if x["name"].lower() == wanted]
            if exact:
                return self._describe(exact, known, name, ts, data, notes)
            found = [x for x in lines if wanted in x["name"].lower()]
            if found and partial is None:
                partial = (found, known, name, ts, data)
            if data is not None:
                searched.append(name)
            if problem:  # a source that refuses or fails is not asked for more
                notes.append("Stopped at this error; other categories were not asked.")
                break
            # every league has unique weapons: an empty list means no data at all
            if name == "UniqueWeapons" and not lines and not category:
                return f"poe.ninja has no data for league '{known}' yet." + _footer(notes)
        if partial:
            return self._describe(*partial, notes)
        where = ", ".join(searched) or "nothing (no data)"
        return f"No unique matching '{item}' in {known}; searched: {where}." + _footer(notes)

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
