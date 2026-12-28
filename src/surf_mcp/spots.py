"""Spot config loading and validation."""

from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from surf_mcp.tides import TideStage

ALL_STAGES = tuple(TideStage)

Degrees = Annotated[float, Field(ge=0, le=360)]


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Point(_Config):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class Advisory(_Config):
    reason: str
    from_: date = Field(alias="from")
    until: date | None = None
    effect: Literal["closed", "caution"]


class Spot(_Config):
    id: str
    name: str
    region: str
    timezone: str
    location: Point
    model_point: Point
    facing_deg: Degrees
    swell_window: tuple[Degrees, Degrees]
    size_factor: float = Field(default=1.0, gt=0)
    out_of_window_factor: float = Field(default=0.3, ge=0, le=1)
    type: Literal["beach", "reef", "point"]
    hazards: str = ""
    # Tide stages that suit the break. All of them means the tide doesn't matter.
    best_tide: list[TideStage] = Field(default=list(ALL_STAGES), min_length=1)
    best_tide_source: str = ""
    advisories: list[Advisory] = []

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (KeyError, ValueError, OSError) as exc:
            raise ValueError(f"unknown IANA timezone: {value!r}") from exc
        return value


class _SpotsFile(_Config):
    spots: list[Spot]


def load_spots(path: Path) -> dict[str, Spot]:
    """Load spots keyed by id, rejecting duplicates."""
    spots = _SpotsFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))).spots
    by_id = {spot.id: spot for spot in spots}
    if len(by_id) != len(spots):
        raise ValueError(f"duplicate spot ids in {path}")
    return by_id
