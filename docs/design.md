# surf-mcp design

## Problem

A daily Claude routine judges local surf by fetching surf-forecast.com pages. The fetch tool often serves cached copies one to three days old, some pages are blocked, and the routine has to parse messy HTML tables. Result: stale or missing forecasts and low-confidence calls.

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
| Swell height, period, direction; wind-wave; combined wave | Open-Meteo Marine API | Multiple models selectable (`ecmwf_wam025`, `gfs_wave025`, `meteofrance_wave`, `best_match`). Grid roughly 5–25 km. Free, non-commercial. |
| Wind speed, gusts, direction; precipitation probability; weather code | Open-Meteo Forecast API | Can pick models; NZ coverage via ECMWF / GFS / ICON. |
| Model run time | Open-Meteo response metadata / model update API | Must be surfaced in every response. |
| Tides (later) | TBD: LINZ tide predictions for NZ; WorldTides or similar for elsewhere | Check licensing. |
| Raw WW3 (later, optional) | NOAA NOMADS GFS-Wave GRIB | Fallback / cross-check if Open-Meteo is down. Heavier. |

Open questions:
- Which wave model performs best for Cook Strait and the Kāpiti coast? Compare ECMWF WAM vs GFS-Wave against real sessions for two weeks.
- Open-Meteo marine grid cells near the coast may be land-masked. Each spot needs a `model_point` (lat/lon slightly offshore) separate from the beach location.

## Spot model

Each spot in `config/spots.yaml`:

- `id`, `name`, `region`, `timezone`
- `location`: beach lat/lon (for display and weather)
- `model_point`: lat/lon in open water used for the marine query
- `facing_deg`: direction the beach faces (wave travel *toward* the beach comes from this direction). Offshore wind = wind *from* `facing_deg + 180`.
- `swell_window`: `[min_deg, max_deg]` of swell directions that reach the break; outside it, scale height down hard.
- `size_factor`: multiplier from model height to typical breaking height (starts at 1.0, tuned from sessions).
- `type`: beach / reef / point; `hazards`: free text (rips, rocks).
- `advisories[]`: optional, with `from`, `until` (nullable), `reason`, `effect: closed|caution`. Closed spots are excluded from recommendations but still listed.

## Wind classification

Angle between wind-from direction and offshore direction (`facing_deg + 180`):
- ≤ 45° → offshore
- 45–80° → cross-offshore
- 80–100° → cross
- 100–135° → cross-onshore
- > 135° → onshore
- speed < 5 km/h → glassy, whatever the direction

## Scoring

Profiles (`config/profiles.yaml`) define limits; verdict rules are code.

Example profiles:
- `intermediate_longboard`: height 1.0–1.8 m (hard max 2.0), period ≥ 7 s, wind < 15 km/h any direction or offshore/cross-off < 25–30 km/h. 0.9–1.0 m at ≥ 12 s with light offshore = "worth a look".
- `beginners`: height 0.3–0.6 m ideal, hard max 0.9 m; wind < 15 km/h (offshore up to 20 OK); rain probability ≤ 30%; avoid period < 5 s.

Verdicts: `good`, `ok`, `marginal`, `skip`, `too_big`, `blown_out`, `closed`, each with a one-line reason.

## Tools

- `list_spots(region?)` → spots with facing, type, and active advisories.
- `surf_forecast(spot_id, days=3, step_hours=3, model="best_match")` → rows: time, swell height/period/dir, wind-wave height, combined height (adjusted by `size_factor`), wind speed/gust/dir, wind class, precip probability, plus `model_run`, `fetched_at`, `source`.
- `best_sessions(profile, days=7, spot_ids?, window="dawn|am|pm|any")` → ranked sessions with verdicts and reasons.
- (later) `compare_models(spot_id)` → side-by-side models, to show uncertainty.

## Deployment

- Docker image; Streamable HTTP transport on an internal port.
- Reverse proxy with TLS (Caddy or Traefik) on a public hostname.
- Auth: start with a long random path segment or bearer token. Move to OAuth before sharing more widely, since Claude custom connectors support OAuth.
- Cache: in-memory TTL keyed by (endpoint, model, point, run); optional Redis later.
- Health endpoint and basic request logging (no PII).
- Add to Claude as a custom connector, then point the surf-outlook routine at it, keeping surf-forecast.com as a fallback during the comparison period.

## Publishing

- **Licence:** choose before making the repo public (MIT or Apache-2.0 are the usual choices for MCP servers).
- **Data terms:** Open-Meteo free tier is non-commercial and asks for attribution (CC BY 4.0). A paid app, or a hosted service with heavy use, needs Open-Meteo's commercial API plan or self-hosting their open-source stack. NOAA data is public domain.
- Keep personal config out of git (enforced by `.gitignore`).
- Multi-user hosting later means per-user spots and profiles, which means auth and storage. Out of scope until v1 works.

## Milestones

1. Fetch and normalise Open-Meteo marine and weather data for one spot; print a table (CLI). Confirm model run time is available.
2. Spot config, wind classification, scoring, with unit tests.
3. MCP server (stdio) with the three tools; test locally in Claude Desktop or Claude Code.
4. Docker and Streamable HTTP; deploy behind TLS; add as a custom connector.
5. Switch the routine over; compare against surf-forecast and real sessions for two weeks; tune `size_factor` per spot.
6. Tidy for publishing: licence, README, example config, CI.

## Decisions

- 2026-12-22: Use open model APIs only, no scraping. Start with Open-Meteo; NOAA GFS-Wave as a later fallback.
- 2026-12-22: Personal spots and profiles stay in gitignored config; committed examples use generic public beaches.
