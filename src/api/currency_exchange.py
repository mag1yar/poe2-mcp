"""
GGG's public Currency Exchange: hourly totals of in-game exchange trades.

``GET https://web.poecdn.com/api/currency-exchange/poe2/<unix hour>``, no login.
A closed hour never changes, so each one is downloaded once and kept in SQLite.
Nothing runs in the background: requests happen only while a tool call asks.
"""

import asyncio
import json
import logging
import math
import os
import time
import zlib
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import aiosqlite
import httpx

try:
    from ..config import CACHE_DIR, DATA_DIR
    from .http_client import RateLimitedError, make_client
except ImportError:
    from src.api.http_client import RateLimitedError, make_client
    from src.config import CACHE_DIR, DATA_DIR

logger = logging.getLogger(__name__)

URL = "https://web.poecdn.com/api/currency-exchange/poe2/{hour}"
QUOTES = {
    "exalted": "Metadata/Items/Currency/CurrencyAddModToRare",
    "chaos": "Metadata/Items/Currency/CurrencyRerollRare",
    "divine": "Metadata/Items/Currency/CurrencyModValues",
}
DEFAULT_HOURS = 24
MAX_HOURS = 168
# The CDN limit is 6 requests/min: 8 new hours keep one tool call near a minute.
# Each hour is saved as it arrives, so the next call continues where this one stopped.
MAX_NEW_PER_CALL = 8
RECHECK_SECONDS = 600  # before asking again for an hour that was not there
# a 404 for an hour over a day old: probably gone, but a CDN failure looks the same
RECHECK_GONE_SECONDS = 86400
# price ranking ignores markets thinner than this (worth of Divine Orbs per hour):
# a few trades are enough to fake a price move there
MIN_VOLUME_DIVINE = 10

Snapshots = Dict[int, List[dict]]


@lru_cache(maxsize=1)
def _names() -> Dict[str, str]:
    path = DATA_DIR / "game" / "base_items" / "base_items.json"
    try:
        items = json.loads(path.read_text(encoding="utf-8"))["base_items"]
    except (OSError, ValueError, KeyError) as e:
        logger.warning(f"No item names, showing ids: {e}")
        return {}
    return {item_id: item["name"] for item_id, item in items.items() if item.get("name")}


def item_name(item_id: str) -> str:
    return _names().get(item_id, item_id)


def hour_label(hour: int) -> str:
    start = datetime.fromtimestamp(hour, timezone.utc)
    end = datetime.fromtimestamp(hour + 3600, timezone.utc)
    return f"{start:%Y-%m-%d %H:%M}-{end:%H:%M} UTC"


def _numbers(value) -> bool:
    return isinstance(value, dict) and all(isinstance(v, (int, float)) for v in value.values())


def _well_formed(market) -> bool:
    if not isinstance(market, dict):
        return False
    pair = market.get("market_pair")
    return (
        isinstance(market.get("league"), str)
        and isinstance(pair, list)
        and len(pair) == 2
        and all(isinstance(item, str) for item in pair)
        and _numbers(market.get("volume_traded"))
        and all(
            _numbers(market.get(key, {}))
            for key in ("lowest_ratio", "highest_ratio", "highest_stock")
        )
    )


def _clean(markets: list, hour: int) -> List[dict]:
    """The external response is a trust boundary: drop markets we cannot read."""
    good = [market for market in markets if _well_formed(market)]
    if len(good) < len(markets):
        logger.warning(f"Hour {hour}: skipped {len(markets) - len(good)} malformed markets")
    return good


def market_quote(markets: List[dict], league: str, item: str, quote: str) -> Optional[dict]:
    """The direct ``item``/``quote`` market of one hour, priced in ``quote``; None if absent."""
    for market in markets:
        if market["league"] != league or sorted(market["market_pair"]) != sorted((item, quote)):
            continue
        sold = market["volume_traded"].get(item, 0)
        paid = market["volume_traded"].get(quote, 0)
        # "lowest"/"highest" refer to GGG's own orientation of the pair, so sort them here
        bounds = sorted(
            ratio[quote] / ratio[item]
            for ratio in (market.get("lowest_ratio", {}), market.get("highest_ratio", {}))
            if ratio.get(item) and ratio.get(quote)
        )
        return {
            "rate": paid / sold if sold and paid else None,
            "low": bounds[0] if bounds else None,
            "high": bounds[-1] if bounds else None,
            "item_volume": sold,
            "quote_volume": paid,
            "stock": market.get("highest_stock", {}).get(item, 0),
        }
    return None


def _change(before: Optional[float], after: Optional[float]) -> Optional[float]:
    return (after - before) / before * 100 if before and after is not None else None


def _halves(snapshots: Snapshots) -> Tuple[List[int], List[int]]:
    hours = sorted(snapshots)
    half = len(hours) // 2
    return hours[:-half], hours[-half:]


def trend_rows(snapshots: Snapshots, league: str, quote: str) -> Dict[str, dict]:
    """Per item: volume (in ``quote`` per hour) and rate, older half vs newer half.

    Needs at least two hours, else empty. Items without a trade in either half are left out.
    """
    if len(snapshots) < 2:  # one half would be empty
        return {}
    sums: Dict[str, List[List[float]]] = {}  # item -> [[item vol, quote vol] per half]
    halves = _halves(snapshots)
    for side, hours in enumerate(halves):
        for hour in hours:
            for market in snapshots[hour]:
                pair = market["market_pair"]
                if market["league"] != league or quote not in pair:
                    continue
                item = pair[1] if pair[0] == quote else pair[0]
                total = sums.setdefault(item, [[0, 0], [0, 0]])[side]
                total[0] += market["volume_traded"].get(item, 0)
                total[1] += market["volume_traded"].get(quote, 0)
    rows = {}
    for item, ((item_old, quote_old), (item_new, quote_new)) in sums.items():
        if not (quote_old or quote_new):
            continue
        rate_before = quote_old / item_old if item_old and quote_old else None
        rate_after = quote_new / item_new if item_new and quote_new else None
        before, after = quote_old / len(halves[0]), quote_new / len(halves[1])
        rows[item] = {
            "volume_before": before,
            "volume_after": after,
            "volume_change": _change(before, after),
            "rate_before": rate_before,
            "rate_after": rate_after,
            "rate_change": _change(rate_before, rate_after),
        }
    return rows


def _pick_league(snapshots: Snapshots, wanted: Optional[str]) -> Tuple[Optional[str], List[str]]:
    """(league, all leagues). Default: POE2_LEAGUE, else the busiest challenge league."""
    wanted = wanted or os.environ.get("POE2_LEAGUE", "").strip() or None
    counts: Dict[str, int] = {}
    for market in (m for markets in snapshots.values() for m in markets):
        counts[market["league"]] = counts.get(market["league"], 0) + 1
    leagues = sorted(counts, key=counts.get, reverse=True)
    if wanted:
        return next((n for n in leagues if n.lower() == wanted.lower()), None), leagues
    seasonal = [n for n in leagues if n not in ("Standard", "Hardcore")]
    return next(iter(seasonal or leagues), None), leagues


def _match_items(snapshots: Snapshots, league: str, text: str) -> List[str]:
    """Ids traded in the league that match an id, a name or part of a name."""
    ids = {
        item
        for markets in snapshots.values()
        for market in markets
        if market["league"] == league
        for item in market["market_pair"]
    }
    wanted = text.strip().lower()
    exact = [i for i in ids if wanted in (i.lower(), item_name(i).lower())]
    return sorted(exact or (i for i in ids if wanted and wanted in item_name(i).lower()))


def _find_item(snapshots: Snapshots, league: str, text: str) -> Tuple[Optional[str], str]:
    found = _match_items(snapshots, league, text)
    if len(found) == 1:
        return found[0], ""
    if not found:
        return None, f"No market for '{text}' in {league} in the loaded data."
    shown = [item_name(i) for i in found]
    names = "\n".join(
        f"- {n} ({i})" if shown.count(n) > 1 else f"- {n}" for i, n in zip(found[:15], shown)
    )
    return None, f"'{text}' matches {len(found)} items in {league}, name one:\n{names}"


def _num(value: float) -> str:
    return f"{value:,.2f}" if value >= 1 else f"{value:.4g}"


def _pct(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:+.0f}%"


def _footer(note: str) -> str:
    lines = [
        "",
        "Source: GGG public Currency Exchange (web.poecdn.com), totals of completed in-game "
        "exchange trades. Data lags by at least 1 hour; this is not a live order book and "
        "does not cover player trade listings.",
    ]
    if note:
        lines.append(f"Note: {note}")
    return "\n".join(lines)


class CurrencyExchange:
    def __init__(
        self,
        db_path: Optional[Path] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        clock: Callable[[], float] = time.time,
    ):
        self.db_path = Path(db_path or CACHE_DIR / "cache.db")
        self.transport = transport
        self.clock = clock
        self._lock = asyncio.Lock()  # two tool calls must not fetch the same hour
        self._missing: Dict[int, float] = {}  # hour not there -> when to ask again

    def _last_closed_hour(self) -> int:
        return int(self.clock()) // 3600 * 3600 - 3600

    async def load(self, hours: int, only_newest: bool = False) -> Tuple[Snapshots, str]:
        """Snapshots of the last ``hours`` closed hours, downloading what is not stored.

        Newest first, at most ``MAX_NEW_PER_CALL`` requests. ``only_newest`` stops at
        the first hour that has data. Returns (hour -> markets, note on what is missing).
        """
        last = self._last_closed_hour()
        wanted = [last - i * 3600 for i in range(hours)]
        found: Snapshots = {}
        note = ""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with self._lock, aiosqlite.connect(self.db_path) as db:
            await db.execute(
                # body: zlib JSON of the markets
                "CREATE TABLE IF NOT EXISTS cx_snapshot (hour INTEGER PRIMARY KEY, body BLOB)"
            )
            async with db.execute(
                # older code stored NULL for a 404: such an hour is asked again
                "SELECT hour, body FROM cx_snapshot "
                "WHERE hour BETWEEN ? AND ? AND body IS NOT NULL",
                (wanted[-1], last),
            ) as cursor:
                stored = dict(await cursor.fetchall())

            requests = 0
            # ponytail: every stored hour is re-parsed per call (~1.4 MB each);
            # normalise into rows if a 168 h trend gets slow.
            async with make_client(transport=self.transport, timeout=60) as client:
                for hour in wanted:
                    if hour in stored:
                        # also on read: rows written by older code were not checked
                        found[hour] = _clean(json.loads(zlib.decompress(stored[hour])), hour)
                    elif self.clock() < self._missing.get(hour, float("-inf")):
                        continue
                    elif requests >= MAX_NEW_PER_CALL:
                        note = note or (
                            f"only {MAX_NEW_PER_CALL} new hours are downloaded per call "
                            "(CDN rate limit); call again to load older ones."
                        )
                        continue
                    elif not note:
                        requests += 1
                        try:
                            markets = await self._fetch(client, db, hour, last)
                        except (RateLimitedError, httpx.HTTPError, ValueError) as e:
                            logger.warning(f"Currency Exchange hour {hour}: {e}")
                            note = f"download stopped: {e}"
                            continue
                        if markets is not None:
                            found[hour] = markets
                    if only_newest and found.get(hour):
                        break
        return found, note

    async def _fetch(self, client, db, hour: int, last: int) -> Optional[List[dict]]:
        response = await client.get(URL.format(hour=hour))
        if response.status_code == 404:
            late = last - hour < 24 * 3600
            self._missing[hour] = self.clock() + (RECHECK_SECONDS if late else RECHECK_GONE_SECONDS)
            return None
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("markets"), list):
            raise ValueError("unexpected response format")
        if data.get("next_change_id") == hour:  # end of the feed: not published yet
            self._missing[hour] = self.clock() + RECHECK_SECONDS
            return None
        markets = _clean(data["markets"], hour)
        if data["markets"] and not markets:  # a format change: keep the hour fetchable
            raise ValueError("unexpected response format")
        body = zlib.compress(json.dumps(markets).encode())
        await db.execute("INSERT OR REPLACE INTO cx_snapshot VALUES (?, ?)", (hour, body))
        await db.commit()
        return markets

    async def current_league(self) -> Optional[str]:
        """POE2_LEAGUE if set, else the busiest challenge league of the newest hour (None without data)."""
        if os.environ.get("POE2_LEAGUE", "").strip():
            return os.environ["POE2_LEAGUE"].strip()
        snapshots, _ = await self.load(hours=3, only_newest=True)
        return _pick_league(snapshots, None)[0]

    async def price_report(self, item: str, league: Optional[str] = None) -> str:
        """Rate of one item against Exalted/Chaos/Divine in the newest available hour."""
        snapshots, note = await self.load(hours=3, only_newest=True)
        snapshots = {h: markets for h, markets in snapshots.items() if markets}
        if not snapshots:
            return "No Currency Exchange data for the last 3 hours." + _footer(note)
        hour = max(snapshots)
        snapshots = {hour: snapshots[hour]}
        league = league or os.environ.get("POE2_LEAGUE", "").strip() or None
        name, leagues = _pick_league(snapshots, league)
        if name is None:
            return f"Unknown league '{league}'. In the data: {', '.join(leagues)}." + _footer(note)
        item_id, problem = _find_item(snapshots, name, item)
        if item_id is None:
            return problem + _footer(note)

        label = item_name(item_id)
        lines = [f"# {label} - {name}", f"Hour: {hour_label(hour)} (newest available)", ""]
        for quote in QUOTES.values():
            if quote == item_id:
                continue
            unit = item_name(quote)
            data = market_quote(snapshots[hour], name, item_id, quote)
            if data is None:
                lines.append(f"- vs {unit}: no direct market this hour")
            elif data["rate"] is None:
                lines.append(f"- vs {unit}: no trades this hour")
            else:
                text = f"- 1 {label} = {_num(data['rate'])} {unit} (hour average"
                if data["low"] is not None:
                    text += f", range {_num(data['low'])}-{_num(data['high'])}"
                text += ")"
                if data["rate"] < 1:
                    text += f"; 1 {unit} = {_num(1 / data['rate'])} {label}"
                text += (
                    f". Volume: {data['item_volume']:,} {label} for "
                    f"{data['quote_volume']:,} {unit}; peak stock {data['stock']:,} {label}"
                )
                lines.append(text)
        others = [n for n in leagues if n != name][:5]
        if others:
            lines += ["", f"Other leagues: {', '.join(others)}"]
        return "\n".join(lines) + _footer(note)

    async def trend_report(
        self,
        item: Optional[str] = None,
        league: Optional[str] = None,
        quote: str = "divine",
        hours: int = DEFAULT_HOURS,
        top: int = 5,
        rank_by: str = "volume",
        min_volume: Optional[float] = None,
    ) -> str:
        """Rate and volume change over ``hours``: one item, or the top movers.

        ``rank_by`` "volume" or "price" (rate in ``quote``). ``min_volume`` is in
        ``quote`` per hour and must be met by both halves; by default price ranking
        uses ``MIN_VOLUME_DIVINE`` and volume ranking uses none.
        """
        try:
            hours = max(2, min(int(hours), MAX_HOURS))
            top = max(1, min(int(top), 20))
            if min_volume is not None:
                min_volume = float(min_volume)
                if not math.isfinite(min_volume):
                    raise ValueError
                min_volume = max(0.0, min_volume)
        except (TypeError, ValueError):
            return "'hours', 'top' and 'min_volume' must be numbers ('hours', 'top' whole numbers)."
        rank_by = str(rank_by).lower()
        if rank_by not in ("volume", "price"):
            return f"Unknown rank_by '{rank_by}'. Use 'volume' or 'price'."
        quote_id = QUOTES.get(str(quote).lower())
        if quote_id is None:
            return f"Unknown quote '{quote}'. Use one of: {', '.join(QUOTES)}."
        # one spare hour: the newest closed hour may not be published yet
        snapshots, note = await self.load(hours=hours + 1)
        snapshots = {h: snapshots[h] for h in sorted(snapshots)[-hours:]}
        if len(snapshots) < 2:
            return f"A trend needs at least 2 hours of data, got {len(snapshots)}." + _footer(note)
        league = league or os.environ.get("POE2_LEAGUE", "").strip() or None
        name, leagues = _pick_league(snapshots, league)
        if not leagues:
            return f"The {len(snapshots)} loaded hours have no trades at all." + _footer(note)
        if name is None:
            return f"Unknown league '{league}'. In the data: {', '.join(leagues)}." + _footer(note)

        older, newer = _halves(snapshots)
        lines = [
            f"# Currency Exchange trend - {name}",
            f"{len(snapshots)} of {hours} hours loaded. Compared: average of {len(older)} h "
            f"({hour_label(older[0])} onwards) vs the newest {len(newer)} h "
            f"(up to {hour_label(newer[-1])}). Volume is per hour.",
            "",
        ]

        def describe(item_id: str, quote_item: str, row: dict) -> str:
            unit = item_name(quote_item)
            rates = " -> ".join(
                "no trades" if row[k] is None else _num(row[k])
                for k in ("rate_before", "rate_after")
            )
            return (
                f"- {item_name(item_id)}: volume {row['volume_before']:,.0f} -> "
                f"{row['volume_after']:,.0f} {unit}/h ({_pct(row['volume_change'])}); "
                f"rate {rates} {unit} ({_pct(row['rate_change'])})"
            )

        if item:
            item_id, problem = _find_item(snapshots, name, item)
            if item_id is None:
                return problem + _footer(note)
            found = [
                describe(item_id, q, rows[item_id])
                for q in QUOTES.values()
                if q != item_id and item_id in (rows := trend_rows(snapshots, name, q))
            ]
            lines += found or [f"No trades of {item_name(item_id)} in the loaded hours."]
        else:
            rows = trend_rows(snapshots, name, quote_id)
            bar = min_volume
            if bar is None and rank_by == "price":
                divine = QUOTES["divine"]
                # the default bar is worth 10 Divine, converted at the window's own rate
                rate = 1 if quote_id == divine else rows.get(divine, {}).get("rate_after")
                if rate:
                    bar = MIN_VOLUME_DIVINE * rate
                else:
                    note = f"{note} No Divine rate: thin markets were not filtered.".strip()
            if bar:
                rows = {
                    i: r
                    for i, r in rows.items()
                    if min(r["volume_before"], r["volume_after"]) >= bar
                }
                lines.append(
                    f"Only markets with at least {bar:,.0f} {item_name(quote_id)}/h "
                    "in both halves."
                )
                lines.append("")
            if rank_by == "price":
                delta = {i: r["rate_change"] for i, r in rows.items() if r["rate_change"]}
            else:
                delta = {i: r["volume_after"] - r["volume_before"] for i, r in rows.items()}
            ranked = sorted(delta, key=delta.get)
            rising = [i for i in reversed(ranked) if delta[i] > 0][:top]
            falling = [i for i in ranked if delta[i] < 0][:top]
            for title, ids in (("Rising", rising), ("Falling", falling)):
                lines.append(f"## {title} {rank_by} (markets against {item_name(quote_id)})")
                lines += [describe(i, quote_id, rows[i]) for i in ids] or ["- none"]
                lines.append("")
        return "\n".join(lines).rstrip() + "\n" + _footer(note)


@lru_cache(maxsize=1)
def default_exchange() -> CurrencyExchange:
    return CurrencyExchange()
