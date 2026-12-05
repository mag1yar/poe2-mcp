"""
Character Data Fetcher

One source: poe.ninja's profile API (SSE events -> character model).
"""

import logging
from typing import Any, Dict, Optional

try:
    from ..api.poe_ninja_api import ASCENDANCY_TO_BASE_CLASS, PoeNinjaAPI
    from ..config import settings
    from ..pob.importer import PoBImporter
except ImportError:
    from src.config import settings
    from src.api.poe_ninja_api import PoeNinjaAPI, ASCENDANCY_TO_BASE_CLASS
    from src.pob.importer import PoBImporter

from .cache_manager import CacheManager
from .http_client import RateLimitedError
from .poe_ninja_ladder import LadderClient, LeagueNotFoundError
from .rate_limiter import RateLimiter

logger = logging.getLogger(__name__)


class CharacterFetcher:
    """Fetch public character data from poe.ninja (no OAuth)."""

    def __init__(
        self,
        cache_manager: Optional[CacheManager] = None,
        rate_limiter: Optional[RateLimiter] = None,  # ignored: limits live in http_client
    ):
        self.cache_manager = cache_manager
        self.ninja_api = PoeNinjaAPI(cache_manager=self.cache_manager)
        # the one shared LadderClient: league list and builds search
        self.ladder = LadderClient(cache_manager=self.cache_manager)

        # Track last error message for debugging
        self.last_error_message: str = ""

    async def get_character(
        self, account_name: str, character_name: str, league: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Fetch a character from poe.ninja.

        Returns None when it is not found. Raises RateLimitedError (back off)
        or LeagueNotFoundError (poe.ninja has no such league yet).
        """
        logger.info(
            f"Fetching character {character_name} for account {account_name} (league: {league})"
        )
        try:
            char_data = await self.get_character_from_poe_ninja(
                account_name, character_name, league
            )
        except (RateLimitedError, LeagueNotFoundError):
            raise
        except Exception as e:
            self.last_error_message = f"poe.ninja error: {e}"
            logger.error(self.last_error_message, exc_info=True)
            return None

        if char_data and char_data.get("level", 0) > 0:
            self.last_error_message = ""
            return char_data

        self.last_error_message = (
            f"Character '{character_name}' not found on poe.ninja "
            f"(account: {account_name}, league: {league}). "
            f"Verify the character exists and is public."
        )
        logger.warning(self.last_error_message)
        return None

    async def get_character_from_poe_ninja(
        self, account_name: str, character_name: str, league: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Cached SSE -> model fetch; without a league, the account's profile list names it."""
        if league:
            league_slug = await self.ladder.resolve_league(league)
        else:
            league_slug = await self.ninja_api.resolve_character_league(
                account_name, character_name
            )
            if not league_slug:
                raise LeagueNotFoundError(
                    f"Could not determine the league of '{character_name}': the account "
                    f"'{account_name}' is private or does not list it. Pass 'league'."
                )
        cache_key = f"poeninja_char:{account_name}:{league_slug}:{character_name}"

        if self.cache_manager:
            cached = await self.cache_manager.get(cache_key)
            if cached:
                logger.info(f"Cache hit for character {character_name}")
                return cached

        model = await self.ninja_api._fetch_char_model(account_name, league_slug, character_name)
        if not model:
            return None

        data = self._normalize_character_data(model, account_name, character_name)
        if self.cache_manager:
            await self.cache_manager.set(cache_key, data, ttl=settings.CACHE_TTL)
        return data

    def _normalize_character_data(
        self, raw_data: Dict[str, Any], account_name: str, character_name: str
    ) -> Dict[str, Any]:
        """
        Normalize character data from various sources into a standard format.

        For poe.ninja-sourced characters (where ``charModel`` is present), the
        ``charModel.pathOfBuildingExport`` blob - when non-empty - is decoded
        via the PoB importer and used as the **primary** parse route (#132).
        This sidesteps our local passive-tree resolution gap (CLAUDE.md
        CRITICAL #1): PoB exports embed all allocated passives in their own
        ``passiveTreeName: "PassiveTree-0.5"`` format. poe.ninja-only fields
        not present in the PoB payload (``defensiveStats``, ``breakdowns``,
        ``league``, ``experience``, ``lastSeen``...) are merged on top.

        When the export is missing or fails to decode, falls back to direct
        field-based normalization of ``charModel`` (the pre-#132 path).
        """
        # Check if this is poe.ninja format with charModel
        char_model = raw_data.get("charModel", raw_data)
        pob_export = char_model.get("pathOfBuildingExport", "") or ""

        # ------------------------------------------------------------------
        # Primary route (#132): decode pob_export via the PoB importer.
        # The export is base64+zlib XML; PoBImporter.import_build_sync handles
        # the full parse and returns name/level/class/ascendancy/items/skills/
        # tree/config/stats/notes/version.
        # ------------------------------------------------------------------
        pob_data: Optional[Dict[str, Any]] = None
        if pob_export and pob_export.startswith(("eNr", "eJx", "eJw", "eNo")):
            try:
                pob_data = PoBImporter().import_build_sync(pob_export)
                logger.info(
                    f"Parsed character via pathOfBuildingExport (#132 primary route): "
                    f"{pob_data.get('name')}, {pob_data.get('class')} lvl {pob_data.get('level')}"
                )
            except Exception as e:
                logger.warning(
                    f"pathOfBuildingExport decode failed for {character_name}, "
                    f"falling back to field-based normalize: {e}"
                )
                pob_data = None

        # Passive tree data - poe.ninja uses 'passiveSelection' (list of node IDs)
        passive_data = (
            char_model.get("passiveSelection")  # poe.ninja format: list of node IDs
            or char_model.get("passives")  # Alternative format
            or char_model.get("passiveTree")  # Another alternative
            or char_model.get("hashes")  # Official API format
            or []
        )

        normalised: Dict[str, Any] = {
            "name": char_model.get("name", character_name),
            "account": char_model.get("account", account_name),
            "level": char_model.get("level", 0),
            "class": char_model.get("class", "Unknown"),
            "league": char_model.get("league", "Standard"),
            "experience": char_model.get("experience", 0),
            "items": char_model.get("items", char_model.get("equipment", [])),
            "skills": char_model.get("skills", []),
            "passive_tree": passive_data,
            "keystones": char_model.get("keystones", []),
            "jewels": char_model.get("jewels", []),
            "flasks": char_model.get("flasks", []),
            "charms": char_model.get("charms", []),
            "stats": char_model.get("defensiveStats", {}),
            "pob_export": pob_export,
            "raw_data": raw_data,  # Keep original data for reference
        }

        # ------------------------------------------------------------------
        # Merge PoB-derived fields when available. PoB is authoritative for
        # items/skills/passive_tree (its export embeds them in
        # PassiveTree-0.5 format, no local resolution needed). poe.ninja-only
        # metadata (account, league, experience, defensiveStats, breakdowns)
        # stays from the manual normalize above.
        # ------------------------------------------------------------------
        if pob_data:
            # PoB items/skills/tree are richer and structurally-complete; prefer them.
            if pob_data.get("items"):
                normalised["items"] = pob_data["items"]
            if pob_data.get("skills"):
                normalised["skills"] = pob_data["skills"]
            if pob_data.get("tree"):
                normalised["passive_tree"] = pob_data["tree"]
            # PoB-only enrichment fields - retained alongside poe.ninja stats.
            normalised["ascendancy"] = pob_data.get("ascendancy")
            normalised["pob_config"] = pob_data.get("config", {})
            normalised["pob_stats"] = pob_data.get("stats", {})
            normalised["pob_notes"] = pob_data.get("notes", "")
            normalised["pob_version"] = pob_data.get("version", "Unknown")
            normalised["parse_source"] = "pob_export"
            # Honor PoB level/class only if the poe.ninja record didn't supply them.
            # (poe.ninja is the source of truth for the live snapshot; PoB's copy
            # is what the character last exported.)
            if normalised["level"] == 0 and pob_data.get("level"):
                normalised["level"] = pob_data["level"]
            if normalised["class"] == "Unknown" and pob_data.get("class"):
                normalised["class"] = pob_data["class"]
        else:
            normalised["parse_source"] = "field_normalize"

        # ------------------------------------------------------------------
        # Class/ascendancy disambiguation (#151 regression guard): poe.ninja's
        # charModel `class` field (and PoB's className for ascended chars)
        # carries the ASCENDANCY name ("Infernalist"), not the base class.
        # The mapping previously lived in the retired snapshot-tier normalizer
        # (#166) — apply it here so every route gets Witch/Infernalist split.
        # ------------------------------------------------------------------
        raw_class = normalised.get("class")
        if raw_class and raw_class in ASCENDANCY_TO_BASE_CLASS:
            if not normalised.get("ascendancy") or normalised["ascendancy"] == raw_class:
                normalised["ascendancy"] = raw_class
            normalised["class"] = ASCENDANCY_TO_BASE_CLASS[raw_class]
        elif normalised.get("ascendancy") and normalised.get("class") == normalised.get(
            "ascendancy"
        ):
            base = ASCENDANCY_TO_BASE_CLASS.get(normalised["ascendancy"])
            if base:
                normalised["class"] = base

        return normalised

    async def close(self):
        """Close the HTTP clients"""
        await self.ninja_api.close()
        await self.ladder.close()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()
