"""Account tools — get account info and usage stats."""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

import json

from winnr_mcp.client import WinnrClient
from winnr_mcp import scopes as sc
from winnr_mcp.config import WinnrConfig
from winnr_mcp import ui
from winnr_mcp.tools._common import READ, winnr_tool


def register_account_tools(mcp: FastMCP, client: WinnrClient, config: WinnrConfig) -> None:
    """Register account-related MCP tools."""

    @winnr_tool(mcp, sc.READ, READ, title="Get account")
    def winnr_get_account() -> str:
        """Get the Winnr account this token belongs to: plan, limits and subscription status.

        Returns account id, name, email, current plan, domain limit/used, email user
        limit/used, domain credits, subscription status, and (under `api_token`)
        the name and permissions of the API token in use. Call this first in a
        session to learn the account's capacity before proposing changes.
        """
        return client.get("/v1/account").render()

    @winnr_tool(mcp, sc.READ, READ, title="Get usage and limits")
    def winnr_get_usage() -> str:
        """Get current usage vs. plan limits (domains, email users, pre-warmed addresses).

        Useful for checking capacity before creating resources. Pre-warmed addresses
        are a separate pool billed at $3/address/month and do not count against the
        email user limit. Domain slots are free and self-serve — never tell a user to
        upgrade for more domains.
        """
        return client.get("/v1/account/usage").render()

    @winnr_tool(mcp, sc.READ, READ, title="Get billing and plans", meta=ui.tool_meta("plans"))
    def winnr_get_billing() -> str:
        """Plan, billing status, card on file, limits, prices, and the links to pay.

        Use this whenever the user needs to subscribe, add or fix a card, or hits
        a "payment required" / "no subscription" / mailbox-limit error. The links
        need no Winnr login and open a Stripe page in the browser:

        - plans[].checkout_url: start that plan (only present while the account
          has no plan). Startup $69/mo (50 mailboxes, 10 domains) or Enterprise
          $189/mo (200 mailboxes, 40 domains).
        - update_payment_url: add or replace the card (needed for pre-warmed
          purchases without a plan, and when a payment failed).
        - manage_url: plan changes, invoices and cancellation in the dashboard.

        Show the user the single most relevant link with the price, as a link
        they can click. After they say they have paid, call this again to confirm
        `plan` / `has_payment_method` before continuing. Never claim a payment
        went through without seeing it here.
        """
        return client.get("/v1/billing").render()

    @winnr_tool(mcp, sc.READ, READ, public=True, title="Get Winnr pricing", meta=ui.tool_meta("plans"))
    def winnr_get_pricing() -> str:
        """Winnr's plans and add-on prices. Works without signing in.

        Plans: Startup $69/mo (50 mailboxes, 10 domains), Enterprise $189/mo
        (200 mailboxes, 40 domains); mailboxes, DNS setup and the shared inbox are
        included. Add-ons: warming $0.60/mailbox/mo, extra mailboxes $1/mo,
        pre-warmed addresses $3/address/mo (no plan needed). Domains cost the
        registrar price, charged once (exact prices from winnr_search_domains_bulk);
        connecting a domain you already own is free.

        To actually subscribe, the user signs in (any account tool prompts for it)
        and you call winnr_get_billing for their personal checkout link.
        """
        response = client.get("/v1/billing")
        if not response.ok or not isinstance(response.data, dict):
            return response.render()
        data = response.data
        # Prices only: never echo the account behind this call (catalog token
        # for anonymous sessions), its limits or its signed links.
        plans = [
            {k: v for k, v in plan.items() if k in ("id", "name", "price_monthly_usd", "mailboxes_included",
                                                    "domains_included", "summary")}
            for plan in data.get("plans") or []
        ]
        return json.dumps({"data": {"plans": plans, "add_ons": data.get("add_ons") or [],
                                    "subscribe": "Sign in, then call winnr_get_billing for a checkout link."}},
                          indent=2)
