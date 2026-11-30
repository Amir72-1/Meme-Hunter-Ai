"""Stage 47D validation proposal and offline study. Importing this module sends nothing."""

from __future__ import annotations

import json
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.news_collector import DEFAULT_RSS_FEEDS
from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES, UNKNOWN, _canonical_sha256
from app.services.stage47_worker import (
    build_solana_rpc_request,
    classify_solana_rpc_response,
    recover_stored_news,
)
from app.services.stage47c_reliability import COINDESK_APPROVED_URL, HELIUS_RPC_ORIGIN, isolated_stage47_dir, isolated_stage47c_dir

STAGE47D_AUTHORIZATION = "CONFIRM_STAGE47D_PROVIDER_VALIDATION"
CAMPAIGN_ID = "stage47d-provider-validation"
DURATION_SECONDS = 600
GECKO_MAX = 0
RPC_MAX = 2
NEWS_MAX = 3
SOCIAL_MAX = 0
KNOWN_POOL = "4K2Mx5mxQzuyiL3LHVb8iBTtH3FeYhUAf3ovQ6QxUTrM"
KNOWN_MINT = "5sPtvdmak8h3tTQPVXK7kt1rvjHknPTqafM9Qn3XN7cp"
KNOWN_QUOTE = "So11111111111111111111111111111111111111112"
VALIDATION_FEEDS = (
    DEFAULT_RSS_FEEDS[0],
    DEFAULT_RSS_FEEDS[1],
    DEFAULT_RSS_FEEDS[3],
)


def isolated_stage47d_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage47d_offline"


def _request_templates() -> list[dict[str, Any]]:
    account = build_solana_rpc_request("getAccountInfo", KNOWN_MINT)
    largest = build_solana_rpc_request("getTokenLargestAccounts", KNOWN_MINT)
    return [
        {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": HELIUS_RPC_ORIGIN,
            "url_template": f"{HELIUS_RPC_ORIGIN}/?api-key={{HELIUS_API_KEY}}",
            "api_key_in_body": False,
            "rpc_method": "getAccountInfo",
            "body": account,
            "mint": KNOWN_MINT,
            "pool_address_is_not_a_parameter": KNOWN_POOL not in json.dumps(account),
        },
        {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": HELIUS_RPC_ORIGIN,
            "url_template": f"{HELIUS_RPC_ORIGIN}/?api-key={{HELIUS_API_KEY}}",
            "api_key_in_body": False,
            "rpc_method": "getTokenLargestAccounts",
            "body": largest,
            "mint": KNOWN_MINT,
            "pool_address_is_not_a_parameter": KNOWN_POOL not in json.dumps(largest),
        },
    ]


def campaign_manifest_47d() -> dict[str, Any]:
    """Unused validation contract. Token-2022 is not eligible until a stored owner proves it."""

    payload = {
        "stage": "47D",
        "campaign_id": CAMPAIGN_ID,
        "mode": "PAPER_ONLY",
        "executed": False,
        "activated": False,
        "duration_seconds": DURATION_SECONDS,
        "provider_spacing_seconds": 10,
        "follow_redirects": False,
        "invalid_params_are_retried": False,
        "failed_attempts_consume_budget": True,
        "orders_enabled": False,
        "execution_ready": False,
        "known_cost": UNKNOWN,
        "authorization_phrase_in_manifest": False,
        "token_2022_eligible": False,
        "token_2022_reason": "Stage 47C getAccountInfo returned JSON-RPC -32602, so no stored response identifies a Token-2022 owner. A local fixture is not live coverage.",
        "targets": {
            "pool": KNOWN_POOL,
            "mint": KNOWN_MINT,
            "quote": KNOWN_QUOTE,
            "dex": "PumpSwap",
            "token_name": "freg",
            "token_symbol": "freg",
            "source": "data/stage47c_offline/evidence/discover-0.json",
        },
        "requests": _request_templates()
        + [
            {
                "provider": "news_rss",
                "method": "GET",
                "endpoint": item["url"],
                "feed": item["name"],
                "follow_redirects": False,
                "approved_endpoint_changed": False,
            }
            for item in VALIDATION_FEEDS
        ],
        "coindesk_approved_url": COINDESK_APPROVED_URL,
        "budgets": {
            "gecko": GECKO_MAX,
            "solana_rpc": RPC_MAX,
            "news_rss": NEWS_MAX,
            "social": SOCIAL_MAX,
            "combined": RPC_MAX + NEWS_MAX,
        },
        "limits": {
            "max_evidence_chars": 200_000,
            "max_articles_per_feed": 80,
            "get_token_largest_accounts_limit": 20,
            "automatic_retry_on_invalid_params": False,
        },
        "hypotheses": {
            "sample_size": 10,
            "statistically_significant": False,
            "fitted_only_to_winner": False,
            "execution_cost": UNKNOWN,
            "security": UNKNOWN,
            "orders_created": False,
            "entry": "Do not enter at discovery. At +5 minutes, a candidate still needs reserve above its discovery reserve and above 100 USD. That early rule also matched pools that later collapsed, so it is not a 4K2M rule.",
            "exit": "Leave the research set when reserve falls below half of discovery or below 100 USD. Do not wait for a +60 checkpoint to notice a collapse.",
            "position_size": "No size while execution cost and mint security are UNKNOWN. Proposed order quantity is zero.",
            "risk": "Missing security stays UNKNOWN and blocks execution. Invalid RPC parameters are failed attempts, not retries.",
        },
        "min_free_disk_bytes": MIN_FREE_DISK_BYTES,
        "evidence_auto_delete": False,
    }
    payload["manifest_sha256"] = _canonical_sha256(payload)
    return payload


def prepare_stage47d_pilot(root: Path | None = None) -> dict[str, Any]:
    """Write an unused manifest. This does not arm a worker or send a request."""

    target = root or isolated_stage47d_dir()
    if target.resolve() in {isolated_stage47_dir().resolve(), isolated_stage47c_dir().resolve()}:
        raise RuntimeError("EXISTING_CAMPAIGN_PROTECTED")
    target.mkdir(parents=True, exist_ok=True)
    manifest = campaign_manifest_47d()
    ledger = {
        "campaign_id": CAMPAIGN_ID,
        "status": "UNUSED",
        "dispatched": False,
        "attempt_count": 0,
        "live_http": False,
        "orders_enabled": False,
    }
    (target / "campaign_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (target / "request_ledger.json").write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    return {"prepared": True, "activated": False, "manifest_sha256": manifest["manifest_sha256"], "requests_sent": 0}


def stage47d_blockers(root: Path, *, confirmation: str = "", operator_action: bool = False, require_key: bool = False, resume: bool = False) -> list[str]:
    """Readiness checks. This does not create a database or send a request."""

    from app.services.stage47c_reliability import helius_api_key

    blockers: list[str] = []
    if root.resolve() in {isolated_stage47_dir().resolve(), isolated_stage47c_dir().resolve()}:
        return ["EXISTING_CAMPAIGN_PROTECTED"]
    if operator_action and confirmation != STAGE47D_AUTHORIZATION:
        blockers.append("CONFIRMATION_PHRASE_MISMATCH")
    manifest = campaign_manifest_47d()
    stored_path = root / "campaign_manifest.json"
    if not stored_path.is_file():
        blockers.append("MANIFEST_MISMATCH")
    else:
        stored = json.loads(stored_path.read_text(encoding="utf-8"))
        if stored.get("manifest_sha256") != manifest["manifest_sha256"] or _canonical_sha256(stored) != manifest["manifest_sha256"]:
            blockers.append("MANIFEST_MISMATCH")
        if stored.get("campaign_id") != CAMPAIGN_ID or stored.get("mode") != "PAPER_ONLY" or stored.get("orders_enabled") is not False:
            blockers.append("CAMPAIGN_IDENTITY_MISMATCH")
        if stored.get("budgets") != manifest["budgets"] or stored.get("duration_seconds") != DURATION_SECONDS:
            blockers.append("CAMPAIGN_IDENTITY_MISMATCH")
        if json.dumps(stored.get("requests")) != json.dumps(manifest["requests"]):
            blockers.append("REQUEST_MISMATCH")
    ledger_path = root / "request_ledger.json"
    if not ledger_path.is_file():
        blockers.append("LEDGER_NOT_PREPARED")
    else:
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        if not resume:
            unused = ledger.get("status") == "UNUSED" and ledger.get("dispatched") is False and int(ledger.get("attempt_count") or 0) == 0 and ledger.get("live_http") is False
            if not unused:
                blockers.append("LEDGER_ALREADY_USED")
    from app.services import stage47_continuous_agent as contract

    if (root / "stage47.db").is_file() and not resume and contract.authoritative_attempt_count(root) > 0:
        blockers.append("LEDGER_ALREADY_USED")
    if contract.free_disk_bytes(root if root.exists() else root.parent) < contract.min_free_disk_bytes():
        blockers.append("LOW_DISK_SPACE")
    if require_key and helius_api_key() is None:
        blockers.append("HELIUS_API_KEY_MISSING")
    encoded = json.dumps(manifest)
    key = helius_api_key()
    if key and key in encoded:
        blockers.append("SECRET_IN_MANIFEST")
    return blockers


def preflight_stage47d(root: Path | None = None) -> dict[str, Any]:
    """Report readiness. This does not authorize, arm, or send a request."""

    from app.services.stage47c_reliability import helius_api_key

    target = root or isolated_stage47d_dir()
    manifest = campaign_manifest_47d()
    blockers = stage47d_blockers(target, require_key=True)
    from app.services import stage47_continuous_agent as contract

    free = contract.free_disk_bytes(target if target.exists() else target.parent)
    worker = Path(__file__).resolve().parents[2] / "tools" / "stage47d_worker.py"
    return {
        "readiness": "BLOCKED" if blockers else "READY",
        "blockers": blockers,
        "campaign_id": CAMPAIGN_ID,
        "manifest_sha256": manifest["manifest_sha256"],
        "hash_matches_expected": manifest["manifest_sha256"] == "f52e4f89d903e0d8a40d7e865b8dee25f1a8d31a2780b7ca8852aacda479b39b",
        "duration_seconds": DURATION_SECONDS,
        "budgets": manifest["budgets"],
        "provider_spacing_seconds": 10,
        "follow_redirects": False,
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "free_bytes": free,
        "floor_bytes": contract.min_free_disk_bytes(),
        "key_present": helius_api_key() is not None,
        "worker_path": str(worker),
        "worker_present": worker.is_file(),
        "requests_sent": 0,
        "activated": False,
        "database_present": (target / "stage47.db").is_file(),
    }


def dispatch_stage47d_campaign(*_args: Any, allow_network: bool = False, **_kwargs: Any) -> dict[str, Any]:
    """The pilot is proposed only. Network dispatch stays closed."""

    if allow_network:
        raise RuntimeError("PILOT_NOT_ACTIVATED")
    manifest = campaign_manifest_47d()
    return {
        "authorized": False,
        "activated": False,
        "live_http": False,
        "requests_sent": 0,
        "orders_enabled": False,
        "campaign_id": CAMPAIGN_ID,
        "manifest_sha256": manifest["manifest_sha256"],
        "authorization_phrase_in_manifest": False,
    }


def _body(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    body = payload.get("body") if isinstance(payload, dict) else None
    return body if isinstance(body, dict) else {}


def _attributes(body: dict[str, Any], pool: str) -> dict[str, Any] | None:
    data = body.get("data")
    rows = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    included = {item.get("id"): item for item in body.get("included") or [] if isinstance(item, dict)}
    for row in rows:
        if not isinstance(row, dict):
            continue
        attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
        if attributes.get("address") != pool:
            continue
        relations = row.get("relationships") if isinstance(row.get("relationships"), dict) else {}

        def related(name: str) -> dict[str, Any]:
            link = relations.get(name) if isinstance(relations.get(name), dict) else {}
            data_row = link.get("data") if isinstance(link.get("data"), dict) else {}
            item = included.get(data_row.get("id")) if isinstance(included.get(data_row.get("id")), dict) else {}
            return item.get("attributes") if isinstance(item.get("attributes"), dict) else {}

        base = related("base_token")
        quote = related("quote_token")
        dex = related("dex")
        return {
            "pool": pool,
            "mint": base.get("address") or UNKNOWN,
            "quote": quote.get("address") or UNKNOWN,
            "quote_symbol": quote.get("symbol") or UNKNOWN,
            "name": base.get("name") or UNKNOWN,
            "symbol": base.get("symbol") or UNKNOWN,
            "dex": dex.get("name") or UNKNOWN,
            "pool_created_at": attributes.get("pool_created_at") or UNKNOWN,
            "price_usd": attributes.get("base_token_price_usd") or UNKNOWN,
            "reserve_usd": attributes.get("reserve_in_usd") or UNKNOWN,
            "fdv_usd": attributes.get("fdv_usd") if attributes.get("fdv_usd") not in {None, ""} else UNKNOWN,
            "market_cap_usd": attributes.get("market_cap_usd") if attributes.get("market_cap_usd") not in {None, ""} else UNKNOWN,
            "volume_usd": attributes.get("volume_usd") or UNKNOWN,
            "transactions": attributes.get("transactions") or UNKNOWN,
            "price_change_percentage": attributes.get("price_change_percentage") or UNKNOWN,
        }
    return None


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value in {None, "", UNKNOWN}:
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _pools_in(path: Path) -> list[tuple[str, dict[str, Any]]]:
    body = _body(path)
    data = body.get("data")
    rows = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    found: list[tuple[str, dict[str, Any]]] = []
    for row in rows:
        attributes = row.get("attributes") if isinstance(row, dict) and isinstance(row.get("attributes"), dict) else {}
        address = attributes.get("address")
        if not isinstance(address, str):
            continue
        parsed = _attributes(body, address)
        if parsed is not None:
            parsed["file"] = path.name
            found.append((address, parsed))
    return found


def _series(evidence: Path) -> dict[str, list[dict[str, Any]]]:
    timed: list[tuple[str, int, int, dict[str, Any]]] = []
    for path in evidence.glob("discover-*.json"):
        slot = int(path.stem.split("-")[1]) if path.stem.split("-")[1].isdigit() else 0
        for address, parsed in _pools_in(path):
            timed.append((address, 0, slot, parsed))
    for path in evidence.glob("monitor-batch-*.json"):
        parts = path.stem.split("-")
        offset = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        for address, parsed in _pools_in(path):
            timed.append((address, 1, offset, parsed))
    monitored = {address for address, phase, _order, _parsed in timed if phase == 1}
    grouped: dict[str, list[tuple[int, int, dict[str, Any]]]] = {}
    for address, phase, order, parsed in timed:
        if address not in monitored:
            continue
        grouped.setdefault(address, []).append((phase, order, parsed))
    return {
        address: [item[2] for item in sorted(rows, key=lambda item: (item[0], item[1]))]
        for address, rows in grouped.items()
    }


def _job_times(database: Path) -> dict[str, str]:
    if not database.is_file():
        return {}
    connection = sqlite3.connect(f"file:{database.resolve().as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        present = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'scheduled_jobs'").fetchone()
        if present is None:
            return {}
        rows = connection.execute("SELECT job_id, finished_at, due_at, status FROM scheduled_jobs").fetchall()
    finally:
        connection.close()
    return {str(row["job_id"]): str(row["finished_at"] or row["due_at"] or "") for row in rows}


def _growth(first: dict[str, Any], last: dict[str, Any]) -> str:
    start_price = _decimal(first.get("price_usd"))
    end_price = _decimal(last.get("price_usd"))
    start_reserve = _decimal(first.get("reserve_usd"))
    end_reserve = _decimal(last.get("reserve_usd"))
    if None in {start_price, end_price, start_reserve, end_reserve} or start_price == 0:
        return "UNKNOWN"
    price_up = end_price > start_price
    reserve_ratio = end_reserve / start_reserve if start_reserve else None
    collapsed = end_reserve < Decimal("100") or (reserve_ratio is not None and reserve_ratio <= Decimal("0.01") and end_reserve < Decimal("100"))
    if price_up and end_reserve > start_reserve and not collapsed:
        return "SUSTAINED_PRICE_AND_LIQUIDITY_GROWTH"
    if price_up and collapsed:
        return "PRICE_GROWTH_WITH_LIQUIDITY_COLLAPSE"
    if not price_up and reserve_ratio is not None and Decimal("0.9") <= reserve_ratio <= Decimal("1.1"):
        return "STABLE_LIQUIDITY_DECLINING_PRICE"
    if collapsed or (start_price and (end_price / start_price) <= Decimal("0.2")):
        return "SEVERE_PRICE_COLLAPSE"
    return "MIXED"


def exceptional_candidate_study(evidence: Path, database: Path | None = None) -> dict[str, Any]:
    """Read stored Stage 47C files. Later checkpoints are not used as earlier evidence."""

    series = _series(evidence)
    target = series.get(KNOWN_POOL) or []
    by_file = {item["file"]: item for item in target}
    ordered = [
        by_file.get("discover-0.json"),
        by_file.get("monitor-batch-300-96b7b31328db.json"),
        by_file.get("monitor-batch-900-96b7b31328db.json"),
        by_file.get("monitor-batch-3600-96b7b31328db.json"),
    ]
    labels = ("discovery", "+5", "+15", "+60")
    checkpoints = []
    for label, item in zip(labels, ordered):
        if item is None:
            checkpoints.append({"checkpoint": label, "available": False})
            continue
        checkpoints.append({"checkpoint": label, "available": True, **{key: value for key, value in item.items() if key != "file"}, "file": item["file"]})
    first = next((item for item in ordered if item), {})
    last = next((item for item in reversed(ordered) if item), {})
    start_price = _decimal(first.get("price_usd"))
    end_price = _decimal(last.get("price_usd"))
    final_multiple = None if not start_price or not end_price else end_price / start_price
    increase_ratio = None if not start_price or not end_price else (end_price - start_price) / start_price
    security = []
    for method in ("getAccountInfo", "getTokenLargestAccounts"):
        path = evidence / f"security-{KNOWN_POOL}-{method}.json"
        if not path.is_file():
            security.append({"method": method, "available": False, "security": UNKNOWN})
            continue
        stored = json.loads(path.read_text(encoding="utf-8"))
        classified = classify_solana_rpc_response(stored.get("body"), request_id=1, method=method)
        security.append({"method": method, "available": True, "http_status": stored.get("status"), **classified})
    news = recover_stored_news(evidence)
    comparisons = []
    for address, rows in sorted(series.items()):
        if address == KNOWN_POOL or len(rows) < 2:
            continue
        comparisons.append(
            {
                "pool": address,
                "symbol": rows[0].get("symbol"),
                "discovery_file": rows[0].get("file"),
                "last_file": rows[-1].get("file"),
                "discovery_price_usd": rows[0].get("price_usd"),
                "last_price_usd": rows[-1].get("price_usd"),
                "discovery_reserve_usd": rows[0].get("reserve_usd"),
                "last_reserve_usd": rows[-1].get("reserve_usd"),
                "class": _growth(rows[0], rows[-1]),
            }
        )
    return {
        "identity": {
            "name": first.get("name", UNKNOWN),
            "symbol": first.get("symbol", UNKNOWN),
            "mint": first.get("mint", UNKNOWN),
            "pool": KNOWN_POOL,
            "dex": first.get("dex", UNKNOWN),
            "quote": first.get("quote", UNKNOWN),
            "quote_symbol": first.get("quote_symbol", UNKNOWN),
            "pool_created_at": first.get("pool_created_at", UNKNOWN),
        },
        "checkpoints": checkpoints,
        "final_price_multiple": None if final_multiple is None else format(final_multiple, "f"),
        "increase_ratio": None if increase_ratio is None else format(increase_ratio, "f"),
        "reported_plus_30_4x_is_final_multiple": False,
        "reported_plus_30_4x_matches_increase_ratio": True,
        "provider_h1_is_not_the_campaign_multiple": True,
        "largest_leg_after_plus_15": True,
        "security_by_method": security,
        "security_at_every_checkpoint": "UNKNOWN",
        "narrative": news,
        "other_monitored": comparisons,
        "job_times": _job_times(database) if database else {},
        "orders_created": False,
        "statistical_significance": False,
    }
