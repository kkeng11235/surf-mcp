# surf-mcp

A self-hosted MCP server that answers "is it worth surfing, and when?" for a configured set of surf spots, straight from open wave and weather model data. It does not scrape surf sites, and it reports the model run time with every forecast.

Status: **early development**. The MCP server works locally over stdio, and can be self-hosted over HTTPS. See [docs/design.md](docs/design.md) for the plan and [CONTRIBUTING.md](CONTRIBUTING.md) to help.

## Why

Scraping surf-forecast sites through an AI fetch tool can return cached copies that are days old. This server gets its data from open wave and weather model APIs, checks for new model runs, and reports the run time, so staleness is always visible.

## What it does

- `surf_forecast(spot, days)`: 3-hourly swell height, period and direction, wind speed, gusts and direction, an offshore/cross/onshore label for that spot, rain chance, tide height, stage and direction, and the model run time.
- `tide_times(spot, days)`: high and low tides in the spot's local time.
- `best_sessions(profile, days, spots?)`: ranks upcoming sessions against a rider profile (e.g. an intermediate longboarder, or beginners learning). A tide that doesn't suit the spot lowers a verdict, but never rules a session out.
- `list_spots()`: the configured spots, with any active advisories (e.g. a shark warning closing a beach).
- `log_observation(...)`, `list_observations()` and `delete_observation(...)`: record what the surf was really like, and compare it with earlier forecasts.

## Data sources

- [Open-Meteo Marine API](https://open-meteo.com/en/docs/marine-weather-api): swell and wave models (MeteoFrance MFWAM and GFS-Wave). Free for non-commercial use, no key needed.
- [Open-Meteo Forecast API](https://open-meteo.com/en/docs): wind, gusts and precipitation.
- Tides: sea level from the Marine API (MeteoFrance SMOC), from which high and low tides are worked out.
- Possibly later: NOAA GFS-Wave (WAVEWATCH III) direct, and nearshore buoys.

**Tides are not for navigation.** They come from a global model with limited accuracy near the coast. Heights are metres above mean sea level, not chart datum, so low tides are often negative and won't match a tide table. If tides can't be fetched, everything else still works and the response says so.

Open-Meteo's free tier is **non-commercial only**. Publishing this in a paid or commercial app needs an Open-Meteo commercial plan or a different source. See `docs/design.md` → "Publishing".

## Configuration

- `config/spots.example.yaml`: spot definitions (coordinates, beach facing, exposure, best tide, correction factor). Copy it to `config/spots.yaml` for your own spots; the real one is gitignored.
- `config/profiles.example.yaml`: rider profiles and their limits.

## Try it

Needs [uv](https://docs.astral.sh/uv/).

```
uv run surf-forecast paekakariki --config config/spots.example.yaml
uv run pytest
```

Add `--profile beginners --profiles-config config/profiles.example.yaml` for a verdict on each row. `--json` prints the full response, and `--marine-model ncep_gfswave025` switches wave model. Without `--config`, spots are read from `$SURF_MCP_SPOTS` or `config/spots.yaml`; profiles use `$SURF_MCP_PROFILES` or `config/profiles.yaml`.

## Use it in Claude Code

Copy the two example configs to `config/spots.yaml` and `config/profiles.yaml`, edit them, then run this from the repo folder:

```
claude mcp add surf -- uv run --directory "/full/path/to/surf-mcp" python -m surf_mcp
```

## Deploy

Run it in Docker behind HTTPS and add it to Claude as a custom connector: see [docs/deploy.md](docs/deploy.md). An optional forecast log saves each prediction, to compare with real sessions.

## Licence

The code is under the [MIT licence](LICENSE). Forecast data has its own terms: see [Data sources](#data-sources).
