"""
Gate v8: one selection for chat and coding. This is GATE_PROFILE "stage7_v8", the current version.

v7 (stage7_v7_light.py) was for chat only and gave every message of a code project to the v5 selection. Here every message is weighed and
sent the same way. Fixed rules, no model. Filing is the same as in v5 to v7, so switching between them is safe.

In a project without code, the only difference from v7 is point 1. The rest is about code:

1. House rules. A short message that lays down house rules is pinned whole, whatever words the new message uses. Pasted code is never read
   for rules.
2. A question is a question, also in a project that has code: it is searched with its own words. Before, v5 answered for it.
3. A short follow-up ("Fix it") is searched together with the request it follows, and that request goes along in full. This is
   stage7_v5_followup's rule, unchanged. It doesn't count for a question.
4. Code is the code channel's job (live_coding.py). On a coding turn a message that is mostly pasted code is sent without the code: only what
   the user wrote around it. An AI reply in a code project is shown without its code blocks. Names such as ItemStack are searched as their words too, and words that are in all C# don't count.
5. What a build or a test printed never enters the memory.

v2: facts a project started with (baseline.py) are added after all this, in a place of their own. A project without such facts
gets exactly what v1 sent.
"""
from __future__ import annotations

import re
import time
from typing import Any

import baseline
import context_gate as cg
import stage6_6_experimental_selection as sel_v1
import stage7_experimental_selection as sel_v2
import stage7_v4_coding_memory as v4
import stage7_v5_followup as v5
import stage7_v6_window as v6
import stage7_v7_light as v7
from stage7_v6_window import CODE_BLOCK_RE, estimate

V8_VERSION = "stage7.v8_one.v2"
HOUSE_RE = re.compile(r"\b(?:house|project|ground|session) rules?\b|\brules? for (?:this|the whole) (?:session|project)\b", re.I)
STANDING_MAX_RULES = 5
STANDING_MAX_TOKENS = 400
HOUSE_MAX_TOKENS = 250
CODING_ADD_TOKENS = 2300      # the code needs the room
CODE_LEFT_OUT = "(code left out here)"
ASKS_FOR_WORK_RE = re.compile(r"^(?:can|could|would|will) (?:you|we)\b|^please\b", re.I)
NAME_PARTS_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|[_.]")


def is_question(prompt: str) -> bool:
    """It asks for an answer, not for work: "Does the budget have a cap?", but not "Can you fix it?" or a message with code in it."""
    sents = sel_v1.sentences(prompt)
    return bool(sents) and sents[-1].endswith("?") and not ASKS_FOR_WORK_RE.search(sents[-1]) and not v4.is_coding_turn(prompt)


def code_query(text: str) -> str:
    """What a coding message is searched with."""
    words = []
    for w in re.findall(r"[A-Za-z0-9_.']+", text):
        parts = [p for p in NAME_PARTS_RE.split(w) if p]
        words += parts + (["".join(parts)] if len(parts) > 1 else [])
    return " ".join(w for w in words if w.lower() not in v4.STOP)


def standing_rules(records: list[dict[str, Any]], newer: list) -> list[tuple[dict[str, Any], str]]:
    """The user's standing rules, oldest first; the newest ones when they don't all fit."""
    found = []
    for rec in records:
        if rec["origin"] != "user":
            continue
        text = CODE_BLOCK_RE.sub("\n\n", sel_v2.current_text(rec, newer)).strip()
        if HOUSE_RE.search(text) and estimate(text) <= HOUSE_MAX_TOKENS:
            found.append((True, rec, text))
        else:
            sents = sel_v1.standing_rule_sentences(text)
            if sents:
                found.append((False, rec, " ".join(sents)))
    kept, used = [], 0
    for house, rec, text in sorted(found, key=lambda f: (f[0], f[1]["created_at_utc"]), reverse=True):      # house rules first, then the newest
        cost = estimate(text)
        if len(kept) < STANDING_MAX_RULES and used + cost <= STANDING_MAX_TOKENS:
            kept.append((rec, text))
            used += cost
    return sorted(kept, key=lambda k: k[0]["created_at_utc"])


def _without_code(rec: dict[str, Any], coding: bool = False) -> dict[str, Any]:
    if "```" not in rec["original_content"] or not (rec["origin"] == "model" or (coding and rec.get("info_type") == v4.REFERENCE_TYPE)):
        return rec
    return dict(rec, original_content=CODE_BLOCK_RE.sub(CODE_LEFT_OUT, rec["original_content"]))


def _plain(text: str) -> str:
    return " ".join(text.split())


def select_and_build_context(store: Any, user_prompt: str, task_id: str, exclude_exchange_id: str, **kw: Any) -> dict[str, Any]:
    t0 = time.perf_counter()
    everything = store.get_all_records()
    task_records = sorted((r for r in everything if r["task_id"] == task_id), key=lambda r: r["created_at_utc"])
    if kw.get("cross_task"):
        return v5.select_and_build_context(store=store, user_prompt=user_prompt, task_id=task_id, exclude_exchange_id=exclude_exchange_id, **kw)
    has_code = any(r["task_id"] == task_id + v6.FILES_TASK_SUFFIX for r in everything)
    followed = [] if is_question(user_prompt) else v5.requests_followed(task_records, user_prompt, exclude_exchange_id)
    coding = bool(followed) or v4.is_coding_turn(user_prompt)

    by_exchange: dict[str, dict[str, Any]] = {}
    for r in task_records:
        e = by_exchange.setdefault(r["exchange_id"], {})
        if r["origin"] == "user" and r.get("info_type") != "tool_output":
            e.setdefault("user", r)
        elif r["origin"] == "model":
            e.setdefault("reply", _without_code(r) if coding or has_code else r)
    general = [r for r in task_records if baseline.is_baseline(r)]
    usable = [r for r in v6.still_usable(task_records) if r.get("info_type") != "tool_output" and not baseline.is_baseline(r)]
    pool = [r for r in usable if r["exchange_id"] != exclude_exchange_id and r["original_content"].strip()]
    newer = v6._clear_corrections(usable)
    standing = standing_rules(pool, newer)
    if coding or has_code:
        pool = [_without_code(r, coding) for r in pool]
        pool = [r for r in pool if _plain(r["original_content"].replace(CODE_LEFT_OUT, ""))]
        # The same text twice (a request sent again, code and all) goes out once: what is in the prompt already, or else the newest copy.
        newest = {_plain(r["original_content"]): r["record_id"] for r in pool}
        pool = [r for r in pool if newest[_plain(r["original_content"])] == r["record_id"] and _plain(r["original_content"]) != _plain(user_prompt)]
    query = code_query("\n\n".join([user_prompt] + [r["original_content"] for r in followed])) if coding else user_prompt
    mix = v7.Mix(pool, query)
    # A whole new request stands on its own; what was said just before it can still be picked.
    kept = [] if coding and not v5.is_short(user_prompt) else v7._last_exchanges(by_exchange, exclude_exchange_id)
    picker = v7.Picker(mix, newer, kept, user_prompt)
    if coding or has_code:
        picker.most = min(picker.most, CODING_ADD_TOKENS)
    for rec in followed:
        text = v5._still_holds(rec, newer)
        size = estimate(text)
        if text and size <= v5.REQUEST_MAX_TOKENS:
            picker.most += size + 30                                        # it doesn't take the room of the rules
            picker.add(rec, text=text)
    items = picker.fill([(r, [text]) for r, text in standing], set(kw.get("must_include_ids") or []))

    messages = []
    if items or kept:
        memory = "\n".join(["", "", "=== FROM MEMORY ==="] + [v6._line(i) for i in items]) if items else ""
        messages.append({"role": "system", "content": v7.SYSTEM_TEXT + memory})
    facts = baseline.facts(general, query, newer) if general else []
    if facts:
        text = baseline.FACTS_TEXT + "\n".join("- " + baseline.shown(r["original_content"]) for r in facts)
        if messages:
            messages[0]["content"] += "\n\n" + text
        else:
            messages.append({"role": "system", "content": text})
    messages += [{"role": "user" if r["origin"] == "user" else "assistant", "content": r["original_content"]} for r in kept]
    messages.append({"role": "user", "content": user_prompt})
    store.mark_records_accessed([i["record_id"] for i in items])

    old = store.get_records_by_ids(kw.get("superseded_this_turn_ids") or []) if kw.get("superseded_this_turn_ids") else []
    whole = [i for i in items if i["delivery_mode"] == "whole"]
    request, raw = sum(estimate(m["content"]) for m in messages), sum(estimate(r["original_content"]) for r in pool)
    added = sum(estimate(v6._line(i)) + 1 for i in items)
    meta = {
        "gate_elapsed_ms": round((time.perf_counter() - t0) * 1000, 2), "task_scope": task_id, "token_budget": picker.most,
        "candidates_scanned": len(pool), "selected_count": len(items), "selected_record_ids": [i["record_id"] for i in items],
        "superseded_historical_count": 0, "superseded_historical_ids": [], "superseded_historical_skipped": len(old),
        "verbatim_count": len(whole), "transformed_count": len(items) - len(whole), "filtered_counts": {"not_sent": len(pool) - len(items) - len(kept)},
        "stale_echo_details": [], "query_tokens": sorted(mix.query), "raw_candidate_tokens_est": raw,
        "raw_selected_tokens_est": sum(i["original_tokens_est"] for i in items), "delivered_context_tokens_est": added,
        "context_reduction_pct": round((1 - min(1.0, request / raw)) * 100, 1) if raw else 0.0, "cache_hits": 0, "cache_misses": 0,
        "v8": {"version": V8_VERSION, "coding": coding, "follow_up": len(followed), "added_tokens": added, "request_tokens": request, "kept_exchanges": len(kept) // 2,
               **({"facts": [r["record_id"] for r in facts]} if general else {})},
    }
    return {"reasoning_messages": messages, "selected_items": items, "historical_superseded_items": [], "excluded_records": [], "gate_meta": meta}
