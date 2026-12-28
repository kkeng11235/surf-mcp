"""Which model run a forecast came from. Shared by the wave, weather and tide code."""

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
