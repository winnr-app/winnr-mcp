"""Client ID Metadata Documents (CIMD, draft-ietf-oauth-client-id-metadata-document).

With CIMD the client's `client_id` is an HTTPS URL that serves its own
registration (name, redirect URIs). Claude uses it when the authorization
server metadata says `client_id_metadata_document_supported: true`, so no
Dynamic Client Registration happens per connection. The MCP spec (2026-07-28)
makes CIMD the SHOULD and DCR a deprecated MAY; we keep DCR for clients that
still use it.

Rules (per the draft and Claude's docs):
- the document's own `client_id` must equal the URL it was fetched from;
- a requested redirect_uri must match one of the document's `redirect_uris`
  exactly, except loopback http URIs, which match with the port ignored
  (RFC 8252 §7.3; Claude Code binds an ephemeral port);
- the fetch is SSRF-guarded: https only, no IP literals, every resolved
  address must be globally routable, no redirects, 5s timeout, 64 KB cap.
Fetched documents are cached for an hour in the OAuth store.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from typing import Any
from urllib.parse import urlparse

import httpx
from mcp.shared.auth import InvalidRedirectUriError, OAuthClientInformationFull
from pydantic import AnyUrl

from winnr_mcp import scopes as sc

CACHE_TTL = 60 * 60
MAX_BYTES = 64 * 1024
FETCH_TIMEOUT = 5.0
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "[::1]", "localhost"}


def is_cimd_client_id(client_id: str) -> bool:
    return isinstance(client_id, str) and client_id.startswith("https://")


def _is_loopback(uri: str) -> bool:
    p = urlparse(uri)
    return p.scheme == "http" and (p.hostname or "") in _LOOPBACK_HOSTS


def _same_ignoring_port(a: str, b: str) -> bool:
    pa, pb = urlparse(a), urlparse(b)
    return (pa.scheme, pa.hostname, pa.path or "/", pa.query) == (pb.scheme, pb.hostname, pb.path or "/", pb.query)


class CimdClient(OAuthClientInformationFull):
    """Client built from a metadata document; loopback redirects ignore the port."""

    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        if redirect_uri is not None:
            wanted = str(redirect_uri)
            for registered in self.redirect_uris or []:
                reg = str(registered)
                if reg == wanted or (_is_loopback(reg) and _is_loopback(wanted) and _same_ignoring_port(reg, wanted)):
                    return redirect_uri
            raise InvalidRedirectUriError(f"Redirect URI '{redirect_uri}' not registered for client")
        return super().validate_redirect_uri(redirect_uri)


def _host_is_public(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return False  # IP literals are never allowed
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    addrs = {info[4][0] for info in infos}
    return bool(addrs) and all(ipaddress.ip_address(a).is_global for a in addrs)


async def fetch_document(client_id: str) -> dict[str, Any] | None:
    parsed = urlparse(client_id)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return None
    if not await asyncio.to_thread(_host_is_public, parsed.hostname):
        return None
    try:
        async with httpx.AsyncClient(timeout=FETCH_TIMEOUT, follow_redirects=False) as http:
            async with http.stream("GET", client_id, headers={"Accept": "application/json"}) as resp:
                if resp.status_code != 200:
                    return None
                body = b""
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        return None
        import json

        doc = json.loads(body)
    except Exception:  # noqa: BLE001 - any failure means "unknown client"
        return None
    return doc if isinstance(doc, dict) else None


def client_from_document(client_id: str, doc: dict[str, Any], is_safe_redirect) -> CimdClient | None:
    if doc.get("client_id") != client_id:
        return None
    redirect_uris = doc.get("redirect_uris")
    if not isinstance(redirect_uris, list) or not redirect_uris:
        return None
    if not all(isinstance(u, str) and is_safe_redirect(u) for u in redirect_uris):
        return None
    host = urlparse(client_id).hostname or client_id
    name = doc.get("client_name") if isinstance(doc.get("client_name"), str) else None
    try:
        return CimdClient(
            client_id=client_id,
            client_name=(name or host)[:80],
            client_uri=doc.get("client_uri") if isinstance(doc.get("client_uri"), str) else None,
            logo_uri=doc.get("logo_uri") if isinstance(doc.get("logo_uri"), str) else None,
            redirect_uris=redirect_uris,
            token_endpoint_auth_method="none",
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            scope=" ".join(sc.ALL_SCOPES),
            client_id_issued_at=int(time.time()),
        )
    except Exception:  # noqa: BLE001 - malformed URIs etc.
        return None
