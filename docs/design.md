# surf-mcp design

## Problem

Asking an AI assistant to judge the surf from forecast websites works badly. Fetch tools can serve cached copies that are days old, some pages are blocked, and HTML tables are awkward to parse. Many sites' terms also forbid scraping. The result is stale or missing forecasts and low-confidence calls.

## Goal

A small, self-hosted MCP server that returns fresh, structured surf forecasts and rule-based verdicts for configured spots, with the model run time attached. It should be good enough for one person's daily use first, and clean enough to publish later (open source, a hosted connector, or behind an app).

### Non-goals (for now)

- Nearshore wave transformation (SWAN-style modelling). Use per-spot correction factors instead.
- Live surf cams or user reports.
- A UI. The MCP client is the UI.

## Why it must be hosted outside the Claude sandbox

Claude's cloud sandbox only reaches an allowlist of hosts, and `marine-api.open-meteo.com` is not on it. A remote MCP server added as a **custom connector** is called by Claude's platform, not from the sandbox, so it gets around the allowlist.

## Data sources

| Need | Source | Notes |
|---|---|---|
| Swell height, period, direction; wind-wave; combined wave | Open-Meteo Marine API | Default `meteofrance_wave` (about 8 km, 3-hourly, new run every 12 h); alternative `ncep_gfswave025` (about 25 km, hourly, every 6 h). The ECMWF wave models (`ecmwf_wam`, `ecmwf_wam025`) returned combined height only, no swell, when checked on 2026-12-22. Free, non-commercial. |
| Wind speed, gusts, direction; precipitation probability; weather code | Open-Meteo Forecast API | Default `ecmwf_ifs` (hourly, new run every 6 h). GFS and ICON also cover NZ. |
| Model run time | Open-Meteo metadata API: `/data/<model>/static/meta.json` on the same host as the forecast | Must be surfaced in every response. See "Model run time". |
| Tides | Open-Meteo Marine API, `sea_level_height_msl` from `meteofrance_currents` (MeteoFrance SMOC, about 8 km, hourly, new run every 24 h) | High and low tides are worked out from it. See "Tides". |
| Raw WW3 (later, optional) | NOAA NOMADS GFS-Wave GRIB | Fallback / cross-check if Open-Meteo is down. Heavier. |

Open questions:
- Which wave model performs best for Cook Strait and the Kāpiti coast? Compare MeteoFrance MFWAM vs GFS-Wave against real sessions for two weeks. They can differ enough to change a verdict.
- Open-Meteo marine grid cells near the coast may be land-masked. Each spot needs a `model_point` (lat/lon slightly offshore) separate from the beach location. All five example points returned swell data on 2026-12-22, but still need checking on a map.
- The `beginners` profile has `no_warnings: true`, but no weather-warning source has been chosen.

## Model run time

Forecast responses don't include the model run, so it is read from the model's metadata before the data is fetched.

- Only named models are supported. `best_match` doesn't say which model it used, so its run time can't be reported.
- Open-Meteo's servers can take about 10 minutes to all receive a new run. A forecast fetched in that window is marked `settling: true` and not cached, because it may still be the previous run.
- Marine and weather data come from different models, so each has its own run time.
- The run time applies to the named model. Rain probability may come from a related ensemble run, which Open-Meteo doesn't identify.
- Forecasts are cached per model and requested point until a new run or a new local day. Metadata is cached for 5 minutes.

## Spot model

Each spot in `config/spots.yaml`:

- `id`, `name`, `region`, `timezone`
- `location`: beach lat/lon (for display and weather)
- `model_point`: lat/lon in open water used for the marine query
- `facing_deg`: direction the beach faces (wave travel *toward* the beach comes from this direction). Offshore wind = wind *from* `facing_deg + 180`.
- `swell_window`: `[min_deg, max_deg]` of swell directions that reach the break; outside it, height is multiplied by `out_of_window_factor`. The window runs clockwise from min to max, so it may cross north (e.g. `[300, 60]`).
- `out_of_window_factor`: default 0.3, a starting guess to tune from sessions.
- `size_factor`: multiplier from model height to typical breaking height (starts at 1.0, tuned from sessions).
- `best_tide`: tide stages that suit the break (`low`, `mid`, `high`). All three, the default, means tide doesn't matter. `best_tide_source` says where that came from.
- `type`: beach / reef / point; `hazards`: free text (rips, rocks).
- `advisories[]`: optional, with `from`, `until` (nullable), `reason`, `effect: closed|caution`. Closed spots are excluded from recommendations but still listed.

## Wind classification

Angle between wind-from direction and offshore direction (`facing_deg + 180`):
- ≤ 45° → offshore
- > 45° to 80° → cross-offshore
- > 80° to 100° → cross
- > 100° to 135° → cross-onshore
- > 135° → onshore
- speed < 5 km/h → glassy, whatever the direction

## Tides

`tides.py` has no surf logic, so it can be reused elsewhere. Sources implement its `TideProvider` interface.

- High and low tides are found in the hourly sea level, with a parabola through each peak to place it between samples. Turning points less than 3 hours apart are treated as ripples.
- Between them, height follows a cosine curve. The tide is `low` in the bottom third of that range, `mid` in the middle third and `high` in the top third.
- Heights are above mean sea level and include some weather effects. They are not for navigation.
- Each fetch covers at least 13 hours either side of the period, and is cached until the next model run.
- If tides can't be fetched, the tide fields are null, a note says why, and no verdict changes. After a 429, no tide requests are sent until `Retry-After` has passed.
- Checked against Surfline's Ngawi times for 28 and 29 December 2026: the model was 2 to 11 minutes later at Windies. Other spots haven't been checked.

## Scoring

Profiles (`config/profiles.yaml`) define limits; verdict rules are code.

Example profiles:
- `intermediate_longboard`: height 1.0–1.8 m (hard max 2.0), period ≥ 7 s, wind ≤ 15 km/h any direction or offshore/cross-off ≤ 28 km/h. 0.9–1.0 m at ≥ 12 s with light offshore = "worth a look".
- `beginners`: height 0.3–0.6 m ideal, hard max 0.9 m; wind ≤ 15 km/h (offshore up to 20 OK); rain probability ≤ 30%; avoid period < 5 s.

Size rules use **swell** height and period. Surf height is swell height × `size_factor`, and × `out_of_window_factor` when the swell is outside the window. Combined height is reported alongside but not scored.

Each verdict has a one-line reason. The first match wins:

1. `closed`: an active advisory closes the spot.
2. `too_big`: height above `hard_max`.
3. `blown_out`: wind above the limit for its class (`offshore_max` for offshore and cross-offshore, otherwise `any_direction_max`), or gusts above the optional `gust_max`.
4. `marginal`: height or period is below the profile minimum, but the `worth_a_look` rule matches. Its `offshore_light` wind means glassy, offshore or cross-offshore, up to `any_direction_max`.
5. `skip`: height or period is below the profile minimum.
6. `marginal`: size and wind pass, but a weather limit such as rain probability fails.
7. `ok`: height above `ideal_max`, up to `hard_max`.
8. `good`: everything within limits.

After these rules, a tide stage that isn't in the spot's `best_tide` turns `good` into `ok`, and `ok` into `marginal`. It never rules a session out, and a good tide never raises a verdict.

If swell or wind data is missing, the verdict is `no_data` (unless the spot is closed). Unknown rain chance counts as failing a rain limit. Caution advisories are added to the reason. For profiles with `no_warnings`, the reason says warnings weren't checked.

Class limits use mean wind speed. `gust_max` applies to gusts from any direction; if it is set and gust data is missing, the verdict is `no_data`. The example values (45 and 30 km/h) are guesses to tune.

## Sessions

`best_sessions` scores every hour and looks at daylight hours that haven't passed.

- Windows: `dawn` is the first 3 daylight hours, `am` is daylight before noon, `pm` is daylight from noon, `any` is all daylight.
- A session is a run of consecutive hours at one spot with the same verdict: `good`, `ok` or `marginal`.
- The reason describes the first hour, then the range of surf height, wind and gusts over the whole session, so a calm start can't hide wind that builds later.
- Ranking: best verdict, then the sooner day (forecasts are more certain), then the longer session, then the earlier start.
- A spot closed for the whole period is listed with the reason and not fetched. If one spot's forecast fails, it is listed as an error and the others are still ranked.
- Verdicts include the tide, so a session can split in two when the tide stops suiting the spot.

## Forecast log

An optional container saves forecasts to SQLite for milestone 5.

- It logs each spot with every wave model, so the models can be compared, plus the verdict for each profile at the time.
- A forecast is stored once per pair of marine and weather runs. Runs that are still settling wait for the next hourly check.

## Observations

`log_observation` stores what someone saw in the same database, one entry per spot and time. Logging the same spot and time again corrects it.

- Height is the wave face in metres. The tool description gives a fixed scale for body heights ("waist high" is 1.0 m), and the original words go in `notes`.
- Beach checks count as well as surfs, because wrong "good" and "skip" verdicts both matter.
- The tide at that time is saved too, or a note is returned if it isn't available.
- Each observation is compared with the last forecast logged before it for the nearest hour, for each wave model.
- Expect few observations. Look for errors shared by all spots first, and only change one spot's `size_factor` once it has about 10 observations that mostly agree.

## Tools

- `list_spots(region?)` → spots with facing, type, and active advisories. Region matching ignores case and macrons. No forecast is involved, so `spot` and `model_run` are null.
- `surf_forecast(spot_id, days=3, step_hours=3, marine_model="meteofrance_wave", weather_model="ecmwf_ifs")` → rows: time, swell height/period/dir, wind-wave height, combined height, surf height (as scored), wind speed/gust/dir, wind class, precip probability (highest hourly value until the next row), tide height, stage and direction, plus `generated_at`, `source`, and `model_run` for each of marine, weather and tide (model, run time, fetch time, grid cell, `settling`).
- `tide_times(spot_id, days=3)` → high and low tides in local time, with heights, datum, source and `model_run`.
- `best_sessions(profile, days=7, spot_ids?, window="dawn|am|pm|any", limit=10)` → ranked sessions with verdicts and reasons, `model_run` by spot, and for each spot the hours of each verdict, so an empty result is explained.
- `log_observation(spot_id, time, surf_height_m, wind_class?, profile?, verdict?, surfed, notes)` → the saved entry, and whether it replaced one.
- `list_observations(spot_id?, limit=20)` → observations with the earlier forecast from each wave model and its height error.
- `delete_observation(spot_id, time)` → removes a mistaken entry.
- (later) `compare_models(spot_id)` → side-by-side models, to show uncertainty.

## Deployment

Steps are in `docs/deploy.md`.

- Docker image; Streamable HTTP transport on an internal port. It is stateless, because every tool call stands alone.
- Reverse proxy with TLS on a public hostname. Caddy is included but optional, for hosts that already run a proxy.
- Auth: one bearer token, not a secret URL path, because paths end up in logs. Claude custom connectors accept it as an "API key" sign-in (checked 2026-12-23). Everyone with the token has the same access, so move to OAuth before sharing more widely.
- Requests are refused if the `Host` isn't the configured hostname, or if an `Origin` is sent that isn't `https://claude.ai`.
- The container runs as a non-root user with a read-only filesystem. Config is mounted, never built into the image.
- Cache: in-memory TTL keyed by (endpoint, model, point, run); optional Redis later.
- `/healthz` is open and returns only `ok`. Request logs hold path and status, with no token or coordinates.
- Add to Claude as a custom connector.

## Publishing

- **Licence:** MIT.
- **Data terms:** Open-Meteo free tier is non-commercial and asks for attribution (CC BY 4.0). A paid app, or a hosted service with heavy use, needs Open-Meteo's commercial API plan or self-hosting their open-source stack. NOAA data is public domain.
- Keep personal config out of git (enforced by `.gitignore`).
- Multi-user hosting later means per-user spots and profiles, which means auth and storage. Out of scope until v1 works.

## Milestones

1. (Done 2026-12-22) Fetch and normalise Open-Meteo marine and weather data for one spot; print a table (CLI). Confirm model run time is available.
2. (Done 2026-12-22) Spot config, wind classification, scoring, with unit tests.
3. (Done 2026-12-22) MCP server (stdio) with the three tools; test locally in Claude Desktop or Claude Code.
4. (Done 2026-12-23) Docker and Streamable HTTP; deploy behind TLS; add as a custom connector.
5. Compare against real sessions for two weeks; tune `size_factor` per spot.
6. Tidy for publishing: licence, README, example config, CI.

## Decisions

- 2026-12-22: Use open model APIs only, no scraping. Start with Open-Meteo; NOAA GFS-Wave as a later fallback.
- 2026-12-22: Personal spots and profiles stay in gitignored config; committed examples use generic public beaches.
- 2026-12-22: Score on swell height and period, not combined height.
- 2026-12-22: Use named models only (`meteofrance_wave`, `ecmwf_ifs` by default), because `best_match` hides the model run.
- 2026-12-23: Use a static bearer token for the hosted server. OAuth waits until there is more than one user.
- 2026-12-23: Log forecasts in a separate container, so the public server stays read-only.
- 2026-12-23: Let the server store observations. It can now write to the log volume, but still not to its config or filesystem.
- 2026-12-24: Rebuild the image nightly on the server, with a health check and rollback. Code and Python packages stay pinned, so a compromised new package release can't deploy itself.
- 2026-12-28: Release the code under the MIT licence.
- 2026-12-28: Run the tests and lint on every pull request, with GitHub Actions pinned to exact commits.
- 2026-12-28: Use Open-Meteo for tides. MetService's API terms (3 December 2026, clause 4.6) don't allow its data to be put into an AI model without written consent, which is what an MCP server does.
- 2026-12-28: Tide only lowers a verdict, by one step. `best_tide` values are starting points to tune from sessions.
