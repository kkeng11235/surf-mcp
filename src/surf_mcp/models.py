"""Response models. Units: metres, seconds, km/h, degrees true (direction it comes from)."""

from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from surf_mcp.runs import ModelRun
from surf_mcp.tides import TideDirection, TideEvent, TideStage

Window = Literal["dawn", "am", "pm", "any"]
ObservedVerdict = Literal["good", "ok", "marginal", "skip", "too_big", "blown_out"]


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


class ModelRuns(BaseModel):
    marine: ModelRun
    weather: ModelRun
    tide: ModelRun | None = None


class TideInfo(BaseModel):
    """Where tides came from, or why there are none."""

    datum: str | None = None  # what tide heights are measured from
    source: str | None = None
    note: str | None = None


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
    tide_height_m: float | None = None
    tide_stage: TideStage | None = None
    tide_direction: TideDirection | None = None
    # Only used to word the reasons, so it is left out of responses.
    nearest_tide: TideEvent | None = Field(default=None, exclude=True)


class Forecast(BaseModel):
    spot: str
    generated_at: datetime
    model_run: ModelRuns
    source: str
    tide: TideInfo = TideInfo()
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
    reason: str  # for the first hour, then the range over the whole session
    surf_height_m: Range
    swell_period_s: Range
    wind_classes: list[WindClass]
    wind_speed_max_kmh: float
    wind_gust_max_kmh: float | None
    precip_probability_max_pct: float | None
    tide_stages: list[TideStage] = []  # in order; empty if tides were unavailable


class SpotOutlook(BaseModel):
    spot: str
    name: str
    status: Literal["ok", "closed", "error"]
    detail: str = ""
    tide_note: str | None = None  # why tides are missing
    # Daylight hours in the requested window with each verdict.
    verdict_hours: dict[Verdict, int] = {}


class BestSessions(BaseModel):
    spot: list[str]
    generated_at: datetime
    profile: str
    window: Window
    model_run: dict[str, ModelRuns]  # by spot id; only spots with a forecast
    source: str
    tide_source: str | None = None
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
    best_tide: list[TideStage]
    best_tide_source: str
    advisories: list[SpotAdvisory]


class SpotList(BaseModel):
    """Configured spots. No forecast is involved, so `spot` and `model_run` are null."""

    spot: None = None
    generated_at: datetime
    model_run: None = None
    source: str = "spot config"
    rows: list[SpotInfo]


class TideTimes(BaseModel):
    """High and low tides at a spot, in its local time."""

    spot: str
    generated_at: datetime
    model_run: ModelRun
    source: str
    datum: str
    note: str = "Not for navigation"
    rows: list[TideEvent]


class Observation(BaseModel):
    """What someone saw at a spot. `surf_height_m` is the wave face, trough to crest."""

    spot: str
    time: datetime
    surf_height_m: float
    wind_class: WindClass | None
    profile: str | None
    verdict: ObservedVerdict | None
    surfed: bool
    notes: str
    logged_at: datetime
    tide_height_m: float | None = None
    tide_stage: TideStage | None = None
    tide_direction: TideDirection | None = None


class SavedObservation(BaseModel):
    replaced: bool  # an earlier entry for this spot and time was corrected
    observation: Observation
    tide_note: str | None = None  # why the tide is missing


class LoggedForecast(BaseModel):
    """The last forecast logged before an observation, for the same hour."""

    marine_model: str
    marine_run: datetime
    weather_run: datetime
    logged_at: datetime
    swell_height_m: float | None
    swell_period_s: float | None
    swell_direction_deg: float | None
    surf_height_m: float | None
    height_error_m: float | None  # forecast minus observed
    wind_speed_kmh: float | None
    wind_gust_kmh: float | None
    wind_class: WindClass | None
    verdict: Verdict | None  # for the observation's profile


class MatchedObservation(Observation):
    forecasts: list[LoggedForecast]


class ObservationList(BaseModel):
    """Each row has its own spot, and each matched forecast its own model runs."""

    spot: None = None
    generated_at: datetime
    model_run: None = None
    source: str = "observations and forecast log"
    rows: list[MatchedObservation]
