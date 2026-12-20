"""Context Gate page, web part. Standard Python only.
Start:  python3 server.py            own copy of the memory
        python3 server.py --live     the live memory (asks for nothing else; every change can still be undone here)
Then open http://127.0.0.1:8765. From another computer, first: ssh -N -L 8765:127.0.0.1:8765 your-server
A person's own AI apps can go through the gate at port 8766, see apps.py (--app-port 0 turns that off).
It listens on this machine only. Commands need the page's own key, so other web sites can't send them."""
from __future__ import annotations

import argparse
import json
import secrets
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import apps
import engine as eng

HERE = Path(__file__).resolve().parent
MAX_BODY = 4_000_000


class App:
    """One thing at a time: a message runs in the background, and everything else that changes the memory waits its turn."""

    def __init__(self, engine: eng.Engine) -> None:
        self.e, self.key, self.lock = engine, secrets.token_urlsafe(32), threading.Lock()
        self.job: dict | None = None
        self.apps = apps.Gateway(self)

    def state(self) -> dict:
        e, j = self.e, self.job
        snaps = e.snapshots()
        return {"version": eng.UI_VERSION, "live": e.live, "window": e.window, "window_ai_default": e.ai_default, "window_seen": e.window_seen, "default_window": eng.DEFAULT_WINDOW,
                "model": eng.config.DEFAULT_MODEL, "ai": e.ai(), "projects": e.projects(), "starts": [{"id": c["id"], "name": c["name"]} for c in eng.baseline.choices()], "save_problem": e.save_problem, "undo": snaps[-1] if snaps else None, "undo_steps": len(snaps),
                "job": None if j is None else {k: j[k] for k in ("id", "project", "text", "coding", "done")} | {"seconds": round(time.time() - j["t0"])},
                "waiting": e.waiting() if j is None or j["done"] else None, "apps": self.apps.state(), "hold": e.hold_state(), "has_rules": bool(eng.gate_rules)}

    def start(self, body: dict) -> dict:
        if not self.lock.acquire(blocking=False):
            raise eng.UserError("The model is still answering. Wait for it to finish.")
        job = {"id": secrets.token_hex(8), "project": body.get("project"), "text": body.get("text"), "coding": bool(body.get("coding")),
               "t0": time.time(), "done": False, "result": None, "error": None}
        self.job = job

        def run() -> None:
            try:
                job["result"] = self.e.message(job["project"], job["text"], job["coding"])
            except eng.UserError as exc:
                job["error"] = str(exc)
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                job["error"] = f"The message failed and was taken back: {exc}"
            finally:
                job["done"] = True
                self.lock.release()
        threading.Thread(target=run, daemon=True).start()
        return {"job": job["id"]}

    def job_state(self, job_id: str) -> dict:
        j = self.job
        if j is None or j["id"] != job_id:
            raise eng.UserError("That message is not known.")
        return {"done": j["done"], "seconds": round(time.time() - j["t0"]), "result": j["result"], "error": j["error"]}

    def get(self, path: str, q: dict) -> dict:
        e, p = self.e, q.get("project", "")
        if path == "/api/state": return self.state()
        if path == "/api/job": return self.job_state(q.get("id", ""))
        if path == "/api/history": return {"turns": e.history(p)}
        if path == "/api/sent": return e.sent(q.get("exchange", ""))
        if path == "/api/saves": return e.saves(p)
        if path == "/api/rules": return e.rules(p)
        if path == "/api/files": e._known(p); return {"files": e.context_files(p)}
        if path == "/api/file": return {"text": e.read_file(p, q.get("name", ""))}
        raise KeyError(path)

    def post(self, path: str, b: dict) -> dict:
        if path == "/api/message": return self.start(b)
        actions = {"/api/window": lambda: {"window": self.e.set_window(b.get("window"))},
                   "/api/ai/local": lambda: {"ai": self.e.use_local()},
                   "/api/ai/outside": lambda: {"ai": self.e.use_api(b.get("service"), b.get("address"), b.get("model"), b.get("key"))},
                   "/api/ai/check": lambda: self.e.check_api(b.get("service"), b.get("address"), b.get("key")),
                   "/api/ai/forget": lambda: {"ai": self.e.remove_key()},
                   "/api/hold": lambda: {"hold": self.e.set_hold(b.get("mb"))},
                   "/api/rules": lambda: self.e.save_rules(b.get("project"), b.get("rules")),
                   "/api/rules/once": lambda: self.e.rules_once(b.get("project"), b.get("on")),
                   "/api/apps": lambda: self.apps.change(b.get("on"), b.get("project")),
                   "/api/apps/remember": lambda: self.apps.remember(b.get("name"), b.get("on")),
                   "/api/apps/keep": lambda: self.apps.keep(b.get("id")),
                   "/api/project": lambda: {"name": self.e.new_project(b.get("name"), b.get("start"))},
                   "/api/save": lambda: self.e.save(b.get("project"), b.get("name")),
                   "/api/save/open": lambda: {"ok": self.e.load_save(b.get("project"), b.get("name")) is None},
                   "/api/save/remove": lambda: {"ok": self.e.remove_save(b.get("project"), b.get("name")) is None},
                   "/api/clear": lambda: {"ok": self.e.clear_project(b.get("project")) is None},
                   "/api/undo": lambda: {"undone": self.e.undo()},
                   "/api/decide": lambda: self.e.decide(b.get("approve")),
                   "/api/file/save": lambda: {"ok": self.e.save_file(b.get("project"), b.get("name"), b.get("text")) is None},
                   "/api/file/remove": lambda: {"ok": self.e.remove_file(b.get("project"), b.get("name")) is None}}
        act = actions[path]
        if not self.lock.acquire(blocking=False):
            raise eng.UserError("Something is still running. Wait for it to finish.")
        try:
            return act()
        finally:
            self.lock.release()


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "ContextGateUI", ""

        def log_message(self, *a) -> None:
            pass

        def reply(self, code: int, body: bytes, kind: str = "application/json") -> None:
            self.send_response(code)
            for k, v in (("Content-Type", kind + "; charset=utf-8"), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                         ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"), ("Referrer-Policy", "no-referrer"),
                         ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                          "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def send(self, code: int, data: dict) -> None:
            self.reply(code, json.dumps(data, ensure_ascii=False).encode("utf-8"))

        def allowed(self, command: bool) -> bool:
            host = self.headers.get("Host", "")
            if urlsplit("//" + host).hostname not in ("127.0.0.1", "localhost"):       # another name pointed at this machine
                return False
            origin = self.headers.get("Origin")
            if origin is not None and origin != "http://" + host:
                return False
            if not command:
                return True
            return (self.headers.get("Content-Type", "").split(";")[0] == "application/json"
                    and secrets.compare_digest(self.headers.get("X-Gate-Key", "").encode(), app.key.encode()))

        def answer(self, work) -> None:
            try:
                self.send(200, work())
            except eng.UserError as exc:
                self.send(400, {"error": str(exc)})
            except KeyError:
                self.send(404, {"error": "Not found."})
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                self.send(500, {"error": f"Something went wrong: {exc}"})

        def do_GET(self) -> None:
            u = urlsplit(self.path)
            if not self.allowed(False):
                return self.send(403, {"error": "Not allowed."})
            if u.path == "/":
                return self.reply(200, (HERE / "page.html").read_text(encoding="utf-8").replace("{{KEY}}", app.key).encode("utf-8"), "text/html")
            if u.path in ("/page.js", "/page.css"):
                return self.reply(200, (HERE / u.path[1:]).read_bytes(), "text/javascript" if u.path.endswith("js") else "text/css")
            if self.headers.get("X-Gate-Key", "") != app.key:
                return self.send(403, {"error": "This page is from an earlier start. Reload it."})
            q = {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
            self.answer(lambda: app.get(u.path, q))

        def do_POST(self) -> None:
            if not self.allowed(True):
                self.close_connection = True
                return self.send(403, {"error": "This page is from an earlier start. Reload it."})
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 < n <= MAX_BODY:
                self.close_connection = True
                return self.send(413, {"error": "That is too large."})
            try:
                body = json.loads(self.rfile.read(n))
                assert isinstance(body, dict)
            except (ValueError, AssertionError):
                return self.send(400, {"error": "That request could not be read."})
            self.answer(lambda: app.post(urlsplit(self.path).path, body))
    return Handler


def serve(home: Path, live: bool, port: int) -> tuple[ThreadingHTTPServer, App]:
    app = App(eng.Engine(home, live))
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(app)), app


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="use the live memory instead of this program's own copy")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--app-port", type=int, default=8766, help="where your own AI apps find the gate; 0 turns it off")
    a = ap.parse_args()
    srv, app = serve(HERE, a.live, a.port)
    if a.app_port:
        try:
            apps.serve(app.apps, a.app_port)
            print(f"Your AI apps find the gate on http://127.0.0.1:{a.app_port}", flush=True)
        except OSError as exc:                      # the page works without it
            print(f"Your AI apps can't use the gate now, port {a.app_port} is taken ({exc.strerror}).", flush=True)
    print(f"Context Gate UI on http://127.0.0.1:{a.port}  memory: {'LIVE' if a.live else 'own copy'}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
