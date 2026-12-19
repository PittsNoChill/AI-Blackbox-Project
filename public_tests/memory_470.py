"""The 470-question memory test. No AI model is needed.

Each question of LongMemEval-S comes with about 490 chat messages. They go through the gate one by one, as in a real chat, with the
recorded replies in place of a model. Then the question is asked, and the test looks at what the gate would send: are the messages
that hold the answer in it? That is counted, not whether a model answers correctly.

    python memory_470.py longmemeval_s_cleaned.json                     all 470, about an hour
    python memory_470.py longmemeval_s_cleaned.json --every 10          47 of them
    python memory_470.py longmemeval_s_cleaned.json --part 1/4          split over four windows: 1/4, 2/4, 3/4, 4/4
    python memory_470.py longmemeval_s_cleaned.json --profile stage7_v5 another version of the gate

It can be stopped and started again: finished questions are kept in the --out folder.
"""
import argparse, csv, datetime as _dt, json, pathlib, re, shutil, sys, tempfile, time, traceback

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument("data", help="longmemeval_s_cleaned.json")
p.add_argument("--profile", default=None, help="version of the gate (default: the one in config.py)")
p.add_argument("--out", default=str(HERE / "runs" / "memory_470"), help="folder for the results")
p.add_argument("--part", default="1/1", help="which part of how many, for example 2/4")
p.add_argument("--every", type=int, default=1, help="only every Nth question")
p.add_argument("--show", action="store_true", help="only add up what is already in the --out folder")
args = p.parse_args()

sys.path.insert(0, str(REPO)); sys.dont_write_bytecode = True
import config  # noqa: E402
PROFILE = config.GATE_PROFILE = args.profile or config.GATE_PROFILE
OUT = pathlib.Path(args.out).resolve() / PROFILE


# The gate looks at the time between messages, so the test sets the clock to the dates of the conversation.
real = _dt.datetime
class Clock(real):
    cur = real(2000, 1, 1, tzinfo=_dt.timezone.utc)
    @classmethod
    def now(cls, tz=None):
        Clock.cur += _dt.timedelta(microseconds=50); c = Clock.cur
        return cls(c.year, c.month, c.day, c.hour, c.minute, c.second, c.microsecond, tzinfo=c.tzinfo)

def set_clock(text):                                       # never backwards
    t = real(*map(int, re.match(r"(\d+)/(\d+)/(\d+) \(\w+\) (\d+):(\d+)", text).groups()), tzinfo=_dt.timezone.utc)
    Clock.cur = max(t, Clock.cur)


# Throwaway databases, so nothing has to be forced onto the disk. This changes the speed, not the result.
import sqlite3  # noqa: E402
_connect = sqlite3.connect
def connect(*a, **k):
    c = _connect(*a, **k); c.execute("PRAGMA synchronous=OFF"); c.execute("PRAGMA journal_mode=MEMORY"); return c
sqlite3.connect = connect

import gate, blackbox  # noqa: E402
from context_gate import estimate_tokens  # noqa: E402
for m in list(sys.modules.values()):
    if getattr(m, "datetime", None) is real: m.datetime = Clock

reply, sent_messages = [""], []
def stand_in(messages, model="none", **k):                 # takes the place of the model, and keeps what it was sent
    sent_messages[:] = messages
    return {"model": model, "assistant_content": reply[0], "assistant_thinking": "", "telemetry": {}, "raw_response": {}}
gate.send_chat = stand_in
gate.append_exchange_log = lambda rec, log_file=None: log_file

STOP = set("a an and are as at be been but by can could did do does for from had has have how i in is it its me my of on or our so that the their them there they this to was we were what when where which who why will with would you your about any some if then than not".split())
def words(t): return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", t.lower()) if w not in STOP}
def flat(t): return " ".join(t.split())


def was_sent(turn, answer):
    """"whole": word for word. "part": shortened, but with every word of the answer that the message had. Otherwise "no"."""
    text, everything = flat(turn["content"]), "\n".join(m["content"] for m in sent_messages)
    if text in flat(everything): return "whole"
    label = r"\[User, [^\]]*\] (.*)" if turn["role"] == "user" else r"\[AI, unverified, [^\]]*\] (.*)"
    for m in re.finditer(label, everything):
        pieces = [x for x in flat(m.group(1)).split(" ... ") if len(x) > 15]
        if pieces and all(x in text for x in pieces):
            return "part" if answer & words(text) <= words(m.group(1)) else "part without the answer"
    return "no"


def run(q, folder):
    Clock.cur = real(2000, 1, 1, tzinfo=_dt.timezone.utc)
    db = blackbox.SQLiteBlackbox(db_path=pathlib.Path(folder) / "memory.db")
    days, n = q["haystack_dates"], 0
    for s in sorted(range(len(days)), key=lambda i: (days[i], i)):
        set_clock(days[s]); turns = [t for t in q["haystack_sessions"][s] if t["content"].strip()]; i = 0
        while i < len(turns):
            t = turns[i]; n += 1
            if t["role"] == "user":
                answered = i + 1 < len(turns) and turns[i + 1]["role"] == "assistant"
                reply[0] = turns[i + 1]["content"] if answered else ""
                Clock.cur += _dt.timedelta(minutes=1)
                gate.process_prompt(t["content"], task_id="test", blackbox=db)
                if answered: i += 1; n += 1
            else:                                          # a reply without a message before it
                db.store_record(exchange_id=f"solo-{s}-{i}", original_content=t["content"], source="ollama:none", origin="model", info_type="model_response",
                                epistemic_status="uncertain", task_id="test", priority_score=0.6, redundancy_status="unique")
            i += 1
    set_clock(q["question_date"]); reply[0] = ""; t0 = time.time()
    gate.process_prompt(q["question"], task_id="test", blackbox=db)
    took, answer = time.time() - t0, words(str(q["answer"]))
    got = [was_sent(t, answer) for s in q["haystack_sessions"] for t in s if t.get("has_answer")]
    return {"id": q["question_id"], "kind": q["question_type"], "messages": n, "ok": all(x in ("whole", "part") for x in got), "got": got,
            "tokens": sum(estimate_tokens(m["content"]) for m in sent_messages), "seconds": round(took, 3)}


def summary():
    rows = {}
    for f in sorted(OUT.glob("part_*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            r = json.loads(line); rows[r["id"]] = r
    good = [r for r in rows.values() if "error" not in r]
    if not good: return print("No results yet.")
    print(f"\n{PROFILE}: everything needed was sent for {sum(r['ok'] for r in good)} of {len(good)} questions ({sum(r['ok'] for r in good) / len(good):.0%}), "
          f"{sum(r['tokens'] for r in good) / len(good):,.0f} tokens on average (estimated)")
    for kind in sorted({r["kind"] for r in good}):
        k = [r for r in good if r["kind"] == kind]; print(f"  {kind:28} {sum(r['ok'] for r in k):3} of {len(k)}")
    if len(rows) > len(good): print(f"  {len(rows) - len(good)} stopped with an error, see {OUT}")
    with open(REPO / "results" / "longmemeval_470.csv", newline="", encoding="utf-8") as f: published = {r["question_id"]: r for r in csv.DictReader(f)}
    column = PROFILE.replace("stage7_", "")
    if good and column in next(iter(published.values())):
        other = [r["id"] for r in good if r["id"] in published and int(published[r["id"]][column]) != int(r["ok"])]
        print(f"Compared with results/longmemeval_470.csv: {len(good) - len(other)} the same, {len(other)} different" + (": " + ", ".join(other[:10]) if other else ""))


if not args.show:
    part, parts = map(int, args.part.split("/"))
    if not 1 <= part <= parts: p.error("--part must be like 2/4")
    with open(args.data, encoding="utf-8") as f: questions = [q for q in json.load(f) if not q["question_id"].endswith("_abs")]   # those have no answer to find
    OUT.mkdir(parents=True, exist_ok=True); mine = OUT / f"part_{part}_of_{parts}_every_{args.every}.jsonl"
    done = {json.loads(l)["id"] for f in OUT.glob("part_*.jsonl") for l in f.read_text(encoding="utf-8").splitlines()}
    todo = questions[::args.every][part - 1::parts]
    for i, q in enumerate(todo, 1):
        if q["question_id"] in done: continue
        folder = tempfile.mkdtemp(dir=OUT)
        try: r = run(q, folder)
        except Exception: r = {"id": q["question_id"], "kind": q["question_type"], "error": traceback.format_exc()}
        shutil.rmtree(folder, ignore_errors=True)
        with open(mine, "a", encoding="utf-8") as f: f.write(json.dumps(r) + "\n")
        print(f"{i} of {len(todo)}  {r['id']}  " + ("ERROR" if "error" in r else f"{'sent' if r['ok'] else 'missing'}, {r['tokens']} tokens"), flush=True)
summary()
