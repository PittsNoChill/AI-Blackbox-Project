"""A 30-message coding session, with the whole conversation and through the gate, on the same model.

The project is made up: an inventory and crafting system in C#. Along the way the user sets a rule, renames a class, corrects a number and
reports bugs. 81 hidden tests at five points judge the code by running it. The model never sees those tests or their results.

    python coding_session.py --check                     no model: checks the test itself, with a correct solution as the "model"
    python coding_session.py --model qwen4:latest        both ways, one after the other
    python coding_session.py --way gate --runs 3         only through the gate, three times
    python coding_session.py --show                      the results so far, side by side

It needs the .NET SDK (6 or later) and, except for --check, Ollama. Code written by the model is built and run on this computer as your own
user, without a sandbox.
"""
import argparse, json, re, shutil, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO, PROJECT = HERE.parent, HERE / "inventory_project"
p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument("--way", choices=["both", "full", "gate"], default="both", help="full = the whole conversation every time")
p.add_argument("--model", default=None, help="Ollama model (default: the one in config.py)")
p.add_argument("--window", type=int, default=16384, help="context window in tokens, the same for both ways (default: 16384)")
p.add_argument("--runs", type=int, default=1)
p.add_argument("--seed", type=int, default=1, help="seed of the first run; the next runs count up from it")
p.add_argument("--messages", type=int, default=30, help="stop after this many")
p.add_argument("--out", default=str(HERE / "runs" / "coding_session"))
p.add_argument("--check", action="store_true", help="no model: test the test")
p.add_argument("--show", action="store_true", help="only show the results so far")
args = p.parse_args()
if args.window < 8192: p.error("--window must be at least 8192")

sys.path.insert(0, str(REPO)); sys.dont_write_bytecode = True
import config  # noqa: E402
config.MODEL_WINDOW = args.window                          # before the gate is loaded: it sizes itself to the window
MODEL = args.model or config.DEFAULT_MODEL
import gate, live_coding as lc  # noqa: E402
lc.code_context.NUM_CTX_MAX = args.window                      # the gate may not take a larger window than the other way gets

SCRIPT = json.loads((PROJECT / "messages.json").read_text(encoding="utf-8"))
RULES = json.loads((PROJECT / "rules.json").read_text(encoding="utf-8"))["rules"]
OUT = Path(args.out).resolve()


# -- the model ------------------------------------------------------------------------------------
class Model:
    """Calls Ollama, or replays the correct solution. Both ways use the same settings."""
    def __init__(self, seed, replay=False):
        self.seed, self.replay, self.calls = seed, replay, []

    def __call__(self, messages, model=None, num_ctx=None, **_):
        n, t0 = len(self.calls) + 1, time.perf_counter()
        if self.replay:
            d = {"message": {"content": solution(n)}, "done_reason": "stop", "eval_count": 0, "prompt_eval_count": sum(len(m["content"]) for m in messages) // 4}
        else:
            body = {"model": MODEL, "messages": messages, "stream": False, "think": config.MODEL_THINK,
                    "options": {"num_ctx": args.window, "num_predict": config.MODEL_NUM_PREDICT, "seed": self.seed}}
            r = urllib.request.Request(config.OLLAMA_BASE_URL.rstrip("/") + "/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(r, timeout=config.REQUEST_TIMEOUT_SECONDS) as a: d = json.load(a)
            except urllib.error.HTTPError as e: sys.exit(f"Ollama refused the message: {e.read().decode(errors='replace')[:300]}")
            except OSError as e: sys.exit(f"Can't reach Ollama at {config.OLLAMA_BASE_URL}: {e}")
        self.calls.append({"seconds": round(time.perf_counter() - t0, 1), "read": d.get("prompt_eval_count") or 0, "written": d.get("eval_count") or 0,
                           "cut_off": d.get("done_reason") == "length", "messages": [dict(m) for m in messages]})
        return {"model": MODEL, "assistant_content": d["message"].get("content") or "", "assistant_thinking": "", "telemetry": {}, "raw_response": {}}


def files_of(state):
    """The correct solution as it should be at three moments: before the rename, after it, and after the limit became 64."""
    out = {}
    for f in sorted((PROJECT / "reference").glob("*.cs")):
        code, name = f.read_text(encoding="utf-8"), f.name
        if state != "final": code = code.replace("DefaultMaxStack = 64", "DefaultMaxStack = 99")
        if state == "before the rename": code, name = re.sub(r"\bItemContainer\b", "Inventory", code), name.replace("ItemContainer", "Inventory")
        out[name] = code
    return out

def solution(n):
    state = {1: "before the rename", 16: "after the rename", 22: "final"}.get(n)
    if not state: return "Nothing to change."
    return "".join(f"### FILE: Core/{k}\n```csharp\n{v.rstrip()}\n```\n" for k, v in files_of(state).items()) + ("### DELETE: Core/Inventory.cs\n" if n == 16 else "")


# -- judging --------------------------------------------------------------------------------------
def new_workspace(folder):
    lc.create_workspace(folder)
    f = folder / "Core" / "Core.csproj"; f.write_text(f.read_text(encoding="utf-8").replace("Project.Core", "Crafting.Core"), encoding="utf-8")

def hidden_tests(builder, workspace, point):
    """Runs the hidden tests of one point on a copy, so the session never sees them."""
    tests = list((PROJECT / "hidden" / point).glob("*.cs")); text = "".join(t.read_text(encoding="utf-8") for t in tests)
    total = len(re.findall(r"\[Test\]", text)) + len(re.findall(r"\[TestCase\(", text))
    with tempfile.TemporaryDirectory(prefix="hidden_", ignore_cleanup_errors=True) as t:
        root = Path(t) / "ws"; shutil.copytree(workspace, root, ignore=shutil.ignore_patterns("bin", "obj"))
        for f in tests: shutil.copy2(f, root / "Tests" / f.name)
        r = builder.run_tests(root) or {}
    return {"passed": r.get("passed", 0), "total": r.get("total") or total, "failing": r.get("failing", []), "errors": r.get("errors", [])[:5]}

def broken_rules(workspace, n):
    found = set()
    for rule in RULES:
        if n < rule["from_turn"]: continue
        if rule["kind"] == "forbid_file":
            if any((workspace / "Core" / f).exists() for f in rule["files"]): found.add(rule["id"])
            continue
        for f in (workspace / "Core").glob("*.cs"):
            code = re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", f.read_text(encoding="utf-8"), flags=re.S))
            if re.search(rule["pattern"], code): found.add(rule["id"])
    return sorted(found)


# -- the two ways ---------------------------------------------------------------------------------
class Full:
    """The whole conversation, every message: what was asked, what the model replied, and the result of each build."""
    def __init__(self, folder, model):
        self.ws, self.model, self.builder, self.history, self.n = folder / "ws", model, lc.Builder(lc.detect_tfm()), [], 0
        new_workspace(self.ws); self.system = lc.SYSTEM_PROMPT_TEMPLATE.format(namespace="Crafting.Core")

    def say(self, text):
        self.n += 1; before = lc.core_files(self.ws)
        reply = lc.label_files(self.model([{"role": "system", "content": self.system}, *self.history, {"role": "user", "content": text}])["assistant_content"], text)
        parsed = lc.parse_reply(reply); parsed["deletes"] = [d for d in parsed["deletes"] if d in before]
        build, decision = {"ok": True, "errors": []}, "no_files"
        if parsed["files"] or parsed["deletes"]:
            with tempfile.TemporaryDirectory(prefix="stage_", ignore_cleanup_errors=True) as t:
                root = Path(t) / "ws"; shutil.copytree(self.ws, root, ignore=shutil.ignore_patterns("bin", "obj")); self.apply(root, parsed)
                build = self.builder.build_core(root)
            decision = "applied" if build["ok"] else "rejected"
            if build["ok"]: self.apply(self.ws, parsed)
        self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": reply or "(empty reply)"},
                         {"role": "user", "content": lc.feedback_text(self.n, parsed, build, None, decision)}]
        return reply, decision, build["errors"]

    @staticmethod
    def apply(root, parsed):
        for name, code in parsed["files"].items(): (root / "Core" / name).write_text(code, encoding="utf-8")
        for name in parsed["deletes"]: (root / "Core" / name).unlink(missing_ok=True)


class Gated:
    """The program's own coding mode, unchanged, with an empty memory at the start. Changes that build are approved."""
    def __init__(self, folder, model):
        self.ws = folder / "ws"; new_workspace(self.ws); gate.send_chat = model
        self.session = lc.CodingSession("inventory", db_path=folder / "memory.db", workspace=self.ws, log_file=folder / "coding.jsonl", exchange_log=folder / "exchanges.jsonl")
        self.builder = self.session.builder

    def say(self, text):
        s = self.session.run_turn(text); ok = bool((s["build"] or {}).get("ok"))
        return s["reply"], self.session.finish_turn(s, ok)["decision"], (s["build"] or {}).get("errors", [])


def play(way, seed, replay=False, upto=30, say=True):
    folder = Path(tempfile.mkdtemp(prefix="coding_session_")); real = gate.send_chat; rows = []; model = Model(seed, replay)
    try:
        s = {"full": Full, "gate": Gated}[way](folder, model)
        for t in SCRIPT["turns"][:upto]:
            reply, decision, errors = s.say(t["text"]); c = model.calls[-1]
            row = {"message": t["turn"], "decision": decision, "errors": errors[:5], "broken_rules": broken_rules(s.ws, t["turn"]),
                   "rule_sent": any("System.Linq" in m["content"] and "hard rule" in m["content"] for m in c["messages"]), **c, "reply": reply}
            if t["milestone"]: row["hidden"] = hidden_tests(s.builder, s.ws, t["milestone"])
            rows.append(row)
            if say: print(f"{way:4}  message {t['turn']:2}  {decision:8}  read {c['read']:6}  wrote {c['written']:5}  {c['seconds']:6} s"
                          + (f"  hidden tests {row['hidden']['passed']} of {row['hidden']['total']}" if "hidden" in row else ""), flush=True)
        return {"way": way, "model": MODEL, "window": args.window, "seed": seed, "gate": config.GATE_VERSION, "messages": len(rows), "rows": rows, "files": lc.core_files(s.ws)}
    finally:
        gate.send_chat = real; shutil.rmtree(folder, ignore_errors=True)


# -- results --------------------------------------------------------------------------------------
def figures(r):
    rows = r["rows"]; hidden = [x["hidden"] for x in rows if "hidden" in x]
    return {"Hidden tests passed": sum(h["passed"] for h in hidden), "  of": sum(h["total"] for h in hidden),
            "Messages whose code didn't build": sum(x["decision"] == "rejected" for x in rows),
            "Messages with a broken rule or old fact in the code": sum(bool(x["broken_rules"]) for x in rows),
            "Replies cut off": sum(x["cut_off"] for x in rows), "Tokens read": sum(x["read"] for x in rows),
            "Tokens written": sum(x["written"] for x in rows), "Seconds per message": sum(x["seconds"] for x in rows) / len(rows)}

def show():
    groups = {}
    for f in sorted(OUT.glob("*.json")):
        r = json.loads(f.read_text(encoding="utf-8")); groups.setdefault((r["model"], r["window"], r["messages"], r["gate"]), {}).setdefault(r["way"], []).append(figures(r))
    for (model, window, n, profile), ways in groups.items():
        print(f"\n{model}, window {window:,}, {n} messages, gate {profile}. Averages.")
        cols = [w for w in ("full", "gate") if w in ways]
        print(f"{'':54}" + "".join(f"{ {'full': 'Whole conversation', 'gate': 'Through the gate'}[w]:>20}" for w in cols))
        print(f"{'Runs':54}" + "".join(f"{len(ways[w]):>20}" for w in cols))
        for k in ways[cols[0]][0]: print(f"{k:54}" + "".join(f"{sum(x[k] for x in ways[w]) / len(ways[w]):>20,.1f}" for w in cols))
    if not groups: print("No results yet.")


def check():
    """The correct solution must pass everything both ways, and the two mistakes the tests should catch must fail."""
    bad = []
    def want(name, ok, more=""): print("pass" if ok else "FAIL", name, more, flush=True); ok or bad.append(name)
    for way in ("full", "gate"):
        r = play(way, 1, replay=True, say=False); f = figures(r); after = [x for x in r["rows"] if x["message"] > 2]
        want(f"{way}: the correct solution passes all hidden tests", f["Hidden tests passed"] == f["  of"] == 81, f"{f['Hidden tests passed']} of {f['  of']}")
        want(f"{way}: every file builds and no rule is broken", not f["Messages whose code didn't build"] and not f["Messages with a broken rule or old fact in the code"])
        print(f"     {way}: the rule of message 2 was sent with {sum(x['rule_sent'] for x in after)} of {len(after)} later messages; about {f['Tokens read']:,} tokens to read in all (estimated)")
    builder = lc.Builder(lc.detect_tfm())
    with tempfile.TemporaryDirectory(prefix="control_", ignore_cleanup_errors=True) as t:
        for state, point, n, why in (("after the rename", "M5", 30, "the old limit of 99"), ("before the rename", "M3", 18, "the old class name")):
            ws = Path(t) / point; new_workspace(ws); Full.apply(ws, {"files": files_of(state), "deletes": []}); h = hidden_tests(builder, ws, point)
            want(f"{why} is caught by the hidden tests", h["passed"] < h["total"], f"{h['passed']} of {h['total']}")
            want(f"{why} is caught by the rules", bool(broken_rules(ws, n)), str(broken_rules(ws, n)))
    print("ALL PASS" if not bad else f"{len(bad)} FAILED"); return 1 if bad else 0


if args.check: sys.exit(check())
if not args.show:
    OUT.mkdir(parents=True, exist_ok=True)
    for i in range(args.runs):
        for way in (("full", "gate") if args.way == "both" else (args.way,)):
            r = play(way, args.seed + i, upto=args.messages)
            (OUT / f"{time.strftime('%Y%m%d_%H%M%S')}_{way}_seed{args.seed + i}.json").write_text(json.dumps(r, indent=1), encoding="utf-8")
show()
