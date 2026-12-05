"""Clipboard item-text parser (task 3.5.3) against the corpus in fixtures/item_text."""

import time
from pathlib import Path

import pytest

from src.parsers import item_text_parser
from src.parsers.item_text_parser import (
    _match_by_affix,
    _pick_local,
    _skeleton,
    parse_item_text,
)

CORPUS = Path(__file__).parent / "fixtures" / "item_text"


def load(name):
    return parse_item_text((CORPUS / f"{name}.txt").read_text(encoding="utf-8"))


def by_type(item, kind):
    return [m for m in item["mods"] if m["type"] == kind]


@pytest.mark.parametrize("path", sorted(CORPUS.glob("*.txt")), ids=lambda p: p.stem)
def test_corpus_parses_with_nothing_unparsed(path):
    item = parse_item_text(path.read_text(encoding="utf-8"))
    assert item["unparsed"] == []
    # an unidentified rare has a base but no name yet
    assert item["rarity"] and (item["name"] or item["base_type"])


def test_normal_item_header_and_properties():
    item = load("normal_helmet")
    assert item["item_class"] == "Helmets"
    assert item["base_type"] == "Divine Crown"
    assert item["quality"] == 9
    assert item["properties"]["Armour"] == "174"
    assert item["requirements"] == {"level": 75, "str": 67, "int": 67}
    assert item["item_level"] == 81
    assert item["mods"] == []


def test_magic_advanced_affixes_tiers_and_match():
    item = load("magic_mace_advanced")
    assert item["base_type"] == "Temple Maul"
    prefix, suffix = item["mods"]
    assert (prefix["type"], prefix["name"], prefix["tier"]) == ("prefix", "Crackling", 7)
    assert (suffix["type"], suffix["name"], suffix["tier"]) == ("suffix", "of the Brute", 8)
    assert suffix["values"] == [8] and suffix["ranges"] == [[5, 8]]
    assert suffix["match"]["mod_id"] == "Strength1"
    assert suffix["match"]["stat_ids"] == ["additional_strength"]


def test_all_mod_types_and_flags():
    item = load("rare_crossbow_all_mod_types_advanced")
    assert (item["name"], item["base_type"]) == ("Storm Core", "Gemini Crossbow")
    assert item["sockets"] == ["S", "S"]
    assert [m["text"] for m in by_type(item, "rune")] == [
        "18% increased Physical Damage",
        "Gain 30 Mana per enemy killed",
    ]
    assert len(by_type(item, "enchant")) == 1
    assert len(by_type(item, "implicit")) == 1
    assert len(by_type(item, "prefix")) == 3 and len(by_type(item, "suffix")) == 3
    assert item["grants_skills"] == ["Level 18 Cackling Companions"]
    assert item["flags"]["corrupted"]
    assert item["flags"]["fractured"]
    assert item["flags"]["desecrated"]
    assert not item["flags"]["unidentified"]
    assert not item["flags"]["mirrored"]


def test_simple_copy_marks_runes_and_desecrated_without_guessing_affix():
    item = load("rare_boots_runes_desecrated")
    assert [m["type"] for m in item["mods"]] == ["rune"] + ["explicit"] * 7
    assert [m["desecrated"] for m in item["mods"]].count(True) == 2
    life = item["mods"][2]
    assert life["text"] == "+83 to maximum Life"
    assert life["match"] == {"mod_id": None, "stat_ids": ["base_maximum_life"]}


def test_unique_flavour_note_and_unscalable():
    item = load("unique_boots_corrupted_enchant")
    assert item["note"] == "~b/o 980 divine"
    assert item["flavour_text"][-1] == "Atziri, Queen of the Vaal"
    assert len(by_type(item, "enchant")) == 2
    assert item["mods"][-1]["unscalable"]
    assert item["flags"]["corrupted"]


def test_unidentified():
    item = load("magic_ring_unidentified_advanced")
    assert item["flags"]["unidentified"]
    assert item["unidentified_tier"] == 4
    assert item["base_type"] == "Sapphire Ring"


def test_gem_and_currency():
    gem = load("gem_meta_corrupted")
    assert gem["rarity"] == "Gem" and gem["item_class"] is None
    assert gem["properties"]["Level"] == "20"
    assert gem["quality"] == 20
    assert gem["flags"]["corrupted"]
    alloy = load("currency_alloy")
    assert alloy["stack_size"] == {"current": 6, "max": 10}
    assert alloy["mods"] == []


def test_mirrored_unknown_line_and_junk():
    # Synthetic: no open sample of a mirrored item was found.
    text = (CORPUS / "rare_bow_advanced.txt").read_text(encoding="utf-8")
    item = parse_item_text(text.replace("\n", "\r\n") + "--------\r\nMirrored\r\n")
    assert item["flags"]["mirrored"]
    odd = parse_item_text(text + "--------\nSomething the game added in 1.0\n")
    assert odd["unparsed"] == ["Something the game added in 1.0"]
    with pytest.raises(ValueError):
        parse_item_text("hello world")


@pytest.mark.asyncio
async def test_mcp_tool_listed_and_answers():
    import json

    from mcp.types import CallToolRequest, CallToolRequestParams, ListToolsRequest

    from src.mcp_server import PoE2BuildOptimizerMCP

    server = PoE2BuildOptimizerMCP().server
    listed = await server.request_handlers[ListToolsRequest](ListToolsRequest(method="tools/list"))
    assert "parse_item_text" in [t.name for t in listed.root.tools]
    sample = (CORPUS / "rare_bow_advanced.txt").read_text(encoding="utf-8")
    result = await server.request_handlers[CallToolRequest](
        CallToolRequest(
            method="tools/call",
            params=CallToolRequestParams(name="parse_item_text", arguments={"text": sample}),
        )
    )
    assert json.loads(result.root.content[0].text)["name"] == "Oblivion Strike"


def test_unusable_item_warning_splits_the_header():
    item = load("normal_quiver_unusable")
    assert item["flags"]["unusable"]
    assert item["name"] == "Fire Quiver"
    assert [m["type"] for m in item["mods"]] == ["implicit"]


def test_unique_without_mods_keeps_flavour_out_of_mods():
    item = load("unique_boots_no_mods")
    assert item["mods"] == []
    assert item["flavour_text"] == ["Some search forever for their path."]


@pytest.mark.parametrize("bracket", ["[", "{"])
def test_skeleton_is_linear_on_unclosed_brackets(bracket):
    start = time.perf_counter()
    _skeleton(bracket * 80_000)
    assert time.perf_counter() - start < 1
    assert _skeleton("[Totem|Totems] {0}% [Armour]") == "totems #% armour"


def test_oversized_text_is_rejected():
    with pytest.raises(ValueError, match="too long"):
        parse_item_text("Rarity: Rare\nx\n--------\n" + "[" * 80_000)


def test_simple_copy_reminder_belongs_to_previous_mod():
    text = "Rarity: Rare\nA\nRuby Ring\n--------\nItem Level: 5\n--------\n"
    item = parse_item_text(text + "+5 to Strength\n(reminder only)\n")
    assert [m["reminder"] for m in item["mods"]] == [["(reminder only)"]]


def test_stray_line_in_grants_skill_block_is_unparsed():
    item = parse_item_text("Rarity: Rare\nA\nB\n--------\nGrants Skill: X\nNew line\n")
    assert item["grants_skills"] == ["X"]
    assert item["unparsed"] == ["New line"]


def _matched(item):
    return [m for m in item["mods"] if m["match"]]


def test_russian_client_parses_like_english():
    ru, en = load("ctrlc-ru-crossbow-rare"), load("ctrlc-en-crossbow-rare")
    assert ru["language"] == "ru" and en["language"] == "en"
    for key in ("rarity", "item_level", "requirements", "quality", "sockets", "flags"):
        assert ru[key] == en[key], key
    assert set(ru["properties"]) == set(en["properties"])
    assert [(m["type"], m["tier"], m["ranges"]) for m in ru["mods"]] == [
        (m["type"], m["tier"], m["ranges"]) for m in en["mods"]
    ]
    assert all(m["name"] for m in by_type(ru, "prefix") + by_type(ru, "suffix"))
    fractured = by_type(ru, "prefix")[0]
    assert fractured["name"] == "Неистовствующий" and fractured["fractured"]
    assert fractured["text_en"] == "#% increased Elemental Damage with Attacks"


def test_russian_mods_match_the_same_stat_ids_as_english():
    ru, en = load("ctrlc-ru-crossbow-rare"), load("ctrlc-en-crossbow-rare")
    pairs = [(r, e) for r, e in zip(ru["mods"], en["mods"]) if e["match"]]
    assert len(pairs) == 9
    for ru_mod, en_mod in pairs:
        assert ru_mod["match"] == en_mod["match"], en_mod["text"]
    # "Adds 2 to 60 Lightning Damage (rune)": local, because the item is a weapon
    assert ru["mods"][0]["match"] == en["mods"][0]["match"]
    assert ru["mods"][0]["match"]["stat_ids"][0] == "local_minimum_added_lightning_damage"


def test_russian_unidentified_helmet():
    item = load("ctrlc-ru-helmet-rare")
    assert item["flags"]["unidentified"] and item["unidentified_tier"] == 5
    assert item["requirements"] == {"dex": 59, "int": 59} and item["item_level"] == 80
    assert (item["name"], item["base_type"]) == (None, "Парящая маска")


def _ru(rarity, *blocks):
    # Synthetic, in the format of the live ru copies: no ru currency/unique/magic
    # sample yet (Валюта/Камень are not confirmed by a live copy).
    head = f"Класс предмета: Тест\nРедкость: {rarity}\nПредмет\n"
    return parse_item_text("\n--------\n".join([head, *blocks]))


def test_russian_rarities_take_the_english_branches():
    currency = _ru("Валюта", "Удаляет случайное свойство\nи добавляет новое")
    assert currency["rarity"] == "Currency" and currency["mods"] == []
    assert currency["description"] == ["Удаляет случайное свойство", "и добавляет новое"]
    unique = _ru("Уникальный", "Уровень предмета: 39", "Кто-то вечно ищет свой путь.")
    assert unique["rarity"] == "Unique" and unique["mods"] == []
    assert unique["flavour_text"] == ["Кто-то вечно ищет свой путь."]
    magic = _ru("Волшебный", "Уровень предмета: 66", "18% повышение скорости атаки")
    assert magic["rarity"] == "Magic" and [m["type"] for m in magic["mods"]] == ["explicit"]
    assert magic["mods"][0]["text_en"] == "#% increased Attack Speed"
    assert currency["warnings"] == unique["warnings"] == magic["warnings"] == []


def test_unknown_russian_rarity_warns():
    item = _ru("Реликвия", "Уровень предмета: 1")
    assert item["rarity"] == "Реликвия" and item["warnings"]


@pytest.mark.parametrize("rarity", ["Rare", "Unique"])
def test_unidentified_single_header_line_is_the_base(rarity):
    # English twin of ctrlc-ru-helmet-rare (no live English copy of one yet)
    item = parse_item_text(
        f"Item Class: Helmets\nRarity: {rarity}\nSoaring Mask\n--------\n"
        "Item Level: 80\n--------\nUnidentified (Tier 5)"
    )
    assert (item["name"], item["base_type"]) == (None, "Soaring Mask")


def test_unidentified_magic_keeps_its_name():
    item = load("magic_ring_unidentified_advanced")
    assert (item["name"], item["base_type"]) == ("Sapphire Ring", "Sapphire Ring")


def _match_of(sample, text):
    (mod,) = [m for m in load(sample)["mods"] if m["text"] == text]
    return mod["match"]


def _added(prefix):
    return [f"{prefix}_{end}_added_lightning_damage" for end in ("minimum", "maximum")]


@pytest.mark.parametrize(
    "sample,text,mod_id,stat_ids",
    [
        (
            "ctrlc-en-helmet-unique-alphas-howl",
            "92% increased Evasion Rating",
            None,
            ["local_evasion_rating_+%"],
        ),
        (
            "ctrlc-en-ring-rare",
            "Adds 2 to 41 Lightning damage to Attacks",
            "AddedLightningDamage7",
            _added("attack"),
        ),
        ("ctrlc-en-crossbow-rare", "Adds 2 to 60 Lightning Damage", None, _added("local")),
        (
            "ctrlc-en-crossbow-rare",
            "Loads an additional bolt",
            None,
            ["base_number_of_crossbow_bolts"],
        ),
    ],
)
def test_live_sample_mods_that_used_to_be_unmatched(sample, text, mod_id, stat_ids):
    assert _match_of(sample, text) == {"mod_id": mod_id, "stat_ids": stat_ids}


@pytest.mark.parametrize(
    "sample,text",
    [
        # base_spirit vs base_spirit_from_equipment: nothing on the item tells
        ("ctrlc-en-helmet-unique-alphas-howl", "+100 to Spirit"),
        # no stat id exists for an allocated passive
        ("ctrlc-en-amulet-rare", "Allocates Grace of the Ancestors"),
    ],
)
def test_ambiguous_mods_stay_unmatched(sample, text):
    assert _match_of(sample, text) is None


def test_local_is_not_assumed_without_the_item_property():
    item = parse_item_text(
        "Item Class: Rings\nRarity: Rare\nX\nRuby Ring\n--------\nItem Level: 80\n--------\n"
        "20% increased Evasion Rating"
    )
    assert item["mods"][0]["match"] is None


def test_missing_trade_stats_warns_on_english(monkeypatch):
    monkeypatch.setattr(item_text_parser, "_trade_stats", lambda: [])
    item = load("ctrlc-en-ring-rare")
    assert any("trade_stats_ru.json" in w for w in item["warnings"])


def test_russian_base_warns():
    assert any("Russian" in w for w in load("ctrlc-ru-crossbow-rare")["warnings"])
    assert load("ctrlc-en-crossbow-rare")["warnings"] == []


def test_magic_base_is_flagged_as_guessed():
    assert load("magic_mace_advanced")["base_type_guessed"]
    assert not load("normal_helmet")["base_type_guessed"]
    assert not load("ctrlc-en-ring-rare")["base_type_guessed"]


def test_hybrid_local_needs_both_properties():
    hybrid = {("local_evasion_and_energy_shield_+%",), ("evasion_and_energy_shield_+%",)}
    assert _pick_local(hybrid, {"Energy Shield": "1"}) == hybrid
    both = {"Energy Shield": "1", "Evasion Rating": "1"}
    assert _pick_local(hybrid, both) == {("local_evasion_and_energy_shield_+%",)}
    # property names match exactly: "armour break" is not an Armour stat
    other = {("local_apply_X_armour_break_on_hit",), ("armour_break",)}
    assert _pick_local(other, {"Armour": "1"}) == other


def test_single_affix_hit_must_agree_with_the_wording():
    mod = {"name": "of the Brute", "type": "suffix", "ranges": [[5, 8]]}
    assert _match_by_affix(mod, {("additional_strength",)})["mod_id"] == "Strength1"
    assert _match_by_affix(mod, {("additional_dexterity",)}) is None
