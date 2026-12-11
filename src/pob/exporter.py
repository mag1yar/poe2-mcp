"""Path of Building export functionality"""

import logging
from typing import Any, Dict

from .xml_generator import PoBXMLGenerator

logger = logging.getLogger(__name__)


class PoBExporter:
    """Export builds to Path of Building format"""

    async def export_build(self, character_data: Dict[str, Any]) -> str:
        """
        Export character to PoB format

        Args:
            character_data: Character data (see PoBXMLGenerator.generate), or
                the dictionary returned by PoBImporter

        Returns:
            PoB2 share code
        """
        try:
            data = dict(character_data)
            # import_pob output names these differently
            if "passives" not in data and isinstance(data.get("tree"), dict):
                tree = data["tree"]
                data["passives"] = {
                    "hashes": tree.get("allocated_nodes", []),
                    "tree_version": tree.get("tree_version"),
                    "spec_xml": tree.get("spec_xml"),
                }
            if "equipment" not in data and "items" in data:
                data["equipment"] = data["items"]
            return PoBXMLGenerator().generate_pob_code(data)
        except Exception as e:
            logger.error(f"PoB export failed: {e}")
            raise ValueError(f"Export failed: {str(e)}")
