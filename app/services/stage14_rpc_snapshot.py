"""PumpSwap RPC snapshot pipeline. PAPER_ONLY.

Stage 14 is mocked HTTP only. Stage 15 may perform live JSON-RPC when the
Stage 15 approval is supplied. Does not use SolanaRpcClient retries.
Each JSON-RPC POST is one ledger attempt. Never an executable quote.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from app.config import Settings, get_settings
from app.services.onchain_observation import compose_onchain_observation
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    PUMPSWAP_PROGRAM,
    WSOL_MINT,
    assemble_onchain_liquidity,
    decode_pumpswap_pool,
    evaluate_slot_observation_age,
)
from app.services.pumpswap_pair_identity import CHAIN_SOLANA, assemble_pair_identity
from app.services.pumpswap_quote_simulation import simulate_pumpswap_round_trip
from app.services.pumpswap_sell_impact import DOCUMENTED_LP_FEE_BPS, DOCUMENTED_PROTOCOL_FEE_BPS
from app.timeutil import as_utc, utc_now

STAGE14_APPROVAL = "CONFIRM_STAGE14_MOCKED_RPC_SNAPSHOT"
STAGE15_APPROVAL = "CONFIRM_STAGE15_LIVE_PUMPSWAP_RPC"
MAX_RPC_ATTEMPTS_ATOMIC = 2
MAX_RPC_ATTEMPTS_DISCOVERY = 3
MAX_RETRIES = 0
ALLOWED_METHODS = frozenset({"getMultipleAccounts", "getBlockTime"})
USER_AGENT = "MEME-HUNTER-AI/0.1 (paper-trading research; stage14-rpc-snapshot)"


class Stage14Error(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class OneShotJsonRpc:
    """Synchronous JSON-RPC POST. Zero retries. No redirects."""

    url: str
    timeout_seconds: float = 15.0
    connect_timeout_seconds: float = 5.0
    transport: httpx.BaseTransport | None = None
    calls: list[str] = field(default_factory=list)
    attempts: int = 0
    _client: httpx.Client | None = None

    def __enter__(self) -> OneShotJsonRpc:
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(self.timeout_seconds, connect=self.connect_timeout_seconds),
            "follow_redirects": False,
            "headers": {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
        }
        if self.transport is not None:
            kwargs["transport"] = self.transport
        self._client = httpx.Client(**kwargs)
        return self

    def __exit__(self, *exc: object) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def post_once(self, method: str, params: list[Any]) -> dict[str, Any]:
        if method not in ALLOWED_METHODS:
            raise Stage14Error("METHOD_NOT_ALLOWED", f"Refusing RPC method {method}.")
        if self._client is None:
            raise Stage14Error("CLIENT", "JSON-RPC client is not started.")
        self.attempts += 1
        self.calls.append(method)
        retrieved = utc_now()
        payload = {"jsonrpc": "2.0", "id": self.attempts, "method": method, "params": params}
        try:
            response = self._client.post(self.url, json=payload)
        except httpx.TimeoutException:
            return {
                "ok": False,
                "error": "TIMEOUT",
                "http_status": 408,
                "method": method,
                "rpc_result": None,
                "retrieved_at": retrieved,
            }
        except httpx.HTTPError as exc:
            return {
                "ok": False,
                "error": str(exc),
                "http_status": None,
                "method": method,
                "rpc_result": None,
                "retrieved_at": retrieved,
            }
        if response.status_code in {301, 302, 303, 307, 308}:
            return {
                "ok": False,
                "error": "REDIRECT_REFUSED",
                "http_status": response.status_code,
                "method": method,
                "rpc_result": None,
                "retrieved_at": retrieved,
            }
        try:
            body = response.json()
        except ValueError:
            body = None
        if response.status_code != 200:
            return {
                "ok": False,
                "error": f"HTTP_{response.status_code}",
                "http_status": response.status_code,
                "method": method,
                "rpc_result": body,
                "retrieved_at": retrieved,
            }
        if not isinstance(body, dict):
            return {
                "ok": False,
                "error": "MALFORMED_RPC",
                "http_status": 200,
                "method": method,
                "rpc_result": body,
                "retrieved_at": retrieved,
            }
        if body.get("error"):
            return {
                "ok": False,
                "error": "RPC_ERROR",
                "http_status": 200,
                "method": method,
                "rpc_result": body,
                "retrieved_at": retrieved,
            }
        return {
            "ok": True,
            "error": None,
            "http_status": 200,
            "method": method,
            "rpc_result": body.get("result"),
            "retrieved_at": retrieved,
        }


def safety_preflight(settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    failures: list[str] = []
    if settings.paper_auto_entry_enabled:
        failures.append("paper_auto_entry_enabled")
    if settings.paper_auto_exit_enabled:
        failures.append("paper_auto_exit_enabled")
    if settings.paper_auto_trading:
        failures.append("paper_auto_trading")
    if float(settings.paper_max_quote_age_seconds) != 60.0:
        failures.append("paper_max_quote_age_seconds_changed")
    return {
        "ok": not failures,
        "failures": failures,
        "quote_age_seconds": settings.paper_max_quote_age_seconds,
        "paper_fee_bps": settings.paper_fee_bps,
        "paper_slippage_bps": settings.paper_slippage_bps,
        "scheduler_started_this_process": False,
        "fastapi_lifespan_started": False,
        "wallet_operations": False,
        "live_solana_rpc": False,
        "production_writes": False,
        "env_modified": False,
        "security_scan": False,
        "note": "Stage 14 uses MockTransport only. SolanaRpcClient retries are not used.",
    }


def _empty_report(preflight: dict[str, Any], *, max_attempts: int) -> dict[str, Any]:
    return {
        "preflight": preflight,
        "http_attempts": 0,
        "max_rpc_attempts": max_attempts,
        "retries": MAX_RETRIES,
        "rpc_methods": [],
        "provider_request_issued": False,
        "recovered_from_ledger": False,
        "live_solana_rpc": False,
        "production_writes": False,
        "paper_quote_created": False,
        "buy_sell": False,
        "scheduler": False,
        "security_scan": False,
        "executable_quote": False,
        "cross_request_discovery": False,
        "accounts_share_one_http_envelope": False,
        "block_time_is_separate_http": True,
        "retrieval_time_is_not_observation_time": True,
    }


def _calls_from_ledger(record: dict[str, Any]) -> list[dict[str, Any]]:
    payload = record.get("payload")
    if isinstance(payload, dict) and isinstance(payload.get("calls"), list):
        return list(payload["calls"])
    return []


def _serialize_call(raw: dict[str, Any]) -> dict[str, Any]:
    retrieved = raw.get("retrieved_at")
    return {
        "ok": raw.get("ok"),
        "error": raw.get("error"),
        "http_status": raw.get("http_status"),
        "method": raw.get("method"),
        "rpc_result": raw.get("rpc_result"),
        "retrieved_at": retrieved.isoformat() if isinstance(retrieved, datetime) else retrieved,
        "addresses": raw.get("addresses"),
        "kind": raw.get("kind"),
    }


def _parse_accounts(result: Any) -> tuple[int | None, list[Any], datetime | None]:
    if not isinstance(result, dict):
        return None, [], None
    slot = None
    context = result.get("context")
    if isinstance(context, dict) and context.get("slot") is not None:
        try:
            slot = int(context["slot"])
        except (TypeError, ValueError):
            slot = None
    value = result.get("value")
    accounts = value if isinstance(value, list) else []
    return slot, accounts, None


def _hydrate_call(call: dict[str, Any]) -> dict[str, Any]:
    retrieved = call.get("retrieved_at")
    if isinstance(retrieved, str):
        try:
            retrieved = datetime.fromisoformat(retrieved)
        except ValueError:
            retrieved = None
    out = dict(call)
    out["retrieved_at"] = retrieved
    return out


def _observation_public(obs: Any) -> dict[str, Any]:
    payload = asdict(obs)
    for key in ("slot_observed_at", "retrieved_at"):
        value = payload.get(key)
        payload[key] = value.isoformat() if hasattr(value, "isoformat") else value
    payload["executable_quote"] = False
    payload["identity_is_current_execution_guarantee"] = False
    return payload


def _complete(calls: list[dict[str, Any]], *, discovery: bool) -> bool:
    methods = [str(item.get("method")) for item in calls]
    if any(not item.get("ok") for item in calls):
        return True
    if discovery:
        return methods.count("getMultipleAccounts") >= 2 and "getBlockTime" in methods
    return "getMultipleAccounts" in methods and "getBlockTime" in methods


def run_stage14_rpc_snapshot(
    *,
    approval: str,
    ledger_path: Path | str | None,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    allow_network: bool = False,
    pool_address: str = GATO_POOL,
    expected_base_mint: str = GATO_MINT,
    expected_quote_mint: str = WSOL_MINT,
    expected_chain: str = CHAIN_SOLANA,
    snapshot_addresses: list[str] | None = None,
    now: datetime | None = None,
    report_hook: Callable[[dict[str, Any]], None] | None = None,
    quote_in_ui: Decimal | None = None,
    lp_fee_bps: int | None = DOCUMENTED_LP_FEE_BPS,
    protocol_fee_bps: int | None = DOCUMENTED_PROTOCOL_FEE_BPS,
    creator_fee_bps: int | None = None,
    virtual_quote_reserves: int | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    preflight = safety_preflight(settings)
    discovery = snapshot_addresses is None
    max_attempts = MAX_RPC_ATTEMPTS_DISCOVERY if discovery else MAX_RPC_ATTEMPTS_ATOMIC
    report = _empty_report(preflight, max_attempts=max_attempts)
    report.update(
        {
            "pool_address": pool_address,
            "expected_base_mint": expected_base_mint,
            "expected_quote_mint": expected_quote_mint,
            "expected_chain": expected_chain,
            "expected_program": PUMPSWAP_PROGRAM,
        }
    )
    live = approval == STAGE15_APPROVAL
    if approval not in {STAGE14_APPROVAL, STAGE15_APPROVAL}:
        report["aborted"] = "APPROVAL_REQUIRED"
        return report
    if live:
        if allow_network and transport is not None:
            report["aborted"] = "LIVE_RPC_MIXED_TRANSPORT"
            return report
        if not allow_network and transport is None:
            report["aborted"] = "TRANSPORT_REQUIRED"
            return report
    else:
        if allow_network:
            report["aborted"] = "LIVE_RPC_DISABLED"
            return report
        if transport is None:
            report["aborted"] = "TRANSPORT_REQUIRED"
            return report
    if not preflight["ok"]:
        report["aborted"] = "PREFLIGHT_FAILED"
        return report
    if ledger_path is None:
        report["aborted"] = "LEDGER_REQUIRED"
        return report
    if expected_chain.strip().lower() != CHAIN_SOLANA:
        report["aborted"] = "WRONG_CHAIN"
        return report
    if snapshot_addresses is not None and len(snapshot_addresses) != 5:
        report["aborted"] = "INVALID_ADDRESS_SET"
        return report

    ledger = IsolatedRequestLedger(Path(ledger_path), max_attempts=max_attempts)
    try:
        record = ledger.load()
    except LedgerError as exc:
        report["aborted"] = exc.code
        report["http_attempts"] = None
        report["ledger_error"] = exc.message
        return report

    calls = [_hydrate_call(item) for item in _calls_from_ledger(record)]
    report["http_attempts"] = int(record["attempt_count"])
    rpc_url = settings.solana_rpc_url
    host = (urlparse(rpc_url).hostname or "").lower()
    report["rpc_host"] = host
    report["rpc_url"] = rpc_url
    report["live_solana_rpc"] = bool(live and allow_network and transport is None)
    expected_host = host
    if live and allow_network and transport is None:
        if not expected_host:
            report["aborted"] = "HOST_NOT_ALLOWED"
            return report
        if urlparse(rpc_url).scheme not in {"https", "http"}:
            report["aborted"] = "HOST_NOT_ALLOWED"
            return report

    issued = False
    if not _complete(calls, discovery=discovery):
        try:
            with OneShotJsonRpc(
                url=rpc_url,
                timeout_seconds=float(settings.solana_rpc_timeout_seconds),
                transport=transport,
            ) as client:
                calls, issued = _fill_calls(
                    client,
                    ledger=ledger,
                    rpc_url=rpc_url,
                    existing=calls,
                    discovery=discovery,
                    pool_address=pool_address,
                    snapshot_addresses=snapshot_addresses,
                )
        except LedgerError as exc:
            report["aborted"] = exc.code
            report["http_attempts"] = int(ledger.load()["attempt_count"])
            report["ledger_error"] = exc.message
            report["provider_request_issued"] = False
            return report

    report["http_attempts"] = int(ledger.load()["attempt_count"])
    report["rpc_methods"] = [str(item.get("method")) for item in calls]
    report["provider_request_issued"] = issued
    report["recovered_from_ledger"] = (not issued) and bool(calls)
    report["cross_request_discovery"] = discovery
    if report_hook is not None:
        report_hook(report)
    return _finalize(
        report,
        calls=calls,
        pool_address=pool_address,
        expected_base_mint=expected_base_mint,
        expected_quote_mint=expected_quote_mint,
        expected_chain=expected_chain,
        snapshot_addresses=snapshot_addresses,
        settings=settings,
        now=now,
        quote_in_ui=quote_in_ui,
        lp_fee_bps=lp_fee_bps,
        protocol_fee_bps=protocol_fee_bps,
        creator_fee_bps=creator_fee_bps,
        virtual_quote_reserves=virtual_quote_reserves,
    )


def _fill_calls(
    client: OneShotJsonRpc,
    *,
    ledger: IsolatedRequestLedger,
    rpc_url: str,
    existing: list[dict[str, Any]],
    discovery: bool,
    pool_address: str,
    snapshot_addresses: list[str] | None,
) -> tuple[list[dict[str, Any]], bool]:
    calls = list(existing)
    issued = False

    def need(method: str, *, kind: str) -> bool:
        return not any(item.get("method") == method and item.get("kind") == kind for item in calls)

    def issue(method: str, params: list[Any], *, kind: str, addresses: list[str] | None = None) -> dict[str, Any]:
        nonlocal issued
        ledger.reserve_attempt(url=rpc_url, preserve_payload=True)
        raw = client.post_once(method, params)
        raw["kind"] = kind
        raw["addresses"] = addresses
        issued = True
        serialized = _serialize_call(raw)
        prior = _calls_from_ledger(ledger.load())
        ledger.record_response(
            {
                "ok": raw["ok"],
                "error": raw["error"],
                "http_status": raw["http_status"],
                "payload": {"kind": "stage14_rpc", "calls": prior + [serialized]},
                "retrieved_at": raw["retrieved_at"],
            }
        )
        return _hydrate_call(serialized)

    if discovery and need("getMultipleAccounts", kind="discovery"):
        raw = issue(
            "getMultipleAccounts",
            [[pool_address], {"encoding": "jsonParsed", "commitment": "confirmed"}],
            kind="discovery",
            addresses=[pool_address],
        )
        calls.append(raw)
        if not raw.get("ok"):
            return calls, issued

    addresses = list(snapshot_addresses or [])
    if discovery:
        disc = next((item for item in calls if item.get("kind") == "discovery"), None)
        if disc is None or not disc.get("ok"):
            return calls, issued
        slot, accounts, _ = _parse_accounts(disc.get("rpc_result"))
        del slot
        pool_account = accounts[0] if accounts else None
        if pool_account is None:
            return calls, issued
        try:
            decoded = decode_pumpswap_pool(pool_account, pool_address)
        except Exception:
            return calls, issued
        addresses = [
            pool_address,
            decoded.pool_base_token_account,
            decoded.pool_quote_token_account,
            decoded.base_mint,
            decoded.quote_mint,
        ]

    if need("getMultipleAccounts", kind="snapshot"):
        raw = issue(
            "getMultipleAccounts",
            [addresses, {"encoding": "jsonParsed", "commitment": "confirmed"}],
            kind="snapshot",
            addresses=addresses,
        )
        calls.append(raw)
        if not raw.get("ok"):
            return calls, issued

    snap = next((item for item in calls if item.get("kind") == "snapshot"), None)
    if snap is not None and snap.get("ok") and need("getBlockTime", kind="block_time"):
        slot, _accounts, _ = _parse_accounts(snap.get("rpc_result"))
        if slot is None:
            return calls, issued
        raw = issue("getBlockTime", [int(slot)], kind="block_time")
        calls.append(raw)
    return calls, issued


def _finalize(
    report: dict[str, Any],
    *,
    calls: list[dict[str, Any]],
    pool_address: str,
    expected_base_mint: str,
    expected_quote_mint: str,
    expected_chain: str,
    snapshot_addresses: list[str] | None,
    settings: Settings,
    now: datetime | None,
    quote_in_ui: Decimal | None,
    lp_fee_bps: int | None,
    protocol_fee_bps: int | None,
    creator_fee_bps: int | None,
    virtual_quote_reserves: int | None,
) -> dict[str, Any]:
    evaluate_at = as_utc(now) or utc_now()
    failed = next((item for item in calls if not item.get("ok") and not item.get("skipped")), None)
    if failed is not None:
        report["rpc_error"] = failed.get("error")
        report["reject_reason"] = failed.get("error")
        report["freshness_class"] = None
        report["executable_quote"] = False
        return report

    discovery = next((item for item in calls if item.get("kind") == "discovery"), None)
    snap = next((item for item in calls if item.get("kind") == "snapshot"), None)
    time_call = next((item for item in calls if item.get("kind") == "block_time"), None)
    if snap is None:
        report["reject_reason"] = "MISSING_ACCOUNT"
        report["executable_quote"] = False
        return report

    snapshot_slot, accounts, _ = _parse_accounts(snap.get("rpc_result"))
    while len(accounts) < 5:
        accounts.append(None)
    discovery_slot = None
    if discovery is not None:
        discovery_slot, _, _ = _parse_accounts(discovery.get("rpc_result"))
        report["cross_request_discovery"] = True
        report["accounts_share_one_http_envelope"] = False
        report["discovery_slot"] = discovery_slot
        report["snapshot_slot"] = snapshot_slot
        if discovery_slot is not None and snapshot_slot is not None and discovery_slot != snapshot_slot:
            report["slot_relationship"] = "CROSS_REQUEST_DIFFERENT_SLOTS"
        else:
            report["slot_relationship"] = "CROSS_REQUEST_ADDRESS_DISCOVERY_ONLY"
    else:
        report["accounts_share_one_http_envelope"] = True
        report["snapshot_slot"] = snapshot_slot
        report["slot_relationship"] = "ATOMIC_FIVE_ACCOUNTS"

    retrieved = snap.get("retrieved_at")
    if isinstance(retrieved, str):
        try:
            retrieved = datetime.fromisoformat(retrieved)
        except ValueError:
            retrieved = evaluate_at
    retrieved = as_utc(retrieved) or evaluate_at

    block_time = None
    if time_call is not None and not time_call.get("skipped"):
        raw_time = time_call.get("rpc_result")
        if raw_time is not None:
            try:
                block_time = int(raw_time)
            except (TypeError, ValueError):
                block_time = None
    report["context_slot"] = snapshot_slot
    report["block_time"] = block_time
    report["retrieved_at"] = retrieved.isoformat()
    observed, age, freshness_reason, basis = evaluate_slot_observation_age(
        block_time=block_time,
        now=evaluate_at,
        settings=settings,
    )
    report["slot_observed_at"] = observed.isoformat() if observed is not None else None
    report["observation_age_seconds"] = age
    report["freshness_basis"] = basis
    report["freshness_reject"] = freshness_reason

    pool_account, base_vault, quote_vault, base_mint, quote_mint = accounts[:5]
    mapping_error = None
    if snapshot_addresses is not None and pool_account is not None:
        try:
            decoded = decode_pumpswap_pool(pool_account, pool_address)
            expected = list(snapshot_addresses)
            actual = [
                pool_address,
                decoded.pool_base_token_account,
                decoded.pool_quote_token_account,
                decoded.base_mint,
                decoded.quote_mint,
            ]
            if actual != expected:
                mapping_error = "INCONSISTENT_ACCOUNT_SET"
        except Exception as exc:
            mapping_error = getattr(exc, "reason", None) or "INVALID_ACCOUNT_DATA"

    identity = assemble_pair_identity(
        pool_address=pool_address,
        expected_base_mint=expected_base_mint,
        expected_quote_mint=expected_quote_mint,
        expected_chain=expected_chain,
        pool_account=pool_account,
        base_vault_account=base_vault,
        quote_vault_account=quote_vault,
        base_mint_account=base_mint,
        quote_mint_account=quote_mint,
        context_slot=snapshot_slot,
        block_time=block_time,
        now=evaluate_at,
        settings=settings,
    )
    reserves = assemble_onchain_liquidity(
        pool_address=pool_address,
        expected_base_mint=expected_base_mint,
        expected_quote_mint=expected_quote_mint,
        pool_account=pool_account,
        base_vault_account=base_vault,
        quote_vault_account=quote_vault,
        base_mint_account=base_mint,
        quote_mint_account=quote_mint,
        context_slot=snapshot_slot,
        block_time=block_time,
        now=evaluate_at,
        settings=settings,
        retrieved_at=retrieved,
    )
    if mapping_error:
        identity.status = "REJECTED"
        identity.reject_reason = mapping_error
        reserves.status = "REJECTED"
        reserves.reject_reason = mapping_error
    if identity.reject_reason == "INVALID_ACCOUNT_DATA" and pool_account is not None:
        owner = str(pool_account.get("owner") or "")
        if owner == PUMPSWAP_PROGRAM:
            identity.reject_reason = "UNSUPPORTED_POOL_VERSION"
            identity.errors.append("Pool discriminator or layout is not the documented PumpSwap Pool account.")

    observation = compose_onchain_observation(
        identity=identity,
        reserves=reserves,
        expected_mint=expected_base_mint,
        expected_pool=pool_address,
        expected_quote_mint=expected_quote_mint,
        settings=settings,
        now=evaluate_at,
        identity_certificate_ref="stage14_same_snapshot",
    )
    observation.executable_quote = False
    observation.identity_is_current_execution_guarantee = False
    observation.details["get_block_time_is_separate_http"] = True
    observation.details["http_retrieval_is_not_observation_time"] = True
    observation.details["block_time_is_slot_estimate_not_last_write"] = True
    report["identity_status"] = identity.status
    report["identity_reject"] = identity.reject_reason
    report["reserve_status"] = reserves.status
    report["reserve_reject"] = reserves.reject_reason
    report["observation"] = _observation_public(observation)
    report["verification_status"] = observation.verification_status
    report["reject_reason"] = (
        observation.reject_reasons[0]
        if observation.reject_reasons
        else identity.reject_reason or reserves.reject_reason
    )
    report["executable_quote"] = False

    spend = quote_in_ui if quote_in_ui is not None else Decimal("0.01")
    simulation = simulate_pumpswap_round_trip(
        observation,
        quote_in_ui=spend,
        settings=settings,
        now=evaluate_at,
        lp_fee_bps=lp_fee_bps,
        protocol_fee_bps=protocol_fee_bps,
        creator_fee_bps=creator_fee_bps,
        virtual_quote_reserves=virtual_quote_reserves,
    )
    report["simulation"] = {
        "status": simulation.status,
        "reject_reason": simulation.reject_reason,
        "executable_quote": False,
        "pool_trading_fees": simulation.pool_trading_fees,
        "price_impact": simulation.price_impact,
        "slippage_allowance": simulation.slippage_allowance,
        "network_fee": simulation.network_fee,
        "priority_fee": simulation.priority_fee,
        "total_entry_cost": simulation.total_entry_cost,
        "total_exit_cost": simulation.total_exit_cost,
        "round_trip_break_even": simulation.round_trip_break_even,
        "paper_fee_bps_unchanged": settings.paper_fee_bps,
        "paper_slippage_bps_unchanged": settings.paper_slippage_bps,
    }
    report["buy_sell"] = False
    report["paper_quote_created"] = False
    return report
