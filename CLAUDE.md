# CLAUDE.md: working instructions for this repo

## What this is

`surf-mcp` is a Python MCP server that turns open wave and weather model data into surf session verdicts for a configured list of spots. The examples use beaches around Wellington, NZ, but it must stay **generic and publishable**. Nothing personal goes in code or committed config.

Read `docs/design.md` before making structural changes. It is the source of truth for scope, data sources, scoring and deployment.

## Hard rules

- **No personal data in the repo.** Real spots, names, home location and family details live only in `config/spots.yaml` and `config/profiles.yaml`, which are gitignored. Committed config is `*.example.yaml` only: public beaches and generic profiles, no names, home locations or family details.
- **Never scrape surf-forecast.com, Surfline, MSW, MetService or similar sites.** Use open model APIs only (see design doc). Their terms forbid it, and scraping is the problem this project exists to fix.
- **Always return the model run time** (and the fetch time) with every forecast, so callers can judge staleness.
- **Keep scoring deterministic and in code.** The server returns numbers, labels and verdicts from rules, and the model does no scoring. Thresholds come from profile config, never hard-coded.
- **Units:** metres, seconds, km/h, degrees true, ISO 8601 times with the spot's IANA timezone. Report wind *direction it comes from*.
- **Respect upstream limits:** cache responses per (model, grid cell, run) and never call upstream more than needed. Open-Meteo's free tier is non-commercial; don't add anything that assumes commercial use without flagging it.
- **No secrets in code.** Config via environment variables; `.env` is gitignored.

## Stack

- Python 3.12+, `uv` for dependencies.
- Official MCP Python SDK (`mcp`), Streamable HTTP transport for remote use, stdio for local testing.
- `httpx` (async), `pydantic` for config and response models, `pyyaml`.
- `pytest` with recorded fixtures; no live network calls in unit tests.
- Docker image, deployed behind a TLS reverse proxy.

## Layout

```
src/surf_mcp/
  server.py      # MCP tool definitions only; thin
  http.py        # HTTP app: bearer token, Host checks, health endpoint
  cli.py         # surf-forecast command
  sources/       # one module per upstream (open_meteo.py, …)
  spots.py       # spot config loading and validation
  profiles.py    # rider profile loading and validation
  scoring.py     # wind-relative-to-beach, size/period/wind rules, verdicts
  sessions.py    # finding and ranking sessions
  forecast_log.py, observations.py  # SQLite storage
  models.py      # pydantic response models
config/          # *.example.yaml committed; real ones gitignored
deploy/          # server scripts
docs/design.md   # design, decisions, open questions
tests/
```

## Conventions

- Small, typed functions; pure functions for scoring so they're easy to test.
- Every tool response includes: `spot`, `generated_at`, `model_run`, `source`, and `rows[]`.
- When a decision is made, record it in `docs/design.md` under "Decisions" with a date.
