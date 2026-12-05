"""
Path of Exile 2 trade (trade2) client.

- ``build_search_query`` / ``build_search_url``: the trade2 JSON query and a
  pathofexile.com link a person opens in their own browser. No network, no cookie.
- ``TradeAPI.search``: automatic search, only when the owner explicitly set
  POESESSID. One search + one fetch per call. Honest User-Agent from
  ``http_client`` (no browser-like headers); rate limits come from the server's
  ``X-Rate-Limit-*`` headers; 429 raises ``RateLimitedError`` and stops.
  The cookie never goes to logs, exceptions or tool output.
"""

import copy
import json
import logging
from typing import Any, Dict, Optional
from urllib.parse import quote

import httpx

try:
    from ..config import settings
    from .http_client import RateLimitedError, make_client
except ImportError:
    from src.api.http_client import RateLimitedError, make_client
    from src.config import settings

logger = logging.getLogger(__name__)

BASE_URL = "https://www.pathofexile.com"
FETCH_MAX = 10  # trade2 fetch takes at most 10 ids
ONE_SHOT = {"retries": 0}  # http_client: never repeat a trade2 request

__all__ = [
    "BASE_URL",
    "TRADE_AUTH_HELP",
    "RateLimitedError",
    "TradeAPI",
    "TradeError",
    "build_search_query",
    "build_search_url",
]

TRADE_AUTH_HELP = """# Automatic trade search (POESESSID)

Status: POESESSID is **{status}**.

Without it you lose nothing but convenience: every trade search returns a link that
you open in your own browser, where you are already logged in.

## The risk, honestly
- trade2 is the website's internal API. GGG has not allowed programs to use it.
  Hotkey price checkers are not known to be punished, but there is no guarantee.
- With POESESSID the requests come **from your main account**. A trade block or
  other sanction lands on that account.
- POESESSID is as good as your login on pathofexile.com. Anyone who gets your
  `.env` gets your account on the website. Never commit, paste or share it.

What the program does with it: one search + one fetch per tool call, only when you
ask; no background requests; honest User-Agent; it obeys the site's rate limits and
stops on HTTP 429. The cookie is never logged or shown.

## To turn it on (you do this yourself)
1. Log in on https://www.pathofexile.com/trade2 in your browser.
2. Open DevTools (F12) -> Application (Storage in Firefox) -> Cookies ->
   https://www.pathofexile.com, copy the value of `POESESSID`.
3. Add one line to `.env` in the project root: `POESESSID=<value>`
   (`.env` is in `.gitignore`; keep it that way).
4. Restart the MCP server.

## To turn it off
Delete the `POESESSID` line from `.env` and restart. Logging out on the website
also invalidates the cookie.
"""


class TradeError(Exception):
    """Trade request failed. The message never contains the cookie."""


def build_search_query(filters: Dict[str, Any]) -> Dict[str, Any]:
    """trade2 search JSON from simple filters.

    filters: term, type, name, stats [{id, min, max}], max_price + price_currency,
    item_filters (raw trade2 ``filters`` object, merged as is).
    """
    query: Dict[str, Any] = {"status": {"option": "securable"}}  # instant buyout
    for key in ("term", "type", "name"):
        if filters.get(key):
            query[key] = filters[key]

    stat_filters = []
    for stat in filters.get("stats") or []:
        if not stat.get("id"):
            continue
        value = {k: stat[k] for k in ("min", "max") if stat.get(k) is not None}
        stat_filters.append({"id": stat["id"], "value": value})
    query["stats"] = [{"type": "and", "filters": stat_filters}]

    item_filters = copy.deepcopy(filters.get("item_filters") or {})
    if filters.get("max_price") is not None:
        trade = item_filters.setdefault("trade_filters", {})
        trade.setdefault("filters", {})["price"] = {
            "max": filters["max_price"],
            "option": filters.get("price_currency") or "exalted",
        }
    if item_filters:
        query["filters"] = item_filters

    return {"query": query, "sort": {"price": "asc"}}


def build_search_url(league: str, query: Dict[str, Any]) -> str:
    """Link to the trade2 search with this query, for the person's own browser."""
    q = json.dumps(query, separators=(",", ":"))
    return f"{BASE_URL}/trade2/search/poe2/{quote(league, safe='')}?q={quote(q, safe='')}"


class TradeAPI:
    """trade2 client. Does nothing over the network without an explicit POESESSID."""

    def __init__(
        self,
        poesessid: Optional[str] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        **_ignored,  # legacy kwargs (cache_manager, rate_limiter)
    ):
        self._poesessid = poesessid or settings.POESESSID or None
        self.client = make_client(
            timeout=30.0, headers={"Accept": "application/json"}, transport=transport
        )
        if self._poesessid:
            self.client.cookies.set("POESESSID", self._poesessid, domain="www.pathofexile.com")

    @property
    def enabled(self) -> bool:
        return bool(self._poesessid)

    def __repr__(self) -> str:
        return f"TradeAPI(enabled={self.enabled})"

    async def search(
        self, league: str, query: Dict[str, Any], limit: int = FETCH_MAX
    ) -> Optional[Dict[str, Any]]:
        """One search + one fetch. None when no POESESSID is set (no request made).

        Returns {"total", "items", "url"}; url opens this exact search (by its id) in
        a browser. Raises RateLimitedError (stop, do not retry) or TradeError; if the
        search itself succeeded, the error carries ``search_url``.
        No retries here (extensions retries=0): one call = at most 1 POST + 1 GET.
        """
        if not self._poesessid:
            return None
        league_path = quote(league, safe="")

        logger.info(f"trade2: search in {league}")
        response = await self.client.post(
            f"{BASE_URL}/api/trade2/search/poe2/{league_path}", json=query, extensions=ONE_SHOT
        )
        data = self._json(response, "search")
        search_id = str(data.get("id") or "")
        url = (
            f"{BASE_URL}/trade2/search/poe2/{league_path}/{quote(search_id, safe='')}"
            if search_id
            else build_search_url(league, query)  # no id: keep the filters in ?q=
        )
        ids = (data.get("result") or [])[: max(1, min(limit, FETCH_MAX))]
        total = data.get("total", len(data.get("result") or []))
        if not ids:
            return {"total": total, "items": [], "url": url}

        try:
            response = await self.client.get(
                f"{BASE_URL}/api/trade2/fetch/{','.join(ids)}",
                params={"query": search_id},
                extensions=ONE_SHOT,
            )
            listings = self._json(response, "fetch").get("result") or []
        except (TradeError, RateLimitedError) as e:
            e.search_url = url
            raise
        items = [self._parse_item_listing(x) for x in listings if x]
        return {"total": total, "items": items, "url": url}

    @staticmethod
    def _json(response: httpx.Response, step: str) -> Dict[str, Any]:
        status = response.status_code
        if status == 403 and response.headers.get("Cf-Mitigated") == "challenge":
            raise TradeError(
                f"trade2 {step}: Cloudflare bot check (HTTP 403), not a cookie problem; "
                "use the link in your browser."
            )
        if status in (401, 403):
            raise TradeError(
                f"trade2 {step}: HTTP {status}. POESESSID is missing, expired or rejected; "
                "log in on pathofexile.com and put a fresh value in .env."
            )
        if status >= 400:
            raise TradeError(f"trade2 {step}: HTTP {status}")
        try:
            return response.json()
        except ValueError:
            raise TradeError(f"trade2 {step}: response is not JSON") from None

    @staticmethod
    def _parse_item_listing(raw: Dict[str, Any]) -> Dict[str, Any]:
        listing = raw.get("listing") or {}
        item = raw.get("item") or {}
        price = listing.get("price") or {}
        account = listing.get("account") or {}
        return {
            "id": raw.get("id"),
            "name": item.get("name", ""),
            "type": item.get("typeLine", ""),
            "base_type": item.get("baseType", ""),
            "item_level": item.get("ilvl", 0),
            "corrupted": item.get("corrupted", False),
            "price": {
                "amount": price.get("amount"),
                "currency": price.get("currency"),
                "type": price.get("type"),
            },
            "seller": {
                "account": account.get("name"),
                "character": account.get("lastCharacterName"),
                "online": bool(account.get("online")),
            },
            "explicit_mods": item.get("explicitMods", []),
            "implicit_mods": item.get("implicitMods", []),
            "listed_time": listing.get("indexed"),
        }

    async def close(self):
        await self.client.aclose()
