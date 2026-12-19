"""
Gate v7: keep by default, light. This is GATE_PROFILE "stage7_v7", the current version.

The same idea as v6 (stage7_v6_window.py) with far less text. Chat only: a coding message goes to the v5 selection unchanged.
Fixed rules, no model. Filing is the same as in v5 and v6, so switching between them is safe.

What is different from v6:

1. No running window. Each message goes out with the last exchange (more of them while they are short) and what the filter picks.
   Nothing that is in those exchanges is picked again.
2. Third order by strength. A hit lends part of its strength to the user's messages around it, less for each one further away. They
   compete with the other messages, where in v6 they all came along.
3. Only what is strong enough goes out: at least FLOOR of the strongest. ADD_TOKENS is a limit, not a target.
4. A sentence goes out once. Of the same sentence in several messages the newest copy stays.
5. When a picked message talks about something that was clearly corrected later, the correction comes along.
6. Memory stands before the last exchanges, so everything is read in the order it was said.
"""
from __future__ import annotations

import bisect
import time
from typing import Any

import config
import stage6_6_experimental_selection as sel_v1
import stage7_experimental_selection as sel_v2
import stage7_v5_followup as v5
import stage7_v6_window as v6
from stage7_v6_window import estimate

V7_VERSION = "stage7.v7_light.v1"
ADD_TOKENS = 3000
FLOOR = 0.25
LEND, LEND_STEP, LEND_EACH_WAY = 0.5, 0.8, 5
REPLY_WEIGHT = 0.5
KEEP_SHORT = 800            # more than one exchange is kept while together they are no bigger than this
KEEP_LIMIT = 6000           # an exchange bigger than this isn't kept whole; the filter can still pick from it
REPEAT_MIN_CHARS = 25

SYSTEM_TEXT = (
    "You are in a running conversation with the user. Below, under FROM MEMORY, are earlier messages of this project that may help, "
    "oldest first, each with its time. \"User\" is what the user said. \"AI, unverified\" is from an earlier reply: a note, not a "
    "fact. When two things the user said disagree, the later one holds; if it isn't clear which one holds, ask."
)


def limits() -> tuple[int, int]:
    """ADD_TOKENS and KEEP_LIMIT, made smaller when the model's window is small. At the normal window of 60k nothing changes."""
    room = max(1000, int((config.MODEL_WINDOW - config.MODEL_NUM_PREDICT) * 0.8))
    return min(ADD_TOKENS, room // 4), min(KEEP_LIMIT, room // 2)


class Mix(v6.Mix):
    """v6's weighing, plus the strength a message gets from the hits around it."""

    def __init__(self, records: list[dict[str, Any]], prompt: str) -> None:
        super().__init__(records, prompt)
        strength: dict[str, float] = {}
        hit: dict[int, float] = {}                                          # by place among the user's messages
        lent: dict[int, float] = {}
        for r in self.hits:
            points = self.score[r["record_id"]]
            if r["origin"] == "model":
                strength[r["record_id"]] = points * REPLY_WEIGHT
                k = bisect.bisect_right(self.times, r["created_at_utc"]) - 1     # the message it answers
                if k >= 0 and points > self.score.get(self.users[k]["record_id"], 0.0):
                    lent[k] = max(lent.get(k, 0.0), points)
            else:
                strength[r["record_id"]] = points
                k = self.place.get(r["record_id"], -1)
            if k >= 0:
                hit[k] = max(hit.get(k, 0.0), points)
        for k, points in hit.items():
            for d in range(1, LEND_EACH_WAY + 1):
                for j in (k - d, k + d):
                    if 0 <= j < len(self.users) and self.conversation[j] == self.conversation[k]:
                        lent[j] = max(lent.get(j, 0.0), points * LEND * LEND_STEP ** (d - 1))
        for k, points in lent.items():
            rid = self.users[k]["record_id"]
            strength[rid] = strength.get(rid, 0.0) + points
        least = FLOOR * max(strength.values(), default=0.0)
        self.order = [r for r in reversed(records) if strength.get(r["record_id"], 0.0) >= least and r["record_id"] in strength]
        self.order.sort(key=lambda r: -strength[r["record_id"]])            # strongest first, the newer one on a tie
        self.strength = strength


def _pieces(text: str) -> list[str]:
    return [p.strip() for p in v6.PIECE_RE.split(text) if p.strip()]


def _plain(sentence: str) -> str:
    return " ".join(sentence.lower().split())


def _sentences(text: str) -> set[str]:
    return {_plain(p) for p in _pieces(text) if len(p) >= REPEAT_MIN_CHARS}


def _without(text: str, said: set[str]) -> str:
    """The text without the sentences that are said elsewhere in the request. Text with a code block is left as it is."""
    if "```" in text:
        return text
    pieces = _pieces(text)
    keep = [k for k, p in enumerate(pieces) if len(p) < REPEAT_MIN_CHARS or _plain(p) not in said]
    if len(keep) == len(pieces):
        return text
    if not any(len(pieces[k]) >= REPEAT_MIN_CHARS for k in keep) and len(pieces) > len(keep):
        return ""                                                           # only bits are left
    return "".join(("" if n == 0 else " " if k == keep[n - 1] + 1 else " ... ") + pieces[k] for n, k in enumerate(keep))


class Picker:
    """Picks at most ADD_TOKENS, strongest first."""

    def __init__(self, mix: Mix, newer: list, kept: list[dict[str, Any]], prompt: str) -> None:
        self.mix, self.newer = mix, newer
        self.by_id = {r["record_id"]: r for r in mix.records}
        self.have = {r["record_id"] for r in kept}
        self.said = _sentences(prompt)                                      # by the user
        for r in kept:
            if r["origin"] == "user":
                self.said |= _sentences(r["original_content"])
        self.base = set(self.said)
        self.items: list[dict[str, Any]] = []
        self.used = 0
        self.most = limits()[0]

    def corrections_of(self, rec: dict[str, Any]) -> list[dict[str, Any]]:
        """Later messages of the user that clearly correct something this one talks about. They need not name the same project: a
        correction too many costs a line, an old value on its own misleads."""
        if rec["origin"] != "user":
            return []
        words = set(v6._words(rec["original_content"]))
        return [self.by_id[cid] for at, cid, attrs in self.newer if at > rec["created_at_utc"] and cid in self.by_id and any(a.core and a.core <= words for a in attrs)]

    def add(self, rec: dict[str, Any], conflict: bool = False, text: str | None = None, mode: str = "whole") -> bool:
        rid, original = rec["record_id"], rec["original_content"]
        if rid in self.have:
            return False
        if text is None:
            if rec["origin"] == "model":
                text = original.strip()
                if len(text) > v6.REPLY_MAX_CHARS:
                    text, mode = self.mix.part(original, v6.REPLY_MAX_CHARS), "reply_part"
            else:
                text = sel_v2.current_text(rec, self.newer).strip()
                if estimate(text) > v6.BIG_TOKENS:
                    text, mode = self.mix.part(_without(text, self.said), v6.BIG_MAX_CHARS), "part"
        new = _without(text, self.said)
        if not new:                                                         # corrected, or said elsewhere
            return False
        item = dict(rec, delivered_content=text, delivery_mode=mode, transform_id=None, v6_conflict=conflict, original_tokens_est=estimate(original),
                    retrieval_score=round(self.mix.strength.get(rid, 0.0), 3), matched_tokens=sorted(set(self.mix.query) & set(v6._words(original))))
        cost = estimate(v6._line(dict(item, delivered_content=new))) + 1
        if self.used + cost > self.most:
            return False
        self.items.append(item)
        self.used += cost
        if mode != "standing_rule":                                        # the other facts of a message with a rule can still be picked
            self.have.add(rid)
        if rec["origin"] == "user":
            self.said |= _sentences(new)
        return True

    def fill(self, standing: list, must: set[str]) -> list[dict[str, Any]]:
        for rec, sents in standing:
            self.add(rec, text=" ".join(sents), mode="standing_rule")
        for rec in self.mix.hits:
            if rec["record_id"] in must:
                self.add(rec, conflict=True)
        for rec in self.mix.order:
            if self.used > self.most * 0.97:
                break
            for newer in self.corrections_of(rec):
                self.add(newer)
            self.add(rec)
        said, out = self.base, []
        for item in sorted(self.items, key=lambda i: (i["created_at_utc"], i["delivery_mode"] == "standing_rule"), reverse=True):   # the newest copy stays
            text = _without(item["delivered_content"], said)
            if not text:
                continue
            if item["origin"] == "user":
                said = said | _sentences(text)
            mode = "part" if text != item["delivered_content"] and item["delivery_mode"] == "whole" else item["delivery_mode"]
            out.append(dict(item, delivered_content=text, delivery_mode=mode, delivered_tokens_est=estimate(text)))
        return out[::-1]                                                    # read in the order they were said


def _last_exchanges(by_exchange: dict[str, dict[str, Any]], exclude_exchange_id: str) -> list[dict[str, Any]]:
    """The last exchange as it was said, and the ones before it while they are short."""
    done = sorted((e["user"]["created_at_utc"], ex) for ex, e in by_exchange.items() if ex != exclude_exchange_id and v6._complete(e))
    kept: list[dict[str, Any]] = []
    size = 0
    for _, ex in reversed(done):
        pair = [by_exchange[ex]["user"], by_exchange[ex]["reply"]]
        size += sum(estimate(r["original_content"]) for r in pair)
        if size > (KEEP_SHORT if kept else limits()[1]):
            break
        kept = pair + kept
    return kept


def select_and_build_context(store: Any, user_prompt: str, task_id: str, exclude_exchange_id: str, **kw: Any) -> dict[str, Any]:
    t0 = time.perf_counter()
    everything = store.get_all_records()
    task_records = sorted((r for r in everything if r["task_id"] == task_id), key=lambda r: r["created_at_utc"])
    if kw.get("cross_task") or v6.is_coding(task_records, everything, task_id, user_prompt, exclude_exchange_id):
        res = v5.select_and_build_context(store=store, user_prompt=user_prompt, task_id=task_id, exclude_exchange_id=exclude_exchange_id, **kw)
        res.setdefault("gate_meta", {})["v7"] = {"version": V7_VERSION, "chat": False}
        return res

    by_exchange: dict[str, dict[str, Any]] = {}
    for r in task_records:
        e = by_exchange.setdefault(r["exchange_id"], {})
        if r["origin"] == "user" and r.get("info_type") != "tool_output":
            e.setdefault("user", r)
        elif r["origin"] == "model":
            e.setdefault("reply", r)
    usable = v6.still_usable(task_records)
    pool = [r for r in usable if r["exchange_id"] != exclude_exchange_id and r["original_content"].strip()]
    newer = v6._clear_corrections(usable)
    mix = Mix(pool, user_prompt)
    kept = _last_exchanges(by_exchange, exclude_exchange_id)
    standing = sel_v1._standing_rules([dict(r, original_content=sel_v2.current_text(r, newer)) if r["origin"] == "user" else r for r in pool], exclude_exchange_id)
    originals = {r["record_id"]: r for r in pool}
    picker = Picker(mix, newer, kept, user_prompt)
    items = picker.fill([(originals[r["record_id"]], s) for r, s in standing], set(kw.get("must_include_ids") or []))

    messages = []
    if items or kept:
        memory = "\n".join(["", "", "=== FROM MEMORY ==="] + [v6._line(i) for i in items]) if items else ""
        messages.append({"role": "system", "content": SYSTEM_TEXT + memory})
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
        "v7": {"version": V7_VERSION, "chat": True, "added_tokens": added, "request_tokens": request, "kept_exchanges": len(kept) // 2},
    }
    return {"reasoning_messages": messages, "selected_items": items, "historical_superseded_items": [], "excluded_records": [], "gate_meta": meta}
