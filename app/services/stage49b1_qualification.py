"""Candidate ranking and genuine qualification. Importing this module sends nothing."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from app.services.pump_bonding_curve import DECODER as BONDING_CURVE_DECODER
from app.services.pump_bonding_curve import bonding_curve_pda, decode_bonding_curve
from app.services.pumpswap_fee_config import PUMP_BONDING_CURVE_PROGRAM
from app.services.pumpswap_feeconfig_layout import (
    PUMP_FEE_PROGRAM_ID,
    decode_fee_config,
    pump_amm_fee_config_pda,
    pump_bonding_fee_config_pda,
)
from app.services.pumpswap_liquidity import PUMPSWAP_PROGRAM, SPL_TOKEN_ACCOUNT_SIZE
from app.services.pumpswap_pool_layout import inspect_pumpswap_pool_layout, pool_account_bytes
from app.services.token_account_ownership import AMM_PROGRAM_IDS, PROTOCOL_PROGRAM_IDS
from app.services.pumpswap_sdk_reference import WSOL_MINT
from app.services.solana_pda import b58encode
from app.services.stage47_continuous_agent import SEIZURE_EXTENSIONS, TRADING_CONTROL_EXTENSIONS, UNKNOWN
from app.services.stage49b1_reliability import TOKEN_PROGRAM

QUALIFICATION_SCORE_MINIMUM = 40
FRESHNESS_SECONDS = 60
# One accepted provider body may be decoded in full up to this size.
# The Stage 49B.6 fee response was 11,388 bytes, and qualification account
# batches plus RSS documents need room above the old diagnostic caps.
# 1 MiB bounds memory and each persisted row. A larger body fails closed.
MAX_PROVIDER_RESPONSE_BYTES = 1_048_576
DIAGNOSTIC_RESPONSE_CHARS = 8000
RPC_QUALIFICATION_READS = 11
RPC_POST_ENTRY_RESERVE = 3
RPC_QUALIFICATION_RECOVERY = 2
QUALIFICATION_RECOVERY_LIMIT = 2
HELIUS_QUALIFICATION_PACKAGES = 3
TRADE_OBSERVATION_CEILING = 242
DISCOVERY_JOB_PRIORITY = 32
GECKO_SOL_USD_READS = 1
GECKO_SOL_USD_FILL_REFRESHES = 3
LIQUIDITY_REFRESH_RPC = 2
EXIT_LIQUIDITY_REFRESHES = 4
EXCEPTIONAL_RESERVE_USD = Decimal("5000")
SOL_USD_URL = "https://api.geckoterminal.com/api/v2/simple/networks/solana/token_price/" + WSOL_MINT
TRADES_URL_PREFIX = "https://api.geckoterminal.com/api/v2/networks/solana/pools/"
TRADES_URL_SUFFIX = "/trades"
SYSTEM_PROGRAM = "11111111111111111111111111111111"
QUALIFY_RPC_KINDS = frozenset(
    {"security", "holders", "pool", "token_accounts", "owners", "fees", "vaults", "priority", "rent"}
)
QUALIFY_KINDS = QUALIFY_RPC_KINDS | {"sol_usd"}
BATCHED_EQUIVALENT = (
    "getMultipleAccounts carries the same account bytes or jsonParsed fields as the individual "
    "getAccountInfo reads it replaces. Ten token-account reads and five owner reads become two "
    "batched reads. The two fee-config accounts become one batched read, and the two vaults become one. "
    "Three largest-account snapshots stay separate because they are observations at different times."
)


def rank_market_observation(payload: dict[str, Any], *, retrieved_at: str | None = None) -> dict[str, Any]:
    """Score one market observation. A missing field adds nothing."""

    components: dict[str, int] = {}
    missing: list[str] = []
    price = _decimal(payload.get("price_usd"))
    reserve = _decimal(payload.get("reserve_usd"))
    if reserve is None:
        reserve = _decimal(payload.get("reserve_in_usd"))
    buys = _count(payload.get("buys"))
    sells = _count(payload.get("sells"))
    buyers = _count(payload.get("buyers"))
    provider_time = _text(payload.get("provider_observed_at"))
    if price is None:
        missing.append("price_usd")
        components["price"] = 0
    else:
        components["price"] = 5
    if reserve is None:
        missing.append("liquidity")
        components["liquidity"] = 0
    else:
        components["liquidity"] = 20 if reserve >= Decimal("500") else 0
    if buys is None or sells is None or buyers is None:
        missing.append("trade_activity")
        components["activity"] = 0
    else:
        components["activity"] = 20 if buys > sells and buyers > 1 else 0
    if provider_time is None:
        missing.append("provider_observed_at")
        components["freshness"] = 0
        components["momentum"] = 0
    else:
        components["freshness"] = 10 if _recent(provider_time, retrieved_at) else 0
        step = _decimal(payload.get("price_step"))
        components["momentum"] = 20 if step is not None and step > 1 else 0
    if payload.get("news_match") is True:
        components["news"] = 10
    else:
        missing.append("news_relevance")
        components["news"] = 0
    names = payload.get("extension_names") if isinstance(payload.get("extension_names"), list) else []
    if names:
        components["extension_risk"] = -100
    else:
        missing.append("extension_review")
        components["extension_risk"] = 0
    score = sum(components.values())
    net_buys = 0 if buys is None or sells is None else buys - sells
    return {
        "score": score,
        "components": components,
        "missing_not_scored": missing,
        "qualifies_for_rpc": score >= QUALIFICATION_SCORE_MINIMUM and components["extension_risk"] == 0,
        "missing_data_treated_as_favorable": False,
        "tie_break": {
            "reserve_usd": format(reserve, "f") if reserve is not None else "0",
            "net_buys": net_buys,
            "buyers": 0 if buyers is None else buyers,
            "pool_created_at": _text(payload.get("pool_created_at")) or "",
        },
    }


def freshness_decision(provider_observed_at: Any, retrieved_at: Any) -> dict[str, Any]:
    """Retrieval time never becomes a provider timestamp."""

    provider_time = _text(provider_observed_at)
    retrieved = _text(retrieved_at)
    if provider_time is None:
        return {
            "executable": False,
            "provider_observed_at": None,
            "retrieved_at": retrieved,
            "reason": "PROVIDER_OBSERVATION_TIME_MISSING",
            "limitation": (
                "The supported GeckoTerminal field is attributes.pool_updated_at. "
                "When it is absent, retrieval time stays a retrieval time and a changed cached payload is not an executable quote."
            ),
            "bounded_alternative": "Require pool_updated_at on the pool response and keep it inside the 60-second cache window.",
        }
    stale = retrieved is not None and not _recent(provider_time, retrieved)
    return {
        "executable": not stale,
        "provider_observed_at": provider_time,
        "retrieved_at": retrieved,
        "reason": "PROVIDER_TIMESTAMP_STALE" if stale else "PROVIDER_TIMESTAMP_PRESENT",
        "limitation": None if not stale else "pool_updated_at is older than the 60-second GeckoTerminal cache window.",
        "bounded_alternative": None,
    }


def extension_block(decoded: dict[str, Any]) -> str | None:
    """A Token-2022 header without decoded extension semantics does not pass."""

    if decoded.get("decoded") is not True:
        return None
    names = decoded.get("extension_names") if isinstance(decoded.get("extension_names"), list) else []
    if decoded.get("extension_verification_complete") is True and not names:
        return None
    if names or decoded.get("extension_verification_complete") is False:
        return "TOKEN2022_EXTENSION_SEMANTICS_NOT_VERIFIED"
    return None


def dangerous_extension_names(decoded: dict[str, Any]) -> list[str]:
    names = decoded.get("extension_names") if isinstance(decoded.get("extension_names"), list) else []
    blocked = TRADING_CONTROL_EXTENSIONS | SEIZURE_EXTENSIONS
    return sorted(str(name) for name in names if name in blocked)


def trades_endpoint(pool: str) -> str:
    return f"{TRADES_URL_PREFIX}{pool}{TRADES_URL_SUFFIX}"


def trades_endpoint_permitted(endpoint: str) -> bool:
    if not endpoint.startswith(TRADES_URL_PREFIX) or not endpoint.endswith(TRADES_URL_SUFFIX):
        return False
    pool = endpoint[len(TRADES_URL_PREFIX) : -len(TRADES_URL_SUFFIX)]
    return "/" not in pool and "?" not in pool and bool(pool)


def campaign_trade_from_body(body: dict[str, Any], *, pool: str, mint: str, retrieved_at: str) -> dict[str, Any]:
    """Use one trade's own price and block_timestamp. Retrieval time is not a market time."""

    from app.services.geckoterminal_trades import TradeInspectError, parse_block_timestamp, select_token_usd_price

    data = body.get("data") if isinstance(body, dict) else None
    items = [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []
    if not items:
        return {"accepted": False, "reason": "EMPTY_TRADES", "liquidity_from_trade": False, "executable_fill": False}
    item = items[0]
    relationships = item.get("relationships") if isinstance(item.get("relationships"), dict) else {}
    pool_rel = relationships.get("pool") if isinstance(relationships.get("pool"), dict) else {}
    pool_data = pool_rel.get("data") if isinstance(pool_rel.get("data"), dict) else {}
    reported = str(pool_data.get("id") or "")
    if reported:
        reported_pool = reported.split("_", 1)[1] if reported.startswith("solana_") else reported
        if reported_pool != pool:
            return {"accepted": False, "reason": "WRONG_POOL", "liquidity_from_trade": False, "executable_fill": False}
    attributes = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
    if attributes.get("is_anomalous") is True:
        return {"accepted": False, "reason": "ANOMALOUS_TRADE", "liquidity_from_trade": False, "executable_fill": False}
    trade_id = item.get("id") if isinstance(item.get("id"), str) and item.get("id") else None
    if trade_id is None:
        return {"accepted": False, "reason": "MISSING_TRADE_IDENTITY", "liquidity_from_trade": False, "executable_fill": False}
    try:
        price, field = select_token_usd_price(attributes, mint)
    except TradeInspectError as exc:
        return {"accepted": False, "reason": exc.reason, "liquidity_from_trade": False, "executable_fill": False}
    counterparty = attributes.get("from_token_address") if attributes.get("to_token_address") == mint else attributes.get("to_token_address")
    if counterparty != WSOL_MINT:
        return {"accepted": False, "reason": "WRONG_QUOTE", "liquidity_from_trade": False, "executable_fill": False}
    stamp = parse_block_timestamp(attributes.get("block_timestamp"))
    retrieved = parse_block_timestamp(retrieved_at)
    if stamp is None or retrieved is None:
        return {"accepted": False, "reason": "MISSING_TIMESTAMP", "liquidity_from_trade": False, "executable_fill": False}
    age = (retrieved - stamp).total_seconds()
    if age < 0:
        return {"accepted": False, "reason": "FUTURE_TIMESTAMP", "liquidity_from_trade": False, "executable_fill": False}
    if age > FRESHNESS_SECONDS:
        return {"accepted": False, "reason": "STALE_TRADE", "liquidity_from_trade": False, "executable_fill": False}
    return {
        "accepted": True,
        "reason": None,
        "price_usd": format(price, "f"),
        "price_field": field,
        "provider_observed_at": stamp.isoformat(),
        "trade_id": trade_id,
        "tx_hash": attributes.get("tx_hash"),
        "pool": pool,
        "mint": mint,
        "quote_mint": WSOL_MINT,
        "age_seconds": age,
        "liquidity_from_trade": False,
        "executable_fill": False,
    }


def rpc_configuration_capacity(maximum: int) -> dict[str, Any]:
    """One open position keeps its exit reserve. Mint screens are not qualifications."""

    package = RPC_QUALIFICATION_READS + RPC_QUALIFICATION_RECOVERY
    pre_entry = LIQUIDITY_REFRESH_RPC
    exit_reserve = EXIT_LIQUIDITY_REFRESHES * LIQUIDITY_REFRESH_RPC
    protected = pre_entry + exit_reserve + RPC_POST_ENTRY_RESERVE
    lifecycle = package + protected
    if maximum < lifecycle:
        complete = 0
        spent = 0
    else:
        complete = 1 + (maximum - lifecycle) // package
        spent = complete * package + protected
    gecko_seconds = max(258 * 12, ((258 + 4) // 5) * 60)
    rpc_seconds = maximum * 12
    return {
        "rpc_maximum": maximum,
        "complete_qualifications": complete,
        "recovery_allowance": complete * RPC_QUALIFICATION_RECOVERY,
        "preliminary_mint_screens": maximum - spent,
        "mint_screens_are_qualifications": False,
        "pre_entry_liquidity_rpc": pre_entry if complete else 0,
        "protected_liquidity_refresh_rpc": (pre_entry + exit_reserve) if complete else 0,
        "post_entry_security_rpc": RPC_POST_ENTRY_RESERVE if complete else 0,
        "exit_reserve_rpc": exit_reserve if complete else 0,
        "exit_reserve_spent_on_new_candidates": False,
        "estimated_helius_credits": "UNKNOWN",
        "credit_assumption_not_in_stored_contract": maximum,
        "provider_request_ceiling": 258 + maximum + 4,
        "fits_two_hours": max(gecko_seconds, rpc_seconds, 4 * 12) <= 7200,
        "binding_seconds": max(gecko_seconds, rpc_seconds, 4 * 12),
    }


def qualification_plan() -> dict[str, Any]:
    amm, _amm_bump = pump_amm_fee_config_pda()
    bonding, _bonding_bump = pump_bonding_fee_config_pda()
    return {
        "rpc_reads": RPC_QUALIFICATION_READS,
        "post_entry_rpc_reserve": RPC_POST_ENTRY_RESERVE,
        "gecko_sol_usd_reads": GECKO_SOL_USD_READS,
        "unbatched_complete_assessment_rpc": 29,
        "second_unbatched_assessment_fits": False,
        "batched_reads": BATCHED_EQUIVALENT,
        "fee_accounts": [amm, bonding],
        "pool_owner_before_package": True,
        "supported_pool_decoder": "inspect_pumpswap_pool_layout",
        "supported_bonding_curve_decoder": BONDING_CURVE_DECODER,
        "steps": [
            "pool_route",
            "security",
            "holders",
            "token_accounts",
            "owners",
            "fees",
            "vaults",
            "priority",
            "rent",
            "sol_usd",
            "holders",
            "holders",
        ],
    }


def discovered_pools_from_body(body: dict[str, Any], retrieved_at: str) -> list[dict[str, Any]]:
    from app.services.stage46_gecko_discovery import parse_new_pools

    parsed = parse_new_pools(body, retrieved_at=retrieved_at)
    records = [row for row in parsed.get("records") or [] if isinstance(row, dict)]
    raw_rows = body.get("data") if isinstance(body.get("data"), list) else []
    pools = []
    for index, record in enumerate(records):
        raw = raw_rows[index] if index < len(raw_rows) and isinstance(raw_rows[index], dict) else {}
        attributes = raw.get("attributes") if isinstance(raw.get("attributes"), dict) else {}
        window = record.get("transactions") if isinstance(record.get("transactions"), dict) else {}
        m5 = window.get("m5") if isinstance(window.get("m5"), dict) else {}
        pools.append(
            {
                "mint": None if record.get("base_token_mint") in (None, UNKNOWN) else record.get("base_token_mint"),
                "pool": None if record.get("pool_address") in (None, UNKNOWN) else record.get("pool_address"),
                "symbol": "" if record.get("token_symbol") in (None, UNKNOWN) else record.get("token_symbol"),
                "price_usd": None if record.get("price_usd") in (None, UNKNOWN) else record.get("price_usd"),
                "reserve_usd": None if record.get("reserve_in_usd") in (None, UNKNOWN) else record.get("reserve_in_usd"),
                "buys": m5.get("buys") if isinstance(m5.get("buys"), int) else None,
                "sells": m5.get("sells") if isinstance(m5.get("sells"), int) else None,
                "buyers": m5.get("buyers") if isinstance(m5.get("buyers"), int) else None,
                "provider_observed_at": _text(attributes.get("pool_updated_at")),
                "pool_created_at": _text(attributes.get("pool_created_at")),
                "discovery_dex": None if record.get("dex") in (None, "", UNKNOWN) else record.get("dex"),
                "retrieved_at": retrieved_at,
            }
        )
    return [row for row in pools if row.get("mint") and row.get("pool")]


def parse_multiple_accounts(body: dict[str, Any]) -> list[dict[str, Any] | None]:
    if not isinstance(body, dict) or body.get("error"):
        return []
    result = body.get("result") if isinstance(body.get("result"), dict) else {}
    value = result.get("value")
    if not isinstance(value, list):
        return []
    return [row if isinstance(row, dict) else None for row in value]


FEE_ACCOUNT_ABSENT = "FEE_ACCOUNT_ABSENT"
FEE_RESPONSE_INCOMPLETE = "FEE_RESPONSE_INCOMPLETE"
FEE_ACCOUNT_COUNT = 2


def classify_fee_response(body: dict[str, Any] | None, *, bonding_curve: bool) -> dict[str, Any]:
    """Separate a proved null fee account from incomplete or invalid fee evidence.

    Confirmed absence requires a complete JSON-RPC result whose required fee-account
    position is explicitly null. Any other defect stays unconfirmed.
    """

    if not isinstance(body, dict) or not body or diagnostic_body_is_truncated(body):
        return {"outcome": "recoverable", "reason": FEE_RESPONSE_INCOMPLETE}
    if body.get("error"):
        return {"outcome": "recoverable", "reason": "JSONRPC_ERROR"}
    result = body.get("result")
    if not isinstance(result, dict) or "value" not in result or not isinstance(result.get("value"), list):
        return {"outcome": "recoverable", "reason": FEE_RESPONSE_INCOMPLETE}
    value = result["value"]
    if len(value) != FEE_ACCOUNT_COUNT:
        return {"outcome": "invalid", "reason": "FEE_CONFIG_MISSING"}
    accounts: list[dict[str, Any] | None] = []
    for row in value:
        if row is None:
            accounts.append(None)
        elif isinstance(row, dict):
            accounts.append(row)
        else:
            return {"outcome": "invalid", "reason": "FEE_CONFIG_MISSING"}
    required = accounts[1] if bonding_curve else accounts[0]
    if required is None:
        return {"outcome": "absent", "reason": FEE_ACCOUNT_ABSENT, "accounts": accounts}
    if str(required.get("owner") or "") != PUMP_FEE_PROGRAM_ID:
        return {"outcome": "invalid", "reason": "FEE_CONFIG_MISSING", "accounts": accounts}
    return {"outcome": "present", "reason": None, "accounts": accounts}


def token_account_fields(account: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(account, dict):
        return {"decoded": False, "reason": "ACCOUNT_MISSING"}
    data = account.get("data")
    if isinstance(data, dict):
        info = data.get("parsed", {}).get("info", {}) if isinstance(data.get("parsed"), dict) else {}
        amount = info.get("tokenAmount", {}).get("amount") if isinstance(info.get("tokenAmount"), dict) else None
        return {
            "decoded": bool(info.get("owner")),
            "owner": info.get("owner"),
            "mint": info.get("mint"),
            "amount": amount,
            "executable": account.get("executable") is True,
        }
    if isinstance(data, list) and data and isinstance(data[0], str):
        try:
            raw = base64.b64decode(data[0], validate=True)
        except (ValueError, TypeError):
            return {"decoded": False, "reason": "BASE64_DECODE_FAILED"}
        if len(raw) < 72:
            return {"decoded": False, "reason": "TOKEN_ACCOUNT_TOO_SHORT"}
        return {
            "decoded": True,
            "mint": b58encode(raw[0:32]),
            "owner": b58encode(raw[32:64]),
            "amount": str(int.from_bytes(raw[64:72], "little")),
            "executable": account.get("executable") is True,
            "account_owner": str(account.get("owner") or ""),
        }
    return {"decoded": False, "reason": "UNSUPPORTED_ACCOUNT_ENCODING"}


def owner_wallet_status(account: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(account, dict):
        return {"verified": False, "reason": "OWNER_ACCOUNT_MISSING", "beneficial_ownership": UNKNOWN}
    executable = account.get("executable") is True
    program = str(account.get("owner") or "")
    if executable or program != SYSTEM_PROGRAM:
        return {
            "verified": False,
            "reason": "OWNER_IS_NOT_A_SYSTEM_WALLET",
            "beneficial_ownership": "PROGRAM_CONTROLLED" if executable else UNKNOWN,
            "executable": executable,
        }
    return {"verified": True, "reason": None, "beneficial_ownership": "WALLET_ACCOUNT", "executable": False}


def _bonding_curve_inventory_status(
    account: dict[str, Any] | None,
    address: str | None,
    *,
    mint: str | None,
    pool: str | None,
) -> dict[str, Any] | None:
    """Classify only this candidate's curve PDA. Any other address stays a wallet check."""

    if not mint or not pool or address != pool:
        return None
    try:
        derived = bonding_curve_pda(mint)
    except ValueError:
        return {
            "verified": False,
            "reason": "BONDING_CURVE_IDENTITY_MISMATCH",
            "beneficial_ownership": UNKNOWN,
            "executable": False,
        }
    if derived != pool:
        return {
            "verified": False,
            "reason": "BONDING_CURVE_IDENTITY_MISMATCH",
            "beneficial_ownership": UNKNOWN,
            "executable": False,
        }
    if not isinstance(account, dict):
        return owner_wallet_status(account)
    program = str(account.get("owner") or "")
    if account.get("executable") is True or program != PUMP_BONDING_CURVE_PROGRAM:
        status = owner_wallet_status(account)
        if status["verified"] is True:
            return {
                "verified": False,
                "reason": "WRONG_PROGRAM",
                "beneficial_ownership": UNKNOWN,
                "executable": False,
            }
        return status
    decoded = decode_bonding_curve(account, pool=pool, mint=mint)
    if decoded.get("supported") is not True:
        return {
            "verified": False,
            "reason": str(decoded.get("reason") or "UNSUPPORTED_BONDING_CURVE_LAYOUT"),
            "beneficial_ownership": UNKNOWN,
            "executable": False,
        }
    return {
        "verified": True,
        "reason": None,
        "beneficial_ownership": "BONDING_CURVE_INVENTORY",
        "executable": False,
    }


def classify_holder_owners(
    accounts: list[dict[str, Any] | None],
    addresses: list[str],
    *,
    curve_address: str | None = None,
    mint: str | None = None,
    pool: str | None = None,
) -> dict[str, Any]:
    """Verify holder wallets. Only this candidate's valid bonding-curve PDA is inventory."""

    recorded_pool = pool or curve_address
    if curve_address and pool and curve_address != pool:
        recorded_pool = None
    wallets = []
    for index, account in enumerate(accounts):
        address = addresses[index] if index < len(addresses) else None
        inventory = _bonding_curve_inventory_status(account, address, mint=mint, pool=recorded_pool)
        status = inventory if inventory is not None else owner_wallet_status(account)
        wallets.append(status)
        if status["verified"] is not True:
            return {"verified": False, "reason": status["reason"], "wallets": wallets}
    return {"verified": True, "reason": None, "wallets": wallets}


def fee_bps_from_accounts(accounts: list[dict[str, Any] | None]) -> dict[str, Any]:
    amm_address, _bump = pump_amm_fee_config_pda()
    if not accounts:
        return {"supported": False, "reason": "FEE_CONFIG_MISSING"}
    decoded = []
    for account in accounts:
        if not isinstance(account, dict) or str(account.get("owner") or "") != PUMP_FEE_PROGRAM_ID:
            decoded.append({"status": "REJECTED", "reject_reason": "WRONG_PROGRAM"})
            continue
        data = account.get("data")
        raw = None
        if isinstance(data, list) and data and isinstance(data[0], str):
            try:
                raw = base64.b64decode(data[0], validate=True)
            except (ValueError, TypeError):
                raw = None
        decoded.append(decode_fee_config(raw))
    amm = decoded[0] if decoded else {}
    fees = amm.get("fields", {}).get("flat_fees") if isinstance(amm.get("fields"), dict) else None
    if amm.get("reject_reason") or fees is None:
        return {"supported": False, "reason": amm.get("reject_reason") or "FEE_CONFIG_UNSUPPORTED", "accounts": decoded}
    return {
        "supported": True,
        "reason": None,
        "fee_bps": {"dex": int(fees.lp_fee_bps), "protocol": int(fees.protocol_fee_bps), "creator": int(fees.creator_fee_bps)},
        "fee_account": amm_address,
        "bonding_fee_config_is_not_the_swap_fee": True,
    }


def priority_samples(body: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(body, dict) or body.get("error"):
        return {"supported": False, "reason": "PRIORITY_FEE_UNAVAILABLE", "samples": []}
    result = body.get("result")
    rows = result.get("value") if isinstance(result, dict) else result
    if not isinstance(rows, list) or not rows:
        return {"supported": False, "reason": "PRIORITY_FEE_UNAVAILABLE", "samples": []}
    samples = []
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("prioritizationFee"), int) and not isinstance(row.get("prioritizationFee"), bool):
            samples.append(int(row["prioritizationFee"]))
    if not samples:
        return {"supported": False, "reason": "PRIORITY_FEE_UNAVAILABLE", "samples": []}
    if any(item > 0 for item in samples):
        return {
            "supported": False,
            "reason": "POSITIVE_SAMPLE_WITHOUT_SINGLE_POOL_COMPUTE_LIMIT",
            "samples": samples,
        }
    return {"supported": True, "reason": "ZERO_RATE_SENSITIVITY_ESTIMATE", "samples": samples}


def rent_exemption(body: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(body, dict) or body.get("error"):
        return {"supported": False, "reason": "RENT_EXEMPTION_UNAVAILABLE"}
    result = body.get("result")
    if isinstance(result, bool) or not isinstance(result, int):
        return {"supported": False, "reason": "RENT_EXEMPTION_UNAVAILABLE"}
    return {
        "supported": True,
        "reason": None,
        "lamports": result,
        "account_size": SPL_TOKEN_ACCOUNT_SIZE,
        "counted_as_permanent_cost": False,
    }


def sol_usd_from_gecko(body: dict[str, Any]) -> dict[str, Any]:
    data = body.get("data") if isinstance(body, dict) else None
    attributes = data.get("attributes") if isinstance(data, dict) else {}
    prices = attributes.get("token_prices") if isinstance(attributes, dict) else None
    raw = prices.get(WSOL_MINT) if isinstance(prices, dict) else None
    price = _decimal(raw)
    if price is None or price <= 0:
        return {"supported": False, "reason": "SOL_USD_UNAVAILABLE"}
    return {
        "supported": True,
        "reason": None,
        "sol_usd": format(price, "f"),
        "mint": WSOL_MINT,
        "provider_observed_at": None,
        "provider_time_supported": False,
    }


def rpc_context_slot(body: dict[str, Any]) -> int | None:
    result = body.get("result") if isinstance(body, dict) else None
    context = result.get("context") if isinstance(result, dict) else None
    slot = context.get("slot") if isinstance(context, dict) else None
    if isinstance(slot, bool) or not isinstance(slot, int) or slot < 0:
        return None
    return slot


def block_time_from_rpc(body: dict[str, Any]) -> str | None:
    """getBlockTime returns a Unix second. Retrieval time is not a substitute."""

    if not isinstance(body, dict) or body.get("error"):
        return None
    result = body.get("result")
    if isinstance(result, bool) or not isinstance(result, int):
        return None
    try:
        stamp = datetime.fromtimestamp(result, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return stamp.isoformat()


def _clock(value: Any) -> datetime | None:
    text = _text(value)
    if text is None:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def retrieval_is_current(retrieved_at: Any, now: Any) -> bool | None:
    """A retrieval bound is not a provider observation time."""

    retrieved = _clock(retrieved_at)
    decision = _clock(now)
    if retrieved is None or decision is None:
        return None
    age = (decision - retrieved).total_seconds()
    if age < 0:
        return False
    return age <= FRESHNESS_SECONDS


def liquidity_timestamps_compatible(evidence: dict[str, Any], now: Any) -> bool | None:
    """Vault block time is the liquidity clock. A trade timestamp is not accepted."""

    if not isinstance(evidence, dict):
        return None
    slot = evidence.get("vault_slot")
    timed_slot = evidence.get("liquidity_time_slot")
    if not isinstance(slot, int) or isinstance(slot, bool) or slot != timed_slot:
        return None
    block = _clock(evidence.get("liquidity_block_time"))
    decision = _clock(now)
    if block is None or decision is None:
        return None
    age = (decision - block).total_seconds()
    if age < 0 or age > FRESHNESS_SECONDS:
        return False
    conversion = retrieval_is_current(evidence.get("sol_usd_retrieved_at"), now)
    if conversion is None:
        return None
    if conversion is not True:
        return False
    return True


def classify_pool_owner(account: dict[str, Any] | None) -> dict[str, Any]:
    """Read the account owner. A discovery DEX name is not an owner."""

    if not isinstance(account, dict):
        return {
            "supported": False,
            "reason": "MISSING_ACCOUNT",
            "protocol": None,
            "owner": None,
            "data_len": None,
            "decoder": None,
            "owner_verified": False,
        }
    owner = str(account.get("owner") or "")
    raw = pool_account_bytes(account)
    data_len = None if raw is None else len(raw)
    if owner == PUMPSWAP_PROGRAM:
        return {
            "supported": True,
            "reason": None,
            "protocol": "pumpswap",
            "owner": owner,
            "data_len": data_len,
            "decoder": "inspect_pumpswap_pool_layout",
            "owner_verified": True,
        }
    if owner == PUMP_BONDING_CURVE_PROGRAM:
        protocol = "pump_fun_bonding_curve"
    elif owner in AMM_PROGRAM_IDS:
        protocol = str(AMM_PROGRAM_IDS[owner])
    elif owner in PROTOCOL_PROGRAM_IDS:
        protocol = str(PROTOCOL_PROGRAM_IDS[owner])
    else:
        protocol = "unknown"
    return {
        "supported": False,
        "reason": "UNSUPPORTED_POOL_PROGRAM",
        "protocol": protocol,
        "owner": owner,
        "data_len": data_len,
        "decoder": None,
        "owner_verified": bool(owner),
    }


def _bonding_curve_liquidity(
    account: dict[str, Any] | None,
    route: dict[str, Any],
    *,
    pool: str,
    mint: str,
    provider_reserve: Any,
    sol_usd: Any,
    retrieved_at: Any,
    provider_time: Any,
) -> dict[str, Any]:
    decoded = decode_bonding_curve(account, pool=pool, mint=mint)
    fields = decoded["fields"] if isinstance(decoded.get("fields"), dict) else {}
    fresh = freshness_decision(provider_time, retrieved_at)
    timestamps_compatible = None if fresh["provider_observed_at"] is None else fresh["executable"] is True
    return {
        "supported": decoded["supported"] is True,
        "reason": decoded["reason"],
        "protocol": "pump_fun_bonding_curve",
        "owner": route["owner"],
        "data_len": decoded["data_len"],
        "decoder": decoded["decoder"],
        "base_vault": None,
        "quote_vault": None,
        "base_mint_matches": fields.get("derived_bonding_curve") == pool,
        "quote_mint_is_wsol": decoded.get("quote_currency") == "SOL",
        "quote_currency": decoded.get("quote_currency"),
        "bonding_curve": fields,
        "virtual_reserves_are_withdrawable": False,
        "extra_undocumented_bytes": fields.get("undocumented_trailing_bytes", 0) if decoded["decoder"] else 0,
        "timestamps_compatible": timestamps_compatible,
        "provider_reserve_usd": provider_reserve,
        "sol_usd": sol_usd,
    }


def pool_liquidity(account: dict[str, Any] | None, *, pool: str, mint: str, provider_reserve: Any, sol_usd: Any, retrieved_at: Any, provider_time: Any) -> dict[str, Any]:
    route = classify_pool_owner(account)
    if route["protocol"] == "pump_fun_bonding_curve":
        return _bonding_curve_liquidity(account, route, pool=pool, mint=mint, provider_reserve=provider_reserve, sol_usd=sol_usd, retrieved_at=retrieved_at, provider_time=provider_time)
    if route["supported"] is not True:
        return {
            "supported": False,
            "reason": route["reason"],
            "protocol": route["protocol"],
            "owner": route["owner"],
            "data_len": route["data_len"],
            "decoder": None,
            "base_vault": None,
            "quote_vault": None,
            "base_mint_matches": False,
            "quote_mint_is_wsol": False,
            "extra_undocumented_bytes": 0,
            "timestamps_compatible": None,
            "provider_reserve_usd": provider_reserve,
            "sol_usd": sol_usd,
        }
    inspection = inspect_pumpswap_pool_layout(account, pool)
    identity = inspection.documented_identity
    base_vault = None if identity is None else identity.pool_base_token_account
    quote_vault = None if identity is None else identity.pool_quote_token_account
    base_mint = None if identity is None else identity.base_mint
    quote_mint = None if identity is None else identity.quote_mint
    fresh = freshness_decision(provider_time, retrieved_at)
    timestamps_compatible: bool | None
    if fresh["provider_observed_at"] is None:
        timestamps_compatible = None
    else:
        timestamps_compatible = fresh["executable"] is True
    return {
        "supported": inspection.reject_reason is None,
        "reason": inspection.reject_reason,
        "protocol": "pumpswap",
        "owner": route["owner"],
        "data_len": route["data_len"],
        "decoder": "inspect_pumpswap_pool_layout",
        "base_vault": base_vault,
        "quote_vault": quote_vault,
        "base_mint_matches": base_mint == mint,
        "quote_mint_is_wsol": quote_mint == WSOL_MINT,
        "extra_undocumented_bytes": inspection.extra_undocumented_bytes,
        "timestamps_compatible": timestamps_compatible,
        "provider_reserve_usd": provider_reserve,
        "sol_usd": sol_usd,
    }


def _bonding_curve_liquidity_snapshot(evidence: dict[str, Any], vaults: list[dict[str, Any]]) -> dict[str, Any]:
    """Value withdrawable quote reserves. Virtual reserves are not liquidity."""

    curve = evidence.get("bonding_curve") if isinstance(evidence.get("bonding_curve"), dict) else {}
    base = next((row for row in vaults if row.get("role") == "base"), None)
    sol = _decimal(evidence.get("sol_usd"))
    real_quote = _decimal(curve.get("real_quote_reserves"))
    real_token = curve.get("real_token_reserves")
    vault_usd = None if sol is None or real_quote is None else real_quote / Decimal("1000000000") * sol
    base_amount = None if not isinstance(base, dict) else base.get("amount")
    base_matches = str(base_amount) == str(real_token) if real_token is not None and base_amount is not None else False
    lamports = curve.get("lamports")
    lamports_cover = isinstance(lamports, int) and real_quote is not None and lamports >= int(real_quote)
    provider = _decimal(evidence.get("provider_reserve_usd"))
    return {
        "pool_identity_verified": evidence.get("pool_supported") is True and evidence.get("base_mint_matches") is True,
        "base_mint_verified": evidence.get("base_mint_matches") is True and base_matches,
        "quote_mint_verified": evidence.get("quote_mint_is_wsol") is True,
        "vault_addresses_verified": evidence.get("base_vault") not in (None, "") and base_matches and lamports_cover,
        "decimals_verified": isinstance(evidence.get("decimals"), int),
        "layout_applicable": evidence.get("pool_supported") is True,
        "timestamps_compatible": evidence.get("timestamps_compatible"),
        "reserve_valuation_supported": vault_usd is not None,
        "provider_reserve_usd": None if provider is None else format(provider, "f"),
        "vault_reserve_usd": None if vault_usd is None else format(vault_usd, "f"),
        "provider_reserve_is_not_real_liquidity": True,
        "reserve_measures_comparable": False,
        "external_reserve_authorizes_entry": False,
        "verified_liquidity_definition": "real_quote_reserves converted at sol_usd; virtual reserves, accumulated fees, and rent are excluded",
        "virtual_reserves_are_withdrawable": False,
        "real_quote_reserves": None if real_quote is None else str(int(real_quote)),
    }


def liquidity_snapshot(evidence: dict[str, Any], vaults: list[dict[str, Any]]) -> dict[str, Any]:
    if evidence.get("protocol") == "pump_fun_bonding_curve":
        return _bonding_curve_liquidity_snapshot(evidence, vaults)
    quote = next((row for row in vaults if row.get("role") == "quote"), None)
    sol = _decimal(evidence.get("sol_usd"))
    amount = _decimal(quote.get("amount") if isinstance(quote, dict) else None)
    vault_usd = None if sol is None or amount is None else amount / Decimal("1000000000") * sol
    provider = _decimal(evidence.get("provider_reserve_usd"))
    flags = {
        "pool_identity_verified": evidence.get("pool_supported") is True and evidence.get("base_mint_matches") is True,
        "base_mint_verified": evidence.get("base_mint_matches") is True,
        "quote_mint_verified": evidence.get("quote_mint_is_wsol") is True,
        "vault_addresses_verified": evidence.get("base_vault") not in (None, "") and evidence.get("quote_vault") not in (None, ""),
        "decimals_verified": isinstance(evidence.get("decimals"), int) and quote is not None and quote.get("mint") == WSOL_MINT,
        "layout_applicable": evidence.get("pool_supported") is True,
        "timestamps_compatible": evidence.get("timestamps_compatible"),
        "reserve_valuation_supported": vault_usd is not None,
        "provider_reserve_usd": None if provider is None else format(provider, "f"),
        "vault_reserve_usd": None if vault_usd is None else format(vault_usd, "f"),
    }
    return flags


def sanitized_raw_response(response: dict[str, Any]) -> dict[str, Any]:
    body = response.get("body") if isinstance(response.get("body"), dict) else {}
    error = body.get("error") if isinstance(body.get("error"), dict) else None
    encoded = _bounded(body)
    return {
        "http_status": response.get("status"),
        "jsonrpc_error": error is not None,
        "jsonrpc_error_code": None if error is None else error.get("code"),
        "body": encoded,
    }


def diagnostic_body_is_truncated(body: Any) -> bool:
    """A bounded diagnostic marker is not a provider response."""

    return isinstance(body, dict) and body.get("truncated") is True and "result" not in body and "text" not in body


def complete_provider_body(payload: dict[str, Any]) -> dict[str, Any]:
    """Return the body that decoding may use. A truncated diagnostic is not enough."""

    body = payload.get("provider_body")
    if isinstance(body, dict) and not diagnostic_body_is_truncated(body):
        return body
    raw = payload.get("raw_provider")
    raw_body = raw.get("body") if isinstance(raw, dict) else None
    if isinstance(raw_body, dict) and not diagnostic_body_is_truncated(raw_body):
        return raw_body
    return {}


def provider_body_bytes(body: Any) -> int:
    import json

    if isinstance(body, dict) and isinstance(body.get("text"), str) and set(body) <= {"text"}:
        return len(body["text"].encode("utf-8"))
    return len(json.dumps(body, default=str).encode("utf-8"))


def _bounded(body: dict[str, Any]) -> dict[str, Any]:
    import json

    text = json.dumps(body, default=str)
    if len(text) <= DIAGNOSTIC_RESPONSE_CHARS:
        return body
    return {"truncated": True, "bytes": len(text)}


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value in (None, "", UNKNOWN):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _text(value: Any) -> str | None:
    if not isinstance(value, str) or not value or value == UNKNOWN:
        return None
    return value


def _recent(provider_time: str, retrieved_at: str | None) -> bool:
    if retrieved_at is None:
        return True
    try:
        provider = datetime.fromisoformat(provider_time.replace("Z", "+00:00"))
        retrieved = datetime.fromisoformat(retrieved_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    return abs((retrieved - provider).total_seconds()) <= FRESHNESS_SECONDS


def wallet_owner_is_token_program(owner: str) -> bool:
    return owner in {TOKEN_PROGRAM, "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"}
