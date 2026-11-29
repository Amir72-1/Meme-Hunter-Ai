"""Read-only audit preview gate. Does not open the production catalog or a tunnel."""

from __future__ import annotations

import json
import threading
from http.client import HTTPConnection
from pathlib import Path

from app.data_protection import project_live_catalog_path
from tools.preview_audit_page import build_audit_model, render_audit_html
from tools.readonly_audit_preview import PreviewState, classify, serve, valid_tunnel_host

HOST = "amber-audit.trycloudflare.com"
MINT = "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump"


def test_tunnel_host_pattern() -> None:
    assert valid_tunnel_host(HOST)
    assert not valid_tunnel_host("127.0.0.1")
    assert not valid_tunnel_host("localhost")
    assert not valid_tunnel_host("evil.example")
    assert not valid_tunnel_host("*.trycloudflare.com")
    assert not valid_tunnel_host(f"{HOST}:443")
    assert valid_tunnel_host("amber-audit.ngrok-free.app")
    assert valid_tunnel_host("amber-audit.localhost.run")
    assert not valid_tunnel_host("amber-audit.example.com")


def test_mutating_methods_and_unlisted_paths_denied() -> None:
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        action, detail = classify(method, "/api/v1/paper/portfolio", HOST, HOST)
        assert action == "deny" and detail == "method"
    assert classify("GET", "/api/v1/security/scan", HOST, HOST)[0] == "deny"
    assert classify("GET", "/api/v1/discovery/scan", HOST, HOST)[0] == "deny"
    assert classify("GET", "/docs", HOST, HOST)[0] == "deny"
    assert classify("GET", "/openapi.json", HOST, HOST)[0] == "deny"
    assert classify("GET", "/.env", HOST, HOST)[0] == "deny"
    assert classify("GET", "/meme_hunter.db", HOST, HOST)[0] == "deny"
    assert classify("GET", "/assets/../../.env", HOST, HOST)[0] == "deny"
    assert classify("GET", "/api/v1/paper/simulate", HOST, HOST)[0] == "deny"
    assert classify("OPTIONS", "/health", HOST, HOST)[0] == "deny"


def test_allowlist_and_host_lock() -> None:
    assert classify("GET", "/health", "127.0.0.1", HOST)[1] == "host"
    assert classify("GET", "/health", "other.trycloudflare.com", HOST)[1] == "host"
    assert classify("GET", "/health", HOST, None)[1] == "host"
    assert classify("GET", "/api/v1/tokens/intelligence?limit=20&offset=0&sort=snapshot_at&order=desc", HOST, HOST)[0] == "proxy"
    assert classify("GET", f"/api/v1/tokens/{MINT}/research", HOST, HOST)[0] == "proxy"
    assert classify("GET", "/api/v1/research/traders/status", HOST, HOST)[0] == "proxy"
    assert classify("GET", f"/api/v1/research/traders/{MINT}", HOST, HOST)[0] == "proxy"
    assert classify("GET", "/smart-trader", HOST, HOST)[0] == "spa"
    assert classify("GET", "/api/v1/tokens/intelligence?cmd=1", HOST, HOST)[0] == "deny"
    assert classify("GET", "/health?token=secret", HOST, HOST)[0] == "deny"
    assert classify("GET", "/audit", HOST, HOST)[0] == "audit"
    assert classify("GET", "/audit/status", HOST, HOST)[0] == "audit-status"
    assert classify("GET", "/audit/screenshots/overview-desktop.png", HOST, HOST)[0] == "screenshot"
    assert classify("GET", "/audit/screenshots/../.env", HOST, HOST)[0] == "deny"
    assert classify("POST", "/audit", HOST, HOST)[0] == "deny"


def test_preview_server_blocks_writes_and_serves_same_origin(tmp_path: Path) -> None:
    catalog = project_live_catalog_path()
    before = (catalog.stat().st_mtime, catalog.stat().st_size) if catalog.exists() else None
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>preview</title>", encoding="utf-8")
    (assets / "app.js").write_text("console.log('preview')", encoding="utf-8")
    (dist / ".env").write_text("SECRET=nope", encoding="utf-8")
    shots = tmp_path / "shots"
    shots.mkdir()
    (shots / "overview-desktop.png").write_bytes(b"\x89PNG\r\n\x1a\npreview")
    state = PreviewState(dist, upstream_port=9, allowed_host=HOST, screenshot_root=shots)
    server = serve(state, 0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        def request(method: str, target: str, host: str = HOST) -> tuple[int, bytes]:
            connection = HTTPConnection("127.0.0.1", port, timeout=8)
            connection.request(method, target, headers={"Host": host})
            response = connection.getresponse()
            body = response.read()
            connection.close()
            return response.status, body

        assert request("GET", "/smart-trader")[0] == 200
        assert b"preview" in request("GET", "/smart-trader")[1]
        assert request("GET", "/assets/app.js")[0] == 200
        assert request("GET", "/.env")[0] == 404
        assert request("POST", "/api/v1/paper/simulate")[0] == 405
        assert request("DELETE", "/api/v1/tokens")[0] == 405
        assert request("GET", "/health", host="127.0.0.1")[0] == 421
        status, body = request("GET", "/health")
        assert status == 502
        assert b"SECRET" not in body
        assert json.loads(body)["detail"] == "local dashboard API unavailable"
        audit_status, audit_body = request("GET", "/audit")
        assert audit_status == 200
        assert b"PAPER_ONLY" in audit_body
        assert b"<script" not in audit_body.lower()
        assert b"SECRET" not in audit_body
        assert request("GET", "/audit/status")[0] == 200
        assert request("GET", "/audit/screenshots/overview-desktop.png")[0] == 200
        assert request("GET", "/audit/screenshots/missing-desktop.png")[0] == 404
        assert request("POST", "/audit")[0] == 405
    finally:
        server.shutdown()
        thread.join(timeout=3)
    after = (catalog.stat().st_mtime, catalog.stat().st_size) if catalog.exists() else None
    assert before == after


def test_audit_html_omits_secrets_and_authorization_phrases() -> None:
    model = build_audit_model(
        {
            "stage46": {
                "stage": 46,
                "default_decision": "WAIT",
                "agent_decision": "WAIT",
                "authorization_status": "AWAITING_LIVE_AUTHORIZATION",
                "provider_health": "DOCUMENTED_NOT_LIVE_VERIFIED",
                "providers": {"geckoterminal_new_pools": {"coverage": "DOCUMENTED_NOT_LIVE_VERIFIED"}},
            },
            "research": {
                "engine_kind": "CONFIRM_NOT_A_REAL_AUTHORIZATION_PHRASE",
                "required_confirmation": "CONFIRM_ALSO_NOT_FOR_PUBLICATION",
                "collection_triggered": False,
            },
            "paper": {"mode": "SECRET=nope", "live_trading": False, "wallet_connected": False},
        }
    )
    page = render_audit_html(model)
    assert "CONFIRM_" not in page
    assert "SECRET" not in page
    assert "required_confirmation" not in page
    assert "REDACTED" in page
    assert "PAPER_ONLY" in page
    assert "WAIT" in page
    assert "DOCUMENTED_NOT_LIVE_VERIFIED" in page
