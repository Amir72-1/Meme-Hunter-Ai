"""Stage 31 trustworthy market-observation pipeline. PAPER_ONLY. Isolated DB only.

Preserves provider observation time, provider retrieval time, and local ingest time.
Does not migrate or write the live catalog. Does not start the scheduler or trade.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.models import (
    MarketSnapshot,
    OpportunityAssessment,
    PaperMarketQuote,
    PaperPairIdentityEvidence,
    Token,
)
from app.services.geckoterminal_trades import parse_block_timestamp
from app.services.market_data import (
    CLOCK_INGEST_ONLY,
    CLOCK_PROVIDER,
    NormalizedMarket,
    extract_provider_timestamp,
    to_float,
)
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage30_opportunity_audit import evaluate_token, inventory_from_catalog, open_readonly_catalog
from app.timeutil import as_utc, utc_now

MIGRATION_ID = "stage31_trustworthy_market_observations"
OBS_TABLE = "stage31_market_observations"
IDENT_TABLE = "stage31_pair_identity_observations"
SOURCE_PROVIDER = CLOCK_PROVIDER
SOURCE_INGEST = CLOCK_INGEST_ONLY
QUALITY_PROVIDER = "PROVIDER_CLOCK"
QUALITY_INGEST = "INGEST_CLOCK_ONLY"
QUALITY_INVALID = "INVALID"
HISTORICAL_STATUS = "HISTORICAL_OBSERVATION"
FUTURE_SKEW = timedelta(seconds=60)
GECKO_TS_KEYS = ("block_timestamp", "block_time")
NOT_PROVIDER_KEYS = ("pairCreatedAt", "pool_created_at", "createdAt", "retrieved_at", "recorded_at")

CREATE_OBS_SQL = f"""
CREATE TABLE IF NOT EXISTS {OBS_TABLE} (
    id INTEGER PRIMARY KEY,
    token_mint VARCHAR(88) NOT NULL,
    pair_address VARCHAR(88),
    provider_name VARCHAR(64) NOT NULL,
    provider_observation_time DATETIME,
    provider_retrieved_at DATETIME,
    ingested_at DATETIME NOT NULL,
    observation_time_source VARCHAR(32) NOT NULL,
    price_usd FLOAT,
    liquidity_usd FLOAT,
    market_cap_usd FLOAT,
    volume_usd FLOAT,
    raw_payload_reference TEXT,
    evidence_quality VARCHAR(32) NOT NULL,
    validation_status VARCHAR(32) NOT NULL,
    reject_reasons TEXT,
    duplicate_of INTEGER,
    out_of_order INTEGER NOT NULL DEFAULT 0,
    eligible_for_provider_clock_backtest INTEGER NOT NULL DEFAULT 0,
    token_id INTEGER
)
"""

CREATE_IDENT_SQL = f"""
CREATE TABLE IF NOT EXISTS {IDENT_TABLE} (
    id INTEGER PRIMARY KEY,
    token_mint VARCHAR(88) NOT NULL,
    pool_address VARCHAR(88) NOT NULL,
    chain VARCHAR(32) NOT NULL DEFAULT 'solana',
    dex VARCHAR(64),
    evidence_source VARCHAR(64) NOT NULL,
    observation_timestamp DATETIME,
    observation_time_source VARCHAR(32) NOT NULL,
    verification_status VARCHAR(32) NOT NULL,
    is_current_verification INTEGER NOT NULL DEFAULT 0,
    ingested_at DATETIME NOT NULL,
    notes TEXT
)
"""

CREATE_INDEX_SQL = (
    f"CREATE INDEX IF NOT EXISTS ix_s31_obs_mint_obs ON {OBS_TABLE} (token_mint, provider_observation_time)",
    f"CREATE INDEX IF NOT EXISTS ix_s31_obs_ingest ON {OBS_TABLE} (ingested_at)",
    f"CREATE INDEX IF NOT EXISTS ix_s31_ident_mint ON {IDENT_TABLE} (token_mint, ingested_at)",
)

INGESTION_PATHS = [
    {
        "path": "token_discovery.insert_snapshot",
        "table": "market_snapshots",
        "timestamp_fields": {"recorded_at": "INGEST_CLOCK", "NormalizedMarket.snapshot_at": "SCAN_OR_HTTP_COLLECTION"},
        "provider_observation": False,
        "note": "Dex pairCreatedAt is pool birth, not observation time. HTTP response time is not observation time.",
    },
    {
        "path": "token_discovery.upsert_token",
        "table": "tokens",
        "timestamp_fields": {"last_discovered_at": "SCAN_CLOCK", "created_at": "INGEST_CLOCK"},
        "provider_observation": False,
        "note": "Discovery records local scan time. Not a provider market timestamp.",
    },
    {
        "path": "paper_quote_service.persist_quote_row",
        "table": "paper_market_quotes",
        "timestamp_fields": {
            "market_observed_at": "PROVIDER_TIMESTAMP_WHEN_PRESENT",
            "retrieved_at": "HTTP_RETRIEVAL_NOT_OBSERVATION",
        },
        "provider_observation": True,
        "note": "DexScreener updatedAt/priceTimestamp/lastTradeTimestamp/timestamp only. Missing stays NULL, freshness RETRIEVAL_UNPROVEN.",
    },
    {
        "path": "geckoterminal_quote.persist_gecko_quote",
        "table": "paper_market_quotes",
        "timestamp_fields": {
            "market_observed_at": "GECKO_TRADE_block_timestamp",
            "retrieved_at": "HTTP_RETRIEVAL_NOT_OBSERVATION",
            "liquidity_observed_at": "USUALLY_UNPROVEN_POOL_RESERVE",
        },
        "provider_observation": True,
        "note": "Trade block_timestamp is blockchain time. Pool reserve_in_usd is not a provider observation clock.",
    },
    {
        "path": "pumpswap_pair_identity.persist_pair_identity",
        "table": "paper_pair_identity_evidence",
        "timestamp_fields": {
            "slot_observed_at": "SLOT_TIME_WHEN_PRESENT",
            "verified_at": "LOCAL_VERIFICATION",
            "ingested_at": "INGEST_CLOCK",
        },
        "provider_observation": True,
        "note": "Historical identity rows are not current verification.",
    },
    {
        "path": "opportunity_scan._persist",
        "table": "opportunity_assessments",
        "timestamp_fields": {"assessed_at": "LOCAL_SCORING_CLOCK", "last_snapshot_at": "SNAPSHOT_INGEST_CLOCK"},
        "provider_observation": False,
        "note": "Scores are computed at local assessed_at. Snapshot recorded_at is not provider time.",
    },
]


class Stage31MigrationError(Exception):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass
class Stage31MigrationResult:
    migration_id: str = MIGRATION_ID
    status: str = "NOT_RUN"
    created_tables: list[str] = field(default_factory=list)
    table_existed: bool = False
    live_catalog_refused: bool = False
    note: str = ""

    def as_public(self) -> dict[str, Any]:
        return {
            "migration_id": self.migration_id,
            "status": self.status,
            "created_tables": self.created_tables,
            "table_existed": self.table_existed,
            "live_catalog_refused": self.live_catalog_refused,
            "historical_snapshots_rewritten": False,
            "provider_timestamps_backfilled": False,
            "note": self.note,
        }


def isolated_stage31_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage31_offline"


def isolated_stage31_db_path(root: Path | None = None) -> Path:
    return (root or isolated_stage31_dir()) / "stage31.db"


def _iso(value: datetime | None) -> str | None:
    stamp = as_utc(value)
    return stamp.isoformat() if stamp is not None else None


def _parse_ts(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return as_utc(value)
    if isinstance(value, (int, float)):
        return parse_block_timestamp(value) or None
    if isinstance(value, str):
        stamp = parse_block_timestamp(value)
        if stamp is not None:
            return stamp
        try:
            return as_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


def refuse_recorded_at_backfill(source: str | None) -> None:
    if source in {"recorded_at", "SNAPSHOT_RECORDED_AT", "INGEST_AS_PROVIDER"}:
        raise Stage31MigrationError(
            "NO_HISTORICAL_BACKFILL",
            "recorded_at must not be copied into provider_observation_time.",
        )


def apply_isolated_schema(database_url: str, *, cwd: Path | None = None) -> Stage31MigrationResult:
    result = Stage31MigrationResult()
    if is_live_production_catalog(database_url, cwd=cwd):
        result.live_catalog_refused = True
        result.status = "REFUSED"
        result.note = "Live production catalog migrations are forbidden."
        raise Stage31MigrationError("LIVE_PRODUCTION_REFUSED", result.note)
    url = make_url(database_url)
    if str(url.drivername) != "sqlite":
        raise Stage31MigrationError("UNSUPPORTED_DATABASE", "Stage 31 schema is SQLite-only.")
    engine = create_engine(database_url, future=True)
    inspector_tables = set()
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'")).fetchall()
        inspector_tables = {str(row[0]) for row in rows}
    existed = OBS_TABLE in inspector_tables and IDENT_TABLE in inspector_tables
    result.table_existed = existed
    created: list[str] = []
    with engine.begin() as conn:
        if OBS_TABLE not in inspector_tables:
            conn.exec_driver_sql(CREATE_OBS_SQL)
            created.append(OBS_TABLE)
        if IDENT_TABLE not in inspector_tables:
            conn.exec_driver_sql(CREATE_IDENT_SQL)
            created.append(IDENT_TABLE)
        for sql in CREATE_INDEX_SQL:
            conn.exec_driver_sql(sql)
    engine.dispose()
    result.created_tables = created
    result.status = "ALREADY_PRESENT" if existed and not created else "CREATED"
    result.note = "Additive isolated tables only. Live market_snapshots were not altered."
    return result


def isolated_engine(path: Path) -> Engine:
    path.parent.mkdir(parents=True, exist_ok=True)
    url = f"sqlite:///{path.as_posix()}"
    apply_isolated_schema(url)
    return create_engine(url, future=True, connect_args={"check_same_thread": False})


def proposed_schema() -> dict[str, Any]:
    return {
        "market_observations": {
            "table": OBS_TABLE,
            "fields": [
                "token_mint",
                "pair_address",
                "provider_name",
                "provider_observation_time",
                "provider_retrieved_at",
                "ingested_at",
                "observation_time_source",
                "price_usd",
                "liquidity_usd",
                "market_cap_usd",
                "volume_usd",
                "raw_payload_reference",
                "evidence_quality",
            ],
            "absent_provider_time": "NULL",
            "never_backfill_from_recorded_at": True,
        },
        "pair_identity_observations": {
            "table": IDENT_TABLE,
            "fields": [
                "token_mint",
                "pool_address",
                "chain",
                "dex",
                "evidence_source",
                "observation_timestamp",
                "verification_status",
            ],
            "historical_not_current": True,
            "is_current_verification_always": 0,
        },
        "live_market_snapshots_columns_added": False,
    }


def provider_timestamp_semantics() -> dict[str, Any]:
    return {
        "dexscreener": {
            "observation_keys": list(("updatedAt", "priceTimestamp", "lastTradeTimestamp", "timestamp")),
            "not_observation": list(NOT_PROVIDER_KEYS),
            "http_response_time": "provider_retrieved_at only",
            "missing": SOURCE_INGEST,
        },
        "geckoterminal_trades": {
            "observation_keys": list(GECKO_TS_KEYS),
            "meaning": "blockchain time of the trade, not HTTP retrieval",
            "pool_created_at": "not observation time",
        },
        "discovery_snapshots": {
            "recorded_at": "ingest clock",
            "strict_provider_clock_backtest": "excluded unless a genuine provider timestamp exists",
        },
        "providers_not_assumed_identical": True,
    }


def validate_observation(
    record: dict[str, Any],
    *,
    now: datetime | None = None,
    expected_mint: str | None = None,
    expected_pair: str | None = None,
    previous: dict[str, Any] | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    now = as_utc(now) or utc_now()
    reasons: list[str] = []
    provider_at = _parse_ts(record.get("provider_observation_time"))
    retrieved = _parse_ts(record.get("provider_retrieved_at"))
    ingested = _parse_ts(record.get("ingested_at")) or now
    if ingested.tzinfo is None:
        ingested = ingested.replace(tzinfo=timezone.utc)
        reasons.append("naive_ingest_normalized_to_utc")
    source = record.get("observation_time_source")
    refuse_recorded_at_backfill(str(record.get("timestamp_backfill_source") or "") or None)
    if source == SOURCE_PROVIDER and provider_at is None:
        reasons.append("missing_provider_timestamp")
        source = SOURCE_INGEST
    if provider_at is None:
        source = SOURCE_INGEST
    else:
        if provider_at.tzinfo is None:
            provider_at = provider_at.replace(tzinfo=timezone.utc)
            reasons.append("naive_provider_normalized_to_utc")
        if provider_at > ingested + FUTURE_SKEW or provider_at > now + FUTURE_SKEW:
            reasons.append("future_timestamp")
        age = (now - provider_at).total_seconds()
        if age > float(settings.paper_max_quote_age_seconds):
            reasons.append("stale_observation")
        source = SOURCE_PROVIDER
    mint = (record.get("token_mint") or "").strip()
    pair = (record.get("pair_address") or "").strip() or None
    if expected_mint and mint and mint != expected_mint.strip():
        reasons.append("wrong_token")
    if expected_pair and pair and pair != expected_pair.strip():
        reasons.append("pair_mismatch")
    if expected_pair and not pair:
        reasons.append("pair_mismatch")
    liq = record.get("liquidity_usd")
    if liq is None:
        reasons.append("missing_liquidity")
    elif float(liq) == 0:
        reasons.append("liquidity_zero_not_unknown")
    out_of_order = False
    if previous is not None and provider_at is not None:
        prev_at = _parse_ts(previous.get("provider_observation_time"))
        prev_ing = _parse_ts(previous.get("ingested_at"))
        if prev_at is not None and prev_ing is not None and ingested >= prev_ing and provider_at < prev_at:
            out_of_order = True
            reasons.append("out_of_order_arrival")
    invalid = any(item in reasons for item in ("future_timestamp", "wrong_token", "pair_mismatch"))
    if source == SOURCE_PROVIDER and not invalid:
        quality = QUALITY_PROVIDER
        eligible = True
    elif source == SOURCE_INGEST:
        quality = QUALITY_INGEST
        eligible = False
    else:
        quality = QUALITY_INVALID
        eligible = False
    if invalid:
        quality = QUALITY_INVALID
        eligible = False
    return {
        "provider_observation_time": provider_at,
        "provider_retrieved_at": retrieved,
        "ingested_at": ingested,
        "observation_time_source": source if provider_at is not None else SOURCE_INGEST,
        "evidence_quality": quality,
        "reject_reasons": reasons,
        "out_of_order": out_of_order,
        "eligible_for_provider_clock_backtest": eligible,
        "liquidity_usd": None if liq is None else liq,
        "validation_status": "INVALID" if invalid else "ACCEPTED",
        "utc_normalized": True,
    }


def adapt_dex_pair_payload(
    pair: dict[str, Any],
    *,
    token_mint: str,
    retrieved_at: datetime | None = None,
    ingested_at: datetime | None = None,
    expected_pair: str | None = None,
) -> dict[str, Any]:
    retrieved = as_utc(retrieved_at) or utc_now()
    ingested = as_utc(ingested_at) or utc_now()
    provider_at, raw = extract_provider_timestamp(pair)
    liq_obj = pair.get("liquidity") if isinstance(pair.get("liquidity"), dict) else {}
    record = {
        "token_mint": token_mint,
        "pair_address": (pair.get("pairAddress") or "").strip() or None,
        "provider_name": "dexscreener",
        "provider_observation_time": provider_at,
        "provider_retrieved_at": retrieved,
        "ingested_at": ingested,
        "observation_time_source": SOURCE_PROVIDER if provider_at else SOURCE_INGEST,
        "price_usd": to_float(pair.get("priceUsd")),
        "liquidity_usd": to_float(liq_obj.get("usd")) if liq_obj else None,
        "market_cap_usd": to_float(pair.get("marketCap")),
        "volume_usd": to_float((pair.get("volume") or {}).get("h24")) if isinstance(pair.get("volume"), dict) else None,
        "raw_payload_reference": f"dexscreener:{raw or 'no_provider_ts'}",
        "timestamp_backfill_source": None,
    }
    validated = validate_observation(record, now=ingested, expected_mint=token_mint, expected_pair=expected_pair)
    record.update(validated)
    return record


def adapt_gecko_trade_payload(
    trade: dict[str, Any],
    *,
    token_mint: str,
    retrieved_at: datetime | None = None,
    ingested_at: datetime | None = None,
    expected_pair: str | None = None,
    liquidity_usd: float | None = None,
) -> dict[str, Any]:
    retrieved = as_utc(retrieved_at) or utc_now()
    ingested = as_utc(ingested_at) or utc_now()
    attrs = trade.get("attributes") if isinstance(trade.get("attributes"), dict) else trade
    provider_at = None
    raw = None
    for key in GECKO_TS_KEYS:
        if attrs.get(key) is not None:
            provider_at = parse_block_timestamp(attrs.get(key))
            raw = str(attrs.get(key))
            if provider_at is not None:
                break
    pool = (attrs.get("pool_address") or trade.get("pool_address") or "").strip() or None
    price = to_float(attrs.get("price_to_in_usd") or attrs.get("price_from_in_usd") or attrs.get("price_usd"))
    record = {
        "token_mint": token_mint,
        "pair_address": pool,
        "provider_name": "geckoterminal",
        "provider_observation_time": provider_at,
        "provider_retrieved_at": retrieved,
        "ingested_at": ingested,
        "observation_time_source": SOURCE_PROVIDER if provider_at else SOURCE_INGEST,
        "price_usd": price,
        "liquidity_usd": liquidity_usd,
        "market_cap_usd": None,
        "volume_usd": to_float(attrs.get("volume_in_usd")),
        "raw_payload_reference": f"geckoterminal:{raw or 'no_provider_ts'}",
        "timestamp_backfill_source": None,
    }
    validated = validate_observation(record, now=ingested, expected_mint=token_mint, expected_pair=expected_pair)
    record.update(validated)
    return record


def adapt_normalized_market(market: NormalizedMarket, *, expected_pair: str | None = None) -> dict[str, Any]:
    record = {
        "token_mint": market.token_address,
        "pair_address": market.pair_address,
        "provider_name": market.provider_name or "dexscreener",
        "provider_observation_time": market.provider_observation_time,
        "provider_retrieved_at": market.provider_retrieved_at or market.snapshot_at,
        "ingested_at": market.ingested_at or utc_now(),
        "observation_time_source": market.observation_time_source or SOURCE_INGEST,
        "price_usd": market.price_usd,
        "liquidity_usd": market.liquidity_usd,
        "market_cap_usd": market.market_cap,
        "volume_usd": market.volume_24h,
        "raw_payload_reference": market.provider_timestamp_raw,
        "timestamp_backfill_source": None,
    }
    if record["observation_time_source"] == SOURCE_PROVIDER and record["provider_observation_time"] is None:
        record["observation_time_source"] = SOURCE_INGEST
    validated = validate_observation(
        record,
        now=record["ingested_at"],
        expected_mint=market.token_address,
        expected_pair=expected_pair or market.pair_address,
    )
    record.update(validated)
    return record


def _duplicate_id(conn, record: dict[str, Any]) -> int | None:
    provider_at = record.get("provider_observation_time")
    if provider_at is None:
        return None
    row = conn.execute(
        text(
            f"""SELECT id FROM {OBS_TABLE}
            WHERE token_mint = :mint
              AND (pair_address = :pair OR (pair_address IS NULL AND :pair IS NULL))
              AND provider_observation_time = :obs
              AND (price_usd = :price OR (price_usd IS NULL AND :price IS NULL))
            LIMIT 1"""
        ),
        {
            "mint": record["token_mint"],
            "pair": record.get("pair_address"),
            "obs": provider_at,
            "price": record.get("price_usd"),
        },
    ).fetchone()
    return int(row[0]) if row else None


def persist_observation(engine: Engine, record: dict[str, Any], *, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    validated = validate_observation(record, previous=previous, expected_mint=record.get("expected_mint"), expected_pair=record.get("expected_pair"))
    merged = {**record, **validated}
    with engine.begin() as conn:
        dup = _duplicate_id(conn, merged)
        if dup is not None:
            merged["duplicate_of"] = dup
            merged["validation_status"] = "DUPLICATE"
            merged["eligible_for_provider_clock_backtest"] = False
            merged["reject_reasons"] = list(merged.get("reject_reasons") or []) + ["duplicate_observation"]
            return merged
        conn.execute(
            text(
                f"""INSERT INTO {OBS_TABLE} (
                    token_mint, pair_address, provider_name, provider_observation_time,
                    provider_retrieved_at, ingested_at, observation_time_source, price_usd,
                    liquidity_usd, market_cap_usd, volume_usd, raw_payload_reference,
                    evidence_quality, validation_status, reject_reasons, duplicate_of,
                    out_of_order, eligible_for_provider_clock_backtest, token_id
                ) VALUES (
                    :token_mint, :pair_address, :provider_name, :provider_observation_time,
                    :provider_retrieved_at, :ingested_at, :observation_time_source, :price_usd,
                    :liquidity_usd, :market_cap_usd, :volume_usd, :raw_payload_reference,
                    :evidence_quality, :validation_status, :reject_reasons, :duplicate_of,
                    :out_of_order, :eligible_for_provider_clock_backtest, :token_id
                )"""
            ),
            {
                "token_mint": merged["token_mint"],
                "pair_address": merged.get("pair_address"),
                "provider_name": merged.get("provider_name") or "unknown",
                "provider_observation_time": merged.get("provider_observation_time"),
                "provider_retrieved_at": merged.get("provider_retrieved_at"),
                "ingested_at": merged["ingested_at"],
                "observation_time_source": merged["observation_time_source"],
                "price_usd": merged.get("price_usd"),
                "liquidity_usd": merged.get("liquidity_usd"),
                "market_cap_usd": merged.get("market_cap_usd"),
                "volume_usd": merged.get("volume_usd"),
                "raw_payload_reference": merged.get("raw_payload_reference"),
                "evidence_quality": merged["evidence_quality"],
                "validation_status": merged["validation_status"],
                "reject_reasons": json.dumps(merged.get("reject_reasons") or []),
                "duplicate_of": None,
                "out_of_order": 1 if merged.get("out_of_order") else 0,
                "eligible_for_provider_clock_backtest": 1 if merged.get("eligible_for_provider_clock_backtest") else 0,
                "token_id": merged.get("token_id"),
            },
        )
        merged["id"] = conn.execute(text("SELECT last_insert_rowid()")).scalar()
    return merged


def persist_identity_observation(engine: Engine, record: dict[str, Any]) -> dict[str, Any]:
    """Historical identity only. Never promoted to current verification."""

    ingested = as_utc(record.get("ingested_at")) or utc_now()
    obs = _parse_ts(record.get("observation_timestamp"))
    source = SOURCE_PROVIDER if obs is not None else SOURCE_INGEST
    payload = {
        "token_mint": record["token_mint"],
        "pool_address": record["pool_address"],
        "chain": record.get("chain") or "solana",
        "dex": record.get("dex"),
        "evidence_source": record.get("evidence_source") or "mock",
        "observation_timestamp": obs,
        "observation_time_source": source,
        "verification_status": record.get("verification_status") or HISTORICAL_STATUS,
        "is_current_verification": 0,
        "ingested_at": ingested,
        "notes": record.get("notes") or "Historical identity evidence is not current verification.",
    }
    with engine.begin() as conn:
        conn.execute(
            text(
                f"""INSERT INTO {IDENT_TABLE} (
                    token_mint, pool_address, chain, dex, evidence_source, observation_timestamp,
                    observation_time_source, verification_status, is_current_verification,
                    ingested_at, notes
                ) VALUES (
                    :token_mint, :pool_address, :chain, :dex, :evidence_source, :observation_timestamp,
                    :observation_time_source, :verification_status, :is_current_verification,
                    :ingested_at, :notes
                )"""
            ),
            payload,
        )
        payload["id"] = conn.execute(text("SELECT last_insert_rowid()")).scalar()
    payload["promoted_to_current_verification"] = False
    return payload


def coverage_from_catalog(session: Session | None) -> dict[str, Any]:
    empty = {
        "total_snapshots": 0,
        "provider_timestamped_snapshots": 0,
        "ingest_clock_only_snapshots": 0,
        "tokens_with_multiple_valid_provider_observations": 0,
        "known_liquidity_count": 0,
        "missing_liquidity_percentage": {"numerator": 0, "denominator": 0, "unit": "snapshots"},
        "pair_identity_evidence_coverage": {"numerator": 0, "denominator": 0, "unit": "tokens"},
        "tokens_with_timestamped_pre_event_scores": 0,
        "tokens_potentially_eligible_for_future_evaluation": 0,
        "available": False,
        "note": "Historical market_snapshots have no provider_observation_time column.",
    }
    if session is None:
        return empty

    def _count(stmt) -> int:
        try:
            return int(session.scalar(stmt) or 0)
        except Exception:
            session.rollback()
            return 0

    total_snaps = _count(select(func.count()).select_from(MarketSnapshot))
    liq = _count(select(func.count()).select_from(MarketSnapshot).where(MarketSnapshot.liquidity_usd.is_not(None)))
    quotes_provider = _count(
        select(func.count()).select_from(PaperMarketQuote).where(PaperMarketQuote.market_observed_at.is_not(None))
    )
    tokens = _count(select(func.count()).select_from(Token))
    ident = _count(select(func.count()).select_from(PaperPairIdentityEvidence))
    scores = _count(select(func.count()).select_from(OpportunityAssessment).where(OpportunityAssessment.assessed_at.is_not(None)))
    try:
        multi = session.execute(
            text(
                """
                SELECT COUNT(*) FROM (
                    SELECT token_id FROM paper_market_quotes
                    WHERE market_observed_at IS NOT NULL
                    GROUP BY token_id
                    HAVING COUNT(*) >= 2
                )
                """
            )
        ).scalar()
        multi_n = int(multi or 0)
    except Exception:
        session.rollback()
        multi_n = 0
    missing = total_snaps - liq
    return {
        "total_snapshots": total_snaps,
        "provider_timestamped_snapshots": quotes_provider,
        "ingest_clock_only_snapshots": total_snaps,
        "tokens_with_multiple_valid_provider_observations": multi_n,
        "known_liquidity_count": liq,
        "missing_liquidity_percentage": {
            "value": (missing / total_snaps) if total_snaps else 0,
            "numerator": missing,
            "denominator": total_snaps,
            "unit": "snapshots",
        },
        "pair_identity_evidence_coverage": {
            "numerator": ident,
            "denominator": tokens,
            "unit": "tokens_in_catalog_vs_identity_rows",
        },
        "tokens_with_timestamped_pre_event_scores": scores,
        "tokens_potentially_eligible_for_future_evaluation": 0,
        "available": True,
        "historical_snapshots_unaltered": True,
        "stage30_eligible_not_manufactured": True,
        "denominators_note": "provider_timestamped_snapshots counts paper_market_quotes with market_observed_at; market_snapshots remain ingest-clock-only.",
        "total_tokens": tokens,
    }


def coverage_from_isolated(engine: Engine) -> dict[str, Any]:
    with engine.connect() as conn:
        total = int(conn.execute(text(f"SELECT COUNT(*) FROM {OBS_TABLE}")).scalar() or 0)
        provider = int(
            conn.execute(
                text(
                    f"SELECT COUNT(*) FROM {OBS_TABLE} WHERE observation_time_source = :src AND provider_observation_time IS NOT NULL"
                ),
                {"src": SOURCE_PROVIDER},
            ).scalar()
            or 0
        )
        ingest_only = int(
            conn.execute(
                text(f"SELECT COUNT(*) FROM {OBS_TABLE} WHERE observation_time_source = :src"),
                {"src": SOURCE_INGEST},
            ).scalar()
            or 0
        )
        multi = int(
            conn.execute(
                text(
                    f"""SELECT COUNT(*) FROM (
                        SELECT token_mint FROM {OBS_TABLE}
                        WHERE provider_observation_time IS NOT NULL
                          AND eligible_for_provider_clock_backtest = 1
                        GROUP BY token_mint HAVING COUNT(*) >= 2
                    )"""
                )
            ).scalar()
            or 0
        )
        known_liq = int(conn.execute(text(f"SELECT COUNT(*) FROM {OBS_TABLE} WHERE liquidity_usd IS NOT NULL")).scalar() or 0)
        ident = int(conn.execute(text(f"SELECT COUNT(*) FROM {IDENT_TABLE}")).scalar() or 0)
        current_ident = int(conn.execute(text(f"SELECT COUNT(*) FROM {IDENT_TABLE} WHERE is_current_verification = 1")).scalar() or 0)
        eligible_tokens = int(
            conn.execute(
                text(
                    f"""SELECT COUNT(*) FROM (
                        SELECT token_mint FROM {OBS_TABLE}
                        WHERE eligible_for_provider_clock_backtest = 1
                          AND liquidity_usd IS NOT NULL
                        GROUP BY token_mint HAVING COUNT(*) >= 2
                    )"""
                )
            ).scalar()
            or 0
        )
    missing = total - known_liq
    return {
        "total_snapshots": total,
        "provider_timestamped_snapshots": provider,
        "ingest_clock_only_snapshots": ingest_only,
        "tokens_with_multiple_valid_provider_observations": multi,
        "known_liquidity_count": known_liq,
        "missing_liquidity_percentage": {
            "value": (missing / total) if total else 0,
            "numerator": missing,
            "denominator": total,
            "unit": "isolated_observations",
        },
        "pair_identity_evidence_coverage": {
            "numerator": ident,
            "denominator": ident,
            "unit": "isolated_identity_rows",
            "current_verification_rows": current_ident,
        },
        "tokens_potentially_eligible_for_future_evaluation": eligible_tokens,
        "historical_identity_promoted": False,
    }


def _stage30_compatibility(session: Session | None) -> dict[str, Any]:
    inventory = inventory_from_catalog(session)
    ingest_only = {
        "mint": "compat",
        "last_discovered_at": utc_now(),
        "tracked_pool": "pool",
        "pair_address": "pool",
        "snapshots": [
            {"price_usd": 1.0, "liquidity_usd": 10000, "pair_address": "pool", "recorded_at": utc_now()},
            {
                "price_usd": 1.2,
                "liquidity_usd": 10000,
                "pair_address": "pool",
                "recorded_at": utc_now() + timedelta(hours=1),
            },
        ],
        "opportunities": [],
        "security": [],
        "narratives": [],
    }
    result = evaluate_token(ingest_only)
    return {
        "catalog_inventory": inventory,
        "ingest_clock_snapshot_eligible": result["eligible"],
        "ingest_clock_reasons": result.get("reasons"),
        "historical_eligible_not_manufactured": result["eligible"] is False,
        "existing_snapshots_unchanged": True,
        "provider_time_not_backfilled": True,
    }


def run_stage31_observation_pipeline(
    *,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
    catalog_session: Session | None = None,
    persist_fixtures: bool = True,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage31_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    db_path = isolated_stage31_db_path(root)
    url = f"sqlite:///{db_path.as_posix()}"
    live_refused = is_live_production_catalog(url)
    if persist_fixtures and db_path.exists() and not is_live_production_catalog(url):
        db_path.unlink()
    migration = apply_isolated_schema(url)
    engine = create_engine(url, future=True, connect_args={"check_same_thread": False})
    fixture_summary: dict[str, Any] = {"persisted": 0}
    if persist_fixtures:
        now = utc_now() - timedelta(hours=2)
        mint = "Stage31Mint1111111111111111111111111111111"
        pool = "Stage31Pool1111111111111111111111111111111"
        first = adapt_dex_pair_payload(
            {
                "pairAddress": pool,
                "priceUsd": "1.0",
                "liquidity": {"usd": 25000},
                "marketCap": 100000,
                "volume": {"h24": 5000},
                "updatedAt": int(now.timestamp() * 1000),
            },
            token_mint=mint,
            retrieved_at=now + timedelta(seconds=2),
            ingested_at=now + timedelta(seconds=3),
            expected_pair=pool,
        )
        second = adapt_dex_pair_payload(
            {
                "pairAddress": pool,
                "priceUsd": "1.1",
                "liquidity": {"usd": 26000},
                "updatedAt": int((now + timedelta(hours=1)).timestamp() * 1000),
            },
            token_mint=mint,
            retrieved_at=now + timedelta(hours=1, seconds=2),
            ingested_at=now + timedelta(hours=1, seconds=3),
            expected_pair=pool,
        )
        persist_observation(engine, first)
        persist_observation(engine, second, previous=first)
        persist_identity_observation(
            engine,
            {
                "token_mint": mint,
                "pool_address": pool,
                "dex": "pumpswap",
                "evidence_source": "mock_fixture",
                "observation_timestamp": now,
                "verification_status": HISTORICAL_STATUS,
            },
        )
        fixture_summary = {"persisted": 2, "identity_rows": 1, "mock_only": True}
    owned = False
    session = catalog_session
    if session is None:
        session = open_readonly_catalog()
        owned = session is not None
    try:
        catalog_coverage = coverage_from_catalog(session)
        stage30 = _stage30_compatibility(session)
    finally:
        if owned and session is not None:
            session.close()
    isolated_coverage = coverage_from_isolated(engine)
    engine.dispose()
    after = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    envelope = {
        "stage": 31,
        "mode": "PAPER_ONLY",
        "safety_preflight": safety,
        "existing_ingestion_paths": INGESTION_PATHS,
        "proposed_schema": proposed_schema(),
        "isolated_migration": migration.as_public(),
        "provider_timestamp_support": provider_timestamp_semantics(),
        "pair_identity_evidence_model": {
            "table": IDENT_TABLE,
            "historical_status": HISTORICAL_STATUS,
            "is_current_verification": 0,
            "promotion_forbidden": True,
        },
        "data_quality_validation": {
            "utc_normalization": True,
            "missing_provider_time_is_null": True,
            "http_time_is_not_observation_time": True,
            "no_recorded_at_backfill": True,
            "future_skew_seconds": FUTURE_SKEW.total_seconds(),
        },
        "coverage_live_catalog": catalog_coverage,
        "coverage_isolated": isolated_coverage,
        "stage30_compatibility": stage30,
        "fixture_summary": fixture_summary,
        "live_catalog_migration_refused": True,
        "isolated_database": str(db_path),
        "live_isolated_url_collision": live_refused,
        "trading_authorized": False,
        "executable_quote": False,
        "orders_created": False,
        "scheduler_started": False,
        "live_solana_rpc": False,
        "external_request": False,
        "catalog_before": before,
        "catalog_after": after,
        "catalog_unchanged": before.get("size_bytes") == after.get("size_bytes")
        and before.get("mtime_epoch") == after.get("mtime_epoch"),
        "evaluated_at": utc_now().isoformat(),
    }
    path = root / "report.json"
    path.write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_path"] = str(path)
    return envelope


def open_readonly_live_catalog() -> Session | None:
    return open_readonly_catalog()
