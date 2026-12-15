# ruff: noqa: F811  (pytest fixtures imported from test_remote)
"""Lazy auth (signed-out public tools), our discovery documents, and CIMD clients."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import httpx
import respx

from tests.test_remote import API, DASH, ISSUER, PUBLIC_TOKEN, env, grant, initialize, lazy, pkce  # noqa: F401

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def anon(client, method, params=None, id=1):
    return client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}})


def text(resp):
    return json.loads(resp.json()["result"]["content"][0]["text"])


# ── signed out ──────────────────────────────────────────────────────────

def test_anonymous_can_initialize_and_list_every_tool(lazy):
    client, _, _ = lazy
    r = anon(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert r.status_code == 200 and "Winnr provisions" in r.json()["result"]["instructions"]
    tools = anon(client, "tools/list").json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert len(tools) == 60 and "winnr_purchase_domains" in names  # protected tools listed so calling one prompts sign-in
    search = next(t for t in tools if t["name"] == "winnr_search_domains_bulk")
    assert {"type": "noauth"} in search["_meta"]["securitySchemes"]


@respx.mock
def test_anonymous_public_tool_runs_on_catalog_token(lazy):
    client, _, _ = lazy
    route = respx.post(f"{API}/v1/domains/search-bulk").mock(
        return_value=httpx.Response(200, json={"data": [{"domain": "acmehq.com", "available": True, "price": 12}]}))
    r = anon(client, "tools/call", {"name": "winnr_search_domains_bulk", "arguments": {"domains": ["acmehq.com"]}})
    assert r.status_code == 200
    assert text(r)["data"][0]["domain"] == "acmehq.com"
    assert route.calls.last.request.headers["authorization"] == f"Bearer {PUBLIC_TOKEN}"


def test_anonymous_protected_tool_gets_401_challenge(lazy):
    client, _, _ = lazy
    r = anon(client, "tools/call", {"name": "winnr_get_account", "arguments": {}})
    assert r.status_code == 401
    www = r.headers["www-authenticate"]
    assert f'resource_metadata="{ISSUER}/.well-known/oauth-protected-resource/mcp"' in www
    assert 'scope="read write purchase"' in www


def test_anonymous_account_resource_and_batches_need_sign_in(lazy):
    client, _, _ = lazy
    assert anon(client, "resources/read", {"uri": "winnr://account"}).status_code == 401
    batch = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "winnr_get_pricing", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "winnr_delete_domain", "arguments": {"domain_id": "d"}}},
    ]
    assert client.post("/mcp", headers=HEADERS, json=batch).status_code == 401
    assert anon(client, "some/new_method").status_code == 401


@respx.mock
def test_anonymous_pricing_never_leaks_catalog_account(lazy):
    client, _, _ = lazy
    respx.get(f"{API}/v1/billing").mock(return_value=httpx.Response(200, json={"data": {
        "plan": None, "limits": {"mailboxes": 0},
        "plans": [{"id": "startup", "name": "Startup", "price_monthly_usd": 69, "checkout_url": "https://api/x?t=SECRET", "current": False}],
        "add_ons": [{"id": "warming", "price_usd": 0.6}],
        "update_payment_url": "https://api/y?t=SECRET2",
    }}))
    r = anon(client, "tools/call", {"name": "winnr_get_pricing", "arguments": {}})
    out = json.dumps(text(r))
    assert "SECRET" not in out and "limits" not in out
    assert text(r)["data"]["plans"][0]["price_monthly_usd"] == 69


def test_invalid_bearer_is_401_even_for_public_tools(lazy):
    client, _, _ = lazy
    r = client.post("/mcp", headers={**HEADERS, "Authorization": "Bearer expired"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "winnr_search_domains", "arguments": {"domain": "a.com"}}})
    assert r.status_code == 401 and "invalid_token" in r.headers["www-authenticate"]


@respx.mock
def test_signed_in_public_tool_uses_the_users_own_token(lazy):
    client, fb, _ = lazy
    tok = grant(client, fb)
    route = respx.get(f"{API}/v1/domains/search").mock(return_value=httpx.Response(200, json={"data": {"available": True}}))
    r = client.post("/mcp", headers={**HEADERS, "Authorization": f"Bearer {tok['access_token']}"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "winnr_search_domains", "arguments": {"domain": "a.com"}}})
    assert r.status_code == 200
    (_, minted), = fb.tokens.items()
    assert route.calls.last.request.headers["authorization"] == f"Bearer {minted['raw']}"


def test_lazy_auth_off_without_catalog_token(env):  # noqa: F811 - fixture from test_remote
    client, _ = env
    assert anon(client, "tools/list").status_code == 401


# ── discovery ───────────────────────────────────────────────────────────

def test_discovery_documents(lazy):
    client, _, _ = lazy
    for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
        prm = client.get(path).json()
        assert prm["resource"] == f"{ISSUER}/mcp" and prm["scopes_supported"] == ["read", "write", "purchase"]
    asm = client.get("/.well-known/oauth-authorization-server").json()
    assert asm["client_id_metadata_document_supported"] is True
    assert "none" in asm["token_endpoint_auth_methods_supported"]
    assert asm["registration_endpoint"] == f"{ISSUER}/register"


# ── CIMD ────────────────────────────────────────────────────────────────

CLAUDE_CIMD = "https://claude.ai/oauth/mcp-oauth-client-metadata"
CODE_CIMD = "https://claude.ai/oauth/claude-code-client-metadata"


def _fake_fetch(app, docs):
    async def fetch(client_id):
        return docs.get(client_id)
    app.state.provider._fetch_cimd = fetch


def _authorize(client, client_id, redirect_uri):
    _, challenge = pkce()
    return client.get("/authorize", params={
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "s", "resource": f"{ISSUER}/mcp",
    }, follow_redirects=False)


def test_cimd_client_authorizes_without_registration(lazy):
    client, fb, app = lazy
    _fake_fetch(app, {CLAUDE_CIMD: {"client_id": CLAUDE_CIMD, "client_name": "Claude",
                                    "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]}})
    r = _authorize(client, CLAUDE_CIMD, "https://claude.ai/api/mcp/auth_callback")
    assert r.status_code in (302, 307) and r.headers["location"].startswith(f"{DASH}/mcp/authorize?request=")
    request_id = parse_qs(urlparse(r.headers["location"]).query)["request"][0]
    info = client.get(f"/oauth/request/{request_id}").json()
    assert info["client_name"] == "Claude" and set(info["scopes"]) == {"read", "write", "purchase"}


def test_cimd_redirect_must_match(lazy):
    client, _, app = lazy
    _fake_fetch(app, {CLAUDE_CIMD: {"client_id": CLAUDE_CIMD, "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]}})
    r = _authorize(client, CLAUDE_CIMD, "https://evil.example/cb")
    assert r.status_code == 400 or "error" in r.headers.get("location", "")


def test_cimd_loopback_ignores_port(lazy):
    client, _, app = lazy
    _fake_fetch(app, {CODE_CIMD: {"client_id": CODE_CIMD, "client_name": "Claude Code",
                                  "redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"]}})
    r = _authorize(client, CODE_CIMD, "http://localhost:53211/callback")
    assert r.status_code in (302, 307) and r.headers["location"].startswith(f"{DASH}/mcp/authorize")


def test_cimd_document_must_name_itself(lazy):
    client, _, app = lazy
    _fake_fetch(app, {CLAUDE_CIMD: {"client_id": "https://other.example/doc",
                                    "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]}})
    r = _authorize(client, CLAUDE_CIMD, "https://claude.ai/api/mcp/auth_callback")
    assert r.status_code == 400 or "dashboard" not in r.headers.get("location", "")
    assert not r.headers.get("location", "").startswith(f"{DASH}/mcp/authorize")


def test_cimd_fetch_refuses_private_hosts():
    import asyncio

    from winnr_mcp.remote import cimd
    assert asyncio.run(cimd.fetch_document("http://claude.ai/x")) is None
    assert asyncio.run(cimd.fetch_document("https://127.0.0.1/x")) is None
    assert asyncio.run(cimd.fetch_document("https://localhost/x")) is None


def test_cimd_full_token_exchange_and_refresh(lazy):
    client, fb, app = lazy
    redirect = "https://claude.ai/api/mcp/auth_callback"
    _fake_fetch(app, {CLAUDE_CIMD: {"client_id": CLAUDE_CIMD, "client_name": "Claude", "redirect_uris": [redirect]}})
    verifier, challenge = pkce()
    r = client.get("/authorize", params={
        "response_type": "code", "client_id": CLAUDE_CIMD, "redirect_uri": redirect, "code_challenge": challenge,
        "code_challenge_method": "S256", "state": "s", "resource": f"{ISSUER}/mcp"}, follow_redirects=False)
    request_id = parse_qs(urlparse(r.headers["location"]).query)["request"][0]
    r = client.post("/oauth/approve", json={"request_id": request_id, "id_token": "good", "decision": "approve"})
    code = parse_qs(urlparse(r.json()["redirect_to"]).query)["code"][0]
    r = client.post("/token", data={"grant_type": "authorization_code", "code": code, "client_id": CLAUDE_CIMD,
                                    "redirect_uri": redirect, "code_verifier": verifier, "resource": f"{ISSUER}/mcp"})
    assert r.status_code == 200, r.text
    tok = r.json()
    (_, minted), = fb.tokens.items()
    assert minted["name"] == "MCP · Claude" and minted["client_id"] == CLAUDE_CIMD
    r = client.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": CLAUDE_CIMD})
    assert r.status_code == 200, r.text


# ── MCP Apps views ──────────────────────────────────────────────────────

def test_ui_views_are_linked_and_readable_signed_out(lazy):
    client, _, _ = lazy
    tools = {t["name"]: t for t in anon(client, "tools/list").json()["result"]["tools"]}
    for name, view in [("winnr_search_domains_bulk", "domains"), ("winnr_search_domains", "domains"),
                       ("winnr_get_pricing", "plans"), ("winnr_get_billing", "plans"), ("winnr_browse_prewarmed", "prewarmed")]:
        meta = tools[name]["_meta"]
        assert meta["ui"]["resourceUri"] == f"ui://winnr/{view}.html" == meta["ui/resourceUri"]
    r = anon(client, "resources/read", {"uri": "ui://winnr/domains.html"})
    assert r.status_code == 200
    content = r.json()["result"]["contents"][0]
    assert content["mimeType"] == "text/html;profile=mcp-app"
    assert content["_meta"]["ui"]["csp"] == {"connectDomains": [], "resourceDomains": []}
    html = content["text"]
    assert 'const VIEW = "domains"' in html and "App=" in html and "export{" not in html
    assert "__VIEW__" not in html and "/*__EXT_APPS__*/" not in html


def test_anonymous_get_and_delete_are_405_not_500(lazy):
    client, _, _ = lazy
    assert client.get("/mcp", headers={"Accept": "text/event-stream"}).status_code == 405
    assert client.delete("/mcp").status_code == 405
