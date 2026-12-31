"""Localhost review page for one job (T-014). Standard library only.

Bound to 127.0.0.1. Every request needs the random token in the URL and a localhost ``Host``
header, so another web page cannot read or submit the review. Requests are not logged.
"""

from __future__ import annotations

import secrets
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from core.job_store import JobStore
from core.review import ReviewPacket, ReviewRefused, export_approved, load_review, submit_review
from core.state_machine import JobState

_MAX_BODY = 2_000_000
_STYLE = (
    "body{font:14px system-ui,sans-serif;margin:12px}table{border-collapse:collapse;width:100%}"
    "td,th{border:1px solid #bbb;padding:4px 6px;vertical-align:top}"
    "td.n{text-align:right;white-space:nowrap}tr.flag{background:#fde8e8}"
    ".err{background:#fde8e8;padding:8px}iframe{width:100%;height:60vh}"
    "input[type=checkbox]{width:20px;height:20px}"
)


def render_page(packet: ReviewPacket, token: str, problems: tuple[str, ...] = ()) -> str:
    result = packet.result
    flagged: dict[int, list[str]] = {}
    for f in packet.findings:
        if f.row_n is not None:
            flagged.setdefault(f.row_n, []).append(f"{f.severity}: {f.message}")
    issues = []
    for index, f in enumerate(packet.findings):
        line = f"<b>{f.severity}</b> {escape(f.rule_id)}: {escape(f.message)}"
        if f.severity == "BLOCKER" and f.overridable:
            line += f'<br><input name="reason-{index}" size="60" placeholder="Reason to override">'
        elif f.severity == "BLOCKER":
            line += "<br>Cannot be overridden. This statement cannot be exported."
        issues.append(f"<li>{line}</li>")
    rows = []
    for row in sorted(result.rows, key=lambda r: (r.n not in flagged, r.n)):
        notes = "".join(f"<br><small>{escape(n)}</small>" for n in flagged.get(row.n, []))
        rows.append(
            f'<tr class="{"flag" if row.n in flagged else ""}">'
            f'<td><input type="checkbox" name="row" value="{row.n}" aria-label="row {row.n}"></td>'
            f"<td>{row.n}</td><td>{row.date:%d-%m-%Y}</td>"
            f"<td>{escape(row.description)}{notes}</td><td>{escape(row.reference)}</td>"
            f'<td class="n">{"" if row.debit is None else row.debit}</td>'
            f'<td class="n">{"" if row.credit is None else row.credit}</td>'
            f'<td class="n">{row.balance}</td>'
            f'<td><a href="/statement.pdf?t={token}#page={row.page}" target="pdf">'
            f"p{row.page}</a></td></tr>"
        )
    errors = "".join(f"<li>{escape(p)}</li>" for p in problems)
    return (
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        f"<title>Review</title><style>{_STYLE}</style><h2>Review every row</h2>"
        + (f'<div class="err"><b>Not exported:</b><ul>{errors}</ul></div>' if errors else "")
        + f"<p>{escape(result.bank_name or '')} &middot; {len(result.rows)} rows &middot; "
        f"opening {result.opening_balance} &middot; debits {result.total_debits} &middot; "
        f"credits {result.total_credits} &middot; closing {result.closing_balance}</p>"
        f'<iframe name="pdf" src="/statement.pdf?t={token}" title="statement"></iframe>'
        f'<form method="post" action="/submit?t={token}">'
        f'<input type="hidden" name="sha" value="{packet.sha256}">'
        + (f"<ul>{''.join(issues)}</ul>" if issues else "<p>No verification findings.</p>")
        + "<p>Compare each row with the statement and tick it.</p>"
        "<table><tr><th>OK</th><th>#</th><th>Date</th><th>Narration</th><th>Reference</th>"
        "<th>Debit</th><th>Credit</th><th>Balance</th><th>Page</th></tr>"
        + "".join(rows)
        + "</table><p><button>Approve and export to Excel</button></p></form>"
    )


class ReviewServer(HTTPServer):
    def __init__(
        self, store: JobStore, job_id: str, pdf: Path, output: Path, port: int = 0
    ) -> None:
        super().__init__(("127.0.0.1", port), _Handler)
        self.store = store
        self.job_id = job_id
        self.pdf = pdf
        self.output = output
        self.token = secrets.token_urlsafe(24)
        self.done = False

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/?t={self.token}"


class _Handler(BaseHTTPRequestHandler):
    server: ReviewServer

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """Nothing is logged: request lines carry the token."""

    def _allowed(self) -> bool:
        port = self.server.server_port
        token = parse_qs(urlsplit(self.path).query).get("t", [""])[0]
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}") or not (
            secrets.compare_digest(token.encode(), self.server.token.encode())
        ):
            self._send(403, "Forbidden")
            return False
        return True

    def _send(self, status: int, body: str | bytes, kind: str = "text/html") -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8" if kind == "text/html" else kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        if kind == "text/html":
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; frame-src 'self'; "
                "form-action 'self'",
            )
        self.end_headers()
        self.wfile.write(data)

    def _page(self, problems: tuple[str, ...] = (), status: int = 200) -> None:
        server = self.server
        if server.store.get_job(server.job_id).state is not JobState.NEEDS_REVIEW:
            self._send(409, "This job is no longer waiting for review.")
            return
        packet = load_review(server.store, server.job_id)
        self._send(status, render_page(packet, server.token, problems))

    def do_GET(self) -> None:  # noqa: N802
        if not self._allowed():
            return
        path = urlsplit(self.path).path
        if path == "/":
            self._page()
        elif path == "/statement.pdf":
            self._send(200, self.server.pdf.read_bytes(), "application/pdf")
        else:
            self._send(404, "Not found")

    def do_POST(self) -> None:  # noqa: N802
        if not self._allowed():
            return
        if urlsplit(self.path).path != "/submit":
            self._send(404, "Not found")
            return
        server = self.server
        port = server.server_port
        origin = self.headers.get("Origin")
        if origin not in (None, f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            self._send(403, "Forbidden")
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
            if not 0 < length <= _MAX_BODY:
                raise ValueError
            form = parse_qs(self.rfile.read(length).decode("ascii"), max_num_fields=100_000)
            rows = {int(v) for v in form.get("row", [])}
            reasons = {
                int(k.removeprefix("reason-")): v[0]
                for k, v in form.items()
                if k.startswith("reason-")
            }
        except (ValueError, UnicodeError):
            self._send(400, "Bad request")
            return
        try:
            # A job approved earlier whose export was refused goes straight to export.
            if server.store.get_job(server.job_id).state is not JobState.APPROVED:
                submit_review(
                    server.store,
                    server.job_id,
                    seen_sha256=form.get("sha", [""])[0],
                    reviewed_rows=rows,
                    reasons=reasons,
                )
            export_approved(server.store, server.job_id, server.output)
        except ReviewRefused as refused:
            if server.store.get_job(server.job_id).state is JobState.NEEDS_REVIEW:
                self._page(refused.problems, status=422)
            else:
                self._send(409, f"{escape(str(refused))}. Go back and submit again.")
            return
        server.done = True
        self._send(200, f"<h2>Exported</h2><p>{escape(str(server.output))}</p>")


def serve(server: ReviewServer) -> None:
    """Handle requests until the statement is exported."""
    while not server.done:
        server.handle_request()
