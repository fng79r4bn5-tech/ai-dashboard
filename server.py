#!/usr/bin/env python3
"""Small local helper for the dashboard. Serves it at http://localhost:8765/ and
lets the page tick Obsidian tasks and trigger a refresh.

Only listens on this Mac (127.0.0.1). Every change request must carry the secret
token that build_dashboard.py puts into the page, so other websites can't use it.
"""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import build_dashboard as bd
from vault_io import read_note

ROOT = Path(__file__).resolve().parent
PORT = 8765
ALLOWED_HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
build_lock = threading.Lock()
file_lock = threading.Lock()


def toggle_task(body):
    cfg = bd.load_config()
    vault = Path(cfg["obsidian"]["vault_path"]).expanduser().resolve()
    path = (vault / body["file"]).resolve()
    if vault not in path.parents or path.suffix != ".md":
        raise PermissionError("that file is outside your vault")
    line_no, raw, done = int(body["line"]), body["raw"], bool(body["done"])
    want_before = raw if done else raw.replace("[ ]", "[x]", 1)
    after = raw.replace("[ ]", "[x]", 1) if done else raw
    with file_lock:
        text = read_note(path, encoding="utf-8")
        lines = text.split("\n")
        if line_no >= len(lines) or lines[line_no].rstrip("\r") != want_before:
            raise ValueError("the note changed since the page was built. Click Refresh and try again")
        lines[line_no] = after + ("\r" if lines[line_no].endswith("\r") else "")
        path.write_text("\n".join(lines), encoding="utf-8")


def set_assignment(body):
    uid, done = str(body["uid"]), bool(body["done"])
    if not uid or len(uid) > 500:
        raise ValueError("bad assignment id")
    with file_lock:
        store = bd.load_done()
        if done:
            from datetime import date
            store[uid] = date.today().isoformat()
        else:
            store.pop(uid, None)
        bd.DONE_PATH.parent.mkdir(exist_ok=True)
        bd.DONE_PATH.write_text(json.dumps(store, indent=1))


def rebuild():
    with build_lock:
        out = subprocess.run([sys.executable, "-W", "ignore", str(ROOT / "build_dashboard.py")],
                             cwd=ROOT, capture_output=True, text=True, timeout=180)
        if out.returncode != 0:
            raise RuntimeError(out.stderr.strip().splitlines()[-1] if out.stderr.strip() else "build failed")


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _host_ok(self):
        return self.headers.get("Host", "") in ALLOWED_HOSTS

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        if self.path.split("?")[0] in ("/", "/index.html", "/dashboard.html"):
            page = ROOT / "dashboard.html"
            if not page.exists():
                return self._send(404, {"error": "dashboard not built yet"})
            return self._send(200, page.read_bytes(), "text/html; charset=utf-8")
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-Token") != bd.server_token():
            return self._send(403, {"error": "forbidden"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/api/task":
                toggle_task(body)
            elif self.path == "/api/assignment":
                set_assignment(body)
            elif self.path == "/api/refresh":
                rebuild()
            else:
                return self._send(404, {"error": "not found"})
            self._send(200, {"ok": True})
        except Exception as e:
            print(f"[server] {self.path} failed: {e}", file=sys.stderr)
            self._send(400, {"error": str(e)})

    def log_message(self, fmt, *args):
        print("[server] " + fmt % args, file=sys.stderr)


if __name__ == "__main__":
    print(f"Dashboard helper on http://localhost:{PORT}/", file=sys.stderr)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
