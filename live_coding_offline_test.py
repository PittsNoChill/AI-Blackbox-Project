"""
Live coding mode, test without a model. It needs a .NET SDK, and internet the first time, for the NUnit packages. The model is stubbed at
the HTTP layer (urllib.request.urlopen inside ollama_client), so the live send_chat builds the real
request and the test reads the payload it would send. Runs on a throwaway copy of your
memory, or an empty one if there is none yet, a throwaway workspace and throwaway logs; deletes them at the end.

Usage: python3 live_coding_offline_test.py
"""
import hashlib
import io
import json
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import gate  # noqa: E402
import ollama_client  # noqa: E402
import live_coding as lc  # noqa: E402

TEST_VERSION = "live_coding_offline_test.v3"
LIVE_FILES = [ROOT / "config.py", ROOT / "gate.py", ROOT / "main.py", ROOT / "data" / "blackbox.db",
              ROOT / "logs" / "exchanges.jsonl"]
TASK = "live_coding_offline_test"

ITEM_V1 = """namespace Project.Core
{
    public class Item
    {
        public string Name { get; }
        public Item(string name) { Name = name; }
    }
}
"""
ITEM_BROKEN = """namespace Project.Core
{
    public class Item
    {
        public string Name { get; }
        public int Count { get; set }
        public Item(string name) { Name = name; }
    }
}
"""
ITEM_HAND_MARK = "// hand edit: the user added this line"
ITEM_V3 = """namespace Project.Core
{
    public class Item
    {
        public string Name { get; }
        public int Count { get; set; }
        public Item(string name) { Name = name; Count = 1; }
    }
}
"""
USER_TESTS = """using NUnit.Framework;
using Project.Core;

public class ItemTests
{
    [Test] public void NameIsKept() { Assert.AreEqual("a", new Item("a").Name); }
    [Test] public void CountStartsAtTwo() { Assert.AreEqual(2, new Item("a").Count); }
}
"""


def fence(name: str, code: str) -> str:
    return f"### FILE: {name}\n```csharp\n{code}```\n"


REPLIES = [
    # turn 1: one good file plus three paths that must be ignored
    fence("Core/Item.cs", ITEM_V1) + fence("Core/Core.csproj", "<Project/>\n") + fence("Tests/Hack.cs", "class Hack {}\n")
    + fence("../Evil.cs", "class Evil {}\n") + "\nAdded Item.\n",
    # turn 2: a compile error (rejected)
    fence("Core/Item.cs", ITEM_BROKEN) + "\nAdded Count.\n",
    # turn 3: a question, no files
    "Item has one property, Name, set in the constructor.",
    # turn 4: a good change, run against the user's tests (approved)
    fence("Core/Item.cs", ITEM_V3) + "\nAdded Count, starting at 1.\n",
    # check 10: a file reply answered with Ctrl-C at the apply question
    fence("Core/Extra.cs", "namespace Project.Core { public static class Extra { } }\n") + "\nAdded Extra.\n",
    # check 11: an ordinary chat prompt in the coding task
    "Item has Name and Count.",
]
PROMPTS = [
    "Create an Item class in Core with a read-only Name set in the constructor.",
    "Add an integer Count property to Item.",
    "What properties does Item have right now?",
    "Add an integer Count property to Item that starts at 1.",
]


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def sha_all() -> dict:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in LIVE_FILES if p.exists()}


def main() -> int:
    before = sha_all()
    tmp = Path(tempfile.mkdtemp(prefix="live_coding_test_"))
    db = tmp / "blackbox_copy.db"
    if (ROOT / "data" / "blackbox.db").exists():       # a fresh copy has no memory yet: start empty
        shutil.copy2(ROOT / "data" / "blackbox.db", db)
    ws = tmp / "workspace"
    payloads: list[dict] = []
    replies = iter(REPLIES)
    real_urlopen = ollama_client.urllib.request.urlopen

    def fake_urlopen(request, timeout=None):
        payloads.append(json.loads(request.data.decode("utf-8")))
        body = {"model": "stub", "message": {"role": "assistant", "content": next(replies)}, "done_reason": "stop",
                "prompt_eval_count": 0, "eval_count": 0}
        return FakeResponse(json.dumps(body).encode("utf-8"))

    checks: dict[str, bool] = {}
    notes: dict = {}
    ollama_client.urllib.request.urlopen = fake_urlopen
    try:
        s = lc.CodingSession(TASK, db_path=db, workspace=ws, log_file=tmp / "live_coding.jsonl",
                             exchange_log=tmp / "exchanges.jsonl")
        b0 = s.builder.build_core(ws)
        checks["1_new_workspace_builds_empty"] = b0["ok"] and not lc.core_files(ws)
        notes["1_build"] = b0

        def versions() -> list[tuple]:
            con = sqlite3.connect(db)
            rows = con.execute("SELECT source, version, origin, is_superseded, original_content FROM context_records "
                               "WHERE task_id=? ORDER BY created_at_utc", (TASK + "::files",)).fetchall()
            con.close()
            return rows

        # turn 1
        st1 = s.run_turn(PROMPTS[0])
        checks["2_staged_not_written"] = (not lc.core_files(ws) and not versions() and st1["build"]["ok"]
                                          and st1["parsed"]["files"] == {"Item.cs": ITEM_V1})
        checks["6_bad_paths_ignored"] = (sorted(st1["parsed"]["ignored"]) == sorted(["Core/Core.csproj", "Tests/Hack.cs", "../Evil.cs"])
                                         and not (ws / "Tests" / "Hack.cs").exists() and not (tmp / "Evil.cs").exists()
                                         and "<Project/>" not in (ws / "Core" / "Core.csproj").read_text())
        e1 = s.finish_turn(st1, approve=True)
        v = versions()
        checks["3a_approved_written_and_versioned"] = (lc.core_files(ws).get("Item.cs") == ITEM_V1 and len(v) == 1
                                                       and v[0][:2] == ("file:Core/Item.cs", 1))

        # turn 2
        st2 = s.run_turn(PROMPTS[1])
        msgs = st2["sent"]["messages"]
        p2 = payloads[-1]
        roles = [m["role"] for m in msgs]
        checks["4_message_order"] = (msgs[0]["content"] == s.system_prompt and msgs[-1]["content"] == PROMPTS[1]
                                     and msgs[-2]["role"] == "user" and msgs[-2]["content"].startswith("PROJECT STATE")
                                     and (len(msgs) == 3 or (len(msgs) == 4 and roles[1] == "system"
                                                             and msgs[1]["content"].startswith("Selected context"))
                                          or (roles[1] == "system" and msgs[1]["content"].startswith("You are in a running")   # v8: the last exchanges stand in between
                                              and roles[2:-2] == ["user", "assistant"] * ((len(roles) - 4) // 2))))
        checks["4_channel_has_file_and_result"] = ("### Core/Item.cs (version 1, full)" in msgs[-2]["content"]
                                                   and "[Tool output after turn 1]" in msgs[-2]["content"]
                                                   and "Applied:" in msgs[-2]["content"])
        checks["4_num_ctx_is_the_window"] = p2["options"].get("num_ctx") == lc.config.MODEL_WINDOW and p2["messages"] == msgs and p2["think"] is False
        notes["4_roles"] = roles
        err = st2["build"]["errors"]
        checks["7b_build_error_with_file_and_line"] = (not st2["build"]["ok"]
                                                       and any(x.startswith("Core/Item.cs(6,") and "error CS" in x for x in err))
        notes["7b_errors"] = err
        e2 = s.finish_turn(st2, approve=False)
        checks["3b_rejected_unchanged"] = (lc.core_files(ws).get("Item.cs") == ITEM_V1 and len(versions()) == 1
                                           and "Not applied: the user rejected these changes" in e2["feedback"])

        # hand edit and a user test, then turn 3 (no files)
        (ws / "Core" / "Item.cs").write_text(ITEM_V1.replace("    public class Item", f"    {ITEM_HAND_MARK}\n    public class Item"))
        (ws / "Tests" / "ItemTests.cs").write_text(USER_TESTS)
        st3 = s.run_turn(PROMPTS[2])
        v = versions()
        ch3 = next(m["content"] for m in st3["sent"]["messages"] if m["content"].startswith("PROJECT STATE"))   # the rejected attempt sits after it
        checks["5_hand_edit_synced"] = (st3["synced"] == ["Item.cs v2"] and v[-1][1] == 2 and v[-1][2] == "user"
                                        and ITEM_HAND_MARK in ch3 and "(version 2, full)" in ch3)
        e3 = s.finish_turn(st3, approve=True)
        notes["3_decision"] = e3["decision"]

        # turn 4: tests run in the copy
        st4 = s.run_turn(PROMPTS[3])
        t = st4["tests"] or {}
        checks["7a_user_tests_run_failing_named"] = (st4["build"]["ok"] and t.get("built") and t.get("total") == 2
                                                    and t.get("passed") == 1
                                                    and any("CountStartsAtTwo" in f for f in t.get("failing", [])))
        notes["7a_tests"] = t
        e4 = s.finish_turn(st4, approve=True)
        checks["3c_second_version_applied"] = lc.core_files(ws).get("Item.cs") == ITEM_V3 and versions()[-1][1] == 3

        con = sqlite3.connect(db)
        rows = con.execute("SELECT origin, info_type, source FROM context_records WHERE task_id=?", (TASK,)).fetchall()
        con.close()
        users = [r for r in rows if r[0] == "user"]
        models = [r for r in rows if r[0] == "model" and r[1] == "model_response"]
        tools = [r for r in rows if r[1] == "tool_output" and r[2] == lc.TOOL_SOURCE]
        log_lines = (tmp / "live_coding.jsonl").read_text().splitlines()
        checks["8_records_and_log_per_turn"] = (len(users) == 4 and len(models) == 4 and len(tools) == 4
                                                and len(log_lines) == 4)
        notes["8_counts"] = {"user": len(users), "model": len(models), "tool_output": len(tools), "log_lines": len(log_lines)}

        # resume: a new session on the same task picks up the turn count and the last result
        s2 = lc.CodingSession(TASK, db_path=db, workspace=ws, log_file=tmp / "live_coding.jsonl",
                              exchange_log=tmp / "exchanges.jsonl")
        notes["resume"] = {"turn": s2.turn, "last_written": s2.last_written,
                           "feedback_starts": s2.last_feedback.splitlines()[0] if s2.last_feedback else ""}
        checks["extra_resume_state"] = s2.turn == 4 and s2.last_written == ["Item.cs"]

        # 10: Ctrl-C at the apply question is a recorded rejection
        import builtins
        answers = iter(["Add an empty static class Extra.", KeyboardInterrupt, "/quit"])

        def fake_input(prompt=""):
            a = next(answers)
            if a is KeyboardInterrupt:
                raise KeyboardInterrupt
            return a

        real_input = builtins.input
        builtins.input = fake_input
        try:
            lc.interactive(s2)
        finally:
            builtins.input = real_input
        last = json.loads((tmp / "live_coding.jsonl").read_text().splitlines()[-1])
        checks["10_ctrl_c_at_apply_is_recorded_rejection"] = (
            last["decision"] == "rejected" and "Not applied" in last["feedback"]
            and "Extra.cs" not in lc.core_files(ws) and s2.turn == 5
            and not any(r[0] == "file:Core/Extra.cs" for r in versions()))

        # 11: file records stay under <task>::files; an ordinary chat prompt in the task selects none
        chat = gate.process_prompt("What does the Item class hold?", task_id=TASK, blackbox=lc.SQLiteBlackbox(db_path=db),
                                   log_file=tmp / "exchanges.jsonl")
        con = sqlite3.connect(db)
        code_in_task = con.execute("SELECT count(*) FROM context_records WHERE task_id=? AND info_type LIKE 'code_file%'",
                                   (TASK,)).fetchone()[0]
        code_ids = {r[0] for r in con.execute("SELECT record_id FROM context_records WHERE task_id=?", (TASK + "::files",))}
        con.close()
        sel = {i["record_id"] for i in chat["selected_items"]} | {i["record_id"] for i in chat["historical_superseded_items"]}
        checks["11_file_records_isolated_from_chat"] = code_in_task == 0 and bool(code_ids) and not (sel & code_ids)
        notes["11"] = {"file_records": len(code_ids), "chat_selected": len(sel)}
    finally:
        ollama_client.urllib.request.urlopen = real_urlopen
        shutil.rmtree(tmp, ignore_errors=True)
    checks["9_send_chat_restored"] = gate.send_chat is ollama_client.send_chat
    checks["9_live_files_unchanged"] = before == sha_all()

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ROOT / "logs" / f"live_coding_offline_{ts}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"test_version": TEST_VERSION, "live_coding_version": lc.LIVE_CODING_VERSION,
                               "checks": checks, "notes": notes}, indent=1, default=str))
    for k, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {k}")
    print(json.dumps(notes, indent=1, default=str)[:3000])
    print(f"=== {sum(checks.values())}/{len(checks)} checks passed; report: {out}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
