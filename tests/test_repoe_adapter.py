"""repoe-fork dump -> data/game shapes, on a few real records (0.5.5.10)."""

import json
import shutil
from pathlib import Path

import pytest

from scripts import fetch_repoe_data as fetch
from src.data import repoe_adapter as adapter

FIXTURES = Path(__file__).parent / "fixtures" / "repoe_mini"


def load(name):
    return json.loads((FIXTURES / f"{name}.min.json").read_text(encoding="utf-8"))


def test_convert_mods_keeps_old_fields_and_crafting_fields():
    mods = {m["mod_id"]: m for m in adapter.convert_mods(load("mods"))}
    mod = mods["Strength1"]
    assert mod["display_name"] == "of the Brute"
    assert (mod["domain"], mod["domain_name"]) == (1, "item")
    assert (mod["generation_type"], mod["generation_type_name"]) == (2, "SUFFIX")
    assert mod["stats"] == [
        {
            "stat_id": "additional_strength",
            "min_value": 5,
            "max_value": 8,
            "is_empty": False,
        }
    ]
    assert mod["groups"] == ["Strength"]
    assert mod["implicit_tags"] == ["attribute"]
    assert mod["adds_tags"] == []
    assert mod["spawn_weights"] == load("mods")["Strength1"]["spawn_weights"]
    (granting,) = adapter.convert_mods({"X": {"grants_skill_gems": ["Metadata/Items/Gem/G"]}})
    assert granting["grants_skill_gems"] == ["Metadata/Items/Gem/G"]


def test_dump_unique_keeps_our_implicit_name():
    (mod,) = adapter.convert_mods({"X": {"generation_type": "unique"}})
    assert (mod["generation_type"], mod["generation_type_name"]) == (3, "IMPLICIT")


def test_unknown_domain_keeps_the_name():
    (mod,) = adapter.convert_mods({"X": {"domain": "new_thing", "stats": []}})
    assert (mod["domain"], mod["domain_name"]) == (None, "new_thing")


def test_spawn_tags_drop_zero_weights():
    mods = {
        "A": {"spawn_weights": [{"tag": "bow", "weight": 1}, {"tag": "d", "weight": 0}]},
        "B": {"spawn_weights": [{"tag": "default", "weight": 0}]},
    }
    assert adapter.spawn_tags_from_mods(mods) == {"A": ["bow"]}


def test_convert_base_items():
    items = adapter.convert_base_items(load("base_items"), load("item_classes"))
    item = items["Metadata/Items/Currency/CurrencyWeaponQuality"]
    assert item["name"] == "Blacksmith's Whetstone"
    assert item["item_class_name"] == "Stackable Currency"
    assert "currency" in item["tags"]
    assert not adapter.convert_base_items({"X": {"name": "[DNT] hidden"}}, {})


def test_convert_support_gems():
    gems = adapter.convert_support_gems(load("skills"), load("skill_gems"))
    assert list(gems) == ["SupportAbidingHexPlayer"]
    gem = gems["SupportAbidingHexPlayer"]
    assert gem["name"] == "Abiding Hex Support"
    assert gem["allowed_types"] == ["AppliesCurse"]
    key = "support_consume_power_charge_to_gain_curse_duration_+%_final"
    assert gem["effects"] == {key: 80}


def test_convert_skill_gems():
    gems = adapter.convert_skill_gems(load("skill_gems"), load("skills"))
    gem = next(g for g in gems if g["name"] == "Alchemist's Boon")
    assert (gem["gem_kind"], gem["gem_type"]) == ("active", "Buff")
    assert gem["requirements"] == {"str": 0, "dex": 100, "int": 0}
    effect = gem["granted_effect"]
    assert effect["effect_id"] == "AlchemistsBoonPlayer"
    assert effect["cast_time"] == 1.0
    assert effect["spirit_reservation"] == 30
    assert "Aura" in effect["skill_types"]


def test_spawn_weight_first_listed_tag_decides():
    weights = [{"tag": "gloves", "weight": 0}, {"tag": "str_armour", "weight": 1}]
    assert adapter.spawn_weight(weights, {"gloves", "str_armour"}) == 0
    assert adapter.spawn_weight(weights, {"boots", "str_armour"}) == 1
    assert adapter.spawn_weight(weights, {"ring"}) == 0
    # the flat file is a one-tag index and lists str_armour anyway
    assert adapter.spawn_tags_from_mods({"M": {"spawn_weights": weights}}) == {"M": ["str_armour"]}


def test_support_without_gem_item_is_named_from_its_id():
    assert adapter.name_from_effect_id("SupportTempestuousTempoPlayer") == "Tempestuous Tempo"
    assert adapter.name_from_effect_id("SupportEmpoweredSparksPlayerTwo") == "Empowered Sparks Two"


def test_stat_ids():
    ids = adapter.stat_ids(load("mods"), load("stats_by_file"))
    assert "additional_strength" in ids
    assert ids == sorted(set(ids))


def test_offline_run_writes_version_beside_active_data(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    shutil.copytree(FIXTURES, cache / "0.5.5.10")
    game = tmp_path / "game"
    game.mkdir()
    original = '{"patch_version": "0.5", "datasets": {"passive_tree": {}}}'
    (game / "version.json").write_text(original, encoding="utf-8")
    monkeypatch.setattr(fetch, "CACHE_DIR", cache)
    monkeypatch.setattr(fetch, "GAME_DIR", game)
    monkeypatch.setattr(fetch, "_get", lambda name: pytest.fail("network used"))

    fetch.main(["--offline"])
    first = (game / "version.json").read_text(encoding="utf-8")
    fetch.main(["--offline"])

    assert (game / "version.json").read_text(encoding="utf-8") == first == original
    index = json.loads((game / "versions/index.json").read_text(encoding="utf-8"))
    assert index["available_versions"]["0.5.5.10"]["record_counts"]["mods"] == 2
    assert (game / "versions/0.5.5.10/mods/mods.json").exists()
    assert not (game / "mods").exists()

    # --activate puts it on the canonical paths; --rollback restores byte for byte.
    (game / "mods").mkdir()
    (game / "mods/mods.json").write_text("old mods", encoding="utf-8")
    fetch.main(["--activate", "0.5.5.10"])
    fetch.main(
        ["--activate", "0.5.5.10"]
    )  # again (re-published dump): undo still reaches the start
    active = json.loads((game / "version.json").read_text(encoding="utf-8"))
    assert active["patch_version"] == "0.5.5.10"
    assert active["datasets"]["mods"]["record_count"] == 2
    assert active["datasets"]["mods"]["patch_version"] == "0.5.5.10"
    assert active["datasets"]["passive_tree"]["patch_version"] == "0.5"  # not in the dump
    assert "repoe-fork" in active["data_policy"] and "passive_tree: kept" in active["data_policy"]
    assert json.loads((game / "mods/mods.json").read_text(encoding="utf-8"))["mods"]
    assert (game / "skill_gems/skill_gems.json").exists()

    fetch.main(["--rollback"])
    assert (game / "version.json").read_text(encoding="utf-8") == first
    assert (game / "mods/mods.json").read_text(encoding="utf-8") == "old mods"
    assert not (game / "skill_gems").exists() or not any((game / "skill_gems").iterdir())
    with pytest.raises(SystemExit):
        fetch.main(["--rollback"])  # one step of undo only


def test_version_string_cannot_escape_the_cache():
    with pytest.raises(SystemExit):
        fetch._check_version("../../evil")


def test_interrupted_activate_rolls_back(tmp_path, monkeypatch):
    game = tmp_path / "game"
    for rel, text in (("versions/1.0/mods/a.json", "new a"), ("versions/1.0/mods/b.json", "new b")):
        (game / rel).parent.mkdir(parents=True, exist_ok=True)
        (game / rel).write_text(text, encoding="utf-8")
    (game / "mods").mkdir()
    (game / "mods/a.json").write_text("old a", encoding="utf-8")
    (game / "version.json").write_text("{}", encoding="utf-8")
    copy2 = shutil.copy2

    def failing_copy(src, dst):
        if Path(dst) == game / "mods/b.json":
            raise OSError("disk full")
        return copy2(src, dst)

    monkeypatch.setattr(fetch.shutil, "copy2", failing_copy)
    with pytest.raises(OSError):
        fetch.activate(game, "1.0")

    assert (game / "mods/a.json").read_text(encoding="utf-8") == "old a"
    assert not (game / "mods/b.json").exists()
    assert not (game / "versions/_previous").exists()


def test_failed_download_leaves_no_part_file(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "_get", lambda name: b"1.0" if name == "version.txt" else b"{}")

    def locked(self, target):
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "replace", locked)
    with pytest.raises(PermissionError):
        fetch.fetch(tmp_path, offline=False, force=False)
    assert not list(tmp_path.rglob("*.part"))


def test_failed_second_activate_keeps_the_first_version_active(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    shutil.copytree(FIXTURES, cache / "1.0")
    shutil.copytree(FIXTURES, cache / "2.0")
    game = tmp_path / "game"
    (game / "mods").mkdir(parents=True)
    (game / "mods/mods.json").write_text("original", encoding="utf-8")
    (game / "version.json").write_text('{"patch_version": "0.5"}', encoding="utf-8")
    monkeypatch.setattr(fetch, "CACHE_DIR", cache)
    monkeypatch.setattr(fetch, "GAME_DIR", game)

    def active():
        return {
            p.relative_to(game).as_posix(): p.read_bytes()
            for p in game.rglob("*")
            if p.is_file() and "versions" not in p.parts
        }

    fetch.main(["--activate", "1.0"])
    first = active()
    copy2 = shutil.copy2

    def failing_copy(src, dst):
        if Path(src) == game / "versions/2.0/skill_gems/skill_gems.json":
            raise OSError("disk full")
        return copy2(src, dst)

    monkeypatch.setattr(fetch.shutil, "copy2", failing_copy)
    with pytest.raises(OSError):
        fetch.main(["--activate", "2.0"])

    assert active() == first
    fetch.main(["--rollback"])  # still reaches the state before the first --activate
    assert (game / "mods/mods.json").read_text(encoding="utf-8") == "original"
