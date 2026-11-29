"""Stage 15 live PumpSwap RPC verification. PAPER_ONLY. Read-only.

Uses the Stage 14 snapshot pipeline with discovery (pool address known; vaults
are not assumed from tests or historical certificates). Isolated ledger/report
only. Never writes meme_hunter.db or places orders.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL, WSOL_MINT
from app.services.stage12_pair_probe import read_gato_catalog_readonly
from app.services.stage14_rpc_snapshot import (
    MAX_RETRIES,
    MAX_RPC_ATTEMPTS_DISCOVERY,
    STAGE15_APPROVAL,
    run_stage14_rpc_snapshot,
    safety_preflight,
)

LEDGER_NAME = "rpc_ledger.json"
REPORT_NAME = "report.json"


def isolated_stage15_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage15_live"


def _readonly_session(path: Path) -> Session:
    uri = "sqlite+pysqlite:///file:" + path.resolve().as_posix() + "?mode=ro&uri=true"
    engine = create_engine(uri, connect_args={"uri": True, "check_same_thread": False})
    return sessionmaker(bind=engine, autocommit=False, autoflush=False)()


def _catalog_fingerprint() -> dict[str, Any]:
    path = project_live_catalog_path()
    return database_identity(f"sqlite:///{path.as_posix()}")


def _gato_readonly() -> dict[str, Any]:
    path = project_live_catalog_path()
    if not path.exists():
        return {"skipped": "NO_CATALOG", "production_writes": False}
    session = _readonly_session(path)
    try:
        return read_gato_catalog_readonly(session)
    finally:
        session.close()
        session.get_bind().dispose()


def run_stage15_live_rpc(
    *,
    approval: str,
    settings: Settings | None = None,
    allow_network: bool = False,
    transport=None,
    workdir: Path | str | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    root = Path(workdir) if workdir is not None else isolated_stage15_dir()
    root.mkdir(parents=True, exist_ok=True)
    ledger_path = root / LEDGER_NAME
    report_path = root / REPORT_NAME
    before = _catalog_fingerprint()
    envelope: dict[str, Any] = {
        "stage": 15,
        "approval_phrase": STAGE15_APPROVAL,
        "token": "GATO",
        "mint": GATO_MINT,
        "tracked_pool": GATO_POOL,
        "quote_mint": WSOL_MINT,
        "max_rpc_attempts": MAX_RPC_ATTEMPTS_DISCOVERY,
        "retries": MAX_RETRIES,
        "fastapi_lifespan_started": False,
        "scheduler_started_this_process": False,
        "market_http": False,
        "security_scan": False,
        "catalog_before": before,
        "ledger_path": str(ledger_path.resolve()),
        "report_path": str(report_path.resolve()),
        "production_db": str(project_live_catalog_path()),
    }
    preflight = safety_preflight(settings)
    envelope["preflight"] = preflight
    if approval != STAGE15_APPROVAL:
        envelope["aborted"] = "APPROVAL_REQUIRED"
        return envelope
    if not preflight["ok"]:
        envelope["aborted"] = "PREFLIGHT_FAILED"
        return envelope

    snapshot = run_stage14_rpc_snapshot(
        approval=STAGE15_APPROVAL,
        ledger_path=ledger_path,
        settings=settings,
        transport=transport,
        allow_network=allow_network,
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        snapshot_addresses=None,
        creator_fee_bps=None,
        virtual_quote_reserves=None,
    )
    envelope["snapshot"] = snapshot
    try:
        envelope["gato_readonly"] = _gato_readonly()
    except Exception as exc:
        envelope["gato_readonly"] = {
            "error": str(exc),
            "token_lookup_column": "token_address",
            "production_writes": False,
        }
    envelope["catalog_after"] = _catalog_fingerprint()
    envelope["catalog_unchanged"] = (
        envelope["catalog_before"].get("size_bytes") == envelope["catalog_after"].get("size_bytes")
        and envelope["catalog_before"].get("mtime_epoch") == envelope["catalog_after"].get("mtime_epoch")
    )
    envelope["executable_quote"] = False
    envelope["buy_sell"] = False
    envelope["production_writes"] = False
    report_path.write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_written"] = True
    return envelope
