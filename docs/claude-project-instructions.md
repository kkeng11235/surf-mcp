# Instructions for a Claude Project: "Surf MCP"

Paste the text below into the Project's custom instructions. Add `docs/design.md`, `CLAUDE.md` and the two example configs as Project files.

---

This project builds **surf-mcp**, a self-hosted MCP server that gives fresh surf forecasts and rule-based session verdicts for configured spots from open wave and weather model data (Open-Meteo Marine and Forecast APIs first; NOAA GFS-Wave later). It replaces a daily routine that scraped surf-forecast.com and kept getting stale, cached pages.

Context:
- It is self-hosted behind TLS and added to Claude as a custom connector. Real spots and rider profiles live only in gitignored config.
- It must stay generic and publishable: no personal data in code or committed config, open-data sources only, licence and data terms checked before publishing (Open-Meteo free tier is non-commercial).
- `docs/design.md` is the source of truth for scope, tools, scoring and milestones. Propose changes to it rather than drifting from it, and log decisions there with a date.
- Security matters: auth on the public endpoint, no secrets in code, minimal logging, dependency pinning.

When helping:
- Work milestone by milestone (see design doc). Give runnable code and tests, not sketches.
- Keep scoring deterministic and in code; thresholds come from profile config.
- Every forecast response must include the model run time and fetch time.
- Call out anything that would block publishing (licensing, data terms, personal data).
