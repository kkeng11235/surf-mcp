# Deploying surf-mcp

This runs the server in Docker behind HTTPS, so Claude can reach it as a custom connector.

You need a server with Docker Compose, and a hostname whose DNS points to it. Claude only connects on port 443.

## 1. Configure

```
cp .env.example .env
cp config/spots.example.yaml config/spots.yaml
cp config/profiles.example.yaml config/profiles.yaml
openssl rand -hex 32
```

If you have a profile for yourself, say so in its `description`, so Claude knows which one "for me" means.

Put the generated token and your hostname in `.env`, then edit the two config files. All three are gitignored and stay out of the Docker image. Restrict the token file with `chmod 600 .env`. The config files must be readable by the container's user (`chmod 644 config/*.yaml`).

## 2. Start

**With the included Caddy**, which gets a certificate automatically. Open ports 80 and 443 in the host firewall and your cloud provider's network rules first.

```
docker compose --profile caddy up -d --build
```

**With Traefik in Docker**, see [Using an existing Traefik](#using-an-existing-traefik).

**With another reverse proxy**, forward the hostname to `127.0.0.1:8000` and keep the original `Host` header:

```
docker compose up -d --build
```

If your proxy runs in a container, `127.0.0.1` won't reach the server. Put both containers on a shared Docker network and forward to `surf-mcp:8000`.

## 3. Check

```
curl https://surf.example.com/healthz
curl -i -X POST https://surf.example.com/mcp
```

Wait until `docker compose ps` shows `healthy`. The first command should print `ok`. The second should return `401`, which shows the token is required.

## 4. Connect

**Claude (web, desktop, mobile):** go to <https://claude.ai/customize/connectors> and choose **Add**, then **Add custom connector**.

1. Enter `https://surf.example.com/mcp`.
2. For the sign-in method, choose **API key**.
3. Send it as **Authorization: Bearer**, and paste the token.

**Claude Code:**

```
claude mcp add --transport http surf https://surf.example.com/mcp --header "Authorization: Bearer YOUR_TOKEN"
```

## Using an existing Traefik

This is for a Traefik container that finds services through Docker labels, such as the one installed by the matrix-docker-ansible-deploy playbook. The playbook doesn't need any changes.

The example uses that playbook's names: network `traefik`, entrypoint `web-secure` and certificate resolver `default`. To check yours, look at the labels of a service that already works:

```
docker inspect WORKING_CONTAINER --format '{{range $k,$v := .Config.Labels}}{{$k}}={{$v}}{{"\n"}}{{end}}' | grep traefik
```

Save this as `compose.override.yaml` next to `compose.yaml`. Compose loads it automatically and takes the hostname from `.env`.

```yaml
services:
  surf-mcp:
    networks: [default, traefik]
    labels:
      traefik.enable: "true"
      traefik.docker.network: traefik
      traefik.http.routers.surf-mcp.rule: Host(`${SURF_MCP_HOST}`)
      traefik.http.routers.surf-mcp.entrypoints: web-secure
      traefik.http.routers.surf-mcp.tls: "true"
      traefik.http.routers.surf-mcp.tls.certresolver: default
      traefik.http.services.surf-mcp.loadbalancer.server.port: "8000"

networks:
  traefik:
    external: true
```

Check that the DNS record points to the server, then start it without the `caddy` profile:

```
docker compose config | grep 'rule:'
docker compose up -d --build
```

The first command should print your hostname. If it prints nothing, the override file is missing or in the wrong folder. Don't share the full `config` output, because it includes the token.

If HTTPS doesn't work once the container is healthy:

- **Self-signed certificate:** Traefik hasn't picked up the container or is still getting a certificate. Recheck the `rule:` output, then the Traefik logs.
- **404:** the labels don't match Traefik's setup.
- **502 or 504:** Traefik can't reach the container, so check the network name.

## Forecast log (optional)

This saves every new forecast, so you can compare predictions with what you found at the beach. It runs in its own container, checks hourly, and stores daylight hours for each spot with both wave models.

Turn it on by adding this line to `.env` (use `caddy,log` if you use the included Caddy), then start as usual:

```
COMPOSE_PROFILES=log
```

```
docker compose up -d --build
docker compose logs forecast-log
```

The log should show the number of rows added. Later checks add 0 until a new model run comes out.

To get the data as CSV:

```
docker compose exec -T forecast-log surf-forecast-log export > forecasts.csv
```

Expect very roughly 3 MB a day for five spots. Nothing is deleted automatically, so turn the log off when you have enough.

`logged_at` is when the forecast was saved and `time` is the hour it predicts. The data lives in the `forecast_log` Docker volume. `docker compose down` keeps it, but `docker compose down -v` deletes it.

## Observations

Tell Claude what the surf was really like, for example "Lyall Bay at 8 this morning was waist high and clean, good for me". It saves that next to the logged forecasts, and "list my surf observations" shows how each wave model compared.

Observations work without the forecast log, but then there is nothing to compare them with. They are stored in the same `forecast_log` volume. To back up both:

```
docker compose cp surf-mcp:/data/forecasts.db forecasts-backup.db
```

## Nightly rebuild (optional)

This rebuilds the image every night at 03:30, so security fixes for Debian and Python arrive without you doing anything. It needs a Linux server with systemd. Give it your timezone, or leave that out to use the server's:

```
sudo deploy/nightly-rebuild.sh install Pacific/Auckland
sudo deploy/nightly-rebuild.sh
```

The second command does a rebuild straight away, to check that it works. It should end with `Rebuilt and healthy`.

Each run pulls fresh base images, rebuilds without the cache, and restarts the services that are running, including Caddy if you use the included one. The server is down for a few seconds. If the build fails, the old version keeps running. If the new version isn't healthy within 3 minutes, the old one is put back.

What it doesn't update:

- **The app's code and Python packages.** It never runs `git pull`, and packages stay at the versions in `uv.lock`. To update those, see [Maintenance](#maintenance).
- **Your own reverse proxy, Docker and the server's operating system.** Update those separately.

Because it builds and restarts from the repo folder, anything you have pulled or changed there goes live that night, including config edits.

To see what happened, or when it runs next:

```
journalctl -u surf-mcp-rebuild -n 50
systemctl list-timers surf-mcp-rebuild.timer
```

To be told when a rebuild fails, set `SURF_MCP_ALERT_URL` in `.env` to an address that accepts a plain-text POST, such as an [ntfy](https://ntfy.sh) topic. Topics on ntfy.sh are public, so use a long random name.

It also clears Docker build cache older than two days, for every project on the server. To turn it off, run `sudo deploy/nightly-rebuild.sh uninstall`.

## Maintenance

- **Backups:** `.env`, your two config files and any `compose.override.yaml` aren't in Git, so keep copies.
- **Config changes:** `docker compose restart`. Config is only read at startup.
- **Update:** `git pull`, then repeat the start command.
- **Tides:** spots without a `best_tide` in `config/spots.yaml` count as good at any tide. Copy the values you want from `config/spots.example.yaml`, then restart.
- **New token:** change it in `.env`, run the start command again, and update the connector.
- **Logs:** `docker compose logs surf-mcp`. They show the path and status of each request, not the token, spots or coordinates.

## New tools don't show up in Claude

After an update, Claude may keep using its old list of tools, even if it says it refreshed them. First check that the server has the new ones. Run this in the repo folder on the server:

```
(. ./.env; curl -s -X POST http://127.0.0.1:8000/mcp \
  -H "Host: $SURF_MCP_HOST" \
  -H "Authorization: Bearer $SURF_MCP_TOKEN" \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}') | grep -oE '"name":"[a-z_]+"'
```

- **The new tools are missing:** the server is running an old build. Check that `git status` shows the right branch, then update again.
- **The new tools are listed:** start a new chat. If that doesn't help, remove the connector completely and add it again, because disconnecting may not be enough. Then check that its **Tool permissions** page lists every tool.

To see whether Claude is contacting the server, run `docker compose logs -f --tail 0 surf-mcp` while you use the connector. Each request from Claude appears as a `POST /mcp` line.

## Security notes

- Anyone with the token can use the server and read your spot config. The only things it can change are the surf observations, which it can add, replace or delete.
- You can also limit port 443 to [Anthropic's outbound IP ranges](https://platform.claude.com/docs/en/api/ip-addresses). Those ranges are shared by all Claude users, so keep the token. This also blocks Claude Code, which connects from your own computer.
