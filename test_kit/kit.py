"""Sessions that start empty and fill as you talk, and a way to see whether the gate keeps what matters.

There is nothing to set up or fill in, and no difference between subjects: chat, code or anything else is an exchange
between you and an AI.

  python3 kit.py talk NAME         open a session. It starts empty; every exchange is captured. Open it again to go on.
  python3 kit.py list              your sessions, and the conversations you had through main.py
  python3 kit.py compare NAME      take questions you really asked, and show what each memory would have sent
  python3 kit.py compare NAME --go also get a reply from each, and pick the better one without knowing which is which

`compare` works on anything in `list`. By default it looks at your last question; --turns all, or --turns 3,8, for others.

Memories (--memories full,gate,open):
  full     the whole conversation up to that question. What you would send without a gate.
  gate     what the installed gate sends (GATE_PROFILE in config.py).
  gate-v5  experimental, not the installed stage7_v5: stage7_v4 with the conflict scope (stage7_v5_conflict_scope.py).
  open     experimental: everything that still holds while it fits, then the gate's choice (stage7_open_memory.py).

`talk` and `compare --go` call the model; nothing else does. Sessions have their own store, so they never touch the gate's
data, and Git ignores sessions/ and runs/. Another program can fill a session too: see capture() below.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

import config  # noqa: E402
import gate  # noqa: E402
import stage7_open_memory as open_memory  # noqa: E402
import stage7_v5_conflict_scope as v5  # noqa: E402
from blackbox import SQLiteBlackbox  # noqa: E402
from ollama_client import OllamaClientError  # noqa: E402
from stage6_6_experimental_selection import sentences  # noqa: E402

SESSIONS = Path(os.environ.get("TEST_KIT_SESSIONS", ROOT / "sessions"))
RUNS = Path(os.environ.get("TEST_KIT_RUNS", ROOT / "runs"))
# What each memory puts in place of the gate's own selection; None is the installed one, as it is.
MEMORIES = {"full": None, "gate": None, "gate-v5": v5.select_and_build_context, "open": open_memory.select_and_build_context}
CHARS_PER_TOKEN, CTX_STEP, CTX_MAX = 3.0, 4096, 131072          # 3.0 is conservative, so a window is never too small
LIVE_FILES = (config.BLACKBOX_DB_FILE, config.EXCHANGE_LOG_FILE)
PASTE = '"""'

Message = dict[str, str]
Exchange = dict[str, Any]                                       # user, reply, files


class KitError(Exception):
    """Something the person running the kit can fix."""


# ----------------------------------------------------------------------------------------------------------
# Sessions
# ----------------------------------------------------------------------------------------------------------

def session_dir(name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise KitError("a session name may hold letters, digits, - and _ only")
    return SESSIONS / name


def capture(name: str, user: str, reply: str, files: list[str] | None = None) -> None:
    """Add one exchange to a session, from any program and any AI. `reply` is what the AI said; for a reply that is not
    text, such as a picture, describe it there and name the file in `files`. The first exchange makes the session."""
    gate.append_exchange_log({
        "exchange_id": str(uuid.uuid4()), "timestamp_utc": datetime.now(timezone.utc).isoformat(), "mode": "captured",
        "task_id": name, "original_messages": {"user_prompt": user, "assistant_content": reply}, "files": files or []},
        log_file=session_dir(name) / "exchanges.jsonl")


def read_log(path: Path) -> dict[str, list[Exchange]]:
    """Every conversation in an exchange log, by name. The gate's own log and a session's log are the same format."""
    found: dict[str, list[Exchange]] = {}
    if path.is_file():
        with path.open(encoding="utf-8") as fh:
            for ln in fh:
                rec = json.loads(ln) if ln.strip() else {}
                said = rec.get("original_messages") or {}
                if said.get("user_prompt") and rec.get("mode") != "bypass":       # a bypassed prompt is never remembered
                    found.setdefault(rec.get("task_id") or config.DEFAULT_TASK_ID, []).append(
                        {"user": said["user_prompt"], "reply": said.get("assistant_content") or "", "files": rec.get("files") or []})
    return found


def conversations() -> dict[str, list[Exchange]]:
    """Everything captured so far: what went through main.py, then sessions, which win when a name is in both."""
    out = read_log(config.EXCHANGE_LOG_FILE)
    for p in sorted(SESSIONS.glob("*/exchanges.jsonl")):
        out.update({p.parent.name: [x for talk in read_log(p).values() for x in talk]})
    return out


def read_prompt() -> str | None:
    """One message: a line, or several between two lines of three quotes. None when the person is done."""
    try:
        text = input("\nYou: ").strip()
        if text.startswith(PASTE):
            lines = [text[len(PASTE):]]
            while not lines[-1].rstrip().endswith(PASTE):
                lines.append(input())
            text = "\n".join(lines).rstrip().removesuffix(PASTE).strip()
    except (EOFError, KeyboardInterrupt):
        return None
    return None if text in ("/quit", "/exit") else text


def talk(a: argparse.Namespace) -> int:
    """Talk to the model through the gate. Each exchange is captured as it happens, and the captured log is all that is
    kept: the gate's store is rebuilt from it, so a session filled by capture(), or cut off halfway, opens the same."""
    log = session_dir(a.name) / "exchanges.jsonl"
    seen = [x for t in read_log(log).values() for x in t]
    tmp = Path(tempfile.mkdtemp(prefix="test_kit_"))

    def rebuild() -> SQLiteBlackbox:
        store = SQLiteBlackbox(db_path=tmp / f"{uuid.uuid4()}.db")
        replay(seen, store, a.name, tmp / "log.jsonl")
        return store

    store = rebuild()
    print(f"Session {a.name}: " + (f"{len(seen)} exchanges so far." if seen else "empty. It fills as you talk.")
          + f"\nType /quit to stop. To paste several lines, put {PASTE} before and after them.")
    saved = gate.select_and_build_context
    try:
        gate.select_and_build_context = MEMORIES[a.memory] or saved
        while (text := read_prompt()) is not None:
            if not text:
                continue
            try:
                res = gate.process_prompt(text, model=a.model, task_id=a.name, blackbox=store, log_file=log)
            except OllamaClientError as exc:
                print(f"No reply, so this question was not captured: {exc}", file=sys.stderr)
                store = rebuild()                               # the gate had already stored the question
                continue
            seen.append({"user": text, "reply": res["assistant_content"], "files": []})
            print(f"\nAI: {res['assistant_content']}\n\n[{len(seen)} captured; {len(res['selected_items'])} earlier messages were "
                  f"sent with this one]", flush=True)
    finally:
        gate.select_and_build_context = saved
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{len(seen)} exchanges in {a.name}." + (f" Next: python3 kit.py compare {a.name}" if len(seen) > 1 else ""))
    return 0


def list_all(a: argparse.Namespace) -> int:
    for name, talk_ in sorted(conversations().items()) or [("nothing captured yet; start with: python3 kit.py talk NAME", [])]:
        print(f"{name}" + (f"  ({len(talk_)} exchanges, last: {short(talk_[-1]['user'])!r})" if talk_ else ""))
    return 0


# ----------------------------------------------------------------------------------------------------------
# What each memory sends
# ----------------------------------------------------------------------------------------------------------

def short(text: str, n: int = 60) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 3] + "..."


def sha(p: Path) -> str | None:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None


def replay(exchanges: list[Exchange], store: SQLiteBlackbox, name: str, log: Path) -> None:
    """Put captured exchanges through the gate, with the replies that were given in place of the model."""
    real, reply = gate.send_chat, ""

    def recorded(messages: list[Message], model: str = "", **kw: Any) -> dict[str, Any]:
        return {"model": "captured", "assistant_content": reply, "assistant_thinking": "", "telemetry": {}, "raw_response": {}}

    try:
        gate.send_chat = recorded
        for x in exchanges:
            reply = x["reply"]
            gate.process_prompt(x["user"], task_id=name, blackbox=store, log_file=log)
    finally:
        gate.send_chat = real


def what_is_sent(memory: str, before: list[Exchange], question: str) -> tuple[list[Message], dict[str, Any]]:
    """The messages this memory would send for the question, after these exchanges. Starts from an empty store and calls
    no model. Also says which of the user's earlier messages that still hold are missing from it."""
    tmp = Path(tempfile.mkdtemp(prefix="test_kit_"))
    files, saved, sent = [sha(p) for p in LIVE_FILES], (gate.send_chat, gate.select_and_build_context), []

    def catch(messages: list[Message], model: str = "", **kw: Any) -> dict[str, Any]:
        sent.extend(dict(m) for m in messages)
        return {"model": "none", "assistant_content": "", "assistant_thinking": "", "telemetry": {}, "raw_response": {}}

    try:
        store = SQLiteBlackbox(db_path=tmp / "blackbox.db")
        gate.select_and_build_context = MEMORIES[memory] or saved[1]
        replay(before, store, "kit", tmp / "log.jsonl")
        gate.send_chat = catch
        res = gate.process_prompt(question, task_id="kit", blackbox=store, log_file=tmp / "log.jsonl")
        # The gate also marks near-repeats, but it takes different messages for repeats, so only the same words count here.
        current = list({open_memory.same_words(r["original_content"]): r["original_content"]
                        for r in reversed(store.get_active_records_for_task(task_id="kit"))
                        if r["origin"] == "user" and r["record_id"] != res["stored_ids"]["user_record_id"]
                        and r.get("redundancy_status") != "unnecessary_boilerplate"}.values())
    finally:
        gate.send_chat, gate.select_and_build_context = saved
        shutil.rmtree(tmp, ignore_errors=True)
    if files != [sha(p) for p in LIVE_FILES]:
        raise RuntimeError("a live gate file changed during the replay")
    if memory == "full":
        sent = [m for x in before for m in ({"role": "user", "content": x["user"]}, {"role": "assistant", "content": x["reply"]})
                if m["content"]] + [{"role": "user", "content": question}]
    blob = " ".join(" ".join(m["content"] for m in sent[:-1]).split())
    missing = [t for t in current if not any(s in blob for s in sentences(t))]
    return sent, {"current": len(current), "missing": missing, "tokens_est": round(sum(len(m["content"]) for m in sent) / CHARS_PER_TOKEN)}


def ask(messages: list[Message], model: str, think: Any) -> dict[str, Any]:
    """One reply. Every memory gets the same settings, and a window that holds the prompt and a full answer."""
    need = sum(len(m["content"]) for m in messages) / CHARS_PER_TOKEN + config.MODEL_NUM_PREDICT
    window = config.MODEL_NUM_CTX
    while window < need and window < CTX_MAX:
        window += CTX_STEP
    if window < need:
        raise KitError(f"the prompt and answer need about {need:.0f} tokens, over the limit of {CTX_MAX}")
    payload = {"model": model, "messages": messages, "stream": False, "think": think,
               "options": {"num_ctx": window, "num_predict": config.MODEL_NUM_PREDICT, "seed": 1}}
    req = urllib.request.Request(f"{config.OLLAMA_BASE_URL}/api/chat", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=3600) as resp:
            got = json.loads(resp.read())
    except urllib.error.URLError as exc:
        raise KitError(f"no answer from Ollama at {config.OLLAMA_BASE_URL}: {exc}") from exc
    return {"reply": (got.get("message") or {}).get("content", ""), "prompt_tokens": got.get("prompt_eval_count"),
            "output_tokens": got.get("eval_count"), "seconds": round(time.perf_counter() - t0, 1), "num_ctx": window}


# ----------------------------------------------------------------------------------------------------------
# Compare
# ----------------------------------------------------------------------------------------------------------

def choose_turns(spec: str, n: int) -> list[int]:
    if spec == "all":
        return list(range(2, n + 1))
    turns = [n] if spec == "last" else sorted({int(t) for t in spec.split(",") if t.strip().isdigit()})
    if not turns or turns[0] < 2 or turns[-1] > n:
        raise KitError(f"--turns takes last, all, or numbers from 2 to {n} (at the first question the context is still empty)")
    return turns


def pick_best(replies: dict[str, str]) -> str | None:
    """Show the replies in random order, without names, and ask. Returns a memory, "same", or None for no answer."""
    order = random.sample(list(replies), len(replies))
    for i, memory in enumerate(order, 1):
        print(f"\n--- Reply {i} ---\n{replies[memory] or '(empty)'}")
    while True:
        try:
            said = input(f"\nWhich is best? 1 to {len(order)}, s for the same, Enter to skip: ").strip().lower()
        except EOFError:
            return None
        if said in ("", "s"):
            return "same" if said else None
        if said.isdigit() and 1 <= int(said) <= len(order):
            print(f"That was: {order[int(said) - 1]}")
            return order[int(said) - 1]


def compare(a: argparse.Namespace) -> int:
    memories = a.memories.split(",")
    if not set(memories) <= set(MEMORIES):
        raise KitError(f"--memories takes {', '.join(MEMORIES)}")
    everything = conversations()
    if a.name not in everything:
        raise KitError(f"nothing is captured under {a.name!r}. There is: {', '.join(sorted(everything)) or 'nothing yet'}")
    talk_ = everything[a.name]
    if len(talk_) < 2:
        raise KitError(f"{a.name} has only one exchange, and its context was still empty. Talk some more first")
    out = RUNS / a.name / time.strftime("%Y%m%d-%H%M%S")
    rows = []
    for t in choose_turns(a.turns, len(talk_)):
        question, replies = talk_[t - 1]["user"], {}
        print(f"\nQuestion {t}: {short(question, 90)!r}")
        for memory in memories:
            messages, about = what_is_sent(memory, talk_[:t - 1], question)
            row = {"turn": t, "question": question, "memory": memory, **about}
            print(f"  {memory:8} about {about['tokens_est']} tokens; has {about['current'] - len(about['missing'])} of your "
                  f"{about['current']} earlier messages that still hold"
                  + "".join(f"\n{'':11}left out: {short(m, 80)!r}" for m in about["missing"][:5])
                  + (f"\n{'':11}and {len(about['missing']) - 5} more" if len(about["missing"]) > 5 else ""), flush=True)
            d = out / f"question-{t}"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{memory}.sent.json").write_text(json.dumps(messages, indent=1, ensure_ascii=False), encoding="utf-8")
            if a.go:
                got = ask(messages, a.model, config.MODEL_THINK if a.think is None else False if a.think == "off" else a.think)
                replies[memory] = got["reply"]
                (d / f"{memory}.reply.md").write_text(got.pop("reply"), encoding="utf-8")
                row.update(got, model=a.model)
            rows.append(row)
        if a.go and len(replies) > 1:
            best = pick_best(replies)
            for row in rows[-len(memories):]:
                row["best"] = best
        (out / "results.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    table = summary(rows, memories)
    (out / "summary.md").write_text(table + "\n", encoding="utf-8")
    print(f"\n{table}\n\nSaved in {out}" + ("" if a.go else ". No model was called; add --go to compare replies too."))
    return 0


def summary(rows: list[dict[str, Any]], memories: list[str]) -> str:
    lines = ["| Memory | Questions | Messages kept | Prompt tokens | Seconds | Picked as best |", "|" + " --- |" * 6]
    judged = sum(r.get("best") is not None for r in rows) // len(memories)
    for memory in memories:
        rs = [r for r in rows if r["memory"] == memory]
        total, missing = sum(r["current"] for r in rs), sum(len(r["missing"]) for r in rs)
        tokens = sum(r.get("prompt_tokens") or r["tokens_est"] for r in rs) / len(rs)
        seconds = f"{sum(r['seconds'] for r in rs) / len(rs):.0f}" if all("seconds" in r for r in rs) else "-"
        best = f"{sum(r.get('best') == memory for r in rs)} of {judged}" if judged else "-"
        lines.append(f"| {memory} | {len(rs)} | {total - missing} of {total} | {tokens:.0f} | {seconds} | {best} |")
    if same := sum(r.get("best") == "same" for r in rows) // len(memories):
        lines.append(f"\nThe same: {same} of {judged}.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("talk", help="open a session and talk; it fills as you go")
    p.add_argument("name")
    p.add_argument("--memory", choices=[m for m in MEMORIES if m != "full"], default="gate")
    p.add_argument("--model", default=config.DEFAULT_MODEL)
    sub.add_parser("list", help="everything captured so far")
    p = sub.add_parser("compare", help="what each memory sends for questions you asked, and with --go how the replies differ")
    p.add_argument("name")
    p.add_argument("--turns", default="last", help="last (default), all, or numbers such as 3,8")
    p.add_argument("--memories", default="full,gate,open")
    p.add_argument("--model", default=config.DEFAULT_MODEL)
    p.add_argument("--think", choices=("off", "low", "high"), help="default: MODEL_THINK in config.py")
    p.add_argument("--go", action="store_true", help="call the model and compare the replies")
    a = ap.parse_args(argv)
    try:
        return {"talk": talk, "list": list_all, "compare": compare}[a.cmd](a)
    except KitError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
