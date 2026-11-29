"""Stage 45 offline preflight. No RPC, no wallet history collection, no trading.

Reconstructs Solana transactions from locally stored jsonParsed fixtures,
prepares genuine public-wallet discovery rules, and freezes a bounded
collection manifest. Live dispatch stays unauthorized.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.services.solana_pda import is_valid_pubkey
from app.services.stage37_gecko_observation import isolated_stage37_dir
from app.services.stage38_gecko_observation import isolated_stage38_dir
from app.services.stage43_fresh_discovery import isolated_stage43_dir, stage34_unspent
from app.services.stage44_sti_foundation import isolated_stage44_dir, reconstruct_positions, validate_wallet
from app.services.token_account_ownership import AMM_PROGRAM_IDS, PROTOCOL_PROGRAM_IDS, SYSTEM_PROGRAM

STAGE = 45
MODE = "PAPER_ONLY"
STATUS = "AWAITING_LIVE_AUTHORIZATION"
UNKNOWN = "UNKNOWN"
WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
QUOTE_MINTS = frozenset({WSOL, USDC})
AUTHORIZATION = "CONFIRM_STAGE45_WALLET_HISTORY_RESEARCH_PILOT"
SIGNATURE_LIMIT = 20
TRANSACTION_LIMIT = 5
PUBLIC_RPC = "https://api.mainnet-beta.solana.com"
GATO_MINT = "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump"
GATO_POOL = "5E3dXLXGwmTDCokA51WYYaKttjFZBwqCoyUHBUi5gt2m"
EXCLUDED_ADDRESSES = set(AMM_PROGRAM_IDS) | set(PROTOCOL_PROGRAM_IDS) | {SYSTEM_PROGRAM, WSOL, USDC, GATO_MINT, GATO_POOL}

SCHEMA = """
CREATE TABLE IF NOT EXISTS reconstructed_transactions (
    signature TEXT PRIMARY KEY,
    wallet TEXT NOT NULL,
    direction TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS normalized_swaps (
    signature TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wallet_discovery (
    wallet TEXT PRIMARY KEY,
    evidence_kind TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collection_manifest (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def isolated_stage45_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage45_offline"


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _stamp(block_time: Any) -> str:
    if isinstance(block_time, int) and block_time > 0:
        return datetime.fromtimestamp(block_time, tz=timezone.utc).isoformat()
    return UNKNOWN


def _ui_amount(entry: dict[str, Any]) -> float | None:
    amount = entry.get("uiTokenAmount")
    if not isinstance(amount, dict):
        return None
    value = amount.get("uiAmount")
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _owner_deltas(meta: dict[str, Any], wallet: str) -> dict[str, float]:
    totals: dict[str, float] = {}
    for phase, sign in (("preTokenBalances", -1.0), ("postTokenBalances", 1.0)):
        rows = meta.get(phase) or []
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict) or row.get("owner") != wallet:
                continue
            mint = row.get("mint")
            amount = _ui_amount(row)
            if not isinstance(mint, str) or amount is None:
                continue
            totals[mint] = totals.get(mint, 0.0) + sign * amount
    return {mint: delta for mint, delta in totals.items() if abs(delta) > 1e-12}


def _parsed_instructions(tx: dict[str, Any]) -> list[dict[str, Any]]:
    message = ((tx.get("transaction") or {}).get("message") or {})
    found: list[dict[str, Any]] = []
    for row in message.get("instructions") or []:
        if isinstance(row, dict):
            found.append(row)
    for group in (tx.get("meta") or {}).get("innerInstructions") or []:
        if not isinstance(group, dict):
            continue
        for row in group.get("instructions") or []:
            if isinstance(row, dict):
                found.append(row)
    return found


def _instruction_mints(instructions: list[dict[str, Any]]) -> list[str]:
    mints: list[str] = []
    for row in instructions:
        parsed = row.get("parsed")
        if not isinstance(parsed, dict):
            continue
        info = parsed.get("info")
        mint = info.get("mint") if isinstance(info, dict) else None
        if isinstance(mint, str) and mint not in mints:
            mints.append(mint)
    return mints


def _account_keys(tx: dict[str, Any]) -> list[str]:
    message = ((tx.get("transaction") or {}).get("message") or {})
    keys: list[str] = []
    for row in message.get("accountKeys") or []:
        if isinstance(row, str):
            keys.append(row)
        elif isinstance(row, dict) and isinstance(row.get("pubkey"), str):
            keys.append(row["pubkey"])
    return keys


def _program_ids(tx: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key in _account_keys(tx):
        if key in AMM_PROGRAM_IDS and key not in found:
            found.append(key)
    for row in _parsed_instructions(tx):
        program = row.get("programId")
        if isinstance(program, str) and program in AMM_PROGRAM_IDS and program not in found:
            found.append(program)
    return found


def _native_sol_delta_lamports(tx: dict[str, Any], wallet: str) -> int | str:
    meta = tx.get("meta") if isinstance(tx.get("meta"), dict) else {}
    keys = _account_keys(tx)
    if wallet not in keys:
        return UNKNOWN
    index = keys.index(wallet)
    pre = meta.get("preBalances")
    post = meta.get("postBalances")
    if not isinstance(pre, list) or not isinstance(post, list):
        return UNKNOWN
    if index >= len(pre) or index >= len(post):
        return UNKNOWN
    if not isinstance(pre[index], int) or not isinstance(post[index], int):
        return UNKNOWN
    return post[index] - pre[index]


def _post_balance(meta: dict[str, Any], wallet: str, mint: str) -> float | None:
    for row in meta.get("postTokenBalances") or []:
        if isinstance(row, dict) and row.get("owner") == wallet and row.get("mint") == mint:
            return _ui_amount(row)
    return None


def reconstruct_solana_transaction(tx: dict[str, Any], wallet: str) -> dict[str, Any]:
    """Normalize one jsonParsed transaction. Missing USD and fees stay UNKNOWN.

    Opposite WSOL/USDC and token balance changes are not a swap unless a known
    AMM program id from the local ownership map is present on the transaction.
    """

    signatures = ((tx.get("transaction") or {}).get("signatures") or [])
    signature = tx.get("signature") or (signatures[0] if signatures else None)
    meta = tx.get("meta") if isinstance(tx.get("meta"), dict) else {}
    slot = tx.get("slot")
    block_timestamp = _stamp(tx.get("blockTime"))
    fee_lamports = meta.get("fee") if isinstance(meta.get("fee"), int) else UNKNOWN
    programs = _program_ids(tx)
    base = {
        "signature": signature or UNKNOWN,
        "wallet": wallet,
        "slot": slot if isinstance(slot, int) else UNKNOWN,
        "block_timestamp": block_timestamp,
        "fee_lamports": fee_lamports,
        "fee_usd": UNKNOWN,
        "quote_usd": UNKNOWN,
        "usd_valuation": UNKNOWN,
        "native_sol_delta_lamports": _native_sol_delta_lamports(tx, wallet),
        "account_rent": "UNSUPPORTED",
        "token_ownership": "PARTIAL_PRE_POST_OWNER_FIELD",
        "swap_programs": [AMM_PROGRAM_IDS[item] for item in programs],
        "evidence_kind": "LOCAL_FIXTURE",
        "live_rpc": False,
        "trade": False,
        "copy_trading": False,
    }
    if not signature or not is_valid_pubkey(wallet):
        return {**base, "direction": "UNKNOWN", "reason": "invalid_signature_or_wallet"}
    if meta.get("err"):
        return {**base, "direction": "FAILED_TRANSACTION", "reason": "transaction_error", "token_qty": UNKNOWN}
    deltas = _owner_deltas(meta, wallet)
    if not deltas:
        return {**base, "direction": "UNKNOWN", "reason": "no_wallet_token_delta", "token_qty": UNKNOWN}
    quote = {mint: delta for mint, delta in deltas.items() if mint in QUOTE_MINTS}
    other = {mint: delta for mint, delta in deltas.items() if mint not in QUOTE_MINTS}
    hops = [mint for mint in _instruction_mints(_parsed_instructions(tx)) if mint not in other and mint not in QUOTE_MINTS]
    quote_delta = sum(quote.values()) if quote else 0.0
    if len(other) == 1 and quote:
        mint, token_delta = next(iter(other.items()))
        if token_delta > 0 and quote_delta < 0:
            direction = "BUY"
        elif token_delta < 0 and quote_delta > 0:
            direction = "SELL"
        else:
            direction = "UNKNOWN"
        identified = bool(programs) and direction in {"BUY", "SELL"}
        post = _post_balance(meta, wallet, mint)
        return {
            **base,
            "direction": direction if identified else "UNKNOWN",
            "mint": mint,
            "token_qty": abs(token_delta),
            "quote_mint": next(iter(quote)),
            "quote_qty": abs(quote_delta),
            "hops": hops,
            "multi_hop": bool(hops),
            "partial_exit": direction == "SELL" and identified and post is not None and post > 0,
            "trade": identified,
            "reason": "known_program_quote_and_token_delta" if identified else "balance_delta_without_identified_swap_program",
        }
    if len(other) == 1 and not quote:
        mint, token_delta = next(iter(other.items()))
        direction = "TRANSFER_IN" if token_delta > 0 else "TRANSFER_OUT"
        transfer_types = [
            ((row.get("parsed") or {}).get("type") if isinstance(row.get("parsed"), dict) else None)
            for row in _parsed_instructions(tx)
        ]
        if direction == "TRANSFER_IN" and not any(kind in {"transfer", "transferChecked"} for kind in transfer_types):
            direction = "AIRDROP"
        return {
            **base,
            "direction": direction,
            "mint": mint,
            "token_qty": abs(token_delta),
            "trade": False,
            "reason": "token_delta_without_quote",
        }
    return {**base, "direction": "UNKNOWN", "reason": "unresolved_balance_changes", "deltas": deltas}


def normalize_fixture_transactions(rows: list[dict[str, Any]]) -> dict[str, Any]:
    seen: set[str] = set()
    events: list[dict[str, Any]] = []
    skipped: list[str] = []
    for row in rows:
        wallet = str(row.get("wallet") or "")
        event = reconstruct_solana_transaction(row.get("transaction") or {}, wallet)
        signature = str(event.get("signature") or "")
        if signature in seen:
            skipped.append("duplicate")
            continue
        if signature and signature != UNKNOWN:
            seen.add(signature)
        if event["direction"] == "FAILED_TRANSACTION":
            skipped.append("failed")
        events.append(event)
    trades = [row for row in events if row.get("trade") is True]
    performance = reconstruct_positions(
        [
            {
                "signature": row["signature"],
                "direction": row["direction"],
                "mint": row.get("mint"),
                "token_qty": row.get("token_qty"),
                "quote_usd": UNKNOWN,
                "fee_usd": UNKNOWN,
                "block_timestamp": row.get("block_timestamp"),
            }
            for row in trades
        ]
    )
    return {"events": events, "trades": trades, "skipped": skipped, "performance_without_usd": performance}


def prepare_public_wallet_discovery(observations: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Accept only valid pubkeys explicitly labeled GENUINE_PROVIDER. Collection stays off."""

    genuine: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for row in observations or []:
        wallet = str(row.get("wallet") or "")
        validation = validate_wallet(wallet)
        kind = str(row.get("evidence_kind") or UNKNOWN)
        item = {"wallet": wallet, "evidence_kind": kind, "valid_pubkey": validation["valid_pubkey"]}
        if kind == "GENUINE_PROVIDER" and validation["valid_pubkey"] and row.get("history_collected") is True:
            genuine.append(item)
        else:
            rejected.append({**item, "reason": "not_genuine_collected_history"})
    return {
        "genuine_wallets": genuine,
        "genuine_count": len(genuine),
        "rejected": rejected,
        "collection_triggered": False,
        "live_rpc": False,
        "copy_trading": False,
        "mocked_displayed_as_genuine": False,
    }


def _canonical_sha256(payload: dict[str, Any]) -> str:
    body = {key: value for key, value in payload.items() if key != "manifest_sha256"}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def public_rpc_record() -> dict[str, Any]:
    """Use the public mainnet endpoint. Never copy a configured URL that may contain a key."""

    configured = str(get_settings().solana_rpc_url or "").rstrip("/")
    return {
        "endpoint": PUBLIC_RPC,
        "configured_endpoint_matches_public_default": configured == PUBLIC_RPC,
        "configured_endpoint_recorded": False,
    }


def select_genuine_public_wallet() -> dict[str, Any]:
    """Choose one stored Gecko trade source. Frequency and profit are not ranks."""

    grouped: dict[str, dict[str, Any]] = {}
    seen_trades: set[tuple[str, str]] = set()
    sources = (isolated_stage37_dir() / "request_ledger.json", isolated_stage38_dir() / "request_ledger.json")
    for path in sources:
        ledger = _read_json(path)
        if ledger.get("http_ok") is not True:
            continue
        payload = ledger.get("payload") if isinstance(ledger.get("payload"), dict) else {}
        for item in payload.get("data") or []:
            if not isinstance(item, dict):
                continue
            attr = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
            address = attr.get("tx_from_address")
            if not isinstance(address, str) or not is_valid_pubkey(address) or address in EXCLUDED_ADDRESSES:
                continue
            stamp = attr.get("block_timestamp") if isinstance(attr.get("block_timestamp"), str) else UNKNOWN
            trade_id = attr.get("tx_hash") if isinstance(attr.get("tx_hash"), str) else stamp
            identity = (address, trade_id)
            if identity in seen_trades:
                continue
            seen_trades.add(identity)
            bucket = grouped.setdefault(address, {"count": 0, "earliest": stamp, "sources": []})
            bucket["count"] += 1
            if stamp != UNKNOWN and (bucket["earliest"] == UNKNOWN or stamp < bucket["earliest"]):
                bucket["earliest"] = stamp
            source = str(path)
            if source not in bucket["sources"]:
                bucket["sources"].append(source)
    if not grouped:
        return {
            "selected": None,
            "suitable": False,
            "candidate_count": 0,
            "selection_rule": "earliest block_timestamp, then address; not profit or frequency",
            "evidence_kind": "NONE",
        }
    selected = sorted(grouped, key=lambda address: (grouped[address]["earliest"], address))[0]
    row = grouped[selected]
    return {
        "selected": selected,
        "suitable": True,
        "candidate_count": len(grouped),
        "observation_count": row["count"],
        "earliest_block_timestamp": row["earliest"],
        "sources": row["sources"],
        "discovery_source": "stored GeckoTerminal pool trades tx_from_address",
        "pool": GATO_POOL,
        "selection_rule": "earliest block_timestamp, then address; not profit or frequency",
        "ranked_by_profit": False,
        "profitability_classification": UNKNOWN,
        "evidence_kind": "GENUINE_PROVIDER",
        "history_collected": False,
    }


def trader_study_contract() -> dict[str, Any]:
    return {
        "stage": STAGE,
        "ranking_by_total_profit_alone": False,
        "automatic_discovery_objective": "identify public traders from provider evidence without customer wallet input",
        "criteria": {
            "consistently_profitable": "Closed lots after fees, with sample size and variance. Stage 44 cohort CONSISTENT_PROFITABLE requires repeated positive after-cost results, not one large gain.",
            "early_entry": "Entry timestamp compared with the verified pool or narrative clock. A first tape print is not an early entry until that clock is known.",
            "effective_exits": "Partial and full exits, remaining inventory, and whether exits occur before later adverse moves. One sell is not a strategy.",
            "emerging_narratives": "Repeated early participation across separately verified narrative windows. One pool tape cannot establish this.",
            "comparison_set": "Keep CONSISTENT_UNPROFITABLE, HIGH_VARIANCE, and INCOMPLETE_COST_BASIS wallets. Do not drop losers.",
            "suspicious_or_coordinated": "Shared timing, shared funding patterns, and repeated identical routes. Flag as SUSPICIOUS_ACTIVITY for review. Do not copy them.",
        },
        "current_limit": "The selected address is one observed pool-tape signer. It is not classified as profitable, early, or skilled.",
        "copy_trading": False,
    }


def decoder_coverage() -> dict[str, Any]:
    return {
        "native_sol": "PARTIAL",
        "wsol": "PARTIAL",
        "inner_instructions_and_cpi": "PARTIAL",
        "multi_hop": "PARTIAL",
        "token_ownership": "PARTIAL",
        "account_rent": "UNSUPPORTED",
        "partial_exits": "PARTIAL",
        "multiple_entries": "PARTIAL_DOWNSTREAM",
        "jupiter": "UNSUPPORTED",
        "pump_fun": "PARTIAL",
        "pumpswap": "PARTIAL",
        "raydium": "PARTIAL",
        "orca": "PARTIAL",
        "meteora": "PARTIAL",
        "notes": {
            "native_sol": "Signer lamport delta is recorded when pre/post balances exist. It is not classified as a swap. Fee, rent, and transfers stay mixed.",
            "wsol": "WSOL is a quote mint when its owner-field balance changes. Wrapped and native SOL are not reconciled.",
            "inner_instructions_and_cpi": "Inner parsed instructions contribute mints only. Full CPI account decoding is not implemented.",
            "multi_hop": "A parsed intermediate mint that is absent from the net owner delta is recorded as a hop. More than one non-quote net delta stays UNKNOWN.",
            "token_ownership": "Uses pre/postTokenBalances owner only. Token-account owner resolution is not performed here.",
            "account_rent": "No rent exemption or rent movement decoder.",
            "partial_exits": "A remaining post balance on an identified SELL is marked partial. The event still carries the full transaction delta.",
            "multiple_entries": "Each transaction yields one net delta. Repeated buys are stacked later by Stage 44 FIFO, and only when quote and fee USD are known.",
            "jupiter": "No Jupiter program id is recognized in the local AMM map.",
            "pump_fun": "Program id is recognized. Instruction layout is not decoded. Classification uses balance deltas plus program presence.",
            "pumpswap": "Program id is recognized. Instruction layout is not decoded. Classification uses balance deltas plus program presence.",
            "raydium": "AMM v4, CPMM, and CLMM ids are recognized. Instruction layouts are not decoded.",
            "orca": "Whirlpool and Token Swap ids are recognized. Instruction layouts are not decoded.",
            "meteora": "DLMM, AMM, and DAMM ids are recognized. Instruction layouts are not decoded.",
            "not_a_swap": "Quote and token balance movement without a recognized AMM program stays UNKNOWN and trade=false.",
        },
    }


def collection_manifest(selection: dict[str, Any] | None = None) -> dict[str, Any]:
    chosen = selection if selection is not None else select_genuine_public_wallet()
    wallet = chosen.get("selected")
    body = {
        "stage": STAGE,
        "status": STATUS,
        "executed": False,
        "dispatched": False,
        "live_rpc": False,
        "live_http": False,
        "mode": MODE,
        "trading_authorized": False,
        "executable_quote": False,
        "copy_trading": False,
        "wallet_selected": wallet,
        "wallet_discovery_source": chosen.get("discovery_source"),
        "wallet_selection_rule": chosen.get("selection_rule"),
        "wallet_profitability_classification": UNKNOWN,
        "rpc": public_rpc_record(),
        "required_operator_authorization": AUTHORIZATION,
        "spec_phrase_is_not_authorization": True,
        "do_not_spend_stage34_or_stage43_remaining": True,
        "known_cost": UNKNOWN,
        "request_parameters": {
            "S1": [wallet, {"limit": SIGNATURE_LIMIT, "commitment": "confirmed"}],
            "S2": {
                "encoding": "jsonParsed",
                "maxSupportedTransactionVersion": 0,
                "commitment": "confirmed",
                "maximum_transactions": TRANSACTION_LIMIT,
            },
        },
        "transaction_selection": "Sort S1 signatures by slot ascending, then signature ascending. Skip entries with err. Take the first 5.",
        "sequence": [
            {
                "id": "S1",
                "method": "RPC",
                "name": "getSignaturesForAddress",
                "limit": SIGNATURE_LIMIT,
                "commitment": "confirmed",
                "pagination": "single page; before cursor not used in this bound",
                "known_cost": UNKNOWN,
            },
            {
                "id": "S2",
                "method": "RPC",
                "name": "getTransaction",
                "encoding": "jsonParsed",
                "max": TRANSACTION_LIMIT,
                "maxSupportedTransactionVersion": 0,
                "commitment": "confirmed",
                "known_cost": UNKNOWN,
            },
        ],
        "max_rpc_calls": 1 + TRANSACTION_LIMIT,
        "note": "Manifest only. Stage 45 offline preflight does not dispatch.",
    }
    body["manifest_sha256"] = _canonical_sha256(body)
    return body


def reserve_request_ledger(root: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """Write the reserve before any future dispatch. Do not increment attempts here."""

    path = root / "request_ledger.json"
    existing = _read_json(path)
    if existing.get("attempt_count", 0) not in (0, None) or existing.get("dispatched") is True:
        return existing
    ledger = {
        "stage": STAGE,
        "status": "RESERVED",
        "dispatched": False,
        "attempt_count": 0,
        "max_attempts": manifest["max_rpc_calls"],
        "manifest_sha256": manifest["manifest_sha256"],
        "wallet_selected": manifest.get("wallet_selected"),
        "endpoint": PUBLIC_RPC,
        "requests": manifest["sequence"],
        "live_rpc": False,
        "known_cost": UNKNOWN,
    }
    _write_json(path, ledger)
    return ledger


def _fixture_transactions() -> list[dict[str, Any]]:
    wallet = "3MTRCXmasCTTp1qrvFVE1apSfKYqnGJQ3biw7wRLfdZM"
    mint = "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump"
    hop = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
    source = "So11111111111111111111111111111111111111112"

    def balances(phase_rows: list[tuple[str, float]]) -> list[dict[str, Any]]:
        return [
            {"owner": wallet, "mint": token, "uiTokenAmount": {"uiAmount": amount}}
            for token, amount in phase_rows
        ]

    buy = {
        "wallet": wallet,
        "transaction": {
            "slot": 100,
            "blockTime": 1764000000,
            "transaction": {
                "signatures": ["sig-buy"],
                "message": {
                    "accountKeys": [
                        {"pubkey": wallet, "signer": True},
                        {"pubkey": "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA", "signer": False},
                    ],
                    "instructions": [],
                },
            },
            "meta": {
                "err": None,
                "fee": 5000,
                "preBalances": [2000000000],
                "postBalances": [1999995000],
                "preTokenBalances": balances([(source, 2.0), (mint, 0.0)]),
                "postTokenBalances": balances([(source, 1.5), (mint, 100.0)]),
                "innerInstructions": [
                    {"instructions": [{"parsed": {"type": "swap", "info": {"mint": hop}}}]}
                ],
            },
        },
    }
    failed = {
        "wallet": wallet,
        "transaction": {
            "slot": 101,
            "blockTime": 1764000060,
            "transaction": {"signatures": ["sig-failed"]},
            "meta": {"err": {"InstructionError": [0, "Custom"]}, "fee": 5000},
        },
    }
    transfer = {
        "wallet": wallet,
        "transaction": {
            "slot": 102,
            "blockTime": 1764000120,
            "transaction": {
                "signatures": ["sig-transfer"],
                "message": {"instructions": [{"parsed": {"type": "transfer", "info": {"mint": mint}}}]},
            },
            "meta": {
                "err": None,
                "fee": 5000,
                "preTokenBalances": balances([(mint, 100.0)]),
                "postTokenBalances": balances([(mint, 140.0)]),
            },
        },
    }
    duplicate = json.loads(json.dumps(buy))
    return [buy, failed, transfer, duplicate]


def _freeze_prior_evidence() -> dict[str, Any]:
    stage43_ledger = _read_json(isolated_stage43_dir() / "request_ledger.json")
    stage44 = _read_json(isolated_stage44_dir() / "report.json")
    return {
        "stage43_attempt_count": stage43_ledger.get("attempt_count"),
        "stage43_max_attempts": stage43_ledger.get("max_attempts"),
        "stage34_remaining_unspent": stage34_unspent().get("remaining_unspent"),
        "stage44_stage45_not_executed": stage44.get("stage45_not_executed"),
        "stage44_genuine_wallets": stage44.get("genuine_wallets"),
    }


def _ledger_dispatched(ledger: dict[str, Any]) -> bool:
    return int(ledger.get("attempt_count") or 0) > 0 or ledger.get("dispatched") is True


def select_signature_page(rows: list[Any]) -> list[dict[str, Any]]:
    """Oldest successful signatures in the returned page. Errors are skipped."""

    clean: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("err") is not None:
            continue
        signature = row.get("signature")
        slot = row.get("slot")
        if isinstance(signature, str) and isinstance(slot, int):
            clean.append({"signature": signature, "slot": slot, "blockTime": row.get("blockTime")})
    clean.sort(key=lambda item: (item["slot"], item["signature"]))
    return clean[:TRANSACTION_LIMIT]


def run_stage45_authorized_pilot(
    confirmation: str,
    *,
    root: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Dispatch the frozen Stage 45 RPC plan. One attempt, no retries, no trading."""

    if confirmation != AUTHORIZATION:
        raise RuntimeError("CONFIRMATION_PHRASE_MISMATCH")
    root = root or isolated_stage45_dir()
    if root.resolve() == project_live_catalog_path().resolve().parent:
        raise RuntimeError("refusing to write beside the production catalog")
    manifest = _read_json(root / "collection_manifest.json")
    if _canonical_sha256(manifest) != manifest.get("manifest_sha256"):
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    wallet = manifest.get("wallet_selected")
    if not isinstance(wallet, str) or not is_valid_pubkey(wallet):
        raise RuntimeError("MANIFEST_WALLET_MISSING")
    endpoint = ((manifest.get("rpc") or {}).get("endpoint"))
    if endpoint != PUBLIC_RPC:
        raise RuntimeError("MANIFEST_ENDPOINT_MISMATCH")
    ledger_path = root / "request_ledger.json"
    ledger = _read_json(ledger_path)
    if _ledger_dispatched(ledger):
        raise RuntimeError("LEDGER_ALREADY_USED")
    if ledger.get("manifest_sha256") != manifest.get("manifest_sha256"):
        raise RuntimeError("LEDGER_MANIFEST_MISMATCH")
    if int(ledger.get("max_attempts") or 0) != int(manifest.get("max_rpc_calls") or 0):
        raise RuntimeError("LEDGER_BUDGET_MISMATCH")
    catalog_url = f"sqlite:///{project_live_catalog_path().as_posix()}"
    before = database_identity(catalog_url)
    frozen = _freeze_prior_evidence()
    calls: list[dict[str, Any]] = []
    ledger["calls"] = calls
    ledger["dispatched"] = True
    ledger["live_rpc"] = transport is None
    stopped: str | None = None
    selected: list[dict[str, Any]] = []

    def reserve(call: dict[str, Any]) -> None:
        if int(ledger.get("attempt_count") or 0) >= int(ledger["max_attempts"]):
            raise RuntimeError("RPC_BUDGET_EXHAUSTED")
        call["status"] = "RESERVED"
        call["reserved_at"] = datetime.now(timezone.utc).isoformat()
        calls.append(call)
        ledger["attempt_count"] = int(ledger.get("attempt_count") or 0) + 1
        ledger["status"] = "RESERVED"
        _write_json(ledger_path, ledger)

    def record(call: dict[str, Any], raw: dict[str, Any]) -> Any:
        call["status"] = "RECORDED"
        call["http_status"] = raw.get("http_status")
        call["ok"] = raw.get("ok")
        call["error"] = raw.get("error")
        call["recorded_at"] = datetime.now(timezone.utc).isoformat()
        _write_json(ledger_path, ledger)
        payload_path = root / "rpc" / f"{call['id']}.json"
        _write_json(payload_path, raw.get("payload"))
        return raw.get("payload")

    def post(method: str, params: list[Any], call_id: str) -> Any:
        call = {"id": call_id, "method": method, "params": params, "endpoint": PUBLIC_RPC}
        reserve(call)
        body = {"jsonrpc": "2.0", "id": call_id, "method": method, "params": params}
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(20.0, connect=5.0),
            "follow_redirects": False,
            "headers": {"Content-Type": "application/json", "User-Agent": "MEME-HUNTER-AI/0.1 (paper-trading research)"},
        }
        if transport is not None:
            kwargs["transport"] = transport
        try:
            with httpx.Client(**kwargs) as client:
                response = client.post(PUBLIC_RPC, json=body)
            status = int(response.status_code)
            try:
                payload = response.json()
            except ValueError:
                payload = None
            ok = 200 <= status < 300 and isinstance(payload, dict) and "error" not in payload
            error = None if ok else (payload.get("error") if isinstance(payload, dict) else f"HTTP_{status}")
            raw = {"http_status": status, "ok": ok, "error": error, "payload": payload}
        except Exception as exc:
            raw = {"http_status": None, "ok": False, "error": f"NETWORK:{type(exc).__name__}", "payload": None}
        return record(call, raw)

    signature_payload = post(
        "getSignaturesForAddress",
        [wallet, {"limit": SIGNATURE_LIMIT, "commitment": "confirmed"}],
        "S1",
    )
    page: list[Any] = []
    if calls[-1].get("ok") is not True or not isinstance(signature_payload, dict):
        stopped = "S1_FAILED"
    else:
        result = signature_payload.get("result")
        if not isinstance(result, list):
            stopped = "S1_RESULT_NOT_A_LIST"
        else:
            page = result
            selected = select_signature_page(page)
    events: list[dict[str, Any]] = []
    if stopped is None:
        for index, item in enumerate(selected, start=1):
            payload = post(
                "getTransaction",
                [
                    item["signature"],
                    {
                        "encoding": "jsonParsed",
                        "maxSupportedTransactionVersion": 0,
                        "commitment": "confirmed",
                    },
                ],
                f"S2-{index}",
            )
            if calls[-1].get("ok") is not True or not isinstance(payload, dict):
                stopped = "S2_FAILED"
                break
            transaction = payload.get("result")
            if not isinstance(transaction, dict):
                events.append(
                    {
                        "signature": item["signature"],
                        "slot": item["slot"],
                        "wallet": wallet,
                        "direction": "UNKNOWN",
                        "trade": False,
                        "reason": "transaction_unavailable",
                        "quote_usd": UNKNOWN,
                        "fee_usd": UNKNOWN,
                        "evidence_kind": "GENUINE_PROVIDER",
                        "live_rpc": True,
                    }
                )
                continue
            event = reconstruct_solana_transaction(transaction, wallet)
            event["evidence_kind"] = "GENUINE_PROVIDER"
            event["live_rpc"] = True
            events.append(event)
    ledger["status"] = "RECORDED" if stopped is None else "STOPPED"
    ledger["stopped"] = stopped
    _write_json(ledger_path, ledger)
    after_frozen = _freeze_prior_evidence()
    if after_frozen != frozen:
        raise RuntimeError("prior stage evidence changed during Stage 45 dispatch")
    after = database_identity(catalog_url)
    report = {
        "stage": STAGE,
        "status": "COLLECTED" if stopped is None else "STOPPED",
        "mode": MODE,
        "offline": False,
        "live_rpc_executed": transport is None,
        "trading_authorized": False,
        "executable_quote": False,
        "copy_trading": False,
        "automatic_orders": False,
        "wallet": wallet,
        "endpoint": PUBLIC_RPC,
        "manifest_sha256": manifest["manifest_sha256"],
        "rpc_calls": len(calls),
        "max_rpc_calls": manifest["max_rpc_calls"],
        "signature_page_count": len(page),
        "selected_signatures": selected,
        "stopped": stopped,
        "events": events,
        "trade_count": sum(1 for row in events if row.get("trade") is True),
        "quote_usd": UNKNOWN,
        "fee_usd": UNKNOWN,
        "profitability_classification": UNKNOWN,
        "known_cost": UNKNOWN,
        "catalog_unchanged": before.get("size_bytes") == after.get("size_bytes") and before.get("mtime_epoch") == after.get("mtime_epoch"),
        "prior_evidence": frozen,
        "prior_evidence_unchanged": True,
    }
    _write_json(root / "live_report.json", report)
    return report


def run_stage45_offline(root: Path | None = None, *, execute_live: bool = False) -> dict[str, Any]:
    if execute_live:
        raise RuntimeError("AWAITING_LIVE_AUTHORIZATION")
    root = root or isolated_stage45_dir()
    existing_ledger = _read_json(root / "request_ledger.json")
    if _ledger_dispatched(existing_ledger):
        raise RuntimeError("STAGE45_LEDGER_ALREADY_DISPATCHED")
    if root.resolve() == project_live_catalog_path().resolve().parent:
        raise RuntimeError("refusing to write beside the production catalog")
    catalog_url = f"sqlite:///{project_live_catalog_path().as_posix()}"
    before = database_identity(catalog_url)
    frozen = _freeze_prior_evidence()
    normalized = normalize_fixture_transactions(_fixture_transactions())
    discovery = prepare_public_wallet_discovery(
        [
            {"wallet": "3MTRCXmasCTTp1qrvFVE1apSfKYqnGJQ3biw7wRLfdZM", "evidence_kind": "MOCK", "history_collected": False},
            {"wallet": "not-a-wallet", "evidence_kind": "GENUINE_PROVIDER", "history_collected": False},
        ]
    )
    selection = select_genuine_public_wallet()
    study = trader_study_contract()
    coverage = decoder_coverage()
    manifest = collection_manifest(selection)
    ledger = reserve_request_ledger(root, manifest)
    after_frozen = _freeze_prior_evidence()
    if after_frozen != frozen:
        raise RuntimeError("prior stage evidence changed during Stage 45 preflight")
    after = database_identity(catalog_url)
    report = {
        "stage": STAGE,
        "status": STATUS,
        "mode": MODE,
        "offline": True,
        "live_rpc_executed": False,
        "live_http_executed": False,
        "trading_authorized": False,
        "executable_quote": False,
        "copy_trading": False,
        "automatic_orders": False,
        "catalog_before": before,
        "catalog_after": after,
        "catalog_unchanged": before.get("size_bytes") == after.get("size_bytes") and before.get("mtime_epoch") == after.get("mtime_epoch"),
        "prior_evidence": frozen,
        "prior_evidence_unchanged": True,
        "reconstruction": {
            "events": normalized["events"],
            "trade_count": len(normalized["trades"]),
            "skipped": normalized["skipped"],
            "usd_valuation": UNKNOWN,
            "fee_usd": UNKNOWN,
            "performance_not_claimed": True,
        },
        "wallet_discovery": discovery,
        "wallet_selection": selection,
        "trader_study": study,
        "decoder_coverage": coverage,
        "request_ledger": ledger,
        "trader_intelligence": {
            "role": "secondary_research",
            "genuine_histories": 0,
            "can_override_opportunity_blockers": False,
            "automatic_buy_sell": False,
            "prepared": True,
            "collection_triggered": False,
        },
        "collection_manifest": manifest,
        "product_vision": "docs/PRODUCT_VISION.md",
        "chatbot": False,
    }
    _write_json(root / "report.json", report)
    _write_json(root / "swap_reconstruction_contract.json", {"directions": ["BUY", "SELL", "TRANSFER_IN", "TRANSFER_OUT", "AIRDROP", "FAILED_TRANSACTION", "UNKNOWN"], "usd_without_evidence": UNKNOWN})
    _write_json(root / "wallet_discovery_contract.json", {"genuine_requires": ["GENUINE_PROVIDER", "valid_pubkey", "history_collected"], "collection_triggered": False})
    _write_json(root / "collection_manifest.json", manifest)
    _write_json(root / "trader_study_contract.json", study)
    _write_json(root / "decoder_coverage.json", coverage)
    database = root / "stage45.db"
    connection = sqlite3.connect(database)
    try:
        connection.executescript(SCHEMA)
        connection.execute("DELETE FROM reconstructed_transactions")
        connection.execute("DELETE FROM normalized_swaps")
        connection.execute("DELETE FROM wallet_discovery")
        connection.execute("DELETE FROM collection_manifest")
        connection.execute("DELETE FROM meta")
        for event in normalized["events"]:
            connection.execute(
                "INSERT INTO reconstructed_transactions(signature, wallet, direction, payload_json) VALUES (?,?,?,?)",
                (event["signature"], event["wallet"], event["direction"], json.dumps(event)),
            )
            if event.get("trade"):
                connection.execute(
                    "INSERT INTO normalized_swaps(signature, payload_json) VALUES (?,?)",
                    (event["signature"], json.dumps(event)),
                )
        connection.execute(
            "INSERT INTO collection_manifest(key, value) VALUES (?,?)",
            ("manifest", json.dumps(manifest)),
        )
        connection.execute("INSERT INTO meta(key, value) VALUES (?,?)", ("status", STATUS))
        connection.commit()
    finally:
        connection.close()
    return report
