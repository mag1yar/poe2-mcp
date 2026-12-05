"""Download the repoe-fork/poe2 dump, convert it into data/game/versions/<v>/, optionally activate it.

    python scripts/fetch_repoe_data.py                   # latest published version, kept aside
    python scripts/fetch_repoe_data.py --force           # download again
    python scripts/fetch_repoe_data.py --offline         # newest cached version, no network
    python scripts/fetch_repoe_data.py --activate        # fetch latest and make it the active data
    python scripts/fetch_repoe_data.py --activate 0.5.5.10 --test  # activate, roll back if pytest fails
    python scripts/fetch_repoe_data.py --rollback        # undo the last --activate

Without --activate the active data (data/game/<dataset>/, version.json) is not
touched; converted versions are listed in data/game/versions/index.json.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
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
MAX_BYTES = 200 * 1024 * 1024  # the largest file (skills.min.json) is ~15 MB


def _get(name: str) -> bytes:
    request = urllib.request.Request(BASE_URL + name, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise SystemExit(f"{name}: response larger than {MAX_BYTES} bytes")
    return body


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
        try:
            part.write_bytes(body)
            part.replace(path)
        finally:
            part.unlink(missing_ok=True)
    # ponytail: no ETag check; a dump re-published under the same version needs --force.
    # Add If-None-Match per file if re-publishes get missed.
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
    # The cache file's time, so a re-run on the same cache writes identical files.
    mtime = (source / "mods.min.json").stat().st_mtime
    extracted_at = datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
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
            "extracted_at": extracted_at,
            "source": BASE_URL,
            "source_repo": "https://github.com/repoe-fork/poe2",
            "source_commit": version,  # the dump is published per game version, not per commit
            "extractor": "scripts/fetch_repoe_data.py",
            "record_count": len(records),
        }
        if key == "skill_gems":
            meta["matched_effect_count"] = sum(1 for g in records if g["granted_effect"])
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
    # versions/ is git-ignored, so its index lives there too: the tracked
    # version.json only describes the active data.
    path = game_dir / "versions" / "index.json"
    manifest = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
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


def _snapshot_dir(game_dir: Path) -> Path:
    return game_dir / "versions" / "_previous"


def activate(game_dir: Path, version: str) -> None:
    """Copy versions/<version>/ over the active datasets and update version.json.

    What it replaces is saved to versions/_previous/ first (one step of undo).
    Datasets the dump does not provide (passive_tree, ascendancies,
    stat_descriptions, skill_gems_v2) stay as they are. If anything fails after
    the copying starts, what this call replaced is put back: the version that
    was active before it stays active.
    """
    source = game_dir / "versions" / version
    files = sorted(p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file())
    if not files:
        raise SystemExit(f"{source} is empty; run without --activate first")
    # The snapshot is kept across repeated --activate calls, so --rollback always
    # returns to the state before the first one (e.g. r12 after two re-published dumps).
    snapshot = _snapshot_dir(game_dir)
    record = snapshot / "files.json"
    had_snapshot = record.exists()
    saved = (
        json.loads(record.read_text(encoding="utf-8"))
        if had_snapshot
        else {"replaced": [], "existed": []}
    )
    for rel in files + ["version.json"]:
        if rel in saved["replaced"] or rel in saved["existed"]:
            continue
        saved["replaced"].append(rel)
        if (game_dir / rel).exists():
            (snapshot / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(game_dir / rel, snapshot / rel)
            saved["existed"].append(rel)
    _write_json(record, saved, indent=2)

    # This call's own backup: the snapshot above may hold an older state.
    with tempfile.TemporaryDirectory() as tmp:
        backup = Path(tmp)
        targets = files + ["version.json"]
        existed = [rel for rel in targets if (game_dir / rel).exists()]
        for rel in existed:
            (backup / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(game_dir / rel, backup / rel)
        try:
            _apply(game_dir, source, version, files)
        except BaseException:  # Ctrl+C too: a half-copied set must not stay active
            print("activate failed; restoring the previous data (if that fails too: --rollback)")
            for rel in targets:
                if rel in existed:
                    shutil.copy2(backup / rel, game_dir / rel)
                else:
                    (game_dir / rel).unlink(missing_ok=True)
            if not had_snapshot:
                shutil.rmtree(snapshot)
            raise
    print(f"active data is now {version} (undo: --rollback)")


def _apply(game_dir: Path, source: Path, version: str, files: list) -> None:
    for rel in files:
        (game_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / rel, game_dir / rel)

    path = game_dir / "version.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    index = json.loads((game_dir / "versions" / "index.json").read_text(encoding="utf-8"))
    entry = index["available_versions"][version]
    # The top patch_version describes what --activate replaced; every dataset keeps
    # its own, so those the dump does not provide still say which patch they are from.
    for info in manifest.get("datasets", {}).values():
        info.setdefault("patch_version", manifest.get("patch_version"))
    manifest.update(
        patch_version=version,
        patch_name=None,
        patch_released=None,
        data_revision=None,
        released_as=f"repoe-{version}",
        extracted_at=entry["fetched_at"],
        extracted_by=f"scripts/fetch_repoe_data.py from {BASE_URL}",
    )
    datasets = manifest.setdefault("datasets", {})
    for dataset in sorted({rel.split("/")[0] for rel in files}):
        names = sorted(rel.split("/", 1)[1] for rel in files if rel.startswith(dataset + "/"))
        datasets[dataset] = {
            "path": f"data/game/{dataset}/",
            "files": names,
            "record_count": entry["record_counts"][dataset],
            "source": f"{BASE_URL} {version}",
            "patch_version": version,
        }
    manifest.pop("datasets_pending_0_5_reextract", None)
    dumped = [n for n, i in datasets.items() if str(i.get("source", "")).startswith(BASE_URL)]
    kept = [n for n in datasets if n not in dumped]
    manifest["data_policy"] = (
        f"{', '.join(sorted(dumped))}: converted from the community dump {BASE_URL} "
        f"(https://github.com/repoe-fork/poe2). "
        f"{', '.join(sorted(kept)) or 'No other datasets'}: kept from the earlier extraction, "
        "see each dataset's patch_version. Structured data only, no game assets. "
        "See data/game/README.md."
    )
    _write_json(path, manifest, indent=2, separators=None)


def rollback(game_dir: Path) -> None:
    snapshot = _snapshot_dir(game_dir)
    record = snapshot / "files.json"
    if not record.exists():
        raise SystemExit(f"nothing to roll back: {record} not found")
    saved = json.loads(record.read_text(encoding="utf-8"))
    for rel in saved["replaced"]:
        if rel not in saved["existed"]:
            (game_dir / rel).unlink(missing_ok=True)  # added by --activate
    for rel in saved["existed"]:
        shutil.copy2(snapshot / rel, game_dir / rel)
    shutil.rmtree(snapshot)
    version = json.loads((game_dir / "version.json").read_text(encoding="utf-8"))
    print(f"active data is back to {version.get('released_as') or version.get('patch_version')}")


def run_tests() -> bool:
    env = {**os.environ, "POE2_MCP_NO_DATA_FETCH": "1"}
    return subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=ROOT, env=env).returncode == 0


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="use the cache only")
    mode.add_argument("--force", action="store_true", help="download again")
    mode.add_argument("--rollback", action="store_true", help="undo the last --activate")
    parser.add_argument(
        "--activate",
        nargs="?",
        const="",
        metavar="VERSION",
        help="make VERSION (default: the one just fetched) the active data",
    )
    parser.add_argument(
        "--test", action="store_true", help="with --activate: run pytest, roll back on failure"
    )
    args = parser.parse_args(argv)

    if args.rollback:
        rollback(GAME_DIR)
        return
    if args.activate:  # an explicit version: convert it from the cache, no network
        version = _check_version(args.activate)
        if not (CACHE_DIR / version).is_dir():
            raise SystemExit(f"{CACHE_DIR / version} not cached; run without a version first")
    else:
        version = fetch(CACHE_DIR, args.offline, args.force)
    counts = convert(CACHE_DIR / version, version, GAME_DIR)
    register(GAME_DIR, version, counts)
    print(f"data/game/versions/{version}/: {counts}")
    if args.activate is None:
        return
    activate(GAME_DIR, version)
    if args.test and not run_tests():
        rollback(GAME_DIR)
        raise SystemExit("tests failed with the new data; rolled back")


if __name__ == "__main__":
    main()
