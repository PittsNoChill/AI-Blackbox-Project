"""Starts the gate and its page inside ContextGate.exe. The exe says where everything is through GATE_... variables.
No gate file is changed: the folders, the model and its address are set here, before the gate is loaded."""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HOME = Path(os.environ["GATE_HOME"])
APP = Path(__file__).resolve().parent
PORT, APP_PORT, OLLAMA_PORT = (int(os.environ.get(k) or 0) for k in ("GATE_PORT", "GATE_APP_PORT", "GATE_OLLAMA_PORT"))
(HOME / "logs").mkdir(parents=True, exist_ok=True)
LOG = HOME / "logs" / "program.log"
if LOG.exists() and LOG.stat().st_size > 2_000_000:
    LOG.replace(LOG.with_name("program_old.log"))
sys.stdout = sys.stderr = open(LOG, "a", encoding="utf-8", buffering=1)
print(time.strftime("\n%Y-%m-%d %H:%M:%S"), "starting", sys.version.split()[0])

sys.path[:0] = [str(APP / "ui"), str(APP)]
sys.dont_write_bytecode = True

# Windows would open a black window for every build
_popen = subprocess.Popen.__init__
def _quiet(self, *a, **k):
    k["creationflags"] = k.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
    _popen(self, *a, **k)
subprocess.Popen.__init__ = _quiet

import socketserver  # noqa: E402
import http.server  # noqa: E402
http.server.HTTPServer.allow_reuse_address = False       # on Windows "reuse" would take a port that another program is using
socketserver.TCPServer.allow_reuse_address = False

import config  # noqa: E402
config.DATA_DIR, config.LOGS_DIR = HOME / "data", HOME / "logs"
config.BLACKBOX_DB_FILE = HOME / "none" / "blackbox.db"   # there is no second memory to copy from: the page's own is the only one
config.EXCHANGE_LOG_FILE = config.LOGS_DIR / "exchanges.jsonl"
config.OLLAMA_BASE_URL = os.environ["GATE_OLLAMA"]


def pick_model() -> str:
    """The model from the settings. Without one: the gate's default if it is installed, otherwise the first that can chat."""
    if os.environ.get("GATE_MODEL"):
        return os.environ["GATE_MODEL"]
    for _ in range(8):                                   # the connection to another computer needs a moment
        try:
            with urllib.request.urlopen(config.OLLAMA_BASE_URL + "/api/tags", timeout=4) as r:
                names = [m["name"] for m in json.load(r).get("models", [])]
            if config.DEFAULT_MODEL not in names and names:
                return next((n for n in names if "embed" not in n and "bge" not in n), names[0])
            break
        except (OSError, ValueError, KeyError):
            if not os.environ.get("GATE_REMOTE"):
                break
            time.sleep(1)
    return config.DEFAULT_MODEL


config.DEFAULT_MODEL = pick_model()

import live_coding  # noqa: E402
live_coding.WORKSPACES = HOME / "none" / "workspaces"
live_coding.NUGET_CACHE = HOME / "packages"
_tfm = live_coding.detect_tfm
def detect_tfm() -> str:
    try:
        return _tfm()
    except (OSError, RuntimeError):
        raise RuntimeError("Code needs the .NET SDK, version 6 or later, from dotnet.microsoft.com/download. Chat works without it") from None
live_coding.detect_tfm = detect_tfm

import apps  # noqa: E402
import server  # noqa: E402

srv, app = server.serve(HOME, False, PORT)
for port in (OLLAMA_PORT, APP_PORT):                     # the last one is the address the page shows
    if port:
        try:
            apps.serve(app.apps, port)
            print("apps on", port)
        except OSError as exc:
            print("port", port, "for apps is taken:", exc)


def follow_exe() -> None:
    """The exe holds the other end. When it is gone, nothing stays behind."""
    try:
        sys.stdin.buffer.read()
    except (OSError, AttributeError):
        pass
    app.lock.acquire(timeout=3)                          # a message that is just being stored is finished first
    os._exit(0)


if sys.stdin:
    threading.Thread(target=follow_exe, daemon=True).start()
print("page on", PORT, "model", config.DEFAULT_MODEL, "at", config.OLLAMA_BASE_URL)
srv.serve_forever()
