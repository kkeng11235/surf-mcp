# Contributing

Bug reports, fixes and new ideas are welcome. For anything bigger than a small fix, please open an issue first, so we can agree on the approach. [docs/design.md](docs/design.md) covers the scope, the scoring rules and past decisions.

## Set up

You need [uv](https://docs.astral.sh/uv/).

```
git clone https://github.com/kkeng11235/surf-mcp.git
cd surf-mcp
uv run pytest
uv run surf-forecast paekakariki --config config/spots.example.yaml
```

The last command fetches a live forecast. The tests never use the network.

## Before you open a pull request

```
uv run ruff format .
uv run ruff check .
uv run pytest
```

- GitHub runs the same checks on every pull request.
- Branch from `main` and keep each pull request to one change.
- Add or update tests when behaviour changes. Use recorded responses in `tests/fixtures`, not live calls.
- If you change the scoring rules, the tools or a design decision, update `docs/design.md` too.

## Ground rules

- **No personal data.** Your own spots and profiles belong in `config/spots.yaml` and `config/profiles.yaml`, which Git ignores. Check that issues, logs and screenshots don't show your token, hostname or home location.
- **No scraping.** Only use open data sources whose terms allow it, and say what those terms are when you add one.
- **Scoring stays in code and is deterministic.** Rider limits come from the profile config.
- **Every forecast reports its model run time and fetch time.**
- **Go easy on upstream APIs.** Keep responses cached. Open-Meteo's free tier is for non-commercial use only.
- **Units:** metres, seconds, km/h and degrees true. Wind and swell directions are where they come from. Times are ISO 8601 in the spot's timezone.

## Adding example spots

Example spots must be well-known public breaks. Check the coordinates and the direction the beach faces on a map, and put `model_point` in open water. If you estimated the swell window, say so in a comment.

## Security problems

Please don't open a public issue. Use **Report a vulnerability** on the repository's **Security** tab. If that button is missing, open an issue asking for a private contact, without any details.

## Licence

By contributing, you agree that your work is released under the project's [MIT licence](LICENSE).
