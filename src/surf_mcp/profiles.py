"""Rider profile loading and validation."""

from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HeightLimits(_Config):
    min: float = Field(ge=0)
    ideal_max: float
    hard_max: float

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not self.min <= self.ideal_max <= self.hard_max:
            raise ValueError("height_m must satisfy min <= ideal_max <= hard_max")
        return self


class HeightRange(_Config):
    min: float = Field(ge=0)
    max: float


class PeriodLimits(_Config):
    min: float = Field(ge=0)


class WindLimits(_Config):
    any_direction_max: float = Field(ge=0)
    offshore_max: float = Field(ge=0)
    gust_max: float | None = Field(default=None, ge=0)  # any direction


class WorthALook(_Config):
    height_m: HeightRange
    period_s: PeriodLimits
    # Offshore or cross-offshore, and no stronger than wind_kmh.any_direction_max.
    wind: Literal["offshore_light"]


class WeatherLimits(_Config):
    rain_probability_max: float | None = Field(default=None, ge=0, le=100)
    # Not enforced yet: there is no warnings source. Verdicts say so.
    no_warnings: bool = False


class Profile(_Config):
    description: str = ""
    height_m: HeightLimits
    period_s: PeriodLimits
    wind_kmh: WindLimits
    worth_a_look: WorthALook | None = None
    weather: WeatherLimits = WeatherLimits()


class _ProfilesFile(_Config):
    profiles: dict[str, Profile]


def load_profiles(path: Path) -> dict[str, Profile]:
    """Load profiles keyed by id."""
    return _ProfilesFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))).profiles
