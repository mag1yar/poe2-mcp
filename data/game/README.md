# `data/game/` — Canonical PoE2 Game Data

This directory is the **repo-as-source-of-truth** for game data the MCP consumes at runtime. Each dataset lives in its own folder. Both `git pull` and `pip install poe2-mcp` deliver this data to users — no separate download step, no GitHub Releases zip lifecycle.

## Layout

```
data/game/
├── version.json                  # Global manifest: patch version, datasets, revisions
├── README.md                     # This file
├── mods/
│   ├── mods.json                 # 16,788 mod records (0.5) — stat_ids inline-resolved
│   └── metadata.json             # Extraction provenance + SHA-256
├── passive_tree/
│   ├── tree.json                 # 9,605 passive tree nodes (0.5)
│   └── metadata.json
├── ascendancies/
│   ├── ascendancies.json         # 37 ascendancies (23 active, incl. NEW 0.5 Spirit Walker + Martial Artist)
│   └── metadata.json
├── support_gems/
│   ├── support_gems.json         # 680 support gems
│   └── metadata.json
├── stats/
│   ├── stats.json                # 26,943 canonical stat IDs (row_index → stat_id)
│   └── metadata.json
└── skill_gems/                   # (pending — extractor port in progress)
```

Each dataset folder has at minimum a data JSON and a `metadata.json` describing what's inside, when it was extracted, and a SHA-256 for integrity. The `record_count` and per-dataset notes in the global `version.json` are the authoritative summary; the layout block above is informational.

## How to use this data from code

Import the canonical paths from `src/data/game_data.py` rather than hardcoding strings:

```python
from src.data.game_data import MODS_JSON, PASSIVE_TREE_JSON
import json

mods = json.loads(MODS_JSON.read_text(encoding="utf-8"))
tree = json.loads(PASSIVE_TREE_JSON.read_text(encoding="utf-8"))
```

That way the layout can move without touching every caller.

## Data policy

After `fetch_repoe_data.py --activate` the datasets it replaced come from the community dump
repoe-fork instead (`version.json` `data_policy` and each dataset's `source` say which).
Otherwise:

**All data in this directory is extracted exclusively from the maintainer's licensed PoE2 install** via the in-repo extraction pipeline (`scripts/extract_poe2_data.py` → per-dataset sub-extractors). **No third-party wiki / scraped data is bundled here.** See `CLAUDE.md` "Data Source Policy" for the full rule.

We ship **structured data** (mods, tree nodes, gem effects, stats) only. We do **NOT** ship **game assets** (images, audio, models, textures). This is the same boundary PoB / poeDB / poe.ninja / mobalytics have operated within for years.

## Lifecycle

When a patch ships:

1. HivemindMinion runs `scripts/extract_poe2_data.py` against the patched local Steam install (extracts `.datc64` blobs to `data/extracted/` — that subdirectory stays gitignored; raw blobs don't enter git).
2. Per-dataset sub-extractors transform the relevant `.datc64` files into JSON and write them here under `data/game/{dataset}/`.
3. `metadata.json` and the global `version.json` are regenerated with fresh extraction timestamps, record counts, and SHA-256s.
4. The diff is reviewed and committed. Users get the update on next `git pull` (source installs) or next `pip install --upgrade poe2-mcp` (pip installs).

The previous GitHub Releases zip distribution model (`src/data/data_distributor.py`, `scripts/publish_data_release.py` from PR #66) is now redundant for the canonical path and will be repurposed or removed in a follow-up — it stays no-op-functional in the meantime.

## Switching to a new patch (repoe-fork dump)

`scripts/fetch_repoe_data.py` downloads the community dump `https://repoe-fork.github.io/poe2/`
into `data/extracted/repoe/<version>/` (git-ignored cache), converts it into
`data/game/versions/<version>/` (git-ignored) and lists it in `data/game/versions/index.json`.
It replaces `mods` (+ `spawn_tags`), `base_items`, `support_gems`, `skill_gems`, `stats`;
`passive_tree`, `ascendancies`, `stat_descriptions`, `skill_gems_v2` stay as they are.

```
python scripts/fetch_repoe_data.py --activate --test     # download latest, make it active, run pytest, roll back if red
python scripts/fetch_repoe_data.py --activate 0.5.5.10   # activate a cached version, no network
python scripts/fetch_repoe_data.py --rollback            # undo the last --activate
python scripts/fetch_repoe_data.py                       # download + convert only, active data untouched
python scripts/fetch_repoe_data.py --offline             # same, newest cached version
python scripts/fetch_repoe_data.py --force               # download again (the dump was re-published under the same version)
```

`--activate` copies the converted files over `data/game/<dataset>/` and rewrites the top of
`version.json` (`patch_version`, `released_as: repoe-<version>`, `extracted_at`, `datasets.*`),
so the tools report the right data version. Each `datasets.<name>.patch_version` says which
patch that dataset is from: the ones the dump does not provide keep the old one. `data_policy` is
rewritten too. If copying fails or is interrupted, what that call replaced is put back. What it overwrote is saved to
`data/game/versions/_previous/`; `--rollback` puts it back (one step). After `--activate` the
tracked files under `data/game/` are modified: commit them to ship the new data, or `--rollback`.

After committing activated data, delete `data/game/versions/_previous/`: the snapshot is kept until
`--rollback`, so a later rollback would otherwise return to the state before the first `--activate`,
not to the commit.

## Current 0.5 status

See `version.json` `datasets` (delivered) and `datasets_pending_0_5_reextract` (blockers + interim file locations).

As of `data-v0.5.0-r5` (2026-05-31):

| Dataset | 0.5-fresh? | Notes |
|---|---|---|
| `mods` | YES | 16,788 records, stat_ids inline-resolved (no separate stats.json load needed at read time) |
| `passive_tree` | YES | 9,605 nodes |
| `ascendancies` | YES | 37 records, includes new Patch 0.5 Spirit Walker (Huntress) + Martial Artist (Monk) |
| `support_gems` | YES | 680 records |
| `stats` | YES | 26,943 canonical stat IDs |
| `skill_gems` | PENDING | PoB2 community shipped 0.5 `Gems.lua` + `tree.lua` upstream on 2026-05-29 (patch day); extractor port from `scripts/extract_complete_pob_skills.py` is the remaining work. Interim source: `data/pob_active_skills.json` (Dec 2025, pre-0.5). |

