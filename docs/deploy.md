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

Put the generated token and your hostname in `.env`, then edit the two config files. All three are gitignored and stay out of the Docker image. Restrict the token file with `chmod 600 .env`. The config files must be readable by the container's user (`chmod 644 config/*.yaml`).

## 2. Start

**With the included Caddy**, which gets a certificate automatically. Open ports 80 and 443 in the host firewall and your cloud provider's network rules first.

```
docker compose --profile caddy up -d --build
```

**With your own reverse proxy**, forward the hostname to `127.0.0.1:8000` and keep the original `Host` header:

```
docker compose up -d --build
```

If your proxy runs in a container, `127.0.0.1` won't reach the server. Put both containers on a shared Docker network and forward to `surf-mcp:8000`.

## 3. Check

```
curl https://surf.example.com/healthz
curl -i -X POST https://surf.example.com/mcp
```

The first should print `ok`. The second should return `401`, which shows the token is required.

## 4. Connect

**Claude (web, desktop, mobile):** go to <https://claude.ai/customize/connectors> and choose **Add**, then **Add custom connector**.

1. Enter `https://surf.example.com/mcp`.
2. For the sign-in method, choose **API key**.
3. Send it as **Authorization: Bearer**, and paste the token.

**Claude Code:**

```
claude mcp add --transport http surf https://surf.example.com/mcp --header "Authorization: Bearer YOUR_TOKEN"
```

## Maintenance

- **Config changes:** `docker compose restart surf-mcp`. Config is only read at startup.
- **Update:** `git pull`, then repeat the start command.
- **New token:** change it in `.env`, run the start command again, and update the connector.
- **Logs:** `docker compose logs surf-mcp`. They show the path and status of each request, not the token, spots or coordinates.

## Security notes

- Anyone with the token can use the server and read your spot config. It can't change anything.
- You can also limit port 443 to [Anthropic's outbound IP ranges](https://platform.claude.com/docs/en/api/ip-addresses). Those ranges are shared by all Claude users, so keep the token. This also blocks Claude Code, which connects from your own computer.
