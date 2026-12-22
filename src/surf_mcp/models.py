"""Response models. Units: metres, seconds, km/h, degrees true (direction it comes from)."""

from datetime import datetime

from pydantic import BaseModel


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
    wind_wave_height_m: float | None
    combined_height_m: float | None
    wind_speed_kmh: float | None
    wind_gust_kmh: float | None
    wind_direction_deg: float | None
    precip_probability_pct: float | None
    weather_code: int | None


class Forecast(BaseModel):
    spot: str
    generated_at: datetime
    model_run: ModelRuns
    source: str
    rows: list[ForecastRow]
