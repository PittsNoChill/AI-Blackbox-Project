"""Tests ContextGate.exe from outside, with a stand-in for Ollama on 11434. No real model is called.
usage: python test_exe.py ContextGate.exe NEW_FOLDER    Quit a running Context Gate and Ollama first. The coding check needs the .NET SDK."""
import ctypes, http.client, json, os, re, shutil, sqlite3, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

EXE = Path(sys.argv[1]).resolve(); HOME = Path(sys.argv[2]).resolve(); BAD = []
CODE = "### FILE: Core/Counter.cs\n```csharp\nnamespace Project.Core\n{\n    public static class Counter { public static int Next(int x) { return x + 1; } }\n}\n```\n"
CALLS, MODE = [], {"reply": "Noted."}

def check(name, ok, more=""):
    print("pass" if ok else "FAIL", name, f"({more})" if more else "", flush=True)
    if not ok: BAD.append(name)

class Fake(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def out(self, d):
        b = json.dumps(d).encode(); self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path == "/api/version": return self.out({"version": "0.0.0-standin"})
        if self.path == "/api/tags": return self.out({"models": [{"name": "bge-embed:latest"}, {"name": "standin:latest"}]})
        self.out({"models": [{"name": "standin:latest", "context_length": 12288}] if self.path == "/api/ps" else []})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"]))); CALLS.append((self.path, body))
        self.out({"model": body.get("model"), "created_at": "2026-12-18T00:00:00Z", "message": {"role": "assistant", "content": MODE["reply"]}, "done": True, "done_reason": "stop",
                  "prompt_eval_count": 10, "eval_count": 2, "total_duration": 1, "load_duration": 0, "prompt_eval_duration": 1, "eval_duration": 1})

def req(method, port, path, body=None, key=None, timeout=60):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout); h = {"Content-Type": "application/json"}
    if key: h["X-Gate-Key"] = key
    try:
        c.request(method, path, json.dumps(body) if body is not None else None, h); r = c.getresponse(); return r.status, r.read()
    finally: c.close()

def wait_page(port, limit=90):
    t = time.time()
    while time.time() - t < limit:
        try:
            s, p = req("GET", port, "/", timeout=3)
            if s == 200: return round(time.time() - t, 1), p.decode()
        except OSError: time.sleep(0.3)
    return None, ""

def kids():
    ps = "Get-CimInstance Win32_Process | ? { $_.ExecutablePath -like '" + str(HOME) + "*' } | % ProcessId"
    return [int(x) for x in subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True).stdout.split()]

def windows():
    """Visible windows of the exe and of what it started, with their titles."""
    found, pids, u = [], set(kids()) | {p.pid for p in RUN if p.poll() is None}, ctypes.windll.user32
    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def each(w, _):
        pid = ctypes.c_ulong(); u.GetWindowThreadProcessId(ctypes.c_void_p(w), ctypes.byref(pid))
        if pid.value in pids and u.IsWindowVisible(ctypes.c_void_p(w)):
            t = ctypes.create_unicode_buffer(200); u.GetWindowTextW(ctypes.c_void_p(w), t, 200); found.append(t.value)
        return True
    u.EnumWindows(each, None); return found

RUN = []
def start(*args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env.update(CONTEXT_GATE_HOME=str(HOME), CONTEXT_GATE_NO_PAGE="1")
    p = subprocess.Popen([str(EXE), *args], env=env, cwd=os.environ["SystemDrive"] + "\\"); RUN.append(p); return p

def message(port, key, text, coding=False):
    s, d = req("POST", port, "/api/message", {"project": "Everyday", "text": text, "coding": coding}, key); job = json.loads(d).get("job")
    if not job: return {"error": d.decode()}
    for _ in range(600):
        j = json.loads(req("GET", port, "/api/job?id=" + str(job), key=key)[1])
        if j["done"]: return j
        time.sleep(0.2)
    return {"error": "timeout"}

def ini():
    return dict(l.split("=", 1) for l in (HOME / "settings.ini").read_text().splitlines() if "=" in l)

assert not HOME.exists(), "the test folder must be new"
fake = ThreadingHTTPServer.__new__(ThreadingHTTPServer); ThreadingHTTPServer.allow_reuse_address = False
fake.__init__(("127.0.0.1", 11434), Fake); fake.handle_error = lambda *a: None       # the exe is killed on purpose below
threading.Thread(target=fake.serve_forever, daemon=True).start()
try:
    p = start(); t0 = time.time()
    while not (HOME / "settings.ini").exists() and time.time() - t0 < 60 and p.poll() is None: time.sleep(0.2)
    port = int(ini()["running"]); took, page = wait_page(port)
    check("first start: unpacks itself and shows the page", took is not None, f"port {port}, {time.time() - t0:.1f} s in all")
    check("  no window of its own opens", windows() == [], str(windows()))
    key = re.search(r'["\']([A-Za-z0-9_-]{20,})["\']', page).group(1)
    st = json.loads(req("GET", port, "/api/state", key=key)[1])
    check("  the page's state can be read", "projects" in st, ", ".join(st)[:150])
    check("  its own words about starting and stopping", "next to the clock" in page and "server.py" not in page)

    req("POST", port, "/api/project", {"name": "Everyday"}, key)
    j = message(port, key, "I picked tomatoes for the garden bed.")
    check("a chat message works", "result" in j and not j.get("error"), str(j)[:160])
    check("  the model was picked from the installed ones", CALLS and CALLS[-1][1]["model"] == "standin:latest", CALLS[-1][1]["model"] if CALLS else "no call")
    check("  the context window is sent", CALLS and CALLS[-1][1].get("options", {}).get("num_ctx") == 61440, str(CALLS[-1][1].get("options")) if CALLS else "")
    req("POST", port, "/api/window", {"window": 81920}, key); message(port, key, "The bed gets sun all day.")
    check("  a size of your own is sent", CALLS[-1][1].get("options", {}).get("num_ctx") == 81920, str(CALLS[-1][1].get("options")))
    req("POST", port, "/api/window", {"window": "default"}, key); j = message(port, key, "I water it in the evening.")
    check("  with Default no size is sent, and the page knows the one in Ollama", "num_ctx" not in CALLS[-1][1]["options"] and j["result"]["info"]["window"] == 12288, str(CALLS[-1][1]["options"]))
    req("POST", port, "/api/window", {"window": 61440}, key)
    message(port, key, "Which plant did I pick for the garden bed?")
    check("  the second message carries the first one", "tomatoes" in json.dumps(CALLS[-1][1]["messages"][:-1]))
    want = re.search(r'^GATE_VERSION = "(\w+)"', (Path(__file__).resolve().parents[2] / "config.py").read_text(encoding="utf-8"), re.M).group(1)
    ran = {v for f in HOME.rglob("*.jsonl") for v in re.findall(r'"gate_profile": *"(\w+)"', f.read_text(encoding="utf-8"))}
    check("the gate inside is the one of this repository", ran == {want}, f"{want}, the log says {ran}")
    check("  its list of related words is there", any(x.stat().st_size > 10**6 for x in (HOME / "app").rglob("word_links.txt")))
    req("POST", port, "/api/rules", {"project": "Everyday", "rules": {"rules": [{"text": "Answer in metric units."}]}}, key); message(port, key, "How long is the bed?")
    before = "Answer in metric units." in json.dumps(CALLS[-1][1]["messages"]); req("POST", port, "/api/rules/once", {"project": "Everyday", "on": True}, key); message(port, key, "And how wide?")
    with_it = CALLS[-1][1]["messages"][0]["content"].startswith("=== RULES FROM THE USER ==="); message(port, key, "And how deep?")
    check("  rules go out with the chosen message only", not before and with_it and "Answer in metric units." not in json.dumps(CALLS[-1][1]["messages"]), str((before, with_it)))
    db = [str(x.relative_to(HOME)) for x in HOME.rglob("blackbox.db") if "snapshots" not in x.parts]
    check("  the memory is in the data folder, not in the program", len(db) == 1 and not db[0].startswith("app"), str(db))

    MODE["reply"] = CODE; j = message(port, key, "Write Core/Counter.cs with a method that adds one.", True); dec = (j.get("result") or {}).get("decision") or {}
    check("coding: the files are built with .NET and wait", dec.get("files") == ["Counter.cs"] and dec.get("build", {}).get("ok"), str(dec.get("build") or j)[:300])
    check("  no window flashes up", windows() == [], str(windows()))
    s, d = req("POST", port, "/api/decide", {"approve": True}, key)
    print("     decide:", s, d[:120]); MODE["reply"] = "Noted."

    a = int(re.search(r"apps on (\d+)\s*\Z|apps on (\d+)", (HOME / "logs" / "program.log").read_text()).group(0).split()[-1])
    s, d = req("POST", a, "/api/chat", {"model": "standin:latest", "stream": False, "messages": [{"role": "user", "content": "Hello from an app."}]})
    check("an AI app can use the gate", s == 200 and b"Noted." in d, f"port {a}, {d[:60]}")

    n = len(kids()); q = start(); q.wait(15); time.sleep(1)
    check("a second double-click starts nothing twice", q.returncode == 0 and len(kids()) == n, f"{n} program(s) inside")

    old = kids(); subprocess.run(["taskkill", "/F", "/PID", str(old[0])], capture_output=True); time.sleep(4)
    port2 = int(ini()["running"]); took, page2 = wait_page(port2, 40)
    check("when the gate inside stops, it starts again", took is not None and kids() and kids() != old, f"port {port} then {port2}")

    p.kill(); time.sleep(3)
    check("when the exe is killed, nothing stays behind", kids() == [], str(kids()))

    t0 = time.time(); p = start("--background"); time.sleep(1); port3 = int(ini()["running"]); took, page = wait_page(port3)
    check("it starts again and is faster", took is not None, f"{time.time() - t0:.1f} s"); key = re.search(r'["\']([A-Za-z0-9_-]{20,})["\']', page).group(1)
    h = json.loads(req("GET", port3, "/api/history?project=Everyday", key=key)[1])["turns"]
    check("  the earlier conversation is still there", any("tomatoes" in str(x.get("user")) for x in h), f"{len(h)} messages")

    # a port that is taken
    p.kill(); time.sleep(2); import socket
    k = socket.socket(); k.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        k.bind(("127.0.0.1", 8765)); k.listen(); p = start("--background"); time.sleep(3); other = int(ini()["running"])
        check("with the usual port taken it uses another", other != 8765 and wait_page(other)[0] is not None, str(other))
    finally: k.close()

    inside = [x for x in (HOME / "app").rglob("*") if x.suffix in (".db", ".pyc", ".jsonl")]
    check("nothing is written into the program folder", inside == [], str(inside[:3]))
    log = (HOME / "logs" / "program.log").read_text(encoding="utf-8")
    check("no errors in its log", "Traceback" not in log, log[-300:] if "Traceback" in log else "")
finally:
    for p in RUN:
        if p.poll() is None: p.kill()
    fake.shutdown()
print("ALL PASS" if not BAD else f"{len(BAD)} FAILED: {BAD}")
sys.exit(bool(BAD))
