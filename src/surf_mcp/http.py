"""Streamable HTTP app: bearer-token login, Host checking and a health endpoint."""

import hmac

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

MIN_TOKEN_LENGTH = 32
HEALTH_PATH = "/healthz"


class BearerAuth:
    """Refuse every request without the token, except health checks."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._expected = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan" or scope.get("path") == HEALTH_PATH:
            await self._app(scope, receive, send)
            return
        scheme, _, token = Headers(scope=scope).get("authorization", "").partition(" ")
        # Compare as bytes: compare_digest rejects non-ASCII strings.
        valid = hmac.compare_digest(token.strip().encode(), self._expected)
        if scheme.lower() == "bearer" and valid:
            await self._app(scope, receive, send)
            return
        response = PlainTextResponse(
            "Unauthorized", status_code=401, headers={"WWW-Authenticate": "Bearer"}
        )
        await response(scope, receive, send)


def create_app(server: MCPServer, token: str, public_host: str) -> Starlette:
    """Build the app. `public_host` is the hostname clients use, without a scheme."""
    if len(token) < MIN_TOKEN_LENGTH:
        raise ValueError(f"SURF_MCP_TOKEN must be at least {MIN_TOKEN_LENGTH} characters")
    if not public_host or "/" in public_host:
        raise ValueError("SURF_MCP_HOST must be a hostname such as surf.example.com")

    @server.custom_route(HEALTH_PATH, methods=["GET"])
    async def health(_: Request) -> Response:
        return PlainTextResponse("ok")

    # Every tool call stands alone, so no sessions are kept between requests.
    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[public_host], allowed_origins=["https://claude.ai"]
        ),
    )
    app.add_middleware(BearerAuth, token=token)
    return app
