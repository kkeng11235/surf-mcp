from pathlib import Path

import pytest

from surf_mcp.spots import load_spots

EXAMPLE = Path(__file__).parent.parent / "config/spots.example.yaml"


def test_example_config_loads():
    spots = load_spots(EXAMPLE)
    assert spots["titahi-bay"].advisories[0].effect == "closed"


@pytest.mark.parametrize(
    ("old", "new"),
    [("Pacific/Auckland", "Pacific/Nowhere"), ("id: paekakariki", "id: lyall-bay")],
)
def test_bad_config_is_rejected(tmp_path, old, new):
    path = tmp_path / "spots.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError):
        load_spots(path)
