"""Negative cache and index-state league resolution, on a stubbed httpx transport."""

import httpx
import pytest

from src.api import http_client
from src.api.cache_manager import CacheManager
from src.api.character_fetcher import CharacterFetcher
from src.api.http_client import make_client
from src.api.poe_ninja_ladder import LeagueNotFoundError

INDEX = {
    "snapshotVersions": [
        {"url": "newleague", "name": "New League", "version": "v1", "snapshotName": "n"},
        {"url": "newleaguehc", "name": "HC New League", "version": "v1", "snapshotName": "nh"},
    ]
}


@pytest.fixture
def stub(monkeypatch):
    """CharacterFetcher over a fake poe.ninja; `.seen` lists requested URLs."""
    monkeypatch.setitem(http_client.HOST_LIMITS, "poe.ninja", (6000, 100))
    seen = []
    state = {"character": 200, "headers": {}}

    def handler(request):
        seen.append(f"{request.url.host}{request.url.path}")
        path = request.url.path
        if path.endswith("/index-state"):
            return httpx.Response(200, json=INDEX)
        if "/events/characters/" in path:
            return httpx.Response(200, text='data: {"version": 1}\n\n')
        if path.endswith("/profile/characters/Acct/1"):
            return httpx.Response(200, json=[{"name": "Char", "leagueUrl": "newleague"}])
        if "/events/" in path:
            return httpx.Response(
                state["character"], headers=state["headers"], text='data: {"version": 7}\n\n'
            )
        return httpx.Response(200, json={"charModel": {"name": "Char", "level": 90}})

    cache = CacheManager()  # never initialized: memory only
    fetcher = CharacterFetcher(cache_manager=cache)
    client = make_client(transport=httpx.MockTransport(handler))
    fetcher.ninja_api.client = client
    fetcher.ladder._client = client
    fetcher.seen, fetcher.state = seen, state
    return fetcher


@pytest.mark.asyncio
async def test_character_fetch_is_index_sse_model_only(stub):
    assert (await stub.get_character("Acct", "Char", "New League"))["level"] == 90
    assert stub.seen == [
        "poe.ninja/poe2/api/data/index-state",
        "poe.ninja/poe2/api/events/character/Acct/newleague/Char",
        "poe.ninja/poe2/api/profile/characters/Acct/newleague/Char/model/7",
    ]
    # another league is another cache key
    await stub.get_character("Acct", "Char", "New League Hardcore")
    assert "/newleaguehc/" in stub.seen[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 403])
async def test_missing_character_is_cached(stub, status):
    stub.state["character"] = status
    assert await stub.get_character("Acct", "Gone", "New League") is None
    count = len(stub.seen)
    assert await stub.get_character("Acct", "Gone", "New League") is None
    assert len(stub.seen) == count


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, headers", [(500, {}), (503, {}), (403, {"Cf-Mitigated": "challenge"})]
)
async def test_temporary_failure_is_not_cached(stub, monkeypatch, status, headers):
    monkeypatch.setattr(http_client, "RETRY_BASE", 0)
    stub.state.update(character=status, headers=headers)
    assert await stub.get_character("Acct", "Flaky", "New League") is None
    stub.state.update(character=200, headers={})
    assert (await stub.get_character("Acct", "Flaky", "New League"))["level"] == 90


@pytest.mark.asyncio
async def test_rate_limit_raises_and_is_not_cached(stub):
    stub.state["character"] = 429
    with pytest.raises(http_client.RateLimitedError):
        await stub.get_character("Acct", "Busy", "New League")
    url = "https://poe.ninja/poe2/api/events/character/Acct/newleague/Busy"
    assert not await stub.ninja_api._known_miss(url)


@pytest.mark.asyncio
async def test_league_resolution_from_index_state(stub):
    resolve = stub.ladder.resolve_league
    assert await resolve("new league") == "newleague"
    assert await resolve("New League HC") == "newleaguehc"
    assert await resolve("Standard") == "standard"
    assert await resolve("Standard Hardcore") == "hardcore"
    assert await resolve("Hardcore") == "hardcore"
    assert await resolve("SSF Standard Hardcore") == "ssf-hardcore"
    assert await resolve("oldslug") == "oldslug"  # a slug from a URL passes
    with pytest.raises(LeagueNotFoundError, match="no data for it yet.*New League"):
        await stub.get_character("Acct", "Char", "Unreleased League")
    assert stub.seen == ["poe.ninja/poe2/api/data/index-state"]  # fetched once


@pytest.mark.asyncio
async def test_no_league_uses_the_profile_list(stub):
    assert (await stub.get_character("Acct", "Char"))["level"] == 90
    assert "/newleague/Char/model/" in stub.seen[-1]
    with pytest.raises(LeagueNotFoundError, match="Pass 'league'"):
        await stub.get_character("Acct", "NotListed")


@pytest.mark.asyncio
async def test_unrecognised_index_state_does_not_block_names(stub):
    await stub.ladder.cache.set("ninja_index_state", {"otherShape": []})
    assert await stub.ladder.resolve_league("Some League") == "someleague"
