"""
Conflict scope. Experimental: the gate does not use it, only the test kit does.

Wraps the stage7_v4 selection. No other file is changed.

Why. Conflicts unrelated to the prompt should stay out of the model's context. The v1 rule
for that ("the prompt shares a topic word with the record") holds for a one-line question. A coding spec has hundreds of
words, so every flagged record passes on words like "back", "all" or "12".
Flagged records also skip the slot limit and the token budget, and they switch on the instruction to stop and ask the
user about them.

What changes, for the length of one selection call only:

1. Scope. A stored conflict is between two records, and what they disagree about is what both sides talk about: the words
   they share, plus the name of any claim they give different values. A conflict counts as related to the prompt only when
   the prompt names that shared topic: at least 2 of its words for a long prompt (LONG_PROMPT_WORDS or more distinct
   words), 1 for a short one. Numbers, stop words and words common across the task's messages do not count.
2. An unrelated conflict loses its flag in this call. Its records then compete as ordinary memory: normal score, slots
   and budget, no "CONFLICT FLAGGED". The blackbox still holds the flag and the relationship, and gate_meta["v5"] lists
   what was set aside.
3. Cap. Related conflicts are delivered whole: conflicts that share a record form one group, sent in full or not at all.
   Best match first, then oldest, up to CONFLICT_MAX_TOKENS; the first group is always sent.

Unchanged: a conflict the prompt itself creates this turn is always delivered, and a prompt that asks about conflicts gets
all of them. Detection (the analyzer) is unchanged, so false flags are still stored; they just stop reaching the model.

How: the selection reads the blackbox through ScopedStore, a read view that shows has_conflict = 0 for records whose
conflicts are out of scope. Nothing is written to the records. All v1, v2 and v4 selection code runs as it is.

Use: V5 = {"analyze_incoming_message": <v4>, "select_and_build_context": select_and_build_context}
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Any

import context_gate as cg
import stage7_v4_coding_memory as v4
from analyzer import parse_claims_json
from stage6_6_experimental_selection import CONFLICT_REQUEST_CUES, ITEM_OVERHEAD_TOKENS

V5_VERSION = "stage7.v5_conflict_scope.v1_1"
LONG_PROMPT_WORDS = 12
LONG_PROMPT_MIN_SHARED = 2
COMMON_SHARE = 0.15             # a word in more than this share of the task's user messages is common ...
COMMON_MIN_MESSAGES = 3         # ... once it is in more than this many of them (both sides of a conflict hold it already)
CONFLICT_MAX_TOKENS = 300       # half of the coding turn's regular memory budget


def _cost(rec: dict[str, Any]) -> int:
    return min(cg.estimate_tokens(rec["original_content"]), v4.DECISION_ITEM_MAX_TOKENS) + ITEM_OVERHEAD_TOKENS


def conflict_topic(a: dict[str, Any], b: dict[str, Any], common: set[str]) -> set[str]:
    """The words both sides use, plus the words of any claim they give different values."""
    topic = (v4.words(a["original_content"]) & v4.words(b["original_content"])) - common
    ca, cb = parse_claims_json(a.get("claims_json")), parse_claims_json(b.get("claims_json"))
    for key in set(ca) & set(cb):
        if ca[key] != cb[key]:
            topic |= v4.words(key.replace("_", " "))
    return topic


def scope_conflicts(store: Any, user_prompt: str, task_id: str, must: set[str], exclude_exchange_id: str) -> dict[str, Any]:
    """Which flagged records stay flagged for this prompt, and which are set aside. The prompt itself is already stored
    when this runs; its own conflicts come in through `must`."""
    active = [r for r in store.get_active_records_for_task(task_id=task_id) if r.get("exchange_id") != exclude_exchange_id]
    by_id = {r["record_id"]: r for r in active}
    flagged = {r["record_id"] for r in active if int(r.get("has_conflict", 0)) == 1}
    meta: dict[str, Any] = {"version": V5_VERSION, "flagged": len(flagged), "kept": [], "set_aside": [], "over_cap": []}
    prompt_lower = user_prompt.lower()
    if not flagged or any(c in prompt_lower for c in CONFLICT_REQUEST_CUES):
        meta["kept"] = sorted(r[:8] for r in flagged)
        return {"hide": set(), "meta": meta}

    users = [v4.words(r["original_content"]) for r in active if r.get("origin") == "user"]
    df = Counter(w for ws in users for w in ws)
    limit = max(COMMON_MIN_MESSAGES, math.floor(COMMON_SHARE * len(users)))
    common = {w for w, n in df.items() if n > limit}
    prompt_words = v4.words(user_prompt)
    need = LONG_PROMPT_MIN_SHARED if len(prompt_words) >= LONG_PROMPT_WORDS else 1

    pairs: dict[frozenset, list[str]] = {}
    for rid in flagged:
        for partner in store.get_conflict_partners({rid}):
            pid = partner["record_id"]
            pair = frozenset((rid, pid))
            if pid in by_id and len(pair) == 2 and pair not in pairs:
                pairs[pair] = sorted(conflict_topic(by_id[rid], by_id[pid], common) & prompt_words)

    # Related pairs that share a record form one group.
    groups: list[dict[str, Any]] = []
    for pair, shared in pairs.items():
        if len(shared) < need:
            continue
        joined = {"ids": set(pair), "shared": set(shared), "match": len(shared)}
        rest = []
        for grp in groups:
            if grp["ids"] & joined["ids"]:
                joined = {"ids": grp["ids"] | joined["ids"], "shared": grp["shared"] | joined["shared"],
                          "match": max(grp["match"], joined["match"])}
            else:
                rest.append(grp)
        groups = rest + [joined]

    def said(rid: str) -> str:
        return by_id[rid]["created_at_utc"]

    keep = {r for r in flagged if r in must}
    used = 0
    for grp in sorted(groups, key=lambda x: (-x["match"], min(said(i) for i in x["ids"]))):
        ids = sorted(grp["ids"], key=said)
        cost = sum(_cost(by_id[i]) for i in ids if i not in keep)
        entry = {"records": [i[:8] for i in ids], "shared_topic": sorted(grp["shared"])}
        if used and used + cost > CONFLICT_MAX_TOKENS:
            meta["over_cap"].append(entry)
            continue
        used += cost
        keep |= grp["ids"]
        meta["kept"].append(entry)
    hide = flagged - keep
    meta["set_aside"] = sorted(r[:8] for r in hide)
    meta["needed_shared_words"] = need
    return {"hide": hide, "meta": meta}


class ScopedStore:
    """Read view of a blackbox for one selection call: records in `hide` show has_conflict = 0 and have no conflict
    partners. Everything else, writes included, goes to the real store."""

    def __init__(self, store: Any, hide: set[str]) -> None:
        self._store, self._hide = store, hide

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    def _view(self, recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [dict(r, has_conflict=0) if r["record_id"] in self._hide else r for r in recs]

    def get_active_records_for_task(self, task_id: str) -> list[dict[str, Any]]:
        return self._view(self._store.get_active_records_for_task(task_id=task_id))

    def get_all_records(self) -> list[dict[str, Any]]:
        return self._view(self._store.get_all_records())

    def get_records_by_ids(self, record_ids: list[str]) -> list[dict[str, Any]]:
        return self._view(self._store.get_records_by_ids(record_ids))

    def get_candidate_records(self, *args: Any, **kw: Any) -> dict[str, Any]:
        res = dict(self._store.get_candidate_records(*args, **kw))
        res["records"] = self._view(res["records"])
        return res

    def get_conflict_partners(self, record_ids: set[str]) -> list[dict[str, Any]]:
        seeds = set(record_ids) - self._hide
        return [r for r in self._store.get_conflict_partners(seeds) if r["record_id"] not in self._hide]


def select_and_build_context(store: Any, user_prompt: str, task_id: str, exclude_exchange_id: str,
                             must_include_ids: list[str] | None = None, **kw: Any) -> dict[str, Any]:
    scoped = scope_conflicts(store, user_prompt, task_id, set(must_include_ids or []), exclude_exchange_id)
    res = v4.select_and_build_context(store=ScopedStore(store, scoped["hide"]), user_prompt=user_prompt, task_id=task_id,
                                      exclude_exchange_id=exclude_exchange_id, must_include_ids=must_include_ids, **kw)
    gm = dict(res.get("gate_meta") or {})
    gm["v5"] = scoped["meta"]
    res["gate_meta"] = gm
    return res


V5 = {"analyze_incoming_message": v4.analyze_incoming_message_v4, "select_and_build_context": select_and_build_context}
