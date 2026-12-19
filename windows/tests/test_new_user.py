"""The first start of a new user: no settings, no Ollama. The question comes up, "Skip" leads to the page.
Also: the exe loads nothing from another Python on this PC. No model is called.
usage: python test_new_user.py ContextGate.exe NEW_FOLDER    Quit a running Context Gate and Ollama first."""
import ctypes, http.client, os, re, subprocess, sys, time
from pathlib import Path

EXE, HOME = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
assert not HOME.exists()
u = ctypes.windll.user32
env = {k: os.environ[k] for k in ("SystemRoot", "SystemDrive", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "ProgramData", "ComSpec") if k in os.environ}
env.update(PATH=os.environ["SystemRoot"] + "\\System32;" + os.environ["SystemRoot"], CONTEXT_GATE_HOME=str(HOME), CONTEXT_GATE_NO_PAGE="1")
p = subprocess.Popen([str(EXE)], env=env, cwd=os.environ["SystemDrive"] + "\\")

def window():
    found = []
    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def each(w, _):
        pid = ctypes.c_ulong(); u.GetWindowThreadProcessId(ctypes.c_void_p(w), ctypes.byref(pid))
        if pid.value == p.pid and u.IsWindowVisible(ctypes.c_void_p(w)):
            t = ctypes.create_unicode_buffer(200); u.GetWindowTextW(ctypes.c_void_p(w), t, 200); found.append((w, t.value))
        return True
    u.EnumWindows(each, None); return found

try:
    for _ in range(60):
        w = window()
        if w: break
        time.sleep(0.5)
    print("question:", [t for _, t in w])
    assert w, "the question did not come up"
    u.PostMessageW(ctypes.c_void_p(w[0][0]), 0x10, 0, 0)          # the same as "Skip"
    page = ""
    for _ in range(60):
        time.sleep(0.5)
        try:
            port = int(re.search(r"running=(\d+)", (HOME / "settings.ini").read_text()).group(1))
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=3); c.request("GET", "/"); page = c.getresponse().read().decode(); break
        except (OSError, AttributeError): pass
    print("page after Skip:", "Context Gate" in page); print((HOME / "settings.ini").read_text().split())
    ps = "Get-Process python -ErrorAction SilentlyContinue | ? { $_.Path -like '" + str(HOME) + "*' } | % { $_.Modules } | % FileName"
    mods = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True).stdout.split("\n")
    out = [m for m in mods if m.strip() and not m.lower().startswith((str(HOME).lower(), os.environ["SystemRoot"].lower()))]
    print("modules:", len([m for m in mods if m.strip()]), "from elsewhere:", out)
    print((HOME / "logs" / "program.log").read_text())
    assert "Context Gate" in page, "the page did not come up"
    assert not [m for m in out if "python" in m.lower()], "it used another Python"
    print("ALL PASS")
finally:
    p.kill()
