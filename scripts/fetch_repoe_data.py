"""Download the repoe-fork/poe2 dump and convert it into data/game/versions/<v>/.

    python scripts/fetch_repoe_data.py            # latest published version
    python scripts/fetch_repoe_data.py --force    # download again
    python scripts/fetch_repoe_data.py --offline  # newest cached version, no network

The active data (data/game/<dataset>/) is not touched. The new version is listed
under `available_versions` in data/game/version.json.
"""

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import __version__  # noqa: E402
from src.data import repoe_adapter as adapter  # noqa: E402

BASE_URL = "https://repoe-fork.github.io/poe2/"
USER_AGENT = f"poe2-mcp/{__version__} (+https://github.com/mag1yar/poe2-mcp)"
NAMES = (
    "mods",
    "base_items",
    "item_classes",
    "skill_gems",
    "skills",
    "stats_by_file",
)
CACHE_DIR = ROOT / "data" / "extracted" / "repoe"
GAME_DIR = ROOT / "data" / "game"
VERSION_RE = re.compile(r"\d+(\.\d+)+")


def _get(name: str) -> bytes:
    request = urllib.request.Request(BASE_URL + name, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def _check_version(text: str) -> str:
    # The version becomes a directory name, so reject anything else.
    version = text.strip()
    if not VERSION_RE.fullmatch(version):
        raise SystemExit(f"unexpected version string: {version[:40]!r}")
    return version


def _newest_cached(cache_dir: Path) -> str:
    versions = [
        p.name
        for p in cache_dir.glob("*")
        if VERSION_RE.fullmatch(p.name) and all((p / f"{n}.min.json").exists() for n in NAMES)
    ]
    if not versions:
        raise SystemExit(f"--offline: no complete cached dump in {cache_dir}")
    return max(versions, key=lambda v: [int(x) for x in v.split(".")])


def fetch(cache_dir: Path, offline: bool, force: bool) -> str:
    """Make sure the cache holds a dump; return its version."""
    if offline:
        return _newest_cached(cache_dir)
    version = _check_version(_get("version.txt").decode("utf-8"))
    target = cache_dir / version
    target.mkdir(parents=True, exist_ok=True)
    for name in NAMES:
        path = target / f"{name}.min.json"
        if path.exists() and not force:
            continue
        print(f"downloading {path.name}")
        body = _get(path.name)
        json.loads(body)  # never cache a truncated or non-JSON response
        part = path.with_suffix(".part")
        part.write_bytes(body)
        part.replace(path)
    # ponytail: no ETag check; a dump re-published under the same version needs --force.
    if _check_version(_get("version.txt").decode("utf-8")) != version:
        raise SystemExit("the dump changed while downloading; run again with --force")
    return version


def _write_json(path: Path, payload, **kwargs) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    kwargs.setdefault("separators", (",", ":"))
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, **kwargs)
        f.write("\n")


def convert(source: Path, version: str, game_dir: Path) -> dict:
    """Write versions/<version>/ from the cached dump; return record counts."""
    dump = {n: json.loads((source / f"{n}.min.json").read_text(encoding="utf-8")) for n in NAMES}
    stats = adapter.stat_ids(dump["mods"], dump["stats_by_file"])
    # (dataset directory, file, envelope key, records)
    outputs = (
        ("mods", "mods.json", "mods", adapter.convert_mods(dump["mods"])),
        (
            "mods",
            "spawn_tags.json",
            "spawn_tags",
            adapter.spawn_tags_from_mods(dump["mods"]),
        ),
        (
            "base_items",
            "base_items.json",
            "base_items",
            adapter.convert_base_items(dump["base_items"], dump["item_classes"]),
        ),
        (
            "support_gems",
            "support_gems.json",
            "support_gems",
            adapter.convert_support_gems(dump["skills"], dump["skill_gems"]),
        ),
        (
            "skill_gems",
            "skill_gems.json",
            "skill_gems",
            adapter.convert_skill_gems(dump["skill_gems"], dump["skills"]),
        ),
        ("stats", "stats.json", "stats", [{"stat_id": s} for s in stats]),
    )
    counts = {}
    for dataset, filename, key, records in outputs:
        meta = {
            "dataset": Path(filename).stem,
            "filename": filename,
            "patch_version": version,
            "source": BASE_URL,
            "extractor": "scripts/fetch_repoe_data.py",
            "record_count": len(records),
        }
        path = game_dir / "versions" / version / dataset / filename
        payload = {"metadata": meta, key: records}
        if key == "skill_gems":
            payload = {"schema_version": 1, **payload}
        _write_json(path, payload)
        meta["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        meta_name = "spawn_tags_metadata.json" if key == "spawn_tags" else "metadata.json"
        _write_json(path.parent / meta_name, meta, indent=2, separators=None)
        counts[meta["dataset"]] = len(records)
    return counts


def register(game_dir: Path, version: str, counts: dict) -> None:
    path = game_dir / "version.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    available = manifest.setdefault("available_versions", {})
    previous = available.get(version, {})
    entry = {
        "path": f"data/game/versions/{version}/",
        "source": BASE_URL,
        # Kept on a re-run with identical counts, so the manifest does not churn.
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "record_counts": counts,
    }
    if previous.get("record_counts") == counts:
        entry["fetched_at"] = previous.get("fetched_at", entry["fetched_at"])
    available[version] = entry
    _write_json(path, manifest, indent=2, separators=None)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="use the cache only")
    mode.add_argument("--force", action="store_true", help="download again")
    args = parser.parse_args(argv)

    version = fetch(CACHE_DIR, args.offline, args.force)
    counts = convert(CACHE_DIR / version, version, GAME_DIR)
    register(GAME_DIR, version, counts)
    print(f"data/game/versions/{version}/: {counts}")


if __name__ == "__main__":
    main()
