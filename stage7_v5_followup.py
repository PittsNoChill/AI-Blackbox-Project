"""
Gate v5: follow-up turns. This is GATE_PROFILE "stage7_v5".

Two faults in consecutive coding turns that this fixes:

1. The rules vanish. v4 looks up the user's rules only when a message looks like code (a .cs name, a code fence, a public
   type). "The numbers must be whole. Fix it." does not, so none of the rules from the history is sent. A short
   message that does name a file has few words to search with, so it can lose them too.
2. The rejected attempt vanishes. When the user does not apply a reply, the next turn shows the build errors or "Not
   applied", but not the code they are about.

What this file does, by fixed rules and with no model:

A. select_and_build_context. A follow-up is a message with fewer than FOLLOWUP_MAX_WORDS distinct words, in a task where the
   model has already sent files. It is searched together with what it follows: the latest longer message that got files
   back, and the short ones that got files since then, up to RECENT_SHORT_MAX (a first request can be short too).
   Those are delivered in full, except one over REQUEST_MAX_TOKENS, which is only searched with. The model still sees only
   the user's own message as the prompt. Every other turn goes to the v4 selection unchanged.
   Sentences a newer correction replaced are left out of them, as everywhere else.
B. build_coding_messages. If the last reply's files were not applied, they are shown once, marked as not applied, just
   before the prompt. Only the last attempt is shown. num_ctx grows to fit it.

Nothing is written to the blackbox. The attempt is read back from the reply record the gate already keeps.

How it is used: gate.py takes select_and_build_context from here, and live_coding.build_coding_messages calls with_last_attempt.
This file must not import live_coding at the top: live_coding imports gate,
and gate imports this file.
BASE_SELECT may be set to stage7_v5_conflict_scope.select_and_build_context to combine the two.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import config
import context_gate as cg
import code_languages as languages
import stage6_6_experimental_code_context as codectx
import stage7_experimental_selection as sel_v2
import stage7_v4_coding_memory as v4
from blackbox import SQLiteBlackbox
from stage6_6_experimental_selection import ITEM_OVERHEAD_TOKENS, _excerpt_item

V5_FOLLOWUP_VERSION = "stage7.v5_followup.v1_3"
FOLLOWUP_MAX_WORDS = 40
REQUEST_MAX_TOKENS = 3000
RECENT_SHORT_MAX = 3
TOOL_SOURCE = "live_coding"              # the same as live_coding.TOOL_SOURCE
NUM_CTX_STEP = 4096
NUM_CTX_MAX = 32768
FILES_IN_REPLY_RE = re.compile(r"^#{2,4}[ \t]*(?:FILE|EDIT):[ \t]*`?([^`\s]+\." + languages.EXT_RE + r")`?[ \t]*\n+(```.*?\n[ \t]*```)", re.S | re.M)
ATTEMPT_HEADER = ("YOUR LAST ATTEMPT (not applied: these files are NOT in the project). It is shown so that you can see what "
                  "the result above and the user's message are about.")

BASE_SELECT = v4.select_and_build_context


def _exchanges_with_files(records: list[dict[str, Any]], exclude_exchange_id: str | None) -> list[dict[str, Any]]:
    """The user messages that got files back, newest first."""
    replies = {r["exchange_id"] for r in records
               if r.get("origin") == "model" and FILES_IN_REPLY_RE.search(r["original_content"])}
    users = [r for r in records if r.get("origin") == "user" and r["exchange_id"] in replies
             and r["exchange_id"] != exclude_exchange_id]
    return sorted(users, key=lambda r: r["created_at_utc"], reverse=True)


def is_short(text: str) -> bool:
    return len(v4.words(text)) < FOLLOWUP_MAX_WORDS


def requests_followed(records: list[dict[str, Any]], prompt: str, exclude_exchange_id: str | None) -> list[dict[str, Any]]:
    """The messages a follow-up belongs to, oldest first; empty when the message is not a follow-up."""
    if not is_short(prompt):
        return []
    found: list[dict[str, Any]] = []
    seen = {" ".join(prompt.split())}
    for rec in _exchanges_with_files(records, exclude_exchange_id):
        text = " ".join(rec["original_content"].split())
        if not is_short(text):
            found.append(rec)
            break
        if text not in seen and len(found) < RECENT_SHORT_MAX:
            seen.add(text)
            found.append(rec)
    return found[::-1]


def _still_holds(rec: dict[str, Any], newer: list[tuple[str, str, list]]) -> str:
    """The request without its replaced sentences; '' when it was retired as a whole."""
    text = sel_v2.current_text(rec, newer)
    retired = int(rec.get("is_superseded", 0)) == 1 or rec.get("lifecycle_state", "active") != "active"
    return "" if retired and text == rec["original_content"] else text


def select_and_build_context(store: Any, user_prompt: str, task_id: str, exclude_exchange_id: str, **kw: Any) -> dict[str, Any]:
    records = [r for r in store.get_all_records() if r["task_id"] == task_id]
    requests = requests_followed(records, user_prompt, exclude_exchange_id)
    if not requests:
        res = BASE_SELECT(store=store, user_prompt=user_prompt, task_id=task_id, exclude_exchange_id=exclude_exchange_id, **kw)
        res.setdefault("gate_meta", {})["v5_followup"] = {"version": V5_FOLLOWUP_VERSION, "follow_up": False}
        return res

    search = "\n\n".join([user_prompt] + [r["original_content"] for r in requests])
    if not v4.is_coding_turn(search):
        search += "\n\nCore/Task.cs"                # files were sent back for it, so it is coding whatever its wording
    res = BASE_SELECT(store=store, user_prompt=search, task_id=task_id, exclude_exchange_id=exclude_exchange_id, **kw)
    newer = sel_v2._newer_corrections(store, task_id)
    current = {r["record_id"]: _still_holds(r, newer) for r in requests}
    full = [r for r in requests if current[r["record_id"]] and cg.estimate_tokens(current[r["record_id"]]) <= REQUEST_MAX_TOKENS]
    items = [_excerpt_item(r, [current[r["record_id"]]], "request_followed", as_constraint=True) for r in full]
    # Repeats of a request that is already there in full add nothing.
    ids = {r["record_id"] for r in full}
    texts = {" ".join(r["original_content"].split()) for r in full}
    kept = [i for i in res["selected_items"] if i["record_id"] not in ids
            and " ".join(i["original_content"].split()) not in texts]
    out = dict(res)
    out["selected_items"] = items + kept
    out["reasoning_messages"] = cg.build_organized_reasoning_channel(
        user_prompt=user_prompt, selected_items=out["selected_items"], incoming_conflicts=kw.get("incoming_conflicts"),
        historical_superseded_items=res.get("historical_superseded_items") or [])
    gm = dict(res.get("gate_meta") or {})
    gm["v5_followup"] = {"version": V5_FOLLOWUP_VERSION, "follow_up": True,
                         "requests": [r["record_id"][:8] for r in requests], "in_full": len(full)}
    gm["delivered_context_tokens_est"] = sum(int(i.get("delivered_tokens_est", 0)) + ITEM_OVERHEAD_TOKENS
                                             for i in out["selected_items"])
    out["gate_meta"] = gm
    return out


def last_attempt(db_path: Path, task_id: str, last_feedback: str) -> str:
    """The files of the last reply when the user did not apply them, else ''."""
    if "\nNot applied:" not in (last_feedback or ""):
        return ""
    records = [r for r in SQLiteBlackbox(db_path=db_path).get_all_records() if r["task_id"] == task_id]
    results = [r for r in records if r.get("source") == TOOL_SOURCE and r["info_type"] == "tool_output"]
    if not results:
        return ""
    exchange = max(results, key=lambda r: r["created_at_utc"])["exchange_id"]
    reply = next((r["original_content"] for r in records if r["exchange_id"] == exchange and r.get("origin") == "model"), "")
    files: dict[str, str] = {}
    for m in FILES_IN_REPLY_RE.finditer(reply):
        files[m.group(1)] = m.group(0)              # a file sent twice: the last one is what was built
    return ATTEMPT_HEADER + "\n\n" + "\n\n".join(files.values()) if files else ""


def with_last_attempt(final: list[dict[str, str]], num_ctx: int, channel: dict[str, Any], db_path: Path, task_id: str,
                      last_feedback: str) -> tuple[list[dict[str, str]], int, dict[str, Any]]:
    """A coding turn's messages with the rejected files, if any, just before the prompt; num_ctx grows to fit them."""
    attempt = last_attempt(db_path, task_id, last_feedback)
    if attempt:
        final = final[:-1] + [{"role": "user", "content": attempt}, final[-1]]
        need = sum(codectx.estimate_code_tokens(m["content"]) for m in final) + config.MODEL_NUM_PREDICT
        while num_ctx < need and num_ctx + NUM_CTX_STEP <= NUM_CTX_MAX:
            num_ctx += NUM_CTX_STEP
    return final, num_ctx, dict(channel, last_attempt_chars=len(attempt))


def build_coding_messages(system_prompt: str, messages: list[dict[str, str]], db_path: Path, task_id: str, prompt: str,
                          last_feedback: str, last_written: list[str]) -> tuple[list[dict[str, str]], int, dict[str, Any]]:
    """For the test tools: the v5 coding turn whatever GATE_PROFILE is set to."""
    import live_coding
    final, num_ctx, channel = live_coding.base_coding_messages(system_prompt, messages, db_path, task_id, prompt,
                                                               last_feedback, last_written)
    return with_last_attempt(final, num_ctx, channel, db_path, task_id, last_feedback)


V5_FOLLOWUP = {"select_and_build_context": select_and_build_context, "build_coding_messages": build_coding_messages}
