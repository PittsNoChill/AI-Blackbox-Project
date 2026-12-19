"""
What goes out with a message: the gate's selection, for chat and for coding. Fixed rules, no model. select_and_build_context() at the end
is what gate.py calls.

Finding. A message is found by the words it shares with the new one. Repeated words add up and rare words count more. There are no points for
kind or age; age only breaks ties. A hit lends part of its strength to the user's messages around it, less for each one further away.
Nothing is left out because it isn't recognized.

Sending. The last exchange always goes along, and more of them while they are short. From the rest, what is strong enough: at least FLOOR of
the strongest, at most ADD_TOKENS in chat and CODING_ADD_TOKENS in coding. These are limits, not targets. A sentence goes out once, and the
newest copy stays. A long message is cut to the sentences that match.

Corrections. A sentence that was clearly corrected later is left out. When a message talks about something that was corrected, the correction
comes along.

House rules. A short message that lays down house rules is sent with every message, whatever words the new one uses.

Code. A question is a question, also in a project that has code. A short follow-up ("Fix it") is searched together with the request it
follows, and that request goes along in full. The code itself is the job of code_context.py: here, pasted code and the code in replies are left
out. What a build or a test printed never enters the memory. Names such as ItemStack are searched as their words too.

The facts a project started with (baseline.py) are added after all this, in a place of their own.
"""
from __future__ import annotations

import bisect
import math
import re
import time
from collections import Counter
from datetime import datetime
from functools import lru_cache
from typing import Any

import baseline
import code_languages as languages
import config
import filing


# ----------------------------------------------------------------------------------------------------------
# Size
# ----------------------------------------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Fast local token approximation (~4 chars per token) for budget allocation."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


# ----------------------------------------------------------------------------------------------------------
# A message without the sentences a newer correction replaced
# ----------------------------------------------------------------------------------------------------------


def _replaced(fact: Any, rec: dict[str, Any], newer: list[tuple[str, str, list]]) -> bool:
    if not fact.attrs:
        return False
    return all(
        any(c_at > rec["created_at_utc"] and cid != rec["record_id"] and filing.replaces(n, a)
            for c_at, cid, c_attrs in newer for n in c_attrs)
        for a in fact.attrs
    )


def current_text(rec: dict[str, Any], newer: list[tuple[str, str, list]]) -> str:
    """The message as it was written, without the sentences a newer correction replaced; '' when nothing is left.
    A list item counts as a sentence of its own. Code blocks are left as they are."""
    text = rec["original_content"]
    if not any(c_at > rec["created_at_utc"] and cid != rec["record_id"] for c_at, cid, _ in newer):
        return text
    facts = {f.text: f.attrs for f in filing.message_facts(text)}
    around = [s for s in filing.split_sentences(text) for _ in s.split()]        # for each word, the message sentence it is in
    named = {s: frozenset().union(*(a.subjects for a in facts.get(s, ()))) or filing.sentence_subjects(s) for s in set(around)}
    parts, word, in_code, changed = filing.list_parts(text), 0, False, False
    for i, part in enumerate(parts):
        fences = part.count("```")
        skip, in_code = in_code or fences > 0, in_code ^ (fences % 2 == 1)
        spans = [m.span() for m in re.finditer(r"\S+", part)]
        keep, at, k = "", 0, 0
        for s in filing.split_sentences(part):
            whole, n = around[word + k], len(s.split())
            start, end = spans[k][0], spans[k + n - 1][1]
            k += n
            if skip or s.endswith("?"):
                continue
            attrs = facts.get(whole, ()) if s == whole else filing._sentence_attrs(s, filing.sentence_subjects(s) or named[whole])
            if _replaced(filing.FactSentence(s, tuple(attrs), False, False), rec, newer):
                keep, at, changed = keep + part[at:start], end, True
        word += len(spans)
        if at:
            left = keep.rstrip() + part[at:] if keep.strip() else part[at:].lstrip()
            empty = re.fullmatch(r"\s*(?:[-*+•]|\d+[.)])?\s*", left)
            parts[i] = "" if empty else left
            if empty and i:
                parts[i - 1] = ""                        # the line break in front of it
    return "".join(parts).strip() if changed else text


# ----------------------------------------------------------------------------------------------------------
# Clear corrections, and what is still usable
# ----------------------------------------------------------------------------------------------------------

RETIRED_BY_CORRECTION = ("superseded_by_correction", "cascaded_stale_model_reply")
CODE_BLOCK_RE = re.compile(r"```.*?(?:```|\Z)", re.S)
CLEAR_CUE_RE = re.compile(
    r"\bcorrection\b|\bscratch that\b|\bmake that\b|\b(?:has |have |is |was )?changed to\b|\brevised to\b|\bupdate:|(?:^|[.!?]\s+)actually,", re.I)


@lru_cache(maxsize=8192)
def clear_correction_attrs(text: str) -> tuple[Any, ...]:
    """What the message clearly corrects. Words such as "instead of" or "override" alone are not clear, and code isn't read."""
    plain = CODE_BLOCK_RE.sub("\n\n", text or "")
    return tuple(a for f in filing.message_facts(plain) if f.attrs and (CLEAR_CUE_RE.search(f.text) or filing.SWITCH_RE.search(f.text)) for a in f.attrs)


def still_usable(task_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The records chat may use. Filing also retires some for a correction that isn't clear, for
    example a word in pasted code. Those come back here; the memory itself isn't changed. A message that was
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
# Finding and weighing: the words
# ----------------------------------------------------------------------------------------------------------

PAUSE_MINUTES = 30
AROUND_EACH_WAY = 5
REPLY_MAX_CHARS = 400
BIG_TOKENS = 1000
BIG_MAX_CHARS = 2000
BM25_K1, BM25_B = 1.2, 0.75
WORD_RE = re.compile(r"[a-z0-9']+")
PIECE_RE = re.compile(r"(?<=[.!?])\s+|\n+")
STOP = frozenset("""a about am an and any are as at be been being but by can could did do does for from get had has have how i id if ill im
in into is it its ive just know like many me more more much my need no not of off on or our out over please really so some tell than
that thats the their them then there these they think this to too up us very want was we were what when where which who why will
with would you your""".split())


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


class WordMatch:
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


# ----------------------------------------------------------------------------------------------------------
# Finding and weighing: the messages around a hit
# ----------------------------------------------------------------------------------------------------------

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


class Mix(WordMatch):
    """The words, plus the strength a message gets from the hits around it."""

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


# ----------------------------------------------------------------------------------------------------------
# Picking
# ----------------------------------------------------------------------------------------------------------


def _complete(e: dict[str, Any] | None) -> bool:
    return bool(e and e.get("user") and e.get("reply"))


def _line(item: dict[str, Any]) -> str:
    at = item["created_at_utc"][:16].replace("T", " ")
    who = "AI, unverified" if item["origin"] == "model" else "User"
    notes = "".join((", part" if item["delivery_mode"] in ("part", "reply_part") else "", ", standing rule" if item["delivery_mode"] == "standing_rule" else "",
                     ", may conflict with the new message" if item.get("v6_conflict") else ""))
    return f"[{who}, {at}{notes}] {item['delivered_content']}"


def _pieces(text: str) -> list[str]:
    return [p.strip() for p in PIECE_RE.split(text) if p.strip()]


def _lower(sentence: str) -> str:
    return " ".join(sentence.lower().split())


def _sentences(text: str) -> set[str]:
    return {_lower(p) for p in _pieces(text) if len(p) >= REPEAT_MIN_CHARS}


def _without(text: str, said: set[str]) -> str:
    """The text without the sentences that are said elsewhere in the request. Text with a code block is left as it is."""
    if "```" in text:
        return text
    pieces = _pieces(text)
    keep = [k for k, p in enumerate(pieces) if len(p) < REPEAT_MIN_CHARS or _lower(p) not in said]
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
        words = set(_words(rec["original_content"]))
        return [self.by_id[cid] for at, cid, attrs in self.newer if at > rec["created_at_utc"] and cid in self.by_id and any(a.core and a.core <= words for a in attrs)]

    def add(self, rec: dict[str, Any], conflict: bool = False, text: str | None = None, mode: str = "whole") -> bool:
        rid, original = rec["record_id"], rec["original_content"]
        if rid in self.have:
            return False
        if text is None:
            if rec["origin"] == "model":
                text = original.strip()
                if len(text) > REPLY_MAX_CHARS:
                    text, mode = self.mix.part(original, REPLY_MAX_CHARS), "reply_part"
            else:
                text = current_text(rec, self.newer).strip()
                if estimate_tokens(text) > BIG_TOKENS:
                    text, mode = self.mix.part(_without(text, self.said), BIG_MAX_CHARS), "part"
        new = _without(text, self.said)
        if not new:                                                         # corrected, or said elsewhere
            return False
        item = dict(rec, delivered_content=text, delivery_mode=mode, transform_id=None, v6_conflict=conflict, original_tokens_est=estimate_tokens(original),
                    retrieval_score=round(self.mix.strength.get(rid, 0.0), 3), matched_tokens=sorted(set(self.mix.query) & set(_words(original))))
        cost = estimate_tokens(_line(dict(item, delivered_content=new))) + 1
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
            out.append(dict(item, delivered_content=text, delivery_mode=mode, delivered_tokens_est=estimate_tokens(text)))
        return out[::-1]                                                    # read in the order they were said


def _last_exchanges(by_exchange: dict[str, dict[str, Any]], exclude_exchange_id: str) -> list[dict[str, Any]]:
    """The last exchange as it was said, and the ones before it while they are short."""
    done = sorted((e["user"]["created_at_utc"], ex) for ex, e in by_exchange.items() if ex != exclude_exchange_id and _complete(e))
    kept: list[dict[str, Any]] = []
    size = 0
    for _, ex in reversed(done):
        pair = [by_exchange[ex]["user"], by_exchange[ex]["reply"]]
        size += sum(estimate_tokens(r["original_content"]) for r in pair)
        if size > (KEEP_SHORT if kept else limits()[1]):
            break
        kept = pair + kept
    return kept


# ----------------------------------------------------------------------------------------------------------
# A short follow-up and the request it follows
# ----------------------------------------------------------------------------------------------------------

FOLLOWUP_MAX_WORDS = 40
REQUEST_MAX_TOKENS = 3000
RECENT_SHORT_MAX = 3
FILES_IN_REPLY_RE = re.compile(r"^#{2,4}[ \t]*(?:FILE|EDIT):[ \t]*`?([^`\s]+\." + languages.EXT_RE + r")`?[ \t]*\n+(```.*?\n[ \t]*```)", re.S | re.M)


def _exchanges_with_files(records: list[dict[str, Any]], exclude_exchange_id: str | None) -> list[dict[str, Any]]:
    """The user messages that got files back, newest first."""
    replies = {r["exchange_id"] for r in records
               if r.get("origin") == "model" and FILES_IN_REPLY_RE.search(r["original_content"])}
    users = [r for r in records if r.get("origin") == "user" and r["exchange_id"] in replies
             and r["exchange_id"] != exclude_exchange_id]
    return sorted(users, key=lambda r: r["created_at_utc"], reverse=True)


def is_short(text: str) -> bool:
    return len(filing.code_words(text)) < FOLLOWUP_MAX_WORDS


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
    text = current_text(rec, newer)
    retired = int(rec.get("is_superseded", 0)) == 1 or rec.get("lifecycle_state", "active") != "active"
    return "" if retired and text == rec["original_content"] else text


# ----------------------------------------------------------------------------------------------------------
# The selection
# ----------------------------------------------------------------------------------------------------------

FILES_TASK_SUFFIX = "::files"        # the same as code_context.files_task_id
SELECTION_VERSION = "stage7.v8_one.v2"      # the name stays, so older records of the memory can be compared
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
    sents = filing.sentences(prompt)
    return bool(sents) and sents[-1].endswith("?") and not ASKS_FOR_WORK_RE.search(sents[-1]) and not filing.is_coding_turn(prompt)


def code_query(text: str) -> str:
    """What a coding message is searched with."""
    words = []
    for w in re.findall(r"[A-Za-z0-9_.']+", text):
        parts = [p for p in NAME_PARTS_RE.split(w) if p]
        words += parts + (["".join(parts)] if len(parts) > 1 else [])
    return " ".join(w for w in words if w.lower() not in filing.CODE_STOP)


def standing_rules(records: list[dict[str, Any]], newer: list) -> list[tuple[dict[str, Any], str]]:
    """The user's standing rules, oldest first; the newest ones when they don't all fit."""
    found = []
    for rec in records:
        if rec["origin"] != "user":
            continue
        text = CODE_BLOCK_RE.sub("\n\n", current_text(rec, newer)).strip()
        if HOUSE_RE.search(text) and estimate_tokens(text) <= HOUSE_MAX_TOKENS:
            found.append((True, rec, text))
        else:
            sents = filing.standing_rule_sentences(text)
            if sents:
                found.append((False, rec, " ".join(sents)))
    kept, used = [], 0
    for house, rec, text in sorted(found, key=lambda f: (f[0], f[1]["created_at_utc"]), reverse=True):      # house rules first, then the newest
        cost = estimate_tokens(text)
        if len(kept) < STANDING_MAX_RULES and used + cost <= STANDING_MAX_TOKENS:
            kept.append((rec, text))
            used += cost
    return sorted(kept, key=lambda k: k[0]["created_at_utc"])


def _without_code(rec: dict[str, Any], coding: bool = False) -> dict[str, Any]:
    if "```" not in rec["original_content"] or not (rec["origin"] == "model" or (coding and rec.get("info_type") == filing.REFERENCE_TYPE)):
        return rec
    return dict(rec, original_content=CODE_BLOCK_RE.sub(CODE_LEFT_OUT, rec["original_content"]))


def _plain(text: str) -> str:
    return " ".join(text.split())


def select_and_build_context(store: Any, user_prompt: str, task_id: str, exclude_exchange_id: str, **kw: Any) -> dict[str, Any]:
    t0 = time.perf_counter()
    everything = store.get_all_records()
    task_records = sorted((r for r in everything if r["task_id"] == task_id), key=lambda r: r["created_at_utc"])
    has_code = any(r["task_id"] == task_id + FILES_TASK_SUFFIX for r in everything)
    followed = [] if is_question(user_prompt) else requests_followed(task_records, user_prompt, exclude_exchange_id)
    coding = bool(followed) or filing.is_coding_turn(user_prompt)

    by_exchange: dict[str, dict[str, Any]] = {}
    for r in task_records:
        e = by_exchange.setdefault(r["exchange_id"], {})
        if r["origin"] == "user" and r.get("info_type") != "tool_output":
            e.setdefault("user", r)
        elif r["origin"] == "model":
            e.setdefault("reply", _without_code(r) if coding or has_code else r)
    general = [r for r in task_records if baseline.is_baseline(r)]
    usable = [r for r in still_usable(task_records) if r.get("info_type") != "tool_output" and not baseline.is_baseline(r)]
    pool = [r for r in usable if r["exchange_id"] != exclude_exchange_id and r["original_content"].strip()]
    newer = _clear_corrections(usable)
    standing = standing_rules(pool, newer)
    if coding or has_code:
        pool = [_without_code(r, coding) for r in pool]
        pool = [r for r in pool if _plain(r["original_content"].replace(CODE_LEFT_OUT, ""))]
        # The same text twice (a request sent again, code and all) goes out once: what is in the prompt already, or else the newest copy.
        newest = {_plain(r["original_content"]): r["record_id"] for r in pool}
        pool = [r for r in pool if newest[_plain(r["original_content"])] == r["record_id"] and _plain(r["original_content"]) != _plain(user_prompt)]
    query = code_query("\n\n".join([user_prompt] + [r["original_content"] for r in followed])) if coding else user_prompt
    mix = Mix(pool, query)
    # A whole new request stands on its own; what was said just before it can still be picked.
    kept = [] if coding and not is_short(user_prompt) else _last_exchanges(by_exchange, exclude_exchange_id)
    picker = Picker(mix, newer, kept, user_prompt)
    if coding or has_code:
        picker.most = min(picker.most, CODING_ADD_TOKENS)
    for rec in followed:
        text = _still_holds(rec, newer)
        size = estimate_tokens(text)
        if text and size <= REQUEST_MAX_TOKENS:
            picker.most += size + 30                                        # it doesn't take the room of the rules
            picker.add(rec, text=text)
    items = picker.fill([(r, [text]) for r, text in standing], set(kw.get("must_include_ids") or []))

    messages = []
    if items or kept:
        memory = "\n".join(["", "", "=== FROM MEMORY ==="] + [_line(i) for i in items]) if items else ""
        messages.append({"role": "system", "content": SYSTEM_TEXT + memory})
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
    request, raw = sum(estimate_tokens(m["content"]) for m in messages), sum(estimate_tokens(r["original_content"]) for r in pool)
    added = sum(estimate_tokens(_line(i)) + 1 for i in items)
    meta = {
        "gate_elapsed_ms": round((time.perf_counter() - t0) * 1000, 2), "task_scope": task_id, "token_budget": picker.most,
        "candidates_scanned": len(pool), "selected_count": len(items), "selected_record_ids": [i["record_id"] for i in items],
        "superseded_historical_count": 0, "superseded_historical_ids": [], "superseded_historical_skipped": len(old),
        "verbatim_count": len(whole), "transformed_count": len(items) - len(whole), "filtered_counts": {"not_sent": len(pool) - len(items) - len(kept)},
        "stale_echo_details": [], "query_tokens": sorted(mix.query), "raw_candidate_tokens_est": raw,
        "raw_selected_tokens_est": sum(i["original_tokens_est"] for i in items), "delivered_context_tokens_est": added,
        "context_reduction_pct": round((1 - min(1.0, request / raw)) * 100, 1) if raw else 0.0, "cache_hits": 0, "cache_misses": 0,
        "v8": {"version": SELECTION_VERSION, "coding": coding, "follow_up": len(followed), "added_tokens": added, "request_tokens": request, "kept_exchanges": len(kept) // 2,
               **({"facts": [r["record_id"] for r in facts]} if general else {})},
    }
    return {"reasoning_messages": messages, "selected_items": items, "historical_superseded_items": [], "excluded_records": [], "gate_meta": meta}
