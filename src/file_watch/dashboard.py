"""A small, read-only local web dashboard: recent actions, confidence,
storage, and last-activity, in one page. Deliberately not part of the
always-on `watch` process -- it's a separate, on-demand command
(`file-watch dashboard`) so it costs nothing when nobody's looking at it,
and a bug in a UI can never touch the safety-critical watch/execute path.

Data comes from two places that were never meant to be joined, so the
join here is best-effort, not authoritative:
  - the journal table (db.py) -- the real, structured record of every
    move: src/dest/status/timestamp.
  - the rotating app log (logger.py) -- the only place a classifier
    decision's confidence gets written down today. Correlated to a
    journal row by filename (paths change as a file moves through the
    pipeline, but the filename is stable), taking the most recent
    log mention. Good enough for an observability page; nothing here
    is used to make routing decisions.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import webbrowser
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from file_watch.maintenance import storage_report

DEFAULT_PORT = 8420
MAX_LOG_LINES_SCANNED = 20_000
MAX_ACTIONS = 200

_LOG_LINE_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} ")
_AUTO_ACCEPTED_RE = re.compile(
    r"auto-accept: applying AI subfolder suggestion for (?P<path>.+?) -> .+? "
    r"\(confidence=(?P<confidence>[\d.]+) >= threshold=(?P<threshold>[\d.]+)\)"
)
_AUTO_DECLINED_RE = re.compile(
    r"auto-accept: declining low-confidence AI subfolder suggestion for (?P<path>.+?) "
    r"\(confidence=(?P<confidence>[\d.]+) < threshold=(?P<threshold>[\d.]+)\)"
)
_NONINTERACTIVE_SKIP_RE = re.compile(
    r"non-interactive: skipping AI subfolder suggestion for (?P<path>.+?) \(would move to .+?\)"
)


def _organize_relative_parts(dest_path: Path, organize_root: Path) -> tuple[str, str] | None:
    """(category, subfolder) for a path under organize_root, or None if
    it isn't under organize_root at all (declined/unrouted files)."""
    try:
        relative = dest_path.relative_to(organize_root)
    except ValueError:
        return None
    parts = relative.parts
    if len(parts) < 2:
        return None  # a file directly in organize_root, no category
    category = parts[0]
    subfolder = "/".join(parts[1:-1])
    return category, subfolder


def parse_log_confidence(log_path: Path, max_lines: int = MAX_LOG_LINES_SCANNED) -> dict[str, dict]:
    """filename -> {"confidence": float, "outcome": str} for the most
    recent AI subfolder decision mentioning that filename. Best-effort:
    a missing or unreadable log file just means no confidence data, not
    an error -- this is an observability page, not a safety path."""
    if not log_path.exists():
        return {}

    events: dict[str, dict] = {}
    try:
        lines = log_path.read_text(errors="replace").splitlines()
    except OSError:
        return {}

    for line in lines[-max_lines:]:
        if not _LOG_LINE_RE.match(line):
            continue  # a traceback continuation line, not a new log record

        match = _AUTO_ACCEPTED_RE.search(line)
        if match:
            name = Path(match.group("path")).name
            events[name] = {"confidence": float(match.group("confidence")), "outcome": "accepted"}
            continue

        match = _AUTO_DECLINED_RE.search(line)
        if match:
            name = Path(match.group("path")).name
            events[name] = {"confidence": float(match.group("confidence")), "outcome": "declined"}
            continue

        match = _NONINTERACTIVE_SKIP_RE.search(line)
        if match:
            name = Path(match.group("path")).name
            events[name] = {"confidence": None, "outcome": "declined"}

    return events


def recent_actions(
    conn: sqlite3.Connection,
    organize_root: Path,
    log_path: Path,
    limit: int = MAX_ACTIONS,
) -> list[dict]:
    confidence_by_name = parse_log_confidence(log_path)

    rows = conn.execute(
        "SELECT id, created_at, src_path, dest_path, reason, status "
        "FROM journal ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()

    actions = []
    for row in rows:
        dest_path = Path(row["dest_path"])
        parts = _organize_relative_parts(dest_path, organize_root)
        category, subfolder = parts if parts is not None else ("", "")
        confidence_info = confidence_by_name.get(dest_path.name, {})
        actions.append(
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "filename": dest_path.name,
                "category": category,
                "subfolder": subfolder,
                "status": row["status"],
                "reason": row["reason"],
                "confidence": confidence_info.get("confidence"),
                "ai_outcome": confidence_info.get("outcome"),
            }
        )
    return actions


def summary_stats(conn: sqlite3.Connection) -> dict:
    total_committed = conn.execute(
        "SELECT COUNT(*) AS n FROM journal WHERE status = 'committed'"
    ).fetchone()["n"]
    total_undone = conn.execute(
        "SELECT COUNT(*) AS n FROM journal WHERE status = 'undone'"
    ).fetchone()["n"]
    total_pending = conn.execute(
        "SELECT COUNT(*) AS n FROM journal WHERE status = 'pending'"
    ).fetchone()["n"]
    last_activity = conn.execute("SELECT MAX(created_at) AS t FROM journal").fetchone()["t"]
    return {
        "total_committed": total_committed,
        "total_undone": total_undone,
        "total_pending": total_pending,
        "last_activity": last_activity,
    }


def dashboard_data(conn: sqlite3.Connection, organize_root: Path, log_path: Path) -> dict:
    storage = storage_report(organize_root) if organize_root.exists() else None
    return {
        "summary": summary_stats(conn),
        "actions": recent_actions(conn, organize_root, log_path),
        "storage": asdict(storage) if storage is not None else None,
    }


_PAGE_TEMPLATE = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>file-watch dashboard</title>
<style>
  :root {
    color-scheme: light dark;
    --bg: #f5f6f8; --card: #ffffff; --text: #1a1d21; --muted: #6b7280;
    --border: #e5e7eb; --accent: #2563eb;
    --good: #16a34a; --warn: #d97706; --bad: #9ca3af;
  }
  @media (prefers-color-scheme: dark) {
    :root { --bg: #15171a; --card: #1e2126; --text: #e8eaed; --muted: #9aa1ab; --border: #2c3037; }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 24px; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 14px;
  }
  h1 { font-size: 18px; font-weight: 600; margin: 0 0 4px; }
  .subtitle { color: var(--muted); margin: 0 0 20px; font-size: 13px; }
  .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 12px; margin-bottom: 20px; }
  .stat-card {
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 14px 16px;
  }
  .stat-value { font-size: 22px; font-weight: 600; }
  .stat-label { color: var(--muted); font-size: 12px; margin-top: 2px; }
  .panel {
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 16px; margin-bottom: 20px; overflow-x: auto;
  }
  .panel h2 { font-size: 14px; margin: 0 0 12px; }
  table { border-collapse: collapse; width: 100%; white-space: nowrap; }
  th, td { text-align: left; padding: 6px 10px; font-size: 12.5px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-weight: 500; }
  tr:last-child td { border-bottom: none; }
  .badge {
    display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11px; font-weight: 600;
  }
  .status-committed { background: rgba(22,163,74,.15); color: var(--good); }
  .status-undone { background: rgba(156,163,175,.2); color: var(--bad); }
  .status-pending { background: rgba(217,119,6,.15); color: var(--warn); }
  .conf-bar-bg { width: 60px; height: 6px; border-radius: 3px; background: var(--border); display: inline-block; vertical-align: middle; margin-right: 6px; }
  .conf-bar-fill { height: 6px; border-radius: 3px; display: block; }
  .storage-row { display: flex; align-items: center; gap: 10px; padding: 4px 0; }
  .storage-name { width: 120px; flex-shrink: 0; }
  .storage-bar-bg { flex: 1; height: 8px; border-radius: 4px; background: var(--border); overflow: hidden; }
  .storage-bar-fill { height: 8px; background: var(--accent); }
  .storage-size { width: 70px; text-align: right; color: var(--muted); font-size: 12px; }
  .empty { color: var(--muted); padding: 12px 0; }
  .refresh-note { color: var(--muted); font-size: 11px; margin-top: -8px; margin-bottom: 20px; }
</style>
</head>
<body>
  <h1>file-watch</h1>
  <p class="subtitle">Local file organization &mdash; live dashboard</p>

  <div class="stats" id="stats"></div>
  <p class="refresh-note" id="refresh-note">Loading&hellip;</p>

  <div class="panel">
    <h2>Storage by category</h2>
    <div id="storage"></div>
  </div>

  <div class="panel">
    <h2>Recent actions</h2>
    <div id="actions"></div>
  </div>

<script>
function fmtBytes(n) {
  if (n < 1024) return n + " B";
  if (n < 1024*1024) return (n/1024).toFixed(1) + " KB";
  if (n < 1024*1024*1024) return (n/1024/1024).toFixed(1) + " MB";
  return (n/1024/1024/1024).toFixed(1) + " GB";
}
function escapeHtml(s) {
  const div = document.createElement("div");
  div.textContent = s === null || s === undefined ? "" : String(s);
  return div.innerHTML;
}
function confColor(c) {
  if (c === null || c === undefined) return "var(--bad)";
  if (c >= 0.75) return "var(--good)";
  if (c >= 0.5) return "var(--warn)";
  return "var(--bad)";
}
function render(data) {
  const s = data.summary;
  document.getElementById("stats").innerHTML = `
    <div class="stat-card"><div class="stat-value">${s.total_committed}</div><div class="stat-label">Files organized</div></div>
    <div class="stat-card"><div class="stat-value">${s.total_pending}</div><div class="stat-label">Pending (dry-run)</div></div>
    <div class="stat-card"><div class="stat-value">${s.total_undone}</div><div class="stat-label">Undone</div></div>
    <div class="stat-card"><div class="stat-value">${s.last_activity ? s.last_activity.replace("T"," ").slice(0,19) : "&mdash;"}</div><div class="stat-label">Last activity</div></div>
  `;
  document.getElementById("refresh-note").textContent =
    "Updated " + new Date().toLocaleTimeString() + " · refreshes every 5s";

  const storageDiv = document.getElementById("storage");
  if (!data.storage || !Object.keys(data.storage.by_subdir).length) {
    storageDiv.innerHTML = '<p class="empty">Nothing organized yet.</p>';
  } else {
    const entries = Object.entries(data.storage.by_subdir).sort((a,b) => b[1]-a[1]);
    const max = entries.length ? entries[0][1] : 1;
    storageDiv.innerHTML = entries.map(([name, size]) => `
      <div class="storage-row">
        <div class="storage-name">${escapeHtml(name)}</div>
        <div class="storage-bar-bg"><div class="storage-bar-fill" style="width:${Math.max(2, size/max*100)}%"></div></div>
        <div class="storage-size">${fmtBytes(size)}</div>
      </div>
    `).join("");
  }

  const actionsDiv = document.getElementById("actions");
  if (!data.actions.length) {
    actionsDiv.innerHTML = '<p class="empty">No actions yet.</p>';
  } else {
    const rows = data.actions.map(a => {
      const conf = a.confidence !== null && a.confidence !== undefined
        ? `<span class="conf-bar-bg"><span class="conf-bar-fill" style="width:${a.confidence*100}%;background:${confColor(a.confidence)}"></span></span>${a.confidence.toFixed(2)}`
        : (a.ai_outcome ? `<span style="color:var(--muted)">n/a</span>` : "&mdash;");
      const sub = a.subfolder ? escapeHtml(a.subfolder) : (a.category ? "<em style='color:var(--muted)'>(root)</em>" : "&mdash;");
      return `<tr>
        <td>${a.created_at.replace("T"," ").slice(0,19)}</td>
        <td>${escapeHtml(a.filename)}</td>
        <td>${escapeHtml(a.category) || "&mdash;"}</td>
        <td>${sub}</td>
        <td>${conf}</td>
        <td><span class="badge status-${a.status}">${escapeHtml(a.status)}</span></td>
      </tr>`;
    }).join("");
    actionsDiv.innerHTML = `<table>
      <thead><tr><th>Time</th><th>File</th><th>Category</th><th>Subfolder</th><th>Confidence</th><th>Status</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  }
}
function refresh() {
  fetch("/api/data").then(r => r.json()).then(render).catch(() => {
    document.getElementById("refresh-note").textContent = "Could not reach the dashboard server.";
  });
}
refresh();
setInterval(refresh, 5000);
</script>
</body>
</html>
"""


def _make_handler(db_path: Path, organize_root: Path, log_path: Path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002 - stdlib signature
            pass  # keep it quiet; this is a local personal dashboard, not a real server

        def do_GET(self) -> None:
            if self.path.rstrip("/") in ("", ""):
                self._send(200, "text/html; charset=utf-8", _PAGE_TEMPLATE.encode())
            elif self.path == "/api/data":
                conn = sqlite3.connect(db_path)
                conn.row_factory = sqlite3.Row
                try:
                    data = dashboard_data(conn, organize_root, log_path)
                finally:
                    conn.close()
                self._send(200, "application/json", json.dumps(data).encode())
            else:
                self._send(404, "text/plain", b"not found")

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def run_dashboard(
    db_path: Path,
    organize_root: Path,
    log_path: Path,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
) -> None:
    server = ThreadingHTTPServer((host, port), _make_handler(db_path, organize_root, log_path))
    url = f"http://{host}:{port}/"
    print(f"Dashboard running at {url} (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
