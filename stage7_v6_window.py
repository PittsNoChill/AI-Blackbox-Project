"""
Gate v6: keep by default, with a running window. This is GATE_PROFILE "stage7_v6". New: try it before relying on it.

Chat only: a coding message goes to the v5 selection unchanged. Fixed rules, no model.

What is different from v5, for a chat message:

1. Nothing is left out because it isn't recognized. Every message of the project is in the mix, whatever it was filed as.
2. Weighing. A message is found by the words it shares with the new one. Repeated words add up and rare words count more. There
   are no points for type, flag or age. The strongest goes first; age only breaks ties.
3. Third order. A message that is sent brings the user's messages around it, from the same conversation. A pause of
   PAUSE_MINUTES starts a new conversation. Only something sent now for the first time does this.
4. Nothing the AI still has is sent again. Earlier turns stay in front of the AI as they were sent (the window), new text is only
   added at the end, and the window is kept in the same database. A turn counts only while its user message and its reply are both
   stored, so an undo, a cleared project or a failed call can't leave the record wrong.
5. Loose cap. At most ADD_TOKENS are added per message. When the window passes WINDOW_NORMAL, or would pass WINDOW_LIMIT, it is
   cleared: the last KEEP_EXCHANGES stay as they were said and the filter rebuilds the rest from memory.
6. The user's messages are sent whole, unless one is over BIG_TOKENS. AI replies are cut to the sentences that match.
7. An old sentence is left out only when a clear correction replaced it. Code blocks are never read for corrections.

Messages are filed by analyze_incoming_message_v4, the same as in v5, so the memory and the coding prompts are the same too.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
import uuid
from collections import Counter
from datetime import datetime
from functools import lru_cache
from typing import Any

import config
import context_gate as cg
import stage6_6_experimental_selection as sel_v1
import stage7_experimental_selection as sel_v2
import stage7_v4_coding_memory as v4
import stage7_v5_followup as v5
from stage7_experimental_analyzer import SWITCH_RE, message_facts

V6_VERSION = "stage7.v6_window.v1"
ADD_TOKENS = 4000
WINDOW_NORMAL = 12000
WINDOW_LIMIT = 16000
KEEP_EXCHANGES = 2
PAUSE_MINUTES = 30
AROUND_EACH_WAY = 5
REPLY_MAX_CHARS = 400
BIG_TOKENS = 1000
BIG_MAX_CHARS = 2000
BM25_K1, BM25_B = 1.2, 0.75
FILES_TASK_SUFFIX = sel_v1.FILES_TASK_SUFFIX
RETIRED_BY_CORRECTION = ("superseded_by_correction", "cascaded_stale_model_reply")

SYSTEM_TEXT = (
    "You are in a running conversation with the user. A message can start with a part called FROM MEMORY: earlier messages of "
    "this project that may help, oldest first, each with its time. \"User\" is what the user said. \"AI, unverified\" is from an "
    "earlier reply: a note, not a fact. When two things the user said disagree, the later one holds; if it isn't clear which one "
    "holds, ask. Answer the part called MESSAGE."
)
MEMORY_HEADER = "=== FROM MEMORY ==="
MESSAGE_HEADER = "=== MESSAGE ==="

CODE_BLOCK_RE = re.compile(r"```.*?(?:```|\Z)", re.S)
CLEAR_CUE_RE = re.compile(
    r"\bcorrection\b|\bscratch that\b|\bmake that\b|\b(?:has |have |is |was )?changed to\b|\brevised to\b|\bupdate:|(?:^|[.!?]\s+)actually,", re.I)
WORD_RE = re.compile(r"[a-z0-9']+")
PIECE_RE = re.compile(r"(?<=[.!?])\s+|\n+")
STOP = frozenset("""a about am an and any are as at be been being but by can could did do does for from get had has have how i id if ill im
in into is it its ive just know like many me more more much my need no not of off on or our out over please really so some tell than
that thats the their them then there these they think this to too up us very want was we were what when where which who why will
with would you your""".split())


def estimate(text: str) -> int:
    return cg.estimate_tokens(text)


def limits() -> tuple[int, int, int]:
    """ADD_TOKENS, WINDOW_NORMAL and WINDOW_LIMIT, made smaller when the model's window is small. A reply needs room too, and the
    count here is an estimate, so a fifth is kept free. At the normal window of 60k nothing changes."""
    room = max(1000, int((config.MODEL_WINDOW - config.MODEL_NUM_PREDICT) * 0.8))
    limit = min(WINDOW_LIMIT, room)
    return min(ADD_TOKENS, limit // 4), min(WINDOW_NORMAL, limit * 3 // 4), limit


@lru_cache(maxsize=65536)
def _words(text: str) -> tuple[str, ...]:
    out = []
    for w in WORD_RE.findall(text.lower()):
        w = w.replace("'", "")
        if len(w) > 1 and w not in STOP:
            out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return tuple(out)


@lru_cache(maxsize=65536)
def _counts(text: str) -> tuple[dict[str, int], int]:
    w = _words(text)
    return dict(Counter(w)), len(w)


# ----------------------------------------------------------------------------------------------------------
# Corrections: only clear ones replace anything
# ----------------------------------------------------------------------------------------------------------

@lru_cache(maxsize=8192)
def clear_correction_attrs(text: str) -> tuple[Any, ...]:
    """What the message clearly corrects. Words such as "instead of" or "override" alone are not clear, and code isn't read."""
    plain = CODE_BLOCK_RE.sub("\n\n", text or "")
    return tuple(a for f in message_facts(plain) if f.attrs and (CLEAR_CUE_RE.search(f.text) or SWITCH_RE.search(f.text)) for a in f.attrs)


def still_usable(task_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The records chat may use. Messages are filed as in v5, which also retires some for a correction that isn't clear, for
    example a word in pasted code. Those come back here, for chat only; the memory itself isn't changed. A message that was
    clearly corrected comes back too, but its corrected sentences are left out when it is sent, see Picker.add."""
    by_id = {r["record_id"]: r for r in task_records}
    out = []
    for r in task_records:
        if int(r.get("is_superseded", 0)) == 0 and r.get("lifecycle_state", "active") == "active":
            out.append(r)
        elif r.get("lifecycle_reason") in RETIRED_BY_CORRECTION:
            newer = by_id.get(r.get("superseded_by_id") or "")
            if r["origin"] == "user" or (newer and not clear_correction_attrs(newer["original_content"])):
                out.append(dict(r, is_superseded=0, lifecycle_state="active"))
    return out


def _clear_corrections(records: list[dict[str, Any]]) -> list[tuple[str, str, list]]:
    out = []
    for r in records:
        if r.get("origin") == "user":
            attrs = clear_correction_attrs(r["original_content"])
            if attrs:
                out.append((r["created_at_utc"], r["record_id"], list(attrs)))
    return out


# ----------------------------------------------------------------------------------------------------------
# The window: what the AI has in front of it now
# ----------------------------------------------------------------------------------------------------------

def _table(conn: Any) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS v6_window (task_id TEXT NOT NULL, window_id TEXT NOT NULL, seq INTEGER NOT NULL, "
                 "exchange_id TEXT NOT NULL, sent_text TEXT NOT NULL, sent_json TEXT NOT NULL)")


def _load_window(store: Any, task_id: str, by_exchange: dict[str, dict[str, Any]], exclude_exchange_id: str) -> dict[str, Any]:
    """The turns the AI still has, oldest first. A coding turn in between had its own prompt, so it is added as it was said."""
    with store._connect() as conn:
        _table(conn)
        rows = [dict(r) for r in conn.execute("SELECT * FROM v6_window WHERE task_id = ? ORDER BY seq", (task_id,)).fetchall()]
    rows = [r for r in rows if r["exchange_id"] != exclude_exchange_id]
    known = {r["exchange_id"] for r in rows}
    turns = []
    live = [r for r in rows if _complete(by_exchange.get(r["exchange_id"]))]
    if live:
        since = min(by_exchange[r["exchange_id"]]["user"]["created_at_utc"] for r in live)
        for ex, e in by_exchange.items():
            if ex != exclude_exchange_id and ex not in known and _complete(e) and e["user"]["created_at_utc"] > since:
                live.append({"window_id": rows[0]["window_id"], "exchange_id": ex, "sent_text": e["user"]["original_content"], "sent_json": "{}", "gap": True})
        live.sort(key=lambda r: by_exchange[r["exchange_id"]]["user"]["created_at_utc"])
        turns = live
    return {"window_id": rows[0]["window_id"] if rows else "", "turns": turns}


def _complete(e: dict[str, Any] | None) -> bool:
    return bool(e and e.get("user") and e.get("reply"))


def _last_exchanges(by_exchange: dict[str, dict[str, Any]], exclude_exchange_id: str) -> list[dict[str, Any]]:
    """The last exchanges as they were said, without the memory that went with them; they may take half of the window."""
    done = sorted((e["user"]["created_at_utc"], ex) for ex, e in by_exchange.items() if ex != exclude_exchange_id and _complete(e))
    kept: list[dict[str, Any]] = []
    room = limits()[1] // 2
    for _, ex in reversed(done[-KEEP_EXCHANGES:]):
        e = by_exchange[ex]
        cost = estimate(e["user"]["original_content"]) + estimate(e["reply"]["original_content"])
        if cost > room:
            break
        room -= cost
        kept.insert(0, {"exchange_id": ex, "sent_text": e["user"]["original_content"], "sent_json": "{}"})
    return kept


def _save_window(store: Any, task_id: str, window_id: str, turns: list[dict[str, Any]]) -> None:
    with store._connect() as conn:
        _table(conn)
        conn.execute("DELETE FROM v6_window WHERE task_id = ?", (task_id,))
        conn.executemany("INSERT INTO v6_window VALUES (?, ?, ?, ?, ?, ?)",
                         [(task_id, window_id, i, t["exchange_id"], t["sent_text"], t["sent_json"]) for i, t in enumerate(turns)])


def _in_window(turns: list[dict[str, Any]], by_exchange: dict[str, dict[str, Any]]) -> tuple[set[str], set[str], int]:
    """Records the AI has whole, the parts it has of others, and the size of the window."""
    whole: set[str] = set()
    parts: set[str] = set()
    size = 0
    for t in turns:
        e = by_exchange[t["exchange_id"]]
        whole |= {e["user"]["record_id"], e["reply"]["record_id"]}
        sent = json.loads(t["sent_json"] or "{}")
        whole |= set(sent.get("whole") or [])
        parts |= set(sent.get("parts") or [])
        size += estimate(t["sent_text"]) + estimate(e["reply"]["original_content"])
    return whole, parts, size


# ----------------------------------------------------------------------------------------------------------
# Finding and weighing
# ----------------------------------------------------------------------------------------------------------

class Mix:
    """Every message of the project that can be sent, weighed against the new one."""

    def __init__(self, records: list[dict[str, Any]], prompt: str) -> None:
        self.records = records
        self.n = len(records)
        self.query = Counter(_words(prompt))
        counts = [_counts(r["original_content"]) for r in records]
        df: Counter = Counter()
        for c, _ in counts:
            for w in self.query:
                if w in c:
                    df[w] += 1
        self.rare = {w: math.log(1 + (self.n - df[w] + 0.5) / (df[w] + 0.5)) for w in self.query}
        average = sum(n for _, n in counts) / max(1, self.n) or 1.0
        self.score: dict[str, float] = {}
        for r, (c, n) in zip(records, counts):
            s = 0.0
            for w, v in self.query.items():
                f = c.get(w)
                if f:
                    s += v * self.rare[w] * f * (BM25_K1 + 1) / (f + BM25_K1 * (1 - BM25_B + BM25_B * n / average))
            if s > 0:
                self.score[r["record_id"]] = s
        self.hits = sorted((r for r in records if r["record_id"] in self.score), key=lambda r: r["created_at_utc"], reverse=True)
        self.hits.sort(key=lambda r: -self.score[r["record_id"]])          # strongest first, the newer one on a tie
        self._conversations()

    def _conversations(self) -> None:
        self.users = [r for r in self.records if r["origin"] == "user"]
        self.place: dict[str, int] = {}
        self.conversation: list[int] = []
        number, last = 0, None
        for i, r in enumerate(self.users):
            at = datetime.fromisoformat(r["created_at_utc"])
            if last is not None and (at - last).total_seconds() >= PAUSE_MINUTES * 60:
                number += 1
            last = at
            self.place[r["record_id"]] = i
            self.conversation.append(number)
        self.times = [r["created_at_utc"] for r in self.users]

    def around(self, rec: dict[str, Any]) -> list[dict[str, Any]]:
        """The user's messages around this one in the same conversation, nearest first."""
        if not self.users:
            return []
        i = self.place.get(rec["record_id"])
        out = []
        if i is None:                                                       # an AI reply: start from the message it answers
            i = max((k for k, t in enumerate(self.times) if t <= rec["created_at_utc"]), default=0)
            out.append(self.users[i])
        for d in range(1, AROUND_EACH_WAY + 1):
            for k in (i - d, i + d):
                if 0 <= k < len(self.users) and self.conversation[k] == self.conversation[i]:
                    out.append(self.users[k])
        return out

    def part(self, text: str, max_chars: int) -> str:
        """The sentences that match the new message best, in their own order."""
        pieces = [p.strip() for p in PIECE_RE.split(text) if p.strip()]
        worth = [math.fsum(self.rare[w] for w in set(_words(p)) if w in self.rare) for p in pieces]   # fsum: the order must not matter
        order = sorted(range(len(pieces)), key=lambda k: (-worth[k], k))
        if order and worth[order[0]] > 0:
            order = [k for k in order if worth[k] > 0]                      # only what matches; nothing to fill it up
        keep, used = [], 0
        for k in order:
            cost = len(pieces[k]) + 5
            if keep and used + cost > max_chars:
                continue
            keep.append(k)
            used += cost
        keep.sort()
        out = "".join(("" if n == 0 else " " if k == keep[n - 1] + 1 else " ... ") + pieces[k] for n, k in enumerate(keep))
        return out if len(out) <= max_chars else out[: max_chars - 4].rstrip() + " ..."


def _mark(record_id: str, text: str) -> str:
    return record_id + ":" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _line(item: dict[str, Any]) -> str:
    at = item["created_at_utc"][:16].replace("T", " ")
    who = "AI, unverified" if item["origin"] == "model" else "User"
    notes = "".join((", part" if item["delivery_mode"] in ("part", "reply_part") else "", ", standing rule" if item["delivery_mode"] == "standing_rule" else "",
                     ", may conflict with the new message" if item.get("v6_conflict") else ""))
    return f"[{who}, {at}{notes}] {item['delivered_content']}"


class Picker:
    """Fills at most ADD_TOKENS with what the AI doesn't have yet."""

    def __init__(self, mix: Mix, newer: list, whole: set[str], parts: set[str]) -> None:
        self.mix, self.newer = mix, newer
        self.whole, self.parts = set(whole), set(parts)
        self.texts = {" ".join(r["original_content"].split()) for r in mix.records if r["record_id"] in self.whole}
        self.items: list[dict[str, Any]] = []
        self.used = 0
        self.most = limits()[0]

    def add(self, rec: dict[str, Any], conflict: bool = False, text: str | None = None, mode: str = "whole") -> bool:
        rid = rec["record_id"]
        if rid in self.whole:
            return False
        original = rec["original_content"]
        if text is None:
            if rec["origin"] == "model":
                text = original.strip()
                if len(text) > REPLY_MAX_CHARS:
                    text, mode = self.mix.part(original, REPLY_MAX_CHARS), "reply_part"
            else:
                text = sel_v2.current_text(rec, self.newer).strip()
                if not text:                                                # every sentence was clearly corrected
                    return False
                if estimate(text) > BIG_TOKENS:
                    text, mode = self.mix.part(text, BIG_MAX_CHARS), "part"
                elif " ".join(text.split()) in self.texts:                  # word for word what the AI already has
                    return False
        if mode != "whole" and _mark(rid, text) in self.parts:
            return False
        item = dict(rec, delivered_content=text, delivery_mode=mode, transform_id=None, v6_conflict=conflict,
                    original_tokens_est=estimate(original), delivered_tokens_est=estimate(text),
                    retrieval_score=round(self.mix.score.get(rid, 0.0), 3), matched_tokens=sorted(set(self.mix.query) & set(_words(original))))
        cost = estimate(_line(item)) + 1
        if self.used + cost > self.most:
            return False
        self.items.append(item)
        self.used += cost
        if mode == "whole":
            self.whole.add(rid)
            self.texts.add(" ".join(text.split()))
        else:
            self.parts.add(_mark(rid, text))
        return True

    def fill(self, standing: list, must: set[str]) -> None:
        for rec, sents in standing:
            self.add(rec, text=" ".join(sents), mode="standing_rule")
        for rec in self.mix.hits:
            if rec["record_id"] in must:
                self.add(rec, conflict=True)
        for rec in self.mix.hits:
            if self.used > self.most * 0.97:
                break
            if self.add(rec):
                for other in self.mix.around(rec):
                    self.add(other)


# ----------------------------------------------------------------------------------------------------------
# The gate's selection
# ----------------------------------------------------------------------------------------------------------

def is_coding(records: list[dict[str, Any]], all_records: list[dict[str, Any]], task_id: str, prompt: str, exclude_exchange_id: str) -> bool:
    return (v4.is_coding_turn(prompt) or any(r["task_id"] == task_id + FILES_TASK_SUFFIX for r in all_records)
            or any(r.get("source") == v5.TOOL_SOURCE for r in records) or bool(v5.requests_followed(records, prompt, exclude_exchange_id)))


def select_and_build_context(store: Any, user_prompt: str, task_id: str, exclude_exchange_id: str, **kw: Any) -> dict[str, Any]:
    t0 = time.perf_counter()
    everything = store.get_all_records()
    task_records = sorted((r for r in everything if r["task_id"] == task_id), key=lambda r: r["created_at_utc"])
    if kw.get("cross_task") or is_coding(task_records, everything, task_id, user_prompt, exclude_exchange_id):
        res = v5.select_and_build_context(store=store, user_prompt=user_prompt, task_id=task_id, exclude_exchange_id=exclude_exchange_id, **kw)
        res.setdefault("gate_meta", {})["v6"] = {"version": V6_VERSION, "chat": False}
        return res

    by_exchange: dict[str, dict[str, Any]] = {}
    for r in task_records:
        e = by_exchange.setdefault(r["exchange_id"], {})
        if r["origin"] == "user" and r.get("info_type") != "tool_output":
            e.setdefault("user", r)
        elif r["origin"] == "model":
            e.setdefault("reply", r)
    usable = still_usable(task_records)
    pool = [r for r in usable if r["exchange_id"] != exclude_exchange_id and r["original_content"].strip()]
    newer = _clear_corrections(usable)
    mix = Mix(pool, user_prompt)
    must = set(kw.get("must_include_ids") or [])
    standing = sel_v1._standing_rules([dict(r, original_content=sel_v2.current_text(r, newer)) if r["origin"] == "user" else r for r in pool], exclude_exchange_id)
    originals = {r["record_id"]: r for r in pool}
    standing = [(originals[r["record_id"]], s) for r, s in standing]

    window = _load_window(store, task_id, by_exchange, exclude_exchange_id)
    turns, window_id, cleared = window["turns"], window["window_id"] or uuid.uuid4().hex, False
    whole, parts, size = _in_window(turns, by_exchange)
    picker = Picker(mix, newer, whole, parts)
    picker.fill(standing, must)
    _, normal, limit = limits()
    over = size > normal or size + picker.used + estimate(user_prompt) > limit
    last = _last_exchanges(by_exchange, exclude_exchange_id) if over or not turns else []
    if (turns and over) or (not turns and last):                            # full, or a project that has no window yet
        cleared, window_id, turns = bool(turns), uuid.uuid4().hex, last
        whole, parts, size = _in_window(turns, by_exchange)
        picker = Picker(mix, newer, whole, parts)
        picker.fill(standing, must)

    items = sorted(picker.items, key=lambda i: i["created_at_utc"])          # read in the order they were said
    text = user_prompt
    if items:
        text = "\n".join([MEMORY_HEADER] + [_line(i) for i in items] + ["", MESSAGE_HEADER, user_prompt])
    messages = [{"role": "system", "content": SYSTEM_TEXT}] if items or turns else []
    for t in turns:
        messages += [{"role": "user", "content": t["sent_text"]}, {"role": "assistant", "content": by_exchange[t["exchange_id"]]["reply"]["original_content"]}]
    messages.append({"role": "user", "content": text})
    sent = {"whole": [i["record_id"] for i in items if i["delivery_mode"] == "whole"],
            "parts": [_mark(i["record_id"], i["delivered_content"]) for i in items if i["delivery_mode"] != "whole"]}
    _save_window(store, task_id, window_id, turns + [{"exchange_id": exclude_exchange_id, "sent_text": text, "sent_json": json.dumps(sent)}])
    store.mark_records_accessed([i["record_id"] for i in items])

    have = whole | {i["record_id"] for i in items}
    not_sent = sum(r["record_id"] not in have for r in pool)
    old = store.get_records_by_ids(kw.get("superseded_this_turn_ids") or []) if kw.get("superseded_this_turn_ids") else []
    in_window = sum(estimate(m["content"]) for m in messages)
    raw = sum(estimate(r["original_content"]) for r in pool)
    meta = {
        "gate_elapsed_ms": round((time.perf_counter() - t0) * 1000, 2), "task_scope": task_id, "token_budget": picker.most,
        "candidates_scanned": len(pool), "selected_count": len(items), "selected_record_ids": [i["record_id"] for i in items],
        "superseded_historical_count": 0, "superseded_historical_ids": [], "superseded_historical_skipped": len(old),
        "verbatim_count": len(sent["whole"]), "transformed_count": len(sent["parts"]), "filtered_counts": {"not_sent": not_sent},
        "stale_echo_details": [], "query_tokens": sorted(mix.query), "raw_candidate_tokens_est": raw,
        "raw_selected_tokens_est": sum(i["original_tokens_est"] for i in items), "delivered_context_tokens_est": picker.used,
        "context_reduction_pct": round((1 - min(1.0, in_window / raw)) * 100, 1) if raw else 0.0, "cache_hits": 0, "cache_misses": 0,
        "v6": {"version": V6_VERSION, "chat": True, "added_tokens": picker.used, "window_tokens": in_window, "window_turns": len(turns), "cleared": cleared},
    }
    # excluded_records stays empty: messages go in and out of the window all the time, and the lifecycle log writes one entry for
    # each change, about 87 per message. What was sent is in the log; how many weren't is in filtered_counts.
    return {"reasoning_messages": messages, "selected_items": items, "historical_superseded_items": [], "excluded_records": [], "gate_meta": meta}
