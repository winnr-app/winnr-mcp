# winnr-mcp

MCP (Model Context Protocol) server for the Winnr email infrastructure API. Thin REST API wrapper — all operations go through api.winnr.app.

## Run locally
```bash
source .venv/bin/activate
WINNR_API_TOKEN=wnr_xxx python -m winnr_mcp
```

## Run tests
```bash
source .venv/bin/activate
pytest
```

## Key paths
- Entrypoint: `src/winnr_mcp/__main__.py`
- Server: `src/winnr_mcp/server.py` (FastMCP, tool registration)
- HTTP client: `src/winnr_mcp/client.py` (httpx wrapper for api.winnr.app)
- Config: `src/winnr_mcp/config.py` (env var / CLI arg loading)
- Error mapping: `src/winnr_mcp/errors.py`
- Tools: `src/winnr_mcp/tools/` (account, domains, email_users, inbox, warming, prewarmed, jobs, export, webhooks)
- Tests: `tests/`

## Architecture
- Pure HTTP client — no direct Firestore/Mailcow/AWS access
- Auth via Winnr API token (`wnr_*` format) passed as env var `WINNR_API_TOKEN`
- Permission gating: write tools hidden if token is read-only
- Rate limit tracking from API response headers

## Conventions
- Type hints required everywhere
- Tools return JSON strings (not dicts) for MCP TextContent
- Errors returned as TextContent with is_error=True, never raise
- Tool names prefixed with `winnr_` to avoid MCP namespace collisions

## Official MCP Registry listing

The hosted server is listed in the official registry (registry.modelcontextprotocol.io) as `app.winnr/winnr`
(remote-only: `https://mcp.winnr.app/mcp`, published 2026-10-07; feeds Glama and PulseMCP. Smithery shut down its
hosted proxy on 2026-10-31 and is now only a directory). Namespace
ownership is proven by DNS: an apex TXT `v=MCPv1; k=ed25519; p=...` on winnr.app (Route 53, alongside the SPF
value; never UPSERT that RRSet without keeping SPF). To publish a new version: bump `version` in a remote-only
server.json, then
`mcp-publisher login dns --domain winnr.app --private-key "$(aws --profile winnr ssm get-parameter --name /winnr/mcp-registry/DNS_AUTH_PRIVATE_KEY --with-decryption --query Parameter.Value --output text)"`
and `mcp-publisher publish`, then `mcp-publisher logout`. The repo's `server.json` (`io.github.winnr-app/winnr-mcp`,
PyPI package) is a separate, unpublished entry: publishing it needs GitHub auth as a winnr-app org member; use
the `winnr-team` user, never a personal account (the `io.github.*` namespace is public).

## Pushing (public repo)

Commit as `Winnr <engineering@winnr.app>` and push only as the `winnr-team` GitHub user (Owner of `winnr-app`,
classic PAT in SSM `/winnr/github/BOT_TOKEN`, expires 2027-01-18). The local clone has a repo-local
`credential.helper` that reads that token, so a plain `git push` already does this.

## Signed-out use (lazy auth) on the hosted server

`remote/lazy_auth.py` replaces the SDK's `/mcp` guard: with NO bearer token a client may
`initialize`, list every tool, and call the PUBLIC tools (`tools/_common.PUBLIC_TOOLS`:
domain search, pricing, pre-warmed catalog; mark with `winnr_tool(..., public=True)`, read
tools only). Anything else signed out gets HTTP 401 + `WWW-Authenticate` (resource_metadata +
`scope="read write purchase"`) BEFORE the SDK runs, which is what makes Claude show its
Connect card and retry. A sent-but-invalid token is always 401. Signed-out public calls run on
the **anonymous catalog token**: SSM `/winnr/mcp/PUBLIC_API_TOKEN`, a READ-only api token
(`source: mcp_public_catalog`) on an internal no-plan account (named in the SSM description). The client
resolver hands it out only inside a public tool (`in_public_call()`). Never revoke it, never give
that account a plan or a registrar pin (prices would stop matching a new signup's). If the
parameter is missing the server falls back to "everything needs sign-in". Public tools must
never echo account data: `winnr_get_pricing` strips `/v1/billing` down to prices.

The same module serves our discovery docs (PRM at both RFC 9728 paths with all three scopes;
AS metadata with `token_endpoint_auth_methods_supported` incl. `none` and
`client_id_metadata_document_supported: true`). CIMD clients (`client_id` = https URL, e.g.
Claude's `https://claude.ai/oauth/mcp-oauth-client-metadata`) are handled in `remote/cimd.py`
(SSRF-guarded fetch, 1h cache in the OAuth table, loopback redirects match without port). DCR
still works for every other client.

Billing: `winnr_get_billing` -> winnr-api `GET /v1/billing` (signed plan checkout + add-card links,
no dashboard login). Every 402 / "no_subscription" / mailbox-limit error tells the model to call it.

## MCP Apps views (`src/winnr_mcp/ui/`)

`app.html` is ONE single-file page; `ui.html(view)` bakes the view name in and inlines the vendored
`@modelcontextprotocol/ext-apps` 1.7.5 browser client (`ext_apps_app_with_deps.js`, its trailing
`export{}` rewritten to local consts; our code sits in its own block because the minified bundle
owns short top-level names like `h`). Views: `domains` (winnr_search_domains[_bulk]), `plans`
(winnr_get_pricing / winnr_get_billing), `prewarmed` (winnr_browse_prewarmed), attached with
`meta=ui.tool_meta(view)`, served as `ui://winnr/<view>.html` (`text/html;profile=mcp-app`, empty CSP
allowlists: the page never touches the network). Buttons only `ui/open-link` (Stripe checkout links
from /v1/billing) or `ui/message` (asks the assistant to buy, which then runs the normal quote ->
confirm flow): keep it that way, in-chat purchases are not allowed by Claude's directory policy.
`ui://` reads are allowed signed out (lazy_auth). `scripts/deploy_remote.py` ships .html/.js too.
To upgrade the client: replace the bundle from the npm tarball's `dist/src/app-with-deps.js`.
