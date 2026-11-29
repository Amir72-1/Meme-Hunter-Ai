"""Temporary same-origin read-only preview for an external audit.

Binds to 127.0.0.1 only. Serves the built dashboard and proxies an allowlist of
GET/HEAD dashboard routes to the local API. POST, PUT, PATCH, and DELETE are
rejected before any upstream call. This process does not open the catalog,
read .env, or start collectors.

The public Host must be the single armed tunnel hostname. Until that name is
armed, every request is refused. Localhost is not treated as public access.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from tools.preview_audit_page import build_audit_model, render_audit_html

HOST_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.(?:trycloudflare\.com|ngrok-free\.app|ngrok\.app|localhost\.run)$"
)
SHOT_RE = re.compile(
    r"^/audit/screenshots/(overview|tokens|opportunities|security|portfolio|intelligence|smart-trader|system)-(desktop|mobile)\.png$"
)
MINT_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
ASSET_RE = re.compile(r"^assets/[A-Za-z0-9._-]+$")
MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
QUERY_KEYS = frozenset(
    {
        "limit",
        "offset",
        "sort",
        "order",
        "q",
        "min_liquidity",
        "opportunity_status",
        "ranking_label",
        "stage",
        "source",
        "evidence_kind",
        "mint",
        "quote_in_wsol",
        "direction",
        "size",
        "status",
        "label",
    }
)
EXACT_API = frozenset(
    {
        "/health",
        "/api/v1/status",
        "/api/v1/paper/status",
        "/api/v1/paper/portfolio",
        "/api/v1/paper/orders",
        "/api/v1/paper/pumpswap-historical-preview",
        "/api/v1/paper/auto-entry/status",
        "/api/v1/paper/auto-exit/status",
        "/api/v1/tokens",
        "/api/v1/tokens/intelligence",
        "/api/v1/security/summary",
        "/api/v1/security/high-risk",
        "/api/v1/security/status",
        "/api/v1/discovery/status",
        "/api/v1/scheduler/status",
        "/api/v1/readiness",
        "/api/v1/readiness/health",
        "/api/v1/readiness/coverage",
        "/api/v1/intelligence/status",
        "/api/v1/intelligence/news",
        "/api/v1/intelligence/narratives",
        "/api/v1/market-monitor/status",
        "/api/v1/opportunities",
        "/api/v1/research/coverage",
        "/api/v1/research/candidates",
        "/api/v1/research/status",
        "/api/v1/research/stage46",
        "/api/v1/research/stage47",
        "/api/v1/research/dashboard",
        "/api/v1/research/traders/status",
        "/api/v1/research/traders",
        "/api/v1/research/traders/patterns",
    }
)
MINT_API = (
    re.compile(r"^/api/v1/paper/(?:identity|evidence|quotes|decision-summary|readiness-checklist|order-preflight)/([1-9A-HJ-NP-Za-km-z]{32,44})$"),
    re.compile(r"^/api/v1/tokens/([1-9A-HJ-NP-Za-km-z]{32,44})(?:/(?:research|history))?$"),
    re.compile(r"^/api/v1/security/tokens/([1-9A-HJ-NP-Za-km-z]{32,44})(?:/history)?$"),
    re.compile(r"^/api/v1/opportunities/([1-9A-HJ-NP-Za-km-z]{32,44})(?:/history)?$"),
    re.compile(r"^/api/v1/research/traders/([1-9A-HJ-NP-Za-km-z]{32,44})$"),
)
SPA_EXACT = frozenset({"/", "/tokens", "/opportunities", "/security", "/portfolio", "/intelligence", "/smart-trader", "/system"})
SPA_MINT = re.compile(r"^/tokens/[1-9A-HJ-NP-Za-km-z]{32,44}$")
SENSITIVE = re.compile(r"(?i)(\.env|\.db|\.sqlite|private|secret|credential|seed|\.pem|\.key)")
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def valid_tunnel_host(value: str) -> bool:
    host = value.strip().lower().rstrip(".")
    return bool(host) and HOST_RE.fullmatch(host) is not None


def _clean_path(target: str) -> str | None:
    if not target.startswith("/") or "\\" in target or "\x00" in target:
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or parts.fragment:
        return None
    path = parts.path
    if "%" in path or ".." in path or SENSITIVE.search(path):
        return None
    if not path.startswith("/"):
        return None
    return path


def _query_ok(target: str) -> bool:
    pairs = parse_qsl(urlsplit(target).query, keep_blank_values=True)
    if len(pairs) > 16:
        return False
    for key, value in pairs:
        if key not in QUERY_KEYS or len(value) > 80 or "\x00" in value:
            return False
    return True


AUDIT_SOURCES = {
    "health": "/health",
    "stage46": "/api/v1/research/stage46",
    "coverage": "/api/v1/research/coverage",
    "research": "/api/v1/research/status",
    "paper": "/api/v1/paper/status",
    "portfolio": "/api/v1/paper/portfolio",
    "security": "/api/v1/security/summary",
    "readiness": "/api/v1/readiness",
    "intelligence": "/api/v1/intelligence/status",
}
AUDIT_CSP = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


def classify(method: str, target: str, host: str, allowed_host: str | None) -> tuple[str, str]:
    """Return (action, detail). action is deny, static, spa, proxy, audit, audit-status, or screenshot."""
    verb = method.upper()
    if verb in MUTATING:
        return "deny", "method"
    if verb not in {"GET", "HEAD"}:
        return "deny", "method"
    presented = host.split(",")[0].strip().lower()
    if ":" in presented:
        return "deny", "host"
    if not allowed_host or presented != allowed_host:
        return "deny", "host"
    path = _clean_path(target)
    if path is None or not _query_ok(target):
        return "deny", "path"
    if path in {"/favicon.ico", "/favicon.svg"}:
        return "favicon", path
    if path == "/audit":
        return "audit", path
    if path == "/audit/status":
        return "audit-status", path
    shot = SHOT_RE.fullmatch(path)
    if shot:
        return "screenshot", f"{shot.group(1)}-{shot.group(2)}.png"
    if path in SPA_EXACT or SPA_MINT.fullmatch(path):
        return "spa", path
    if path.startswith("/assets/"):
        relative = path.lstrip("/")
        if ASSET_RE.fullmatch(relative) and Path(relative).suffix.lower() in CONTENT_TYPES:
            return "static", relative
        return "deny", "path"
    if path in EXACT_API:
        return "proxy", path
    for pattern in MINT_API:
        if pattern.fullmatch(path):
            return "proxy", path
    return "deny", "path"


class PreviewState:
    def __init__(
        self,
        static_root: Path,
        upstream_port: int,
        allowed_host: str | None = None,
        screenshot_root: Path | None = None,
    ) -> None:
        self.static_root = static_root.resolve()
        self.upstream_port = upstream_port
        self.screenshot_root = (screenshot_root or (project_root() / "data" / "preview_audit" / "screenshots")).resolve()
        self.allowed_host = allowed_host
        self.lock = threading.Lock()

    def set_host(self, host: str) -> None:
        cleaned = host.strip().lower().rstrip(".")
        if not valid_tunnel_host(cleaned):
            raise ValueError("allowed host must be the single generated tunnel hostname")
        with self.lock:
            self.allowed_host = cleaned

    def host(self) -> str | None:
        with self.lock:
            return self.allowed_host


def static_file(state: PreviewState, relative: str) -> Path | None:
    candidate = (state.static_root / relative).resolve()
    root = state.static_root
    if root not in candidate.parents and candidate != root:
        return None
    if not candidate.is_file():
        return None
    if candidate.suffix.lower() not in CONTENT_TYPES:
        return None
    return candidate


def proxy_get(state: PreviewState, target: str, timeout: float = 8) -> tuple[int, bytes, str]:
    connection = HTTPConnection("127.0.0.1", state.upstream_port, timeout=timeout)
    try:
        connection.request(
            "GET",
            target,
            headers={
                "Host": f"127.0.0.1:{state.upstream_port}",
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "Connection": "close",
                "User-Agent": "mha-readonly-preview",
            },
        )
        response = connection.getresponse()
        body = response.read(5_000_001)
        if len(body) > 5_000_000:
            return 502, b'{"detail":"upstream response too large"}', "application/json"
        content_type = response.getheader("Content-Type") or "application/json"
        if "json" not in content_type and "text/plain" not in content_type:
            return 502, b'{"detail":"upstream content type refused"}', "application/json"
        return response.status, body, "application/json" if "json" in content_type else "text/plain; charset=utf-8"
    except OSError:
        return 502, b'{"detail":"local dashboard API unavailable"}', "application/json"
    finally:
        connection.close()


def _read_audit_source(state: PreviewState, key: str, path: str) -> tuple[str, dict | None]:
    status, body, content_type = proxy_get(state, path, timeout=1.5)
    if status != 200 or "json" not in content_type:
        return key, None
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return key, None
    return key, parsed if isinstance(parsed, dict) else None


def load_audit_sources(state: PreviewState) -> dict[str, dict | None]:
    with ThreadPoolExecutor(max_workers=len(AUDIT_SOURCES)) as pool:
        pairs = pool.map(lambda item: _read_audit_source(state, item[0], item[1]), AUDIT_SOURCES.items())
    return dict(pairs)


def screenshot_file(state: PreviewState, name: str) -> Path | None:
    if "/" in name or "\\" in name or ".." in name or not name.endswith(".png"):
        return None
    root = state.screenshot_root
    candidate = (root / name).resolve()
    if root not in candidate.parents or not candidate.is_file():
        return None
    if candidate.stat().st_size > 4_000_000:
        return None
    return candidate


def _send(
    handler: BaseHTTPRequestHandler,
    status: int,
    body: bytes,
    content_type: str,
    csp: str = "frame-ancestors 'none'",
) -> None:
    if handler.command == "HEAD":
        body = b""
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("X-Frame-Options", "DENY")
    handler.send_header("Content-Security-Policy", csp)
    handler.send_header("X-MHA-Mode", "PAPER_ONLY")
    handler.send_header("X-MHA-Preview", "read-only")
    handler.end_headers()
    if body:
        handler.wfile.write(body)


def make_handler(state: PreviewState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch()

        def do_HEAD(self) -> None:  # noqa: N802
            self._dispatch()

        def do_POST(self) -> None:  # noqa: N802
            self._deny_method()

        def do_PUT(self) -> None:  # noqa: N802
            self._deny_method()

        def do_PATCH(self) -> None:  # noqa: N802
            self._deny_method()

        def do_DELETE(self) -> None:  # noqa: N802
            self._deny_method()

        def _deny_method(self) -> None:
            _send(self, 405, b'{"detail":"preview is read-only"}', "application/json")

        def _dispatch(self) -> None:
            host = self.headers.get("Host", "")
            action, detail = classify(self.command, self.path, host, state.host())
            if action == "favicon":
                icon = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><rect width="16" height="16" fill="#111827"/></svg>'
                _send(self, 200, b"" if self.command == "HEAD" else icon, "image/svg+xml")
                return
            if action == "deny":
                status = 405 if detail == "method" else 421 if detail == "host" else 404
                _send(self, status, b'{"detail":"not available on the read-only preview"}', "application/json")
                return
            if action == "audit":
                page = render_audit_html(build_audit_model(load_audit_sources(state))).encode("utf-8")
                _send(self, 200, page, "text/html; charset=utf-8", AUDIT_CSP)
                return
            if action == "audit-status":
                payload = json.dumps(build_audit_model(load_audit_sources(state)), separators=(",", ":")).encode("utf-8")
                _send(self, 200, payload, "application/json", AUDIT_CSP)
                return
            if action == "screenshot":
                file_path = screenshot_file(state, detail)
                if file_path is None:
                    _send(self, 404, b'{"detail":"screenshot not available"}', "application/json")
                    return
                _send(self, 200, file_path.read_bytes() if self.command != "HEAD" else b"", "image/png")
                return
            if action in {"spa", "static"}:
                relative = "index.html" if action == "spa" else detail
                file_path = static_file(state, relative)
                if file_path is None:
                    _send(self, 404, b'{"detail":"not available on the read-only preview"}', "application/json")
                    return
                content_type = CONTENT_TYPES[file_path.suffix.lower()]
                _send(self, 200, file_path.read_bytes() if self.command != "HEAD" else b"", content_type)
                return
            status, body, content_type = proxy_get(state, self.path)
            _send(self, status, body, content_type)

        def log_message(self, fmt: str, *args) -> None:
            return

    return Handler


def watch_host_file(path: Path, state: PreviewState, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text and valid_tunnel_host(text):
            state.set_host(text.split()[0])
        stop.wait(0.5)


def serve(state: PreviewState, port: int, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    if host not in {"127.0.0.1", "::1"}:
        raise ValueError("preview binds to loopback only")

    class LoopbackServer(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if host == "::1" else socket.AF_INET
        allow_reuse_address = True

    server = LoopbackServer((host, port), make_handler(state))
    server.daemon_threads = True
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only MHA audit preview")
    parser.add_argument("--port", type=int, default=4180)
    parser.add_argument("--upstream-port", type=int, default=8000)
    parser.add_argument("--host-file", type=Path, default=None)
    parser.add_argument("--allowed-host", default=None)
    parser.add_argument("--bind", choices=("127.0.0.1", "localhost"), default="127.0.0.1")
    parser.add_argument("--static-root", type=Path, default=None)
    args = parser.parse_args()
    static_root = args.static_root or (project_root() / "frontend" / "dist")
    if not (static_root / "index.html").is_file():
        raise SystemExit("frontend/dist/index.html is missing. Build the dashboard before starting the preview.")
    state = PreviewState(static_root, args.upstream_port)
    if args.allowed_host:
        state.set_host(args.allowed_host)
    stop = threading.Event()
    if args.host_file:
        threading.Thread(target=watch_host_file, args=(args.host_file, state, stop), daemon=True).start()
    binds = ("127.0.0.1", "::1") if args.bind == "localhost" else ("127.0.0.1",)
    servers = [serve(state, args.port, host) for host in binds]
    print(
        json.dumps(
            {
                "bind": [f"{host}:{args.port}" for host in binds],
                "mode": "PAPER_ONLY",
                "methods": ["GET", "HEAD"],
                "mutating_methods_blocked": sorted(MUTATING),
                "upstream": f"127.0.0.1:{args.upstream_port}",
                "database": "not opened",
                "env_files": "not read",
                "allowed_host": state.host(),
                "arm_host_file": str(args.host_file) if args.host_file else None,
            }
        ),
        flush=True,
    )
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in servers[1:]]
    for thread in threads:
        thread.start()
    try:
        servers[0].serve_forever()
    finally:
        stop.set()
        for server in servers:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    main()
