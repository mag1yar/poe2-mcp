"""PlayerStat extraction and PoB2 export round-trip.

The XML below is hand-written after the PoB2 save format (numbers live in
<Build><PlayerStat stat= value=/>); it is not a file saved by PoB itself.
"""

import json
import xml.etree.ElementTree as ET

from src.pob.exporter import PoBExporter
from src.pob.importer import PoBImporter

SAVED = "values as saved by PoB, not recalculated"

POB2_XML = """<PathOfBuilding2>
  <Build level="90" targetVersion="0_1" className="Witch" ascendClassName="Lich" mainSocketGroup="1">
    <PlayerStat stat="TotalDPS" value="123456.78"/>
    <PlayerStat stat="Life" value="2150"/>
    <PlayerStat stat="FireResist" value="-12"/>
    <MinionStat stat="Life" value="999"/>
  </Build>
</PathOfBuilding2>"""


def _stats(body: str) -> dict:
    xml = f'<PathOfBuilding2><Build level="1">{body}</Build></PathOfBuilding2>'
    return PoBImporter().import_xml_sync(xml)["stats"]


def test_player_stats_extracted():
    stats = PoBImporter().import_xml_sync(POB2_XML)["stats"]
    assert stats["note"] == SAVED
    assert stats["values"] == {"TotalDPS": 123456.78, "Life": 2150.0, "FireResist": -12.0}


def test_no_player_stats():
    assert _stats("") == {"note": "no numbers in this build", "values": {}}


def test_broken_values_are_reported_not_fatal():
    stats = _stats(
        '<PlayerStat stat="Life" value="100"/>'
        '<PlayerStat stat="Mana" value="oops"/>'
        '<PlayerStat stat="Spirit"/>'
        '<PlayerStat stat="TotalEHP" value="inf"/>'
    )
    assert stats["values"] == {"Life": 100.0}
    assert stats["unreadable"] == ["Mana", "Spirit", "TotalEHP"]
    json.dumps(stats, allow_nan=False)  # import_pob serialises this


def test_only_broken_values_means_no_numbers():
    stats = _stats('<PlayerStat stat="Life" value=""/>')
    assert stats["note"] == "no numbers in this build"
    assert stats["unreadable"] == ["Life"]


async def test_export_roundtrip():
    code = await PoBExporter().export_build(
        {
            "name": "Round Trip",
            "level": 42,
            "class": "Witch",
            "ascendancy": "Lich",
            "passives": {"hashes": [1, 2, 3]},
            "equipment": [
                {"inventoryId": "Helm", "frameType": 2, "name": "Doom", "typeLine": "Cap"}
            ],
            "skills": [{"slot": "Helmet", "gems": [{"name": "Spark", "level": 7}]}],
        }
    )
    importer = PoBImporter()
    assert ET.fromstring(importer._decode_pob_code(code)).tag == "PathOfBuilding2"
    build = importer.import_build_sync(code)
    assert (build["name"], build["level"], build["class"], build["ascendancy"]) == (
        "Round Trip",
        42,
        "Witch",
        "Lich",
    )
    assert build["tree"]["allocated_nodes"] == [1, 2, 3]
    assert build["items"][0]["slot"] == "Helmet"
    assert build["items"][0]["name"] == "Doom"
    assert build["skills"][0]["gems"][0]["name"] == "Spark"
    assert build["skills"][0]["gems"][0]["level"] == 7
    assert build["stats"]["values"] == {}


async def test_import_output_can_be_exported_again():
    """export_pob is fed import_pob output too: nothing may be silently lost."""
    importer = PoBImporter()
    first = importer.import_xml_sync(
        """<PathOfBuilding2>
          <Build level="10" className="Monk"/>
          <Tree><Spec nodes="5,6"/></Tree>
          <Skills><SkillSet><Skill enabled="false">
            <Gem nameSpec="Ice Strike" skillId="IceStrike" enabled="false"/>
          </Skill></SkillSet></Skills>
          <Items>
            <Item id="3">Rarity: RARE
Storm Grip
Leather Gloves</Item>
            <ItemSet id="1"><Slot name="Gloves" itemId="3"/></ItemSet>
          </Items>
          <Config>
            <Input name="enemyIsBoss" string="None"/>
            <Input name="usePowerCharges" boolean="true"/>
            <Input name="enemyLevel" number="82"/>
          </Config>
        </PathOfBuilding2>"""
    )
    code = await PoBExporter().export_build(first)
    second = importer.import_build_sync(code)
    for key in ("skills", "config", "tree", "class", "level"):
        assert second[key] == first[key]
    assert [(i["slot"], i["raw_text"]) for i in second["items"]] == [
        (i["slot"], i["raw_text"]) for i in first["items"]
    ]
    root = ET.fromstring(importer._decode_pob_code(code))
    inputs = {i.get("name"): i.attrib for i in root.find("Config")}
    assert len(root.find("Config")) == 3
    assert inputs["usePowerCharges"]["boolean"] == "true"
    assert inputs["enemyLevel"]["number"] == "82"
