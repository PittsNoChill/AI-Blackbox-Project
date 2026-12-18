"""
Open memory. Experimental: the gate does not use it, only the test kit does.

Wraps stage7_v5_conflict_scope, which wraps stage7_v4. No other file is changed.

Why. Context is just context: it starts empty, fills as the user and the AI talk, and should not depend on the subject.
The gate breaks that in three ways:
  - it chooses even when there is nothing to choose between. A message that shares no word with the prompt is dropped
    although the whole conversation would fit ("send something back" never finds "return window");
  - its memory for rules and decisions runs only when the prompt names a .cs file or holds code;
  - it takes different messages for repeats and never sends the later one: after "Add a save button to the profile page",
    "Add a delete button to the profile page" counts as redundant.

What it does instead.
1. Fill. Send every message of the user's that still holds, in full, then the newest AI replies that fit in the rest of
   FILL_TOKENS. The user's own words come first because they are short and hold the rules; replies are long. Left out
   are messages that were replaced, messages said again in the same words, small talk the analyzer marks as boilerplate,
   and replies that repeat a value the user has since corrected. A sentence that was replaced is cut from its message.
2. Choose, once the user's messages alone no longer fit. The v4 selection with its memory for rules and decisions on,
   whatever the subject, then the last exchange, so a follow-up such as "make that shorter" makes sense.

FILL_TOKENS is what v4 already allows a coding turn (1,400 for decisions and 600 for the rest), so no turn can cost more
than a coding turn does today.

Known limits. Once it has to choose, the v4 selection still drops what it takes for a repeat, and an old message is
found by its words, so one that shares none with the prompt can be missed. And the blackbox's access and exclusion counters are still those of the v4 selection.

Use: OPEN = {"analyze_incoming_message": <v4>, "select_and_build_context": select_and_build_context}
"""
from __future__ import annotations

import re
from typing import Any

import context_gate as cg
import stage7_experimental_selection as sel_v2
import stage7_v4_coding_memory as v4
import stage7_v5_conflict_scope as v5
from stage6_6_experimental_selection import ITEM_OVERHEAD_TOKENS
from stage7_experimental_analyzer import message_facts, split_sentences

OPEN_VERSION = "stage7.open_memory.v1"
FILL_TOKENS = v4.DECISIONS_MAX_TOKENS + v4.CODING_REGULAR_TOKENS


def _current_text(rec: dict[str, Any], newer: list[tuple[str, str, list]]) -> str:
    """The message as it was written, without any sentence a later correction replaced. A message the gate retired as a
    whole keeps its other sentences, but only when it is known which one was replaced."""
    text = rec["original_content"].strip()
    if rec["origin"] == "model":
        return text
    gone = {f.text for f in message_facts(text) if sel_v2._replaced(f, rec, newer)}
    if not gone:
        return "" if int(rec.get("is_superseded", 0)) else text
    return " ".join(s for s in split_sentences(text) if s not in gone)


def same_words(text: str) -> str:
    """Two messages are repeats only when this is equal: the same words in the same order."""
    return " ".join(re.findall(r"\w+|[^\w\s.,!?]", text.lower()))


def current_items(store: Any, task_id: str, exclude_exchange_id: str, unflag: set[str]) -> list[dict[str, Any]]:
    """Everything in the conversation that still holds, oldest first, as items the gate can send."""
    records = [r for r in store.get_all_records()
               if r["task_id"] == task_id and r.get("exchange_id") != exclude_exchange_id
               and (r.get("lifecycle_state", "active") == "active" or r["origin"] == "user" and r["lifecycle_state"] == "superseded")
               and r["origin"] in ("user", "model", "external")
               and r.get("redundancy_status") != "unnecessary_boilerplate" and r.get("info_type") != "boilerplate"]
    records.sort(key=lambda r: (r["created_at_utc"], r["origin"] == "model"))
    # The gate's own idea of a repeat is too wide, so its mark is not used here, neither for messages nor for their claims.
    claims = cg.collect_active_confirmed_claims([{**r, "redundancy_status": "unique"} for r in records if not int(r.get("is_superseded", 0))])
    newer = sel_v2._newer_corrections(store, task_id)
    last = {(r["origin"], same_words(r["original_content"])): r["record_id"] for r in records}
    items = []
    for rec in records:
        if last[rec["origin"], same_words(rec["original_content"])] != rec["record_id"]:
            continue
        text = "" if cg.is_stale_model_echo(rec, claims)[0] else _current_text(rec, newer)
        if text:
            items.append({**rec, "has_conflict": 0 if rec["record_id"] in unflag else rec.get("has_conflict", 0),
                          "delivered_content": text, "delivery_mode": "verbatim", "transform_id": None,
                          "original_tokens_est": cg.estimate_tokens(rec["original_content"]),
                          "delivered_tokens_est": cg.estimate_tokens(text)})
    return items


def _cost(item: dict[str, Any]) -> int:
    return int(item.get("delivered_tokens_est") or cg.estimate_tokens(item["delivered_content"])) + ITEM_OVERHEAD_TOKENS


def select_and_build_context(store: Any, user_prompt: str, task_id: str, exclude_exchange_id: str,
                             must_include_ids: list[str] | None = None, incoming_conflicts: list[dict[str, Any]] | None = None,
                             **kw: Any) -> dict[str, Any]:
    subject_test = v4.is_coding_turn
    v4.is_coding_turn = lambda prompt: True                    # the memory for rules and decisions, for any subject
    try:
        res = v5.select_and_build_context(store=store, user_prompt=user_prompt, task_id=task_id, exclude_exchange_id=exclude_exchange_id,
                                          must_include_ids=must_include_ids, incoming_conflicts=incoming_conflicts, **kw)
    finally:
        v4.is_coding_turn = subject_test

    unflag = v5.scope_conflicts(store, user_prompt, task_id, set(must_include_ids or []), exclude_exchange_id)["hide"]
    everything = current_items(store, task_id, exclude_exchange_id, unflag)
    said = [i for i in everything if i["origin"] != "model"]
    mode = "fill" if sum(_cost(i) for i in said) <= FILL_TOKENS else "choose"
    final = said if mode == "fill" else list(res["selected_items"])
    have, used, extra = {i["record_id"] for i in final}, sum(_cost(i) for i in final), []
    last_exchange = everything[-1].get("exchange_id") if everything else None
    for item in reversed(everything):                          # newest first
        if mode == "choose" and item.get("exchange_id") != last_exchange:
            break
        if item["record_id"] not in have and used + _cost(item) <= FILL_TOKENS:
            extra.append(item)
            used += _cost(item)
    final = final + extra[::-1]

    sent = {i["record_id"] for i in final}
    out = dict(res)
    out["selected_items"] = final
    out["excluded_records"] = [r for r in res.get("excluded_records") or [] if r["record_id"] not in sent]
    out["reasoning_messages"] = cg.build_organized_reasoning_channel(
        user_prompt=user_prompt, selected_items=final, incoming_conflicts=incoming_conflicts,
        historical_superseded_items=res.get("historical_superseded_items") or [])
    out["gate_meta"] = {**(res.get("gate_meta") or {}), "selected_count": len(final), "selected_record_ids": sorted(sent),
                        "delivered_context_tokens_est": sum(_cost(i) for i in final),
                        "open": {"version": OPEN_VERSION, "mode": mode, "current_tokens": sum(_cost(i) for i in everything), "room": FILL_TOKENS,
                                 "current": len(everything), "sent": len(final)}}
    return out


OPEN = {"analyze_incoming_message": v4.analyze_incoming_message_v4, "select_and_build_context": select_and_build_context}
