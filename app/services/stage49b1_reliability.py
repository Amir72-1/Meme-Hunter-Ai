"""Stage 49B.1 scheduling and evidence corrections. Importing this module sends nothing."""

from __future__ import annotations

import base64
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

from app.services.solana_pda import b58encode
from app.services.stage47_continuous_agent import UNKNOWN
from app.services.stage47_worker import content_fingerprint

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
TOKEN2022_EXTENSION_NAMES = {
    1: "transferFeeConfig",
    2: "transferFeeAmount",
    3: "mintCloseAuthority",
    4: "confidentialTransferMint",
    5: "confidentialTransferAccount",
    6: "defaultAccountState",
    7: "immutableOwner",
    8: "memoTransfer",
    9: "nonTransferable",
    10: "interestBearingConfig",
    11: "cpiGuard",
    12: "permanentDelegate",
    13: "nonTransferableAccount",
    14: "transferHook",
    15: "transferHookAccount",
    16: "confidentialTransferFeeConfig",
    17: "confidentialTransferFeeAmount",
    18: "metadataPointer",
    19: "tokenMetadata",
    20: "groupPointer",
    21: "tokenGroup",
    22: "groupMemberPointer",
    23: "tokenGroupMember",
}


def _token2022_extension_name(label: str) -> str:
    try:
        type_id = int(str(label).rsplit("-", 1)[-1])
    except ValueError:
        return "unknownExtension"
    return TOKEN2022_EXTENSION_NAMES.get(type_id, f"unknownExtension-{type_id}")
MINT_HEADER_BYTES = 82
DISCOVERY_LIMIT = 12
DISCOVERY_INTERVAL_SECONDS = 600
NEWS_LIMIT = 4
NEWS_INTERVAL_SECONDS = 1800
UNQUALIFIED_MARKET_LIMIT = 2
RPC_EXECUTION_COST_RESERVE = 6
RPC_POST_ENTRY_RESERVE = 3
NEWS_SOURCE = "CoinDesk"
NEWS_ENDPOINT = "https://www.coindesk.com/arc/outboundfeeds/rss/"


def _missing(value: Any) -> bool:
    return value in (None, "", UNKNOWN)


def decode_base64_mint(data: bytes, owner: str) -> dict[str, Any]:
    """Decode the 82-byte SPL mint header. A short or foreign account stays UNKNOWN."""

    if owner not in {TOKEN_PROGRAM, TOKEN_2022_PROGRAM}:
        return {
            "decoded": False,
            "reason": "ACCOUNT_OWNER_IS_NOT_A_TOKEN_PROGRAM",
            "token_program": owner or UNKNOWN,
            "authorities_assumed_revoked": False,
        }
    if len(data) < MINT_HEADER_BYTES:
        return {
            "decoded": False,
            "reason": "MINT_DATA_SHORTER_THAN_HEADER",
            "token_program": owner,
            "authorities_assumed_revoked": False,
        }
    mint_option = int.from_bytes(data[0:4], "little")
    freeze_option = int.from_bytes(data[46:50], "little")
    if mint_option not in (0, 1) or freeze_option not in (0, 1):
        return {
            "decoded": False,
            "reason": "MINT_AUTHORITY_OPTION_INVALID",
            "token_program": owner,
            "authorities_assumed_revoked": False,
        }
    if data[45] != 1:
        return {
            "decoded": False,
            "reason": "MINT_NOT_INITIALIZED",
            "token_program": owner,
            "authorities_assumed_revoked": False,
        }

    def authority(option: int, raw: bytes) -> tuple[str, str | None]:
        if option == 0:
            return "VERIFIED_REVOKED", None
        return "VERIFIED_PRESENT", b58encode(raw)

    mint_status, mint_key = authority(mint_option, data[4:36])
    freeze_status, freeze_key = authority(freeze_option, data[50:82])
    extensions: list[str] = []
    if owner == TOKEN_2022_PROGRAM and len(data) > MINT_HEADER_BYTES:
        cursor = MINT_HEADER_BYTES
        while cursor + 4 <= len(data):
            extension_type = int.from_bytes(data[cursor : cursor + 2], "little")
            length = int.from_bytes(data[cursor + 2 : cursor + 4], "little")
            cursor += 4
            if extension_type == 0 and length == 0:
                break
            if length < 0 or cursor + length > len(data):
                extensions = []
                break
            extensions.append(f"token2022-type-{extension_type}")
            cursor += length
    names = [_token2022_extension_name(label) for label in extensions]
    return {
        "decoded": True,
        "reason": None,
        "mint_authority": mint_status,
        "mint_authority_address": mint_key,
        "freeze_authority": freeze_status,
        "freeze_authority_address": freeze_key,
        "supply": str(int.from_bytes(data[36:44], "little")),
        "decimals": data[44],
        "token_program": owner,
        "token_standard": "token-2022" if owner == TOKEN_2022_PROGRAM else "spl-token",
        "extensions_present": extensions,
        "extension_names": names,
        "extension_semantics_decoded": False,
        "extension_verification_complete": owner != TOKEN_2022_PROGRAM or not extensions,
        "authorities_assumed_revoked": False,
        "encoding": "base64",
    }


def mint_evidence_from_rpc(body: dict[str, Any]) -> dict[str, Any] | None:
    """Read one getAccountInfo body. Missing data is not treated as a revoked authority."""

    if not isinstance(body, dict) or "result" not in body and "error" not in body:
        return None
    if body.get("error"):
        return {"decoded": False, "reason": "JSON_RPC_ERROR", "json_rpc_error": True, "authorities_assumed_revoked": False}
    result = body.get("result")
    if not isinstance(result, dict):
        return {"decoded": False, "reason": "MALFORMED_RPC_RESULT", "authorities_assumed_revoked": False}
    value = result.get("value")
    if value is None:
        return {"decoded": False, "reason": "ACCOUNT_NOT_FOUND", "authorities_assumed_revoked": False}
    if not isinstance(value, dict):
        return {"decoded": False, "reason": "MALFORMED_ACCOUNT", "authorities_assumed_revoked": False}
    owner = str(value.get("owner") or "")
    data = value.get("data")
    if isinstance(data, dict):
        return {
            "decoded": False,
            "reason": "JSON_PARSED_MINT_IS_NOT_THE_CAMPAIGN_ENCODING",
            "token_program": owner or UNKNOWN,
            "authorities_assumed_revoked": False,
        }
    if not isinstance(data, list) or not data or not isinstance(data[0], str):
        return {
            "decoded": False,
            "reason": "UNSUPPORTED_ACCOUNT_ENCODING",
            "token_program": owner or UNKNOWN,
            "authorities_assumed_revoked": False,
        }
    encoding = str(data[1] if len(data) > 1 else "base64")
    if encoding != "base64":
        return {
            "decoded": False,
            "reason": "UNSUPPORTED_ACCOUNT_ENCODING",
            "token_program": owner or UNKNOWN,
            "encoding": encoding,
            "authorities_assumed_revoked": False,
        }
    try:
        raw = base64.b64decode(data[0], validate=True)
    except (ValueError, TypeError):
        return {"decoded": False, "reason": "BASE64_DECODE_FAILED", "token_program": owner, "authorities_assumed_revoked": False}
    decoded = decode_base64_mint(raw, owner)
    context = result.get("context") if isinstance(result.get("context"), dict) else {}
    decoded["slot"] = context.get("slot")
    return decoded


def holders_from_rpc(body: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(body, dict) or "result" not in body:
        return None
    if body.get("error"):
        return {"accounts": [], "reason": "JSON_RPC_ERROR"}
    result = body.get("result")
    value = result.get("value") if isinstance(result, dict) else None
    if not isinstance(value, list):
        return {"accounts": [], "reason": "LARGEST_ACCOUNTS_UNAVAILABLE"}
    accounts = []
    for row in value:
        if not isinstance(row, dict) or not row.get("address"):
            continue
        accounts.append(
            {
                "token_account": row.get("address"),
                "amount": row.get("amount"),
                "decimals": row.get("decimals"),
                "owner_verified": False,
                "share": None,
            }
        )
    return {"accounts": accounts, "reason": None}


def apply_mint_evidence(observation: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Copy a decoded mint into an observation. Campaign evidence remains when no RPC result exists."""

    evidence = mint_evidence_from_rpc(body)
    if evidence is None:
        return observation
    observation["mint_decode"] = evidence
    observation["security_decode_reason"] = evidence.get("reason")
    if evidence.get("decoded") is True:
        observation["security_available"] = True
        observation["mint_authority"] = evidence.get("mint_authority", UNKNOWN)
        observation["freeze_authority"] = evidence.get("freeze_authority", UNKNOWN)
        observation["supply"] = evidence.get("supply", UNKNOWN)
        observation["extensions_present"] = evidence.get("extensions_present") or []
        observation["token_program"] = evidence.get("token_program", UNKNOWN)
    else:
        observation["security_available"] = False
        observation["mint_authority"] = UNKNOWN
        observation["freeze_authority"] = UNKNOWN
    return observation


def classify_retrieved_observation(previous: dict[str, Any] | None, payload: dict[str, Any]) -> str:
    """Separate cached repeats from changed rows that have no provider timestamp."""

    if payload.get("http_status") not in (None, 200):
        return "invalid"
    has_market = not _missing(payload.get("price_usd")) or not _missing(payload.get("reserve_usd"))
    has_identity = not _missing(payload.get("mint")) and not _missing(payload.get("pool"))
    if not has_market and not has_identity:
        return "invalid"
    if previous is not None and _market_fingerprint(previous) == _market_fingerprint(payload):
        return "cached_identical"
    provider_time = _provider_time(payload.get("provider_observed_at"))
    if provider_time is None:
        return "changed_unknown_timestamp" if previous is not None else "unknown_timestamp"
    previous_time = _provider_time(previous.get("provider_observed_at")) if previous is not None else None
    if previous_time is not None and provider_time < previous_time:
        return "stale"
    return "fresh_provider_timestamp"


def observation_record(payload: dict[str, Any], classification: str, retrieved_at: str) -> dict[str, Any]:
    provider_time = _provider_time(payload.get("provider_observed_at"))
    explicit_observed = payload.get("observed_at") not in (None, "", UNKNOWN)
    independent = classification == "fresh_provider_timestamp" or (explicit_observed and classification != "stale")
    return {
        "source": "market",
        "observation_class": classification,
        "mint": payload.get("mint"),
        "pool": payload.get("pool"),
        "symbol": payload.get("symbol"),
        "price_usd": payload.get("price_usd"),
        "reserve_usd": payload.get("reserve_usd"),
        "transactions": payload.get("transactions")
        or {"m5": {"buys": payload.get("buys", 0), "sells": payload.get("sells", 0), "buyers": payload.get("buyers", 0)}},
        "observed_at": payload.get("observed_at"),
        "provider_observed_at": provider_time,
        "provider_freshness": "PROVIDER_TIMESTAMP" if provider_time else UNKNOWN,
        "retrieved_at": retrieved_at,
        "independent_momentum": independent,
        "executable_quote": False if classification != "fresh_provider_timestamp" else payload.get("costs_known") is True,
        "cached_duplicate": False,
    }


def _market_fingerprint(payload: dict[str, Any]) -> str:
    from app.services.stage49a4_runner import _observation_fingerprint

    return _observation_fingerprint(payload)


def _provider_time(value: Any) -> str | None:
    from app.services.stage49a4_runner import _provider_timestamp

    return _provider_timestamp(value)


def parse_news_feed(body: dict[str, Any] | str, retrieved_at: str, *, source: str = NEWS_SOURCE) -> list[dict[str, Any]]:
    """Parse an RSS document. A missing publication time stays unknown and is not replaced by retrieval time."""

    raw = body
    if isinstance(body, dict):
        raw = body.get("text") or body.get("xml") or ""
    if not isinstance(raw, str) or "<" not in raw:
        return []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []
    articles = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        published = (item.findtext("pubDate") or "").strip()
        if not title and not link:
            continue
        published_at = _rfc822(published)
        articles.append(
            {
                "source": source,
                "title": title,
                "url": link,
                "published_at": published_at,
                "retrieved_at": retrieved_at,
                "fingerprint": content_fingerprint(title, link),
                "credibility": "NAMED_SOURCE",
                "publication_timestamp_unknown": published_at is None,
            }
        )
    return articles


def _rfc822(value: str) -> str | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if not isinstance(parsed, datetime):
        return None
    return parsed.isoformat()


def rpc_allows_holder_sample(maximum: int, consumed: int, reserved: int) -> bool:
    """One largest-account read must leave the cost package and the post-entry reserve untouched."""

    return int(consumed) + int(reserved) + 1 + RPC_EXECUTION_COST_RESERVE + RPC_POST_ENTRY_RESERVE <= int(maximum)
