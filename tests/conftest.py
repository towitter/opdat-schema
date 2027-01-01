import json
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
WFS_URL = "https://gdi.berlin.de/services/wfs/ua_stratlaerm_2022"
LAYER = "ua_stratlaerm_2022:aa_fp_gesamt2022"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str) -> Any:
    return json.loads(fixture_text(name))


@pytest.fixture
def wfs_fixtures() -> dict[str, str]:
    return {
        "capabilities": fixture_text("geoserver_wfs_capabilities.xml"),
        "describe": fixture_text("geoserver_wfs_describe.xsd"),
        "features": fixture_text("geoserver_wfs_features.json"),
    }
