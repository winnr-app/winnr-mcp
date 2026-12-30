"""Lazy authentication for /mcp, plus our own OAuth discovery documents.

Lazy auth (https://claude.com/docs/connectors/building/lazy-authentication):
a client may connect, list tools and call the PUBLIC tools (domain search,
pricing, the pre-warmed catalog) with no access token. Calling anything else
without a token is answered with HTTP 401 + `WWW-Authenticate` BEFORE the MCP
SDK runs, which is what makes Claude show its inline Connect card and retry
the same call after sign-in. A tool result saying "please sign in" (a 200)
would not.

Requests that DO carry a bearer token behave exactly as before: an invalid or
expired token is a 401 (so clients refresh), a valid one runs with its scopes.

This module also serves the discovery documents, replacing the SDK's:
- protected resource metadata lists every scope (the SDK lists only the
  required `read`, so a client that requests "all advertised scopes" would
  never be offered write/purchase), at both RFC 9728 paths;
- authorization server metadata adds `none` to the token endpoint auth methods
  (every client we have is a public PKCE client) and advertises Client ID
  Metadata Documents (remote/cimd.py).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from typing import Any

from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from winnr_mcp import scopes as sc

# JSON-RPC methods an anonymous session may use as long as they touch no account.
_OPEN_METHODS = frozenset({
    "initialize", "ping", "tools/list", "prompts/list", "prompts/get",
    "resources/list", "resources/templates/list", "completion/complete", "logging/setLevel",
})
UI_SCHEME = "ui://"


def needs_account(message: Any, public_tools: Iterable[str]) -> bool:
    """True if this JSON-RPC message cannot be answered without the user's account."""
    if not isinstance(message, dict):
        return False
    method = message.get("method")
    if not isinstance(method, str) or method.startswith("notifications/") or method in _OPEN_METHODS:
        return False
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    if method == "tools/call":
        return params.get("name") not in set(public_tools)
    if method == "resources/read":
        return not str(params.get("uri", "")).startswith(UI_SCHEME)
    # Anything new or unknown: safest to ask for an account.
    return True


def _www_authenticate(resource_metadata_url: str, error: str, description: str) -> str:
    return (
        f'Bearer error="{error}", error_description="{description}", '
        f'resource_metadata="{resource_metadata_url}", scope="{" ".join(sc.ALL_SCOPES)}"'
    )


class LazyAuthGate:
    """ASGI endpoint for /mcp. Runs after the SDK's AuthenticationMiddleware."""

    def __init__(self, app: Any, *, resource_metadata_url: str, public_tools: Callable[[], Iterable[str]],
                 anonymous_enabled: Callable[[], bool]) -> None:
        self.app = app
        self.resource_metadata_url = resource_metadata_url
        self.public_tools = public_tools
        self.anonymous_enabled = anonymous_enabled

    async def __call__(self, scope, receive, send) -> None:
        user = scope.get("user")
        if isinstance(user, AuthenticatedUser):
            creds = scope.get("auth")
            if creds is None or sc.READ not in (creds.scopes or []):
                await self._refuse(send, 403, "insufficient_scope", f"Required scope: {sc.READ}")
                return
            if scope.get("method") == "GET":
                # A GET asks for a server-to-client event stream. This server is stateless
                # and never sends one: the transport held it open until the Lambda's 29 s
                # limit and answered 500. 405 is the spec's "no stream here"; clients go on.
                await _method_not_allowed(send)
                return
            await self.app(scope, receive, send)
            return

        if _has_bearer(scope):
            # A token was sent but did not validate (expired, revoked, unknown):
            # 401 so the client refreshes or signs in again, never a silent downgrade.
            await self._refuse(send, 401, "invalid_token", "The access token is invalid or expired")
            return

        if scope.get("method") != "POST":
            # Signed out there is no SSE stream or session to open or close: the
            # spec answer is 405 (handing GET to the transport here was a 500).
            await _method_not_allowed(send)
            return
        if not self.anonymous_enabled():
            await self._refuse(send, 401, "invalid_token", "Authentication required")
            return

        body = await _read_body(receive)
        try:
            payload = json.loads(body or b"null")
        except ValueError:
            payload = None
        messages = payload if isinstance(payload, list) else [payload]
        public = list(self.public_tools())
        if any(needs_account(m, public) for m in messages):
            await self._refuse(send, 401, "invalid_token", "Sign in to Winnr to use this tool")
            return

        token = _set_anonymous()
        try:
            await self.app(scope, _replay(body), send)
        finally:
            sc.reset_request_scopes(token)

    async def _refuse(self, send, status: int, error: str, description: str) -> None:
        body = json.dumps({"error": error, "error_description": description}).encode()
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"www-authenticate", _www_authenticate(self.resource_metadata_url, error, description).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body})


async def _method_not_allowed(send) -> None:
    body = json.dumps({"jsonrpc": "2.0", "error": {"code": -32000, "message": "Method not allowed."}, "id": None}).encode()
    await send({
        "type": "http.response.start",
        "status": 405,
        "headers": [(b"content-type", b"application/json"), (b"allow", b"POST"),
                    (b"content-length", str(len(body)).encode())],
    })
    await send({"type": "http.response.body", "body": body})


def _set_anonymous():
    # sc.set_request_scopes() normalizes, which would drop the marker.
    return sc._request_scopes.set(frozenset({sc.ANONYMOUS}))  # noqa: SLF001


def _has_bearer(scope) -> bool:
    for key, value in scope.get("headers") or []:
        if key.lower() == b"authorization" and value.strip():
            return True
    return False


async def _read_body(receive) -> bytes:
    body = b""
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return body
        body += message.get("body", b"")
        if not message.get("more_body", False):
            return body


def _replay(body: bytes):
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return receive


# ── discovery documents ──────────────────────────────────────────────────

def protected_resource_metadata(issuer: str, docs_url: str) -> dict[str, Any]:
    return {
        "resource": f"{issuer}/mcp",
        "authorization_servers": [f"{issuer}/"],
        "scopes_supported": list(sc.ALL_SCOPES),
        "bearer_methods_supported": ["header"],
        "resource_name": "Winnr",
        "resource_documentation": docs_url,
    }


def authorization_server_metadata(issuer: str, docs_url: str) -> dict[str, Any]:
    return {
        "issuer": f"{issuer}/",
        "authorization_endpoint": f"{issuer}/authorize",
        "token_endpoint": f"{issuer}/token",
        "registration_endpoint": f"{issuer}/register",
        "revocation_endpoint": f"{issuer}/revoke",
        "scopes_supported": list(sc.ALL_SCOPES),
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "revocation_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "code_challenge_methods_supported": ["S256"],
        "client_id_metadata_document_supported": True,
        "service_documentation": docs_url,
    }


def json_endpoint(build: Callable[[], dict[str, Any]]):
    async def endpoint(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_CORS)
        return JSONResponse(build(), headers={**_CORS, "Cache-Control": "public, max-age=300"})

    return endpoint


_CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "*",
}
