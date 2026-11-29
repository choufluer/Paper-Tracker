"""On-demand, loopback-only editor for Paper Tracker feedback.csv."""
from __future__ import annotations

import argparse
import csv
import hashlib
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
from pathlib import Path
import re
import secrets
from threading import Lock
from urllib.parse import parse_qs
import webbrowser

from review_workflow import FEEDBACK_FIELDS


ROOT = Path(__file__).resolve().parents[1]
ARXIV_ID = re.compile(r"\d{4}\.\d{4,5}|[a-zA-Z.-]+/\d{7}")
ARCHIVE_VALUES = ("", "yes", "no")
RATING_VALUES = ("", "0", "1", "2", "3", "4", "5")
MAX_BODY_BYTES = 1_000_000


def read_rows(path: Path) -> tuple[list[dict[str, str]], str]:
    """Read structurally valid CSV while allowing bad choices to be repaired in the UI."""
    if not path.exists():
        return [], "missing"
    raw = path.read_bytes()
    revision = hashlib.sha256(raw).hexdigest()
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    if reader.fieldnames != list(FEEDBACK_FIELDS):
        raise ValueError(f"{path} must have columns: {', '.join(FEEDBACK_FIELDS)}")
    rows = []
    seen = set()
    for number, row in enumerate(reader, start=2):
        key = (row.get("arxiv_id") or "").strip()
        if not ARXIV_ID.fullmatch(key) or key in seen or None in row:
            raise ValueError(f"Invalid or duplicate arXiv ID / CSV structure on line {number}")
        seen.add(key)
        rows.append({name: row.get(name) or "" for name in FEEDBACK_FIELDS})
    return rows, revision


def validate_submission(rows: list[dict[str, str]], fields: dict[str, list[str]]) -> list[dict[str, str]]:
    updated = []
    for row in rows:
        key = row["arxiv_id"]
        values = {}
        for name in ("rating", "archive", "notes"):
            submitted = fields.get(f"{name}:{key}")
            if submitted is None or len(submitted) != 1:
                raise ValueError(f"Choose a valid {name} for {key}")
            values[name] = submitted[0]
        if values["rating"] not in RATING_VALUES:
            raise ValueError(f"Rating for {key} must be blank or 0–5")
        if values["archive"] not in ARCHIVE_VALUES:
            raise ValueError(f"Archive for {key} must be blank, yes, or no")
        if len(values["notes"]) > 4000:
            raise ValueError(f"Notes for {key} exceed 4000 characters")
        updated.append({**row, **values})
    return updated


def save_rows(path: Path, rows: list[dict[str, str]], revision: str) -> None:
    _, current = read_rows(path)
    if current != revision:
        raise RuntimeError("Feedback changed while this page was open. Refresh and review before saving.")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".feedback-editor.tmp")
    try:
        with temporary.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=FEEDBACK_FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        _, latest = read_rows(path)
        if latest != revision:
            raise RuntimeError("Feedback changed during saving. Refresh and review before saving.")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _select(name: str, key: str, current: str, choices: tuple[str, ...]) -> str:
    display = {"": "Blank", "yes": "Yes", "no": "No"}
    options = []
    if current not in choices:
        options.append(f'<option value="invalid" selected disabled>Invalid: {escape(current)}</option>')
    for choice in choices:
        label = display.get(choice, choice)
        selected = " selected" if choice == current else ""
        options.append(f'<option value="{escape(choice)}"{selected}>{escape(label)}</option>')
    return f'<select name="{escape(name)}:{escape(key)}" aria-label="{escape(name)} for {escape(key)}">{"".join(options)}</select>'


def render(rows: list[dict[str, str]], revision: str, token: str, *, read_only: bool,
           message: str = "", error: str = "") -> bytes:
    parts = ["<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>",
             "<title>Paper Tracker Feedback</title><style>body{font:16px system-ui;max-width:1050px;margin:2rem auto;padding:0 1rem;color:#20252b}table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ddd;padding:.65rem;text-align:left;vertical-align:top}select,textarea{font:inherit;max-width:100%}textarea{width:20rem;height:4rem}button{font:inherit;padding:.6rem 1rem;margin-top:1rem}small{color:#555}.error{color:#a00}.ok{color:#176534}code{overflow-wrap:anywhere}</style>",
             "<h1>Paper Tracker Feedback</h1><p>Choose Blank, Yes, or No for Zotero archiving. Blank keeps the local PDF. Ratings and notes guide future model review. Changes take effect on the next run.</p>"]
    if read_only:
        parts.append("<p><strong>Read-only preview; saving is disabled.</strong></p>")
    if message:
        parts.append(f'<p class="ok">{escape(message)}</p>')
    if error:
        parts.append(f'<p class="error">{escape(error)}</p>')
    if any(row["archive"].strip().lower() not in ARCHIVE_VALUES or row["rating"].strip() not in RATING_VALUES for row in rows):
        parts.append('<p class="error">Some existing values are invalid. Choose valid values explicitly before saving.</p>')
    parts.append('<form method="post" action="/"><input type="hidden" name="token" value="' + escape(token) + '"><input type="hidden" name="revision" value="' + escape(revision) + '">')
    parts.append("<table><thead><tr><th>Paper</th><th>Rating</th><th>Archive</th><th>Notes</th></tr></thead><tbody>")
    for row in rows:
        key = row["arxiv_id"]
        parts.append("<tr><td>" + escape(row["title"]) + "<br><small>" + escape(key) + "</small></td><td>" +
                     _select("rating", key, row["rating"].strip(), RATING_VALUES) + "</td><td>" +
                     _select("archive", key, row["archive"].strip().lower(), ARCHIVE_VALUES) +
                     "</td><td><textarea name=\"notes:" + escape(key) + "\">" + escape(row["notes"]) + "</textarea></td></tr>")
    parts.append("</tbody></table>")
    if not rows:
        parts.append("<p>No feedback entries yet. Recommended papers with valid PDFs appear here after a run.</p>")
    if not read_only and rows:
        parts.append("<button type='submit'>Save feedback</button>")
    parts.append("</form><p><small>Archive=Yes requires Zotero to be enabled before the next production run. This page is available only on this computer.</small></p></html>")
    return "".join(parts).encode("utf-8")


def create_server(path: Path, port: int = 0, *, read_only: bool = False) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(32)
    save_lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path != "/":
                self.send_error(404)
                return
            try:
                rows, revision = read_rows(path)
                self._send(200, render(rows, revision, token, read_only=read_only))
            except (OSError, ValueError) as exc:
                self._send(500, render([], "", token, read_only=True, error=str(exc)))

        def do_POST(self) -> None:
            if self.path != "/" or read_only:
                self.send_error(403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BODY_BYTES:
                    raise ValueError("Invalid or oversized form submission")
                fields = parse_qs(self.rfile.read(size).decode("utf-8"), keep_blank_values=True)
                if fields.get("token") != [token]:
                    self.send_error(403)
                    return
                with save_lock:
                    rows, revision = read_rows(path)
                    if fields.get("revision") != [revision]:
                        self._send(409, render(rows, revision, token, read_only=False,
                                               error="Feedback changed while this page was open. Refresh before saving."))
                        return
                    updated = validate_submission(rows, fields)
                    save_rows(path, updated, revision)
                    rows, revision = read_rows(path)
                self._send(200, render(rows, revision, token, read_only=False, message="Feedback saved."))
            except RuntimeError as exc:
                rows, revision = read_rows(path)
                self._send(409, render(rows, revision, token, read_only=False, error=str(exc)))
            except (OSError, ValueError, UnicodeError) as exc:
                rows, revision = read_rows(path)
                self._send(400, render(rows, revision, token, read_only=False, error=str(exc)))

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Edit Paper Tracker feedback in a local browser")
    parser.add_argument("--feedback-file", type=Path, default=ROOT / "feedback.csv")
    parser.add_argument("--port", type=int, default=0, help="Local port; 0 selects a free port")
    parser.add_argument("--no-browser", action="store_true", help="Print the URL without opening a browser")
    parser.add_argument("--read-only", action="store_true", help="Preview feedback without allowing saves")
    args = parser.parse_args()
    server = create_server(args.feedback_file.resolve(), args.port, read_only=args.read_only)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Feedback editor: {url} (Ctrl+C to stop)", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
