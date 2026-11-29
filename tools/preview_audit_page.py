"""Server-rendered, sanitized audit page for the read-only preview.

The page is built from allowlisted read-only JSON fields. It does not open the
catalog, read environment files, or include authorization phrases.
"""

from __future__ import annotations

import html
import re
from typing import Any

UNKNOWN = "UNKNOWN"
REDACT = re.compile(
    r"(?i)(api[_-]?key=|bearer\s|private[_-]?key|begin [a-z ]*private|mnemonic|seed phrase|confirm_[a-z0-9_]+|secret=)"
)
PAGES = (
    ("/", "Overview"),
    ("/tokens", "Token Explorer"),
    ("/opportunities", "Opportunity Hunter"),
    ("/security", "Security Scanner"),
    ("/portfolio", "Paper Portfolio"),
    ("/intelligence", "Market Intelligence"),
    ("/smart-trader", "Smart Trader Intelligence"),
    ("/system", "System Status"),
)
SHOTS = tuple(f"{slug}-{layout}" for slug, _title in (
    ("overview", ""),
    ("tokens", ""),
    ("opportunities", ""),
    ("security", ""),
    ("portfolio", ""),
    ("intelligence", ""),
    ("smart-trader", ""),
    ("system", ""),
) for layout in ("desktop", "mobile"))


def safe_text(value: Any) -> str:
    if value is None or value == "":
        return UNKNOWN
    if isinstance(value, bool):
        text = "true" if value else "false"
    else:
        text = str(value)
    if REDACT.search(text):
        return "REDACTED"
    if len(text) > 240:
        text = text[:240] + "..."
    return html.escape(text, quote=True)


def _pick(payload: dict[str, Any] | None, *keys: str) -> Any:
    current: Any = payload
    for key in keys:
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def build_audit_model(sources: dict[str, dict[str, Any] | None]) -> dict[str, Any]:
    """Select public research fields. Missing sources stay UNKNOWN."""

    stage46 = sources.get("stage46")
    coverage = sources.get("coverage")
    paper = sources.get("paper")
    portfolio = sources.get("portfolio")
    security = sources.get("security")
    readiness = sources.get("readiness")
    intelligence = sources.get("intelligence")
    research = sources.get("research")
    health = sources.get("health")
    providers = _pick(stage46, "providers")
    provider_rows = []
    if isinstance(providers, dict):
        for name in sorted(providers):
            item = providers[name]
            coverage_label = item.get("coverage") if isinstance(item, dict) else None
            provider_rows.append({"name": name, "coverage": coverage_label or UNKNOWN})
    positions = []
    for row in (_pick(portfolio, "positions") or [])[:5]:
        if not isinstance(row, dict):
            continue
        positions.append(
            {
                "mint": row.get("mint_address"),
                "quantity": row.get("quantity"),
                "average_cost_usd": row.get("average_cost_usd"),
                "market_value_usd": row.get("market_value_usd"),
            }
        )
    return {
        "mode": "PAPER_ONLY",
        "read_only": True,
        "collection_triggered_by_this_page": False,
        "database_writes": False,
        "stage": _pick(stage46, "stage") or UNKNOWN,
        "authorization_status": _pick(stage46, "authorization_status") or UNKNOWN,
        "agent_decision": _pick(stage46, "agent_decision") or _pick(stage46, "default_decision") or "WAIT",
        "default_decision": _pick(stage46, "default_decision") or "WAIT",
        "provider_health": _pick(stage46, "provider_health") or UNKNOWN,
        "genuine_new_pools": _pick(stage46, "genuine_new_pools"),
        "scheduling_enabled": _pick(stage46, "scheduling_enabled"),
        "gecko_campaign_version": _pick(stage46, "gecko_campaign_version"),
        "gecko_campaign_executed": _pick(stage46, "gecko_campaign_executed"),
        "original_campaign_executed": _pick(stage46, "campaign_executed"),
        "rejection_reasons": _pick(stage46, "rejection_reasons") or [],
        "providers": provider_rows,
        "tokens_requested": _pick(coverage, "tokens_requested"),
        "tokens_observed": _pick(coverage, "tokens_observed"),
        "genuine_provider_observations": _pick(coverage, "genuine_provider_observations"),
        "research_candidates": _pick(coverage, "research_candidates"),
        "liquidity_coverage_pct": _pick(coverage, "liquidity_coverage_pct"),
        "request_budget_usage": _pick(coverage, "request_budget_usage"),
        "missing_evidence": _pick(coverage, "missing_evidence"),
        "paper_mode": _pick(paper, "mode") or _pick(health, "paper_trading_enabled"),
        "live_trading": _pick(paper, "live_trading"),
        "wallet_connected": _pick(paper, "wallet_connected"),
        "automatic_orders": _pick(paper, "automatic_orders"),
        "cash_available_usd": _pick(portfolio, "cash_available_usd"),
        "valuation_status": _pick(portfolio, "valuation_status"),
        "positions": positions,
        "security_tokens_assessed": _pick(security, "tokens_assessed"),
        "security_note": _pick(security, "note"),
        "catalog_tokens": _pick(readiness, "coverage", "tokens"),
        "catalog_snapshots": _pick(readiness, "coverage", "snapshots"),
        "latest_snapshot_at": _pick(readiness, "coverage", "latest_snapshot_at"),
        "news_scan": _pick(intelligence, "news", "last_scan_status"),
        "social_x": _pick(intelligence, "social", "x"),
        "research_engine": _pick(research, "engine_kind"),
        "research_collection_triggered": _pick(research, "collection_triggered"),
        "pages": [{"path": path, "title": title} for path, title in PAGES],
        "screenshots": [{"name": name, "path": f"/audit/screenshots/{name}.png"} for name in SHOTS],
    }


def render_audit_html(model: dict[str, Any]) -> str:
    def row(label: str, value: Any) -> str:
        return f"<tr><th>{html.escape(label)}</th><td>{safe_text(value)}</td></tr>"

    provider_rows = "".join(
        f"<li>{safe_text(item.get('name'))}: {safe_text(item.get('coverage'))}</li>"
        for item in model.get("providers") or []
    ) or "<li>UNKNOWN</li>"
    position_rows = "".join(
        "<li>"
        f"{safe_text(item.get('mint'))} quantity {safe_text(item.get('quantity'))} "
        f"average cost {safe_text(item.get('average_cost_usd'))} "
        f"market value {safe_text(item.get('market_value_usd'))}"
        "</li>"
        for item in model.get("positions") or []
    ) or "<li>No paper positions in the sanitized summary.</li>"
    page_links = "".join(
        f"<li><a href=\"{html.escape(item['path'], quote=True)}\">{html.escape(item['title'])}</a></li>"
        for item in model.get("pages") or []
    )
    shot_links = "".join(
        f"<li><a href=\"{html.escape(item['path'], quote=True)}\">{html.escape(item['name'])}</a></li>"
        for item in model.get("screenshots") or []
    )
    reasons = model.get("rejection_reasons") or []
    reason_text = ", ".join(safe_text(item) for item in reasons) if reasons else "none"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MEME HUNTER AI read-only audit</title>
<style>
body {{ font-family: Segoe UI, sans-serif; margin: 24px; background: #0b0d12; color: #e8e8e8; }}
a {{ color: #9ecbff; }}
table {{ border-collapse: collapse; width: 100%; max-width: 920px; }}
th, td {{ border-bottom: 1px solid #2a3140; text-align: left; padding: 6px 8px; vertical-align: top; }}
th {{ width: 280px; color: #a8b0be; font-weight: 600; }}
.banner {{ border: 1px solid #3d4a33; background: #141a12; padding: 12px 14px; max-width: 920px; }}
</style>
</head>
<body>
<p class="banner">PAPER_ONLY read-only audit. No wallet, no order ticket, and no live collection is started by opening this page. JavaScript is not required.</p>
<h1>MEME HUNTER AI</h1>
<p>Server-rendered dashboard summary for external review.</p>
<h2>Stage and agent</h2>
<table>
{row("Development stage", model.get("stage"))}
{row("Authorization status", model.get("authorization_status"))}
{row("Agent decision", model.get("agent_decision"))}
{row("Default decision", model.get("default_decision"))}
{row("Provider health", model.get("provider_health"))}
{row("Genuine new pools collected", model.get("genuine_new_pools"))}
{row("Scheduling", model.get("scheduling_enabled"))}
{row("Gecko campaign", model.get("gecko_campaign_version"))}
{row("Gecko campaign executed", model.get("gecko_campaign_executed"))}
{row("Original campaign executed", model.get("original_campaign_executed"))}
{row("Rejection reasons", reason_text)}
{row("Research engine", model.get("research_engine"))}
{row("Research collection triggered", model.get("research_collection_triggered"))}
</table>
<h2>Genuine data coverage</h2>
<table>
{row("Tokens requested", model.get("tokens_requested"))}
{row("Tokens observed", model.get("tokens_observed"))}
{row("Genuine provider observations", model.get("genuine_provider_observations"))}
{row("Research candidates", model.get("research_candidates"))}
{row("Liquidity coverage percent", model.get("liquidity_coverage_pct"))}
{row("Request budget", model.get("request_budget_usage"))}
{row("Missing evidence", model.get("missing_evidence"))}
{row("Catalog tokens", model.get("catalog_tokens"))}
{row("Catalog snapshots", model.get("catalog_snapshots"))}
{row("Latest stored snapshot", model.get("latest_snapshot_at"))}
</table>
<h2>Provider status</h2>
<ul>{provider_rows}</ul>
<h2>Paper portfolio</h2>
<table>
{row("Mode", model.get("paper_mode"))}
{row("Live trading", model.get("live_trading"))}
{row("Wallet connected", model.get("wallet_connected"))}
{row("Automatic orders", model.get("automatic_orders"))}
{row("Cash available USD", model.get("cash_available_usd"))}
{row("Valuation", model.get("valuation_status"))}
{row("News scan", model.get("news_scan"))}
{row("X social adapter", model.get("social_x"))}
{row("Security assessments", model.get("security_tokens_assessed"))}
{row("Security note", model.get("security_note"))}
</table>
<ul>{position_rows}</ul>
<h2>Dashboard pages</h2>
<p>These routes are the interactive dashboard and need a browser that runs JavaScript.</p>
<ul>{page_links}</ul>
<h2>Screenshots</h2>
<ul>{shot_links}</ul>
<p>Read-only status JSON: <a href="/audit/status">/audit/status</a></p>
</body>
</html>
"""
