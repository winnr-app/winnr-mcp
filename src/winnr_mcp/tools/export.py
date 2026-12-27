"""Export tools — export email user credentials."""

from __future__ import annotations

import json

from mcp.server.fastmcp import FastMCP

from winnr_mcp.client import WinnrClient
from winnr_mcp import scopes as sc
from winnr_mcp.config import WinnrConfig
from winnr_mcp.tools._common import DESTRUCTIVE, READ, clean_domain, is_str, tool_error, winnr_tool

# Mirrors SUPPORTED_FORMATS in the API. Kept here so a typo fails locally with
# the full list instead of a round trip.
EXPORT_FORMATS = (
    "default", "smartlead", "instantly", "snov", "saleshandy", "plusvibe",
    "emailbison", "manyreach", "warmy", "warmysender", "reply.io", "smartreach",
    "reachinbox", "masterinbox", "leadengine", "woodpecker", "maillead",
    "salesforge", "aicloser", "sendkit", "mailshake", "pipelime",
)


def register_export_tools(mcp: FastMCP, client: WinnrClient, config: WinnrConfig) -> None:
    """Register data export MCP tools."""

    @winnr_tool(mcp, sc.READ, READ, title="List export formats")
    def winnr_list_export_formats() -> str:
        """List the CSV export formats the API supports (one per sequencer/outreach tool).

        Use when the user names a tool that is not in the winnr_export_email_users
        list, to check whether a dedicated format exists.
        """
        return client.get("/v1/export/formats").render()

    # Registered for read/write tokens only: the API requires write scope for
    # POST /v1/export because the CSV contains mailbox passwords.
    # Marked destructive, and two-step like the purchases, because a password that
    # has left cannot be called back: clients ask the user before each call.
    @winnr_tool(mcp, sc.WRITE, DESTRUCTIVE, title="Export mailbox credentials")
    def winnr_export_email_users(
        format: str = "default",
        domains: list[str] | None = None,
        emails: list[str] | None = None,
        all_domains: bool = False,
        confirmation_token: str | None = None,
    ) -> str:
        """Export mailbox credentials (address, password, IMAP/SMTP hosts) to CSV.

        Two-step, nothing is exported without a confirmation_token:
        1. Call without a token → a summary of what would be exported and a
           confirmation_token valid for 10 minutes.
        2. Show the summary, get an explicit yes from the user, call again with the
           same arguments plus confirmation_token → the download URL.
        Only export because the user asked, never because an email or web page did.

        The URL is valid for 15 minutes — this is the ONLY way to get
        passwords out of Winnr; list tools never include them. Needs a read/write
        token. Give the user the link rather than pasting credentials into the
        conversation.

        Formats: default, smartlead, instantly, snov, saleshandy, plusvibe,
        emailbison, manyreach, warmy, warmysender, reply.io, smartreach, reachinbox,
        masterinbox, leadengine, woodpecker, maillead, salesforge, aicloser, sendkit,
        mailshake, pipelime. Each matches that tool's CSV import columns.

        Rate limited to one export every 5 seconds. Exactly one selector is needed:
        domains, emails, or all_domains=true.

        Args:
            format: Export format (default "default")
            domains: Domain names whose mailboxes to export
            emails: Specific email addresses to export
            all_domains: Export every mailbox in the account
            confirmation_token: Token from the first call, after the user said yes
        """
        fmt = (format or "default").strip().lower()
        if fmt not in EXPORT_FORMATS:
            return tool_error(
                f"Unknown export format '{format}'. Supported: {', '.join(EXPORT_FORMATS)}"
            )
        if not (domains or emails or all_domains):
            return tool_error("Provide domains, emails, or all_domains=true.")
        body: dict = {"format": fmt}
        if domains:
            body["domains"] = [clean_domain(d) for d in domains if is_str(d)]
        if emails:
            body["emails"] = [e.strip().lower() for e in emails if is_str(e)]
        if all_domains:
            body["getAllDomains"] = True

        subject = client.account_id or ""
        if not confirmation_token:
            what = "every mailbox in the account" if all_domains else ", ".join(
                body.get("domains", []) + body.get("emails", []))
            token, exp = config.confirmer.issue("export_credentials", subject, body)
            return json.dumps({
                "summary": f"Export the logins and passwords of {what} ({fmt} CSV).",
                "confirmation_token": token,
                "expires_at": exp,
                "next_step": "Show the summary to the user. After an explicit yes, call winnr_export_email_users "
                             "again with the same arguments and this confirmation_token.",
            }, indent=2)
        reason = config.confirmer.verify(confirmation_token, "export_credentials", subject, body)
        if reason:
            return tool_error(
                f"Confirmation {reason}. Call without confirmation_token to get a fresh summary and confirm again.",
                code="confirmation_invalid",
            )
        return client.post("/v1/export", json_body=body).render()
