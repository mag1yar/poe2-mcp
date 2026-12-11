"""Import/export against XML saved by PoB2 0.25 itself (build:SaveDB).

The fixture is the one from the headless-runner branch. The live test needs
that runner (src/pob/headless.py) and POB2_PATH; it is skipped without them.
"""

import importlib.util
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from src.pob.exporter import PoBExporter
from src.pob.importer import PoBImporter

FIXTURE = (Path(__file__).parent / "fixtures" / "pob2_headless_build.xml").read_text("utf-8")

_LIVE = bool(os.environ.get("POB2_PATH")) and importlib.util.find_spec("src.pob.headless")


def _rich_xml() -> str:
    """The fixture plus what the plain build lacks: second main group, custom mod,
    attribute-node override, a rolled range."""
    root = ET.fromstring(FIXTURE)
    root.find("Build").set("mainSocketGroup", "2")
    skills = root.find("Skills/SkillSet")
    spark = ET.SubElement(skills, "Skill", enabled="true", mainActiveSkill="1")
    ET.SubElement(
        spark,
        "Gem",
        nameSpec="Spark",
        skillId="SparkPlayer",
        level="12",
        quality="0",
        enabled="true",
    )
    root.find("Config/ConfigSet/CustomModifierBlock").text = "+200 to maximum Life"
    item = root.find("Items/Item")
    item.text = item.text.rstrip() + "\n+(10-200) to maximum Life\n"
    ET.SubElement(item, "ModRange", id="3", range="1")
    return ET.tostring(root, encoding="unicode")


async def _export_xml(xml: str) -> str:
    importer = PoBImporter()
    code = await PoBExporter().export_build(importer.import_xml_sync(xml))
    return importer._decode_pob_code(code)


def test_real_pob_xml_imports():
    build = PoBImporter().import_xml_sync(FIXTURE)
    assert len(build["stats"]["values"]) == 113
    assert build["stats"]["values"]["Life"] == 1289
    assert build["ascendancy"] is None
    assert build["target_version"] == "0_1"
    assert build["tree"]["tree_version"] == "1_0"
    assert build["config"] == {}


async def test_export_keeps_what_pob_needs():
    root = ET.fromstring(await _export_xml(_rich_xml()))
    assert root.find("Build").get("targetVersion") == "0_1"
    assert root.find("Build").get("mainSocketGroup") == "2"
    assert root.find("Build").get("ascendClassName") is None
    assert root.find("Spec") is None  # PoB reads Tree/Spec only
    spec = root.find("Tree/Spec")
    assert spec.get("treeVersion") == "1_0"
    assert spec.find("Overrides/AttributeOverride") is not None
    assert root.find("Config/CustomModifierBlock").text == "+200 to maximum Life"
    assert root.find("Items/Item/ModRange[@range='1']") is not None


def test_config_set_is_read():
    xml = """<PathOfBuilding2><Config activeConfigSet="2">
      <ConfigSet id="1"><Input name="enemyLevel" number="1"/></ConfigSet>
      <ConfigSet id="2"><Input name="enemyLevel" number="82"/>
        <Placeholder name="enemyArmour" number="5"/></ConfigSet>
    </Config></PathOfBuilding2>"""
    assert PoBImporter().import_xml_sync(xml)["config"] == {"enemyLevel": 82}


async def test_export_from_scratch_names_current_versions():
    code = await PoBExporter().export_build({"class": "Witch", "passives": {"hashes": [1]}})
    root = ET.fromstring(PoBImporter()._decode_pob_code(code))
    assert root.find("Build").get("targetVersion") == "0_1"
    assert root.find("Tree/Spec").get("treeVersion") == "1_0"


@pytest.mark.skipif(not _LIVE, reason="needs src.pob.headless and POB2_PATH")
@pytest.mark.parametrize("xml", [FIXTURE, _rich_xml()], ids=["plain", "rich"])
async def test_exported_build_loads_in_pob_with_same_numbers(xml):
    from src.pob.headless import PobHeadless

    names = ["CombinedDPS", "Life", "TotalEHP", "FireResist", "ColdResist", "LightningResist"]
    exported = await _export_xml(xml)
    with PobHeadless() as pob:
        pob.load_xml(xml)
        before = pob.call("get_stats", {"stats": names})
        pob.load_xml(exported)
        after = pob.call("get_stats", {"stats": names})
    print(f"\nbefore {before}\nafter  {after}")
    assert after == pytest.approx(before, rel=0.01)
