"""Interactive views (MCP Apps, SEP-1865) rendered inside Claude, ChatGPT and other hosts.

A tool declares its view with `_meta.ui.resourceUri` (+ the legacy flat
`ui/resourceUri` key); the host reads that `ui://` resource and renders the
HTML in a sandboxed iframe, then pushes the tool's result into it. Hosts
without MCP Apps ignore all of this and show the tool's text as before.

Each view is the same single-file page (app.html) with the view name baked in.
The MCP Apps browser client (@modelcontextprotocol/ext-apps 1.7.5,
`dist/src/app-with-deps.js`, license in EXT_APPS_LICENSE) is inlined, so the
page loads nothing from the network: the default sandbox CSP (no connect, no
remote scripts) is all it needs. The page never calls the Winnr API itself;
buttons either open a Stripe link through the host (`ui/open-link`) or send a
message into the chat (`ui/message`) so purchases always go through the
two-step quote -> confirm flow in the conversation.
"""

from __future__ import annotations

import hashlib
import re
from functools import cache
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
MIME_TYPE = "text/html;profile=mcp-app"
VIEWS = ("domains", "plans", "prewarmed")
REMOTE_MCP_URL = "https://mcp.winnr.app/mcp"

_EXPORT = re.compile(r"export\{([^}]*)\};?\s*$")


def uri(view: str) -> str:
    return f"ui://winnr/{view}.html"


def claude_sandbox_domain(server_url: str = REMOTE_MCP_URL) -> str:
    """Claude serves app iframes from <sha256(server url)[:32]>.claudemcpcontent.com."""
    return hashlib.sha256(server_url.encode()).hexdigest()[:32] + ".claudemcpcontent.com"


@cache
def _client_script() -> str:
    """The ext-apps bundle with its final `export{...}` turned into local consts."""
    bundle = (HERE / "ext_apps_app_with_deps.js").read_text()
    match = _EXPORT.search(bundle)
    if not match:
        raise RuntimeError("ext-apps bundle has no trailing export statement")
    bindings = []
    for part in match.group(1).split(","):
        local, _, exported = part.strip().partition(" as ")
        bindings.append(f"{(exported or local).strip()}={local.strip()}")
    return bundle[: match.start()] + "const " + ",".join(bindings) + ";"


@cache
def html(view: str) -> str:
    if view not in VIEWS:
        raise ValueError(f"unknown view {view!r}")
    page = (HERE / "app.html").read_text()
    return page.replace("/*__EXT_APPS__*/", _client_script()).replace('"__VIEW__"', f'"{view}"')


def tool_meta(view: str) -> dict[str, Any]:
    """`_meta` for a tool rendered by `view` (both the nested and the legacy flat key)."""
    return {"ui": {"resourceUri": uri(view)}, "ui/resourceUri": uri(view)}


def resource_meta() -> dict[str, Any]:
    # No `domain`: the page makes no network requests, so it does not need a
    # stable origin, and the value is host-specific (Claude's format would be
    # wrong for ChatGPT and for a local stdio server).
    return {"ui": {"csp": {"connectDomains": [], "resourceDomains": []}, "prefersBorder": True}}


def register_ui_resources(mcp) -> None:
    """Serve every view as a `ui://winnr/<view>.html` resource."""
    for view in VIEWS:
        def make(v: str):
            def read() -> str:
                return html(v)
            read.__name__ = f"winnr_ui_{v}"
            return read

        mcp.resource(
            uri(view),
            name=f"winnr_ui_{view}",
            title=f"Winnr {view} view",
            description=f"Interactive {view} view for MCP Apps hosts",
            mime_type=MIME_TYPE,
            meta=resource_meta(),
        )(make(view))
