"""Reusable local website review package for an external reader.

Reads the running read-only preview and audit API. It does not open the
production catalog, change the tunnel, or send a mutating request.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

from tools.preview_audit_page import PAGES, build_audit_model
from tools.readonly_audit_preview import AUDIT_SOURCES

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "chatgpt_review" / "latest"
HOST_FILE = ROOT / "data" / "preview_audit" / "allowed_host.txt"
BROWSER_RUNNER = ROOT / "tools" / "browser_runner"
BROWSER = BROWSER_RUNNER / "review_browser.mjs"
REDACT = re.compile(
    r"(?i)(api[_-]?key=|bearer\s|private[_-]?key|begin [a-z ]*private|mnemonic|seed phrase|confirm_[a-z0-9_]+|secret=)"
)
SENSITIVE_KEY = re.compile(
    r"(?i)(required_confirmation|required_operator|password|secret|api[_-]?key|private_key|mnemonic|credential|database_url|bearer)"
)


def redact_text(value: Any) -> str:
    if value is None or value == "":
        return "UNKNOWN"
    if isinstance(value, bool):
        text = "true" if value else "false"
    else:
        text = str(value)
    text = REDACT.sub("REDACTED", text)
    if len(text) > 500:
        return text[:500] + "..."
    return text


def sanitize(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if SENSITIVE_KEY.search(str(key)):
                cleaned[str(key)] = "REDACTED"
            else:
                cleaned[str(key)] = sanitize(item)
        return cleaned
    if isinstance(value, list):
        return [sanitize(item) for item in value[:40]]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return redact_text(value)


def project_root() -> Path:
    return ROOT


def _get_json(port: int, path: str) -> dict[str, Any] | None:
    request = Request(f"http://127.0.0.1:{port}{path}", headers={"Accept": "application/json", "User-Agent": "mha-review-export"})
    try:
        with urlopen(request, timeout=8) as response:
            if response.status != 200:
                return None
            payload = json.loads(response.read().decode("utf-8"))
    except (URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None
    return payload if isinstance(payload, dict) else None


def review_status(api_port: int) -> dict[str, Any]:
    sources = {key: _get_json(api_port, path) for key, path in AUDIT_SOURCES.items()}
    model = sanitize(build_audit_model(sources))
    stage46 = _get_json(api_port, "/api/v1/research/stage46") or {}
    status = _get_json(api_port, "/api/v1/status") or {}
    return sanitize(
        {
            "mode": "PAPER_ONLY",
            "read_only": True,
            "collection_triggered_by_this_export": False,
            "production_database_modified": False,
            "system_status": {
                "application": (status.get("application") or {}).get("status"),
                "environment": (status.get("application") or {}).get("environment"),
                "paper_mode": (status.get("paper_trading") or {}).get("mode"),
                "live_trading": (status.get("paper_trading") or {}).get("live_trading"),
                "database_backend": (status.get("database") or {}).get("backend"),
            },
            "development_stage": stage46.get("stage") or model.get("stage"),
            "dex_campaign_status": stage46.get("authorization_status"),
            "gecko_campaign_status": stage46.get("gecko_authorization_status"),
            "gecko_campaign_executed": stage46.get("gecko_campaign_executed"),
            "gecko_attempts": stage46.get("gecko_attempts"),
            "agent_decision": stage46.get("agent_decision") or model.get("agent_decision"),
            "provider_health": stage46.get("provider_health") or model.get("provider_health"),
            "genuine_new_pools": stage46.get("genuine_new_pools"),
            "security_completeness": stage46.get("security_completeness"),
            "paper_portfolio": {
                "mode": model.get("paper_mode"),
                "live_trading": model.get("live_trading"),
                "wallet_connected": model.get("wallet_connected"),
                "automatic_orders": model.get("automatic_orders"),
                "cash_available_usd": model.get("cash_available_usd"),
                "valuation_status": model.get("valuation_status"),
                "positions": model.get("positions"),
            },
            "market_data_coverage": {
                "tokens_requested": model.get("tokens_requested"),
                "tokens_observed": model.get("tokens_observed"),
                "genuine_provider_observations": model.get("genuine_provider_observations"),
                "research_candidates": model.get("research_candidates"),
                "liquidity_coverage_pct": model.get("liquidity_coverage_pct"),
                "request_budget": model.get("request_budget_usage"),
                "missing_evidence": model.get("missing_evidence"),
                "catalog_tokens": model.get("catalog_tokens"),
                "catalog_snapshots": model.get("catalog_snapshots"),
                "latest_snapshot_at": model.get("latest_snapshot_at"),
            },
            "providers": model.get("providers"),
            "dashboard_pages": [{"path": path, "title": title} for path, title in PAGES],
        }
    )


class _Forwarder(BaseHTTPRequestHandler):
    host_name = ""
    upstream_port = 5173

    def do_GET(self) -> None:  # noqa: N802
        self._forward()

    def do_HEAD(self) -> None:  # noqa: N802
        self._forward()

    def do_POST(self) -> None:  # noqa: N802
        self._reject()

    def do_PUT(self) -> None:  # noqa: N802
        self._reject()

    def do_PATCH(self) -> None:  # noqa: N802
        self._reject()

    def do_DELETE(self) -> None:  # noqa: N802
        self._reject()

    def _reject(self) -> None:
        body = b'{"detail":"review export is read-only"}'
        self.send_response(405)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _forward(self) -> None:
        connection = HTTPConnection("127.0.0.1", self.upstream_port, timeout=20)
        try:
            connection.request(
                self.command,
                self.path,
                headers={
                    "Host": self.host_name,
                    "Accept": self.headers.get("Accept", "*/*"),
                    "User-Agent": "mha-review-export",
                    "Connection": "close",
                },
            )
            response = connection.getresponse()
            body = response.read()
            content_type = response.getheader("Content-Type") or "application/octet-stream"
            self.send_response(response.status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body if self.command != "HEAD" else b"")))
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)
        except OSError:
            body = b'{"detail":"read-only preview unavailable"}'
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        finally:
            connection.close()

    def log_message(self, fmt: str, *args: object) -> None:
        return


def start_forwarder(host_name: str, upstream_port: int) -> tuple[ThreadingHTTPServer, int]:
    handler = type("ReviewForwarder", (_Forwarder,), {"host_name": host_name, "upstream_port": upstream_port})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, int(server.server_address[1])


def _run(command: list[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
    merged = os.environ.copy()
    merged.pop("MHA_AUDIT_READONLY", None)
    merged.pop("DATABASE_URL", None)
    if env:
        merged.update(env)
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=merged,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )
    output = REDACT.sub("REDACTED", (completed.stdout or "") + (completed.stderr or ""))
    return completed.returncode, output


def _node_env(extra: dict[str, str]) -> dict[str, str]:
    env = os.environ.copy()
    env.update(extra)
    env["PLAYWRIGHT_CHANNEL"] = env.get("PLAYWRIGHT_CHANNEL", "msedge")
    return env


def ensure_browser_runner() -> None:
    if (BROWSER_RUNNER / "node_modules" / "playwright").is_dir():
        return
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if npm is None:
        raise RuntimeError("npm is not available")
    code, output = _run([npm, "install", "--omit=dev"], BROWSER_RUNNER, {"PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1"})
    if code != 0:
        raise RuntimeError(f"browser runner install failed: {output[-2000:]}")


def capture_browser(origin: str, out_dir: Path) -> dict[str, Any]:
    ensure_browser_runner()
    code, output = _run(
        ["node", str(BROWSER), "capture"],
        ROOT,
        _node_env({"REVIEW_ORIGIN": origin, "REVIEW_DIR": str(out_dir)}),
    )
    capture_path = out_dir / "capture.json"
    if not capture_path.is_file():
        raise RuntimeError(f"browser capture failed: {output}")
    payload = json.loads(capture_path.read_text(encoding="utf-8"))
    capture_path.unlink()
    if code != 0:
        payload["capture_exit"] = code
    return sanitize(payload)


def write_pdf(out_dir: Path, summary: dict[str, Any], shots: list[dict[str, Any]], pdf_path: Path | None = None) -> None:
    rows = "".join(
        f"<tr><th>{html.escape(str(key))}</th><td>{html.escape(redact_text(value))}</td></tr>"
        for key, value in (
            ("Mode", summary.get("mode")),
            ("Stage", summary.get("development_stage")),
            ("Gecko campaign", summary.get("gecko_campaign_status")),
            ("Gecko attempts", summary.get("gecko_attempts")),
            ("Original Dex campaign", summary.get("dex_campaign_status")),
            ("System", (summary.get("system_status") or {}).get("application")),
            ("Agent decision", summary.get("agent_decision")),
            ("Provider health", summary.get("provider_health")),
            ("Genuine new pools", summary.get("genuine_new_pools")),
            ("Security", summary.get("security_completeness")),
            ("Paper cash USD", (summary.get("paper_portfolio") or {}).get("cash_available_usd")),
            ("Wallet connected", (summary.get("paper_portfolio") or {}).get("wallet_connected")),
            ("Automatic orders", (summary.get("paper_portfolio") or {}).get("automatic_orders")),
            ("Observed tokens", (summary.get("market_data_coverage") or {}).get("tokens_observed")),
            ("Console error groups", summary.get("console_error_count")),
            ("Failed requests", summary.get("failed_request_count")),
            ("Broken links", summary.get("broken_link_count")),
            ("Backend tests", (summary.get("tests") or {}).get("backend")),
            ("Frontend tests", (summary.get("tests") or {}).get("frontend")),
        )
    )
    figures = []
    index = ["<h2>Index</h2><ol>"]
    for number, shot in enumerate(shots, start=1):
        title = f"{number}. {shot.get('title')} — {shot.get('layout')}"
        src = html.escape((out_dir / str(shot.get("file"))).resolve().as_uri(), quote=True)
        index.append(f"<li>{html.escape(title)}</li>")
        figures.append(
            f"<section class='sheet'><h2>{html.escape(title)}</h2><img src=\"{src}\" alt=\"{html.escape(title)}\"></section>"
        )
    index.append("</ol>")
    document = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>MEME HUNTER AI website review</title>
<style>
@page {{ size: A4; margin: 12mm; }}
body {{ font-family: Segoe UI, sans-serif; margin: 0; color: #111; }}
table {{ border-collapse: collapse; width: 100%; margin-bottom: 16px; }}
th, td {{ border-bottom: 1px solid #ccc; text-align: left; padding: 4px 8px; vertical-align: top; }}
.sheet {{ break-after: page; page-break-after: always; height: 250mm; overflow: hidden; }}
img {{ width: auto; max-width: 100%; max-height: 220mm; object-fit: contain; object-position: top left; }}
</style></head><body>
<h1>MEME HUNTER AI website review</h1>
<p>PAPER_ONLY compact overview. Full-resolution PNGs stay in the screenshots folder. Desktop and mobile views are labeled in the index.</p>
<table>{rows}</table>
{''.join(index)}
{''.join(figures)}
</body></html>"""
    html_path = out_dir / "review.html"
    html_path.write_text(document, encoding="utf-8")
    ensure_browser_runner()
    code, output = _run(
        ["node", str(BROWSER), "pdf"],
        ROOT,
        _node_env({"REVIEW_HTML": str(html_path), "REVIEW_PDF": str(pdf_path or (out_dir / "MHA_Website_Review.pdf"))}),
    )
    expected = pdf_path or (out_dir / "MHA_Website_Review.pdf")
    if code != 0 or not expected.is_file():
        raise RuntimeError(f"PDF export failed: {output}")


def run_tests() -> dict[str, Any]:
    backend_code, backend_output = _run([sys.executable, "-m", "pytest", "-q", "--tb=line"], ROOT)
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if npm is None:
        raise RuntimeError("npm is not available")
    frontend_code, frontend_output = _run([npm, "test", "--", "--run"], ROOT / "frontend")
    text = f"backend_exit={backend_code}\n{backend_output}\n\nfrontend_exit={frontend_code}\n{frontend_output}\n"
    (OUT / "test_results.txt").write_text(text, encoding="utf-8")
    backend_ok = "passed" in backend_output and backend_code == 0
    frontend_ok = "passed" in frontend_output and frontend_code == 0
    return {
        "backend": "passed" if backend_ok else f"exit {backend_code}",
        "frontend": "passed" if frontend_ok else f"exit {frontend_code}",
        "backend_exit": backend_code,
        "frontend_exit": frontend_code,
    }


def export_review(*, preview_port: int = 5173, api_port: int = 8011, run_test_suite: bool = True) -> Path:
    if not HOST_FILE.is_file():
        raise RuntimeError("preview host file is missing; the export will not start a tunnel")
    host_name = HOST_FILE.read_text(encoding="utf-8").strip().split()[0].lower()
    if not host_name or "://" in host_name or "/" in host_name:
        raise RuntimeError("preview host file is not a bare hostname")
    OUT.mkdir(parents=True, exist_ok=True)
    for child in list(OUT.iterdir()):
        try:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        except PermissionError:
            continue
    (OUT / "screenshots").mkdir(parents=True, exist_ok=True)
    server, port = start_forwarder(host_name, preview_port)
    try:
        capture = capture_browser(f"http://127.0.0.1:{port}", OUT)
    finally:
        server.shutdown()
        server.server_close()
    status = review_status(api_port)
    tests = run_tests() if run_test_suite else {"backend": "not run", "frontend": "not run"}
    summary = {
        **status,
        "console_error_count": len(capture.get("consoleErrors") or []),
        "failed_request_count": len(capture.get("failedRequests") or []),
        "broken_link_count": len(capture.get("brokenLinks") or []),
        "tests": tests,
    }
    (OUT / "review.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (OUT / "console_errors.json").write_text(json.dumps(capture.get("consoleErrors") or [], indent=2), encoding="utf-8")
    (OUT / "failed_requests.json").write_text(json.dumps(capture.get("failedRequests") or [], indent=2), encoding="utf-8")
    (OUT / "broken_links.json").write_text(json.dumps(capture.get("brokenLinks") or [], indent=2), encoding="utf-8")
    text = (OUT / "review.json").read_text(encoding="utf-8")
    if REDACT.search(text):
        raise RuntimeError("sanitized review still contains a secret or authorization phrase")
    pdf_path = OUT / "MHA_Website_Review.pdf"
    try:
        with pdf_path.open("ab"):
            pass
    except PermissionError:
        pdf_path = OUT / "MHA_Website_Review_stage47b.pdf"
    write_pdf(OUT, summary, capture.get("shots") or [], pdf_path)
    return pdf_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Write a sanitized local website review package")
    parser.add_argument("--preview-port", type=int, default=5173)
    parser.add_argument("--api-port", type=int, default=8011)
    parser.add_argument("--skip-tests", action="store_true")
    args = parser.parse_args()
    pdf = export_review(preview_port=args.preview_port, api_port=args.api_port, run_test_suite=not args.skip_tests)
    print(pdf)


if __name__ == "__main__":
    main()
