"""Response models. Units: metres, seconds, km/h, degrees true (direction it comes from)."""

from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

Window = Literal["dawn", "am", "pm", "any"]


class WindClass(StrEnum):
    GLASSY = "glassy"
    OFFSHORE = "offshore"
    CROSS_OFFSHORE = "cross_offshore"
    CROSS = "cross"
    CROSS_ONSHORE = "cross_onshore"
    ONSHORE = "onshore"


class Verdict(StrEnum):
    GOOD = "good"
    OK = "ok"
    MARGINAL = "marginal"
    SKIP = "skip"
    TOO_BIG = "too_big"
    BLOWN_OUT = "blown_out"
    CLOSED = "closed"
    NO_DATA = "no_data"


class GridCell(BaseModel):
    lat: float
    lon: float


class ModelRun(BaseModel):
    model: str
    initialised_at: datetime
    available_at: datetime
    fetched_at: datetime
    # True just after a run is published, when some upstream servers may still
    # be serving the previous run.
    settling: bool
    grid_cell: GridCell


class ModelRuns(BaseModel):
    marine: ModelRun
    weather: ModelRun


class ForecastRow(BaseModel):
    time: datetime
    swell_height_m: float | None
    swell_period_s: float | None
    swell_direction_deg: float | None
    surf_height_m: float | None  # swell height with the spot's corrections applied
    wind_wave_height_m: float | None
    combined_height_m: float | None
    wind_speed_kmh: float | None
    wind_gust_kmh: float | None
    wind_direction_deg: float | None
    wind_class: WindClass | None
    precip_probability_pct: float | None  # highest hourly value until the next row
    weather_code: int | None
    is_daylight: bool | None


class Forecast(BaseModel):
    spot: str
    generated_at: datetime
    model_run: ModelRuns
    source: str
    rows: list[ForecastRow]


class ScoredRow(ForecastRow):
    verdict: Verdict
    reason: str


class ScoredForecast(Forecast):
    profile: str
    rows: list[ScoredRow]


class Range(BaseModel):
    min: float
    max: float


class Session(BaseModel):
    """Consecutive daylight hours at one spot with the same verdict."""

    spot: str
    name: str
    start: datetime
    end: datetime
    verdict: Verdict
    reason: str  # for the first hour
    surf_height_m: Range
    swell_period_s: Range
    wind_classes: list[WindClass]
    wind_speed_max_kmh: float
    wind_gust_max_kmh: float | None
    precip_probability_max_pct: float | None


class SpotOutlook(BaseModel):
    spot: str
    name: str
    status: Literal["ok", "closed", "error"]
    detail: str = ""
    # Daylight hours in the requested window with each verdict.
    verdict_hours: dict[Verdict, int] = {}


class BestSessions(BaseModel):
    spot: list[str]
    generated_at: datetime
    profile: str
    window: Window
    model_run: dict[str, ModelRuns]  # by spot id; only spots with a forecast
    source: str
    total_sessions: int  # rows may be cut to the requested limit
    rows: list[Session]
    spots: list[SpotOutlook]


class SpotAdvisory(BaseModel):
    reason: str
    effect: Literal["closed", "caution"]
    until: date | None


class SpotInfo(BaseModel):
    spot: str
    name: str
    region: str
    timezone: str
    type: str
    facing_deg: float
    hazards: str
    advisories: list[SpotAdvisory]


class SpotList(BaseModel):
    """Configured spots. No forecast is involved, so `spot` and `model_run` are null."""

    spot: None = None
    generated_at: datetime
    model_run: None = None
    source: str = "spot config"
    rows: list[SpotInfo]
