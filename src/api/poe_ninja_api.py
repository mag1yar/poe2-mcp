"""
poe.ninja API client: character profile API and economy data.
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import unquote

import httpx

try:
    from ..api.cache_manager import CacheManager
    from ..api.http_client import RateLimitedError, make_client
    from ..api.rate_limiter import RateLimiter
except ImportError:
    from src.api.cache_manager import CacheManager
    from src.api.http_client import RateLimitedError, make_client
    from src.api.rate_limiter import RateLimiter

logger = logging.getLogger(__name__)

# 404 / private profile answers are remembered this long (seconds)
NEGATIVE_TTL = 600

# PoE2 Ascendancy to Base Class mapping
# Maps ascendancy class names to their base class
ASCENDANCY_TO_BASE_CLASS = {
    # Warrior ascendancies
    "Titan": "Warrior",
    "Warbringer": "Warrior",
    "Smith of Kitava": "Warrior",
    # Ranger ascendancies
    "Deadeye": "Ranger",
    "Pathfinder": "Ranger",
    # Huntress ascendancies
    "Amazon": "Huntress",
    "Ritualist": "Huntress",
    # Witch ascendancies
    "Infernalist": "Witch",
    "Blood Mage": "Witch",
    "Bloodmage": "Witch",  # Alternate spelling
    "Lich": "Witch",
    "Abyssal Lich": "Witch",
    # Sorceress ascendancies
    "Stormweaver": "Sorceress",
    "Chronomancer": "Sorceress",
    "Disciple of Varashta": "Sorceress",
    # Mercenary ascendancies
    "Tactician": "Mercenary",
    "Witchhunter": "Mercenary",
    "Gemling Legionnaire": "Mercenary",
    # Monk ascendancies
    "Invoker": "Monk",
    "Acolyte of Chayula": "Monk",
    # Druid ascendancies
    "Oracle": "Druid",
    "Shaman": "Druid",
}

# Base classes (not ascendancies)
BASE_CLASSES = {"Warrior", "Ranger", "Huntress", "Witch", "Sorceress", "Mercenary", "Monk", "Druid"}


# poe.ninja URL shapes that identify a character. Ordered most-specific first;
# the 3-segment profile form is what poe.ninja actually links post-0.5
# (league slug sits BETWEEN account and /character/).
_POE_NINJA_URL_PATTERNS = [
    # /poe2/profile/{account}/{league}/character/{char} — current 0.5 format
    re.compile(
        r"poe\.ninja/poe2/profile/(?P<account>[^/?#\s]+)/(?P<league>[^/?#\s]+)/character/(?P<character>[^/?#\s]+)"
    ),
    # /poe2/profile/{account}/character/{char} — pre-0.5 / league-less form
    re.compile(
        r"poe\.ninja/poe2/profile/(?P<account>[^/?#\s]+)/character/(?P<character>[^/?#\s]+)"
    ),
    # /poe2/builds/{league}/character/{account}/{char}
    re.compile(
        r"poe\.ninja/poe2/builds/(?P<league>[^/?#\s]+)/character/(?P<account>[^/?#\s]+)/(?P<character>[^/?#\s]+)"
    ),
    # /poe2/builds/character/{account}/{char} — legacy
    re.compile(r"poe\.ninja/poe2/builds/character/(?P<account>[^/?#\s]+)/(?P<character>[^/?#\s]+)"),
    # /builds/character/{account}/{char} — PoE1-style legacy
    re.compile(r"poe\.ninja/builds/character/(?P<account>[^/?#\s]+)/(?P<character>[^/?#\s]+)"),
]


def parse_poe_ninja_url(url: str) -> Optional[Dict[str, Optional[str]]]:
    """
    Extract account / character / league from any known poe.ninja URL shape.

    Returns a dict with keys ``account``, ``character`` and ``league_slug``
    (raw slug from the URL, or None when the URL form has no league
    segment). Returns None when no pattern matches.
    """
    for pattern in _POE_NINJA_URL_PATTERNS:
        match = pattern.search(url)
        if match:
            groups = match.groupdict()
            return {
                "account": unquote(groups["account"]),
                "character": unquote(groups["character"]),
                "league_slug": groups.get("league"),
            }
    return None


class PoeNinjaAPI:
    """
    Fetches characters, PoB codes and item prices
    """

    def __init__(
        self,
        rate_limiter: Optional[RateLimiter] = None,  # ignored: limits live in http_client
        cache_manager: Optional[CacheManager] = None,
    ):
        self.base_url = "https://poe.ninja"
        self.api_base = f"{self.base_url}/api/data"
        self.cache_manager = cache_manager
        self.client = make_client(
            timeout=30.0,
            follow_redirects=True,
            headers={"Accept": "application/json"},
        )

    # ------------------------------------------------------------------
    # Profile API (post-0.5, no auth) — account enumeration + char model.
    # Endpoint map from the 2026-06-02 HAR analysis (#133/#134):
    #   GET /poe2/api/events/characters/{account}            -> SSE {"version": N}
    #   GET /poe2/api/profile/characters/{account}/{N}       -> JSON char list
    #   GET /poe2/api/events/character/{acct}/{slug}/{char}  -> SSE {"version": M}
    #   GET /poe2/api/profile/characters/{acct}/{slug}/{char}/model/{M}
    #                                                        -> {type, charModel}
    # ------------------------------------------------------------------

    async def _known_miss(self, key: str) -> bool:
        return bool(self.cache_manager and await self.cache_manager.get(f"ninja_miss:{key}"))

    async def _remember_miss(self, key: str, response: httpx.Response) -> None:
        # only "does not exist / private"; 5xx, network errors and Cloudflare
        # bot challenges are temporary and retried later
        if response.headers.get("Cf-Mitigated") == "challenge":
            return
        if self.cache_manager and response.status_code in (200, 403, 404):
            await self.cache_manager.set(f"ninja_miss:{key}", True, ttl=NEGATIVE_TTL)

    async def _read_sse_version(self, url: str) -> Optional[int]:
        """Read the first ``data: {"version": N}`` message from an SSE URL."""
        if await self._known_miss(url):
            return None
        try:
            async with self.client.stream("GET", url) as response:
                if response.status_code != 200:
                    logger.warning(f"SSE endpoint returned {response.status_code}: {url}")
                    await self._remember_miss(url, response)
                    return None
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        try:
                            version = json.loads(line[5:].strip()).get("version")
                        except (json.JSONDecodeError, AttributeError):
                            continue
                        if version:
                            return version
                        break
            await self._remember_miss(url, response)  # stream without a version
        except RateLimitedError:
            raise  # surface "retry in N s" instead of "not found"
        except Exception as e:
            logger.warning(f"SSE read failed for {url}: {e}")
        return None

    async def list_account_characters(self, account: str) -> Optional[List[Dict[str, Any]]]:
        """
        Enumerate ALL characters on an account's public poe.ninja profile.

        Two-step profile-API flow: account SSE for the list version, then
        the character-list endpoint. Each item carries name, level, league,
        ``leagueUrl`` (the slug the model endpoint needs), ``className``,
        ``isCurrent``, ``updated``, and a skills summary.

        Returns the list, or None when the account is private/unknown or
        the endpoint shape changed.
        """
        cache_key = f"ninja_char_list_{account}"
        if self.cache_manager:
            cached = await self.cache_manager.get(cache_key)
            if cached:
                return cached

        events_url = f"{self.base_url}/poe2/api/events/characters/{account}"
        version = await self._read_sse_version(events_url)
        if version is None:
            logger.warning(f"No list version from account events SSE for {account}")
            return None

        try:
            url = f"{self.base_url}/poe2/api/profile/characters/{account}/{version}"
            response = await self.client.get(url)
            if response.status_code != 200:
                logger.warning(f"Character list returned {response.status_code} for {account}")
                await self._remember_miss(events_url, response)
                return None
            characters = response.json()
            if not isinstance(characters, list):
                logger.warning(
                    f"Unexpected character-list shape for {account}: {type(characters).__name__}"
                )
                return None
            if self.cache_manager:
                await self.cache_manager.set(cache_key, characters, ttl=600)
            logger.info(f"Enumerated {len(characters)} characters for account {account}")
            return characters
        except RateLimitedError:
            raise  # surface "retry in N s" instead of "not found"
        except Exception as e:
            logger.error(f"Character-list fetch failed for {account}: {e}")
            return None

    async def resolve_character_league(self, account: str, character: str) -> Optional[str]:
        """
        Resolve a character's league slug (``leagueUrl``) via enumeration —
        answers "which league is this character in" without guessing, which
        the model endpoint needs as a path segment.
        """
        characters = await self.list_account_characters(account)
        if not characters:
            return None
        wanted = character.lower().strip()
        for entry in characters:
            if str(entry.get("name", "")).lower() == wanted:
                return entry.get("leagueUrl")
        logger.warning(f"Character {character} not in {account}'s profile list")
        return None

    async def _fetch_char_model(
        self, account: str, league_url: str, character: str
    ) -> Optional[Dict[str, Any]]:
        """Fetch the raw ``{type, charModel}`` blob via the profile API."""
        events_url = f"{self.base_url}/poe2/api/events/character/{account}/{league_url}/{character}"
        version = await self._read_sse_version(events_url)
        if version is None:
            return None
        try:
            url = (
                f"{self.base_url}/poe2/api/profile/characters/"
                f"{account}/{league_url}/{character}/model/{version}"
            )
            response = await self.client.get(url)
            if response.status_code != 200:
                logger.warning(f"Model endpoint returned {response.status_code} for {character}")
                await self._remember_miss(events_url, response)
                return None
            return response.json()
        except RateLimitedError:
            raise  # surface "retry in N s" instead of "not found"
        except Exception as e:
            logger.error(f"Model fetch failed for {character}: {e}")
            return None

    async def get_item_prices(
        self, league: str = "Standard", item_type: str = "UniqueWeapon"
    ) -> List[Dict[str, Any]]:
        """
        Get item prices from poe.ninja economy API

        Args:
            league: League name
            item_type: Type of items (UniqueWeapon, UniqueArmour, etc.)

        Returns:
            List of items with prices
        """
        cache_key = f"ninja_prices_{league}_{item_type}"

        if self.cache_manager:
            cached = await self.cache_manager.get(cache_key)
            if cached:
                return cached

        try:

            url = f"{self.api_base}/itemoverview"
            params = {"league": league, "type": item_type}

            response = await self.client.get(url, params=params)

            if response.status_code == 200:
                data = response.json()
                items = data.get("lines", [])

                if items and self.cache_manager:
                    await self.cache_manager.set(cache_key, items, ttl=3600)

                return items

            return []

        except RateLimitedError:
            raise  # surface "retry in N s" instead of "not found"
        except Exception as e:
            logger.error(f"Error fetching item prices: {e}")
            return []

    async def get_pob_import(self, account: str, character: str) -> Optional[str]:
        """
        Get the Path of Building export code for a character.

        Rewired (#133): the old ``/poe2/api/builds/pob/import`` snapshot
        endpoint is dead post-0.5. The export now comes from the profile
        API's character model — ``charModel.pathOfBuildingExport`` — via:
        enumeration (league resolution) → char SSE (version) → model.

        Args:
            account: Path of Exile account name
            character: Character name (league auto-resolved from the
                account's profile list)

        Returns:
            Base64-encoded PoB build code, or None when the account is
            private, the character is unknown, or no export is embedded.
        """
        cache_key = f"ninja_pob_{account}_{character}"

        if self.cache_manager:
            cached = await self.cache_manager.get(cache_key)
            if cached:
                logger.info(f"✅ Cache hit for PoB code: {character}")
                return cached

        try:
            logger.info(f"📦 Fetching PoB code via profile API: {character} (Account: {account})")

            league_url = await self.resolve_character_league(account, character)
            if not league_url:
                logger.warning(
                    f"⚠️ Could not resolve league for {character} — account "
                    f"private or character not on {account}'s profile"
                )
                return None

            model = await self._fetch_char_model(account, league_url, character)
            if not model:
                return None

            char_model = model.get("charModel") or {}
            pob_code = char_model.get("pathOfBuildingExport")

            if pob_code:
                logger.info(f"✅ Got PoB export from charModel for {character}")
                if self.cache_manager:
                    await self.cache_manager.set(cache_key, pob_code, ttl=3600)
                return pob_code

            logger.warning(
                f"⚠️ Character model for {character} has no pathOfBuildingExport "
                f"(keys: {list(char_model.keys())[:10]})"
            )
            return None

        except RateLimitedError:
            raise  # surface "retry in N s" instead of "not found"
        except Exception as e:
            logger.error(f"❌ PoB export fetch failed: {e}", exc_info=True)
            return None

    async def close(self):
        """Close HTTP client"""
        await self.client.aclose()
