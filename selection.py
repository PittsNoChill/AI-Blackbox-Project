"""
What goes out with a message (gate v9, SELECTION_VERSION below). Fixed rules, no model. select_and_build_context() at the end is what
gate.py calls.

1. The message comes first. It goes out whole, last in the request.
2. Every stored entry is weighed against the message: shared words add up, rare words count more, an AI reply counts half. The strongest goes
   first, the newer one on a tie. What has less than FLOOR of the best match stays out.
    - Everyday words (ORDINARY_WORDS) say nothing about a subject. From BIG_MEMORY talks on they bring nothing in.
    - A long message of the user goes out as its matching sentences.
    - Of the AI's replies only the best match goes out, and it goes whole. Cutting a reply to the sentences that repeat the question cut
      out the answer, and of 1,763 cut replies 48 were needed (470 public questions).
3. Around an entry that is being sent, the user's messages next to it in the same talk go along, when they are on the subject too.
4. Hidden search words find an entry and are never sent: the words of the AI's reply to a message, at half weight ("Spotify" is found by
   "music service", because the reply said so), and words that several entries of the same talk use close together.
5. ADD_TOKENS is a limit, not a goal. Free room is no reason to send more.
6. When everything that shares a word with the message is short together (ALL_FITS), nothing is left out.
7. Root words: old, older and oldest count as one word, Dr. as doctor, and "10 days ago" finds what was said on that day.
8. Words that often stand in the same sentence belong together ("hike" and "trail"). The list, word_links.txt, was counted once over the
   public conversations of LongMemEval. A linked word counts half at most, it finds an entry and is never sent. 6 is for every project, 7 and
   8 are for chat only: in a project with code the links only bring in text nobody needs.

Around that: the last exchange always goes along, and more of them while they are short. A sentence goes out once, the newest copy stays. A
sentence that was clearly corrected later is left out, and the correction comes along. A short follow-up ("Fix it") is searched together
with the request it follows. Code is the job of code_context.py: pasted code and the code in replies are left out here, and what a build or
a test printed never enters the memory. The user's own rules (gate_rules.py) go out only when the user presses the button; the gate does
not look for rules itself. The entries are kept in RAM by hold.py. The facts a project started with (baseline.py) have their own place.
"""
from __future__ import annotations

import bisect
import math
import pathlib
import re
import sys
import threading
import time
from collections import Counter
from datetime import datetime
from functools import lru_cache
from typing import Any

import baseline
import code_languages as languages
import config
import filing
import gate_rules
import hold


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
# Words
# ----------------------------------------------------------------------------------------------------------

WORD_RE = re.compile(r"[a-z0-9']+")
PIECE_RE = re.compile(r"(?<=[.!?])\s+|\n+")
STOP = frozenset("""a about am an and any are as at be been being but by can could did do does for from get had has have how i id if ill im
in into is it its ive just know like many me more more much my need no not of off on or our out over please really so some tell than
that thats the their them then there these they think this to too up us very want was we were what when where which who why will
with would you your""".split())
VOWELS = frozenset("aeiouy")


def _stem(w: str) -> str:
    """One form for the forms of a word ("serviced", "services", "service"), by plain endings. No word list."""
    if len(w) <= 3:
        return w
    if w.endswith("ies") and len(w) > 4:
        w = w[:-3] + "y"
    elif w.endswith(("sses", "xes", "zes", "ches", "shes")):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    for end in ("ing", "ed"):
        if w.endswith(end) and len(w) - len(end) >= 3 and VOWELS & set(w[:-len(end)]):
            w = w[:-len(end)]
            if len(w) > 3 and w[-1] == w[-2] and w[-1] not in VOWELS and w[-1] not in "ls":
                w = w[:-1]                                                          # planned: plan
            break
    if len(w) > 3 and w.endswith("e"):
        w = w[:-1]                                                                  # service, serviced, servicing: servic
    return w


AGO_RE = re.compile(r"\b(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten)\s+(day|week|month)s?\s+ago\b", re.I)
NUMBERS = {w: i for i, w in enumerate("one two three four five six seven eight nine ten".split(), 1)} | {"a": 1, "an": 1}
LINK_WORTH = 0.5            # what a linked word counts at most, against the word itself
SAME: dict[str, str] = {}   # for the message being weighed: other forms of its words in the memory -> the form the message uses


def _read_links() -> dict[str, str]:
    """word_links.txt: a word, a tab, then its linked words with their strength in thousandths. Kept as text, it takes little RAM that way."""
    try:
        lines = pathlib.Path(__file__).with_name("word_links.txt").read_text(encoding="utf8").splitlines()
    except OSError:
        return {}                                                                   # the gate works without the list, it only finds less
    return dict(x.split("\t", 1) for x in lines if "\t" in x)


LINKS = _read_links()


def links_of(word: str) -> list[tuple[str, float]]:
    x = LINKS.get(word, "").split()
    return [(v, int(n) / 1000) for v, n in zip(x[::2], x[1::2])]


@lru_cache(maxsize=200000)
def root(w: str) -> str:
    """older, oldest, old: old. 10th: 10."""
    m = re.fullmatch(r"(\d+)(?:st|nd|rd|th)", w)
    if m:
        return m.group(1)
    if len(w) == 3 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]                                                                  # EPs, EP
    for end in ("est", "er"):
        if w.endswith(end) and len(w) - len(end) >= 3 and VOWELS & set(w[:-len(end)]):
            w = w[:-len(end)]
            break
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in VOWELS:
        w = w[:-1]
    if len(w) > 3 and w.endswith("e"):
        w = w[:-1]
    return w[:-1] + "i" if len(w) > 3 and w.endswith("y") else w


def _split(text: str) -> list[str]:
    """The counted words of a text, one form per word. Each word is kept once in RAM, however many entries use it."""
    out = []
    for w in WORD_RE.findall(text.lower()):
        w = w.replace("'", "")
        if len(w) > 1 and w not in STOP:
            out.append(sys.intern(_stem(w)))
    return out


@lru_cache(maxsize=8192)
def _words_of(text: str) -> tuple[str, ...]:
    """For short texts that come again: the message, a sentence of an entry."""
    return tuple(_split(text))


def words_of(text: str) -> tuple[str, ...]:
    w = _words_of(text)
    return tuple(SAME.get(x, x) for x in w) if SAME else w


def counts_of(text: str) -> tuple[dict[str, int], int]:
    c, n = _counts_of(text)
    if SAME and not SAME.keys().isdisjoint(c):
        out: dict[str, int] = {}
        for w, k in c.items():
            w = SAME.get(w, w)
            out[w] = out.get(w, 0) + k
        return out, n
    return c, n


@lru_cache(maxsize=65536)
def _counts_of(text: str) -> tuple[dict[str, int], int]:
    """The search table of an entry: how often it uses each word. This is most of what an entry takes in RAM while its project is weighed."""
    w = _split(text)
    return dict(Counter(w)), len(w)


hold.CLEARS[:] = [_words_of.cache_clear, _counts_of.cache_clear, root.cache_clear]      # dropped when the hold lets go


# Words that say nothing about a subject: everyday words, and words of time, amount and asking.
# They can't bring an entry in and add no strength. STOP (a, the, is ...) is left out before this list is even looked at.
ORDINARY_WORDS = """able actually again all almost already also although always another any anybody anymore anyone anything
anyway around ask asked away back bad because before behind below best better between bit both bunch came cannot cant come comes complete completely
correct could couldnt day did didnt different does doesnt doing done dont down each either else enough even ever every everyone everything exactly
explain far few fine first found gave gets getting give gives given go goes going gone good got great happen happened happening happens hasnt havent
having he her here him his idea inside instead isnt keep keeps kind knows last least let lets little long look looks lot made make makes making maybe
mean means might mine most much must myself never new next nice nothing now okay once one ones only other others own pretty probably put puts quite
rather really right said same saw say says second see seem seems several she should shouldnt simple simply since small someone something sometimes
still stuff such suddenly supposed sure take takes telling than thats thing things think though thought three through tiny tried tries try trying
two under understand until upon us use used uses using usually wasnt way well went werent whats whatever whose without wont worse worst wouldnt yes
yet youre
ago today yesterday tomorrow tonight morning afternoon evening night week weekly weekend month monthly year yearly daily hour minute moment recently
lately currently previously earlier later soon past previous current latest recent after during while time times
total number amount count many couple dozen half double lots more less four five six seven eight nine ten
recommend recommended recommendation suggest suggested suggestion advice advise tip option mention mentioned remember remind reminded recall told tell
talk talked discuss discussed conversation chat looking wondering thinking planning hoping wanted want need needed like liked love loved feel felt
help thank thanks please hello hi hey ok""".split()
ORDINARY = frozenset(_stem(w) for w in ORDINARY_WORDS)


def subject_words(text: str) -> list[str]:
    """The words of a text that can say what it is about."""
    return [w for w in words_of(text) if w not in ORDINARY]


# ----------------------------------------------------------------------------------------------------------
# Weighing
# ----------------------------------------------------------------------------------------------------------

BM25_K1, BM25_B = 1.2, 0.75   # the usual values: how fast repeating a word stops counting, and how much length counts against an entry
FLOOR = 0.25                # step 2: at least this much of the best match
ALL_FITS = 1500             # when the user's messages that match are no bigger than this together, none is left out
REF_ALL = 0.8               # the best match is at least this much of the best one with every word counted, so leaving the everyday words out doesn't lower the bar
HALF = 0.5                  # what an AI reply counts, what its words count for the message it answers, and what a hidden word of the talk counts
BIG_MEMORY = 8              # the everyday words, and the strong finds below, only from this many talks on; a small memory has hardly any filler
PAUSE_MINUTES = 30          # a pause this long starts a new talk
TOPIC_MIN, REACH = 2, 12    # a word that this many entries of a talk use close together is a hidden word of the entries this near
STRONG = 0.7                # a strong find: a message of the user with this much of the best match. Around weaker ones there is nothing to support
REPLY_ALONE = 0.5           # a reply with this much of the best match goes out without a strong find in its talk
THIRD_EACH_WAY = 2          # step 3: the user's messages before and after a sent entry ...
THIRD_LEAST = 0.25          # ... that reach this much of step 2's bar themselves
THIRD_SHARE, THIRD_MIN = 0.3, 250   # ... up to this share of what step 2 took, or this many tokens
ORDINARY_IN_PART = 0.3      # inside an entry that is sent, an everyday word still helps to choose the sentences


def rarity(tables: list[tuple[dict[str, int], int]], query: Counter) -> tuple[dict[str, int], dict[str, float], float]:
    """How many entries use each word of the message, how much the word counts for that, and the average length of an entry."""
    n = len(tables)
    df = {w: sum(1 for c, _ in tables if w in c) for w in query}
    return df, {w: math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5)) for w in query}, sum(size for _, size in tables) / max(1, n) or 1.0


def worth(w: str, table: tuple[dict[str, int], int], query: Counter, rare: dict[str, float], average: float) -> float:
    f, size = table[0][w], table[1]
    return query[w] * rare[w] * f * (BM25_K1 + 1) / (f + BM25_K1 * (1 - BM25_B + BM25_B * size / average))


class Weighing:
    """Every entry the gate holds for this project, weighed against the new message."""

    def __init__(self, records: list[dict[str, Any]], prompt: str, chat: bool = True, now: str = "") -> None:
        SAME.clear()
        if chat:
            self._same_words(records, prompt)
        self.records, self.query = records, Counter(words_of(prompt))
        self._talks()
        tables = [counts_of(r["original_content"]) for r in records]
        df, rare, average = rarity(tables, self.query)
        known = sorted(w for w in self.query if df[w])
        self.subject = [w for w in known if w not in ORDINARY] or known             # a message of everyday words only is searched with them
        big = bool(self.talk) and max(self.talk) + 1 >= BIG_MEMORY
        counted = set(self.subject if big else known)
        value = lambda w, i: worth(w, tables[i], self.query, rare, average)         # noqa: E731
        half = lambda r, s: s * (HALF if r["origin"] == "model" else 1.0)           # noqa: E731

        own: dict[int, float] = {}                                                  # by place: what the entry's own words count
        best_all = 0.0                                                              # the best match with every word of the message counted
        for i, (c, _) in enumerate(tables):
            values = {w: value(w, i) for w in known if w in c}
            best_all = max(best_all, half(records[i], sum(values.values())))
            s = sum(x for w, x in values.items() if w in counted)
            if s > 0:
                own[i] = s
        # The reply's words help to find the message it answers. It is the message that goes out, not the reply.
        for i in range(1, len(records)):
            r, u = records[i], records[i - 1]
            if r["origin"] == "model" and u["origin"] != "model" and r["exchange_id"] == u["exchange_id"]:
                s = sum(value(w, i) for w in known if w in counted and w in tables[i][0] and w not in tables[i - 1][0])
                if s > 0:
                    own[i - 1] = own.get(i - 1, 0.0) + HALF * s
        if chat:
            self._linked(own, tables, rare)
            if now:
                self._that_day(own, prompt, now)
        near = self._hidden(tables, {w: self.query[w] * rare[w] for w in self.subject})
        strength = {i: half(records[i], own[i] + min(HALF * near[i], own[i]) if i in own else HALF * near[i]) for i in range(len(records)) if i in own or near[i]}
        self.strength = {records[i]["record_id"]: s for i, s in strength.items()}

        best = max([strength[i] for i in own] + [REF_ALL * best_all], default=0.0)
        self.least = FLOOR * best
        newest_first = sorted(own, reverse=True)
        if sum(min(estimate_tokens(records[i]["original_content"]), USER_WHOLE_TOKENS) + 12 for i in own if records[i]["origin"] == "user") <= ALL_FITS:
            self.least = 0.0                                                        # everything that matches is short: nothing is left out
        self.hits = [records[i] for i in sorted(newest_first, key=lambda i: -strength[i])]      # strongest first, the newer one on a tie
        order = [i for i in newest_first if strength[i] >= self.least]
        self.strong: set[int] | None = None                                         # the talks with a strong find. None: a small memory, all talks do
        if big:
            self.strong = {self.talk[i] for i in order if records[i]["origin"] == "user" and strength[i] >= STRONG * best}
            order = [i for i in order if records[i]["origin"] == "user" or strength[i] >= REPLY_ALONE * best or self.talk[i] in self.strong]
        order.sort(key=lambda i: -strength[i])
        reply = next((i for i in order if records[i]["origin"] == "model"), None)   # the one reply that goes out
        self.order = [records[i] for i in order if records[i]["origin"] == "user" or i == reply]
        self.rare = {w: x * (1.0 if w in self.subject else ORDINARY_IN_PART) for w, x in rare.items()}      # for part()

    @staticmethod
    def _same_words(records: list[dict[str, Any]], prompt: str) -> None:
        """Other forms of the message's words, as this memory uses them."""
        mine = set(_split(prompt))
        roots = {root(w): w for w in sorted(mine) if w not in ORDINARY}
        for c in (_counts_of(r["original_content"])[0] for r in records):
            for v in c:
                if v not in mine and v not in SAME and (w := roots.get(root(v))):
                    SAME[v] = w
        if "doctor" in mine and "dr" not in mine:
            SAME["dr"] = "doctor"

    def _linked(self, own: dict[int, float], tables: list, rare: dict[str, float]) -> None:
        """An entry without a word of the message, but with a linked one, counts for the strongest link."""
        for w in self.query:
            links = [] if w in ORDINARY else links_of(w)
            for i, (c, _) in enumerate(tables) if links else ():
                if w not in c:
                    best = max((x for v, x in links if v in c), default=0.0)
                    if best:
                        own[i] = own.get(i, 0.0) + LINK_WORTH * best * self.query[w] * rare[w]

    def _that_day(self, own: dict[int, float], prompt: str, now: str) -> None:
        """"10 days ago" finds what the user said around that day, first of all what says "today"."""
        ago = AGO_RE.search(prompt)
        if not ago:
            return
        x = ago.group(1).lower()
        days = (int(x) if x.isdigit() else NUMBERS[x]) * {"day": 1, "week": 7, "month": 30}[ago.group(2).lower()]
        day = lambda at: datetime.fromisoformat(at).date()                          # noqa: E731
        that = [i for i, r in enumerate(self.records) if r["origin"] == "user" and abs((day(now) - day(r["created_at_utc"])).days - days) <= 1]
        said = [i for i in that if "today" in _counts_of(self.records[i]["original_content"])[0]]
        for some in (that, said):
            for i in some:
                own[i] = own.get(i, 0.0) + math.log(1 + (len(self.records) - len(some) + 0.5) / (len(some) + 0.5))

    def _talks(self) -> None:
        """Which talk each entry belongs to. A pause starts a new one; a reply belongs to the message it answers."""
        self.users = [r for r in self.records if r["origin"] == "user"]
        self.times = [r["created_at_utc"] for r in self.users]
        self.place = {r["record_id"]: k for k, r in enumerate(self.users)}
        self.user_talk: list[int] = []
        number, last = 0, None
        for at in map(datetime.fromisoformat, self.times):
            if last is not None and (at - last).total_seconds() >= PAUSE_MINUTES * 60:
                number += 1
            last = at
            self.user_talk.append(number)
        self.talk = [self.user_talk[self._answers(r)] if self.users else 0 for r in self.records]

    def _answers(self, rec: dict[str, Any]) -> int:
        """The place of an entry among the user's messages; for a reply, of the message it answers."""
        k = self.place.get(rec["record_id"])
        return max(0, bisect.bisect_right(self.times, rec["created_at_utc"]) - 1) if k is None else k

    def _hidden(self, tables: list, value: dict[str, float]) -> list[float]:
        """What the hidden words of its talk count for each entry: words it doesn't hold itself, but TOPIC_MIN entries near it do."""
        first: dict[int, int] = {}
        last: dict[int, int] = {}
        for i, t in enumerate(self.talk):
            first.setdefault(t, i)
            last[t] = i
        near = [0.0] * len(self.records)
        for w, x in value.items():
            at, done = [i for i, (c, _) in enumerate(tables) if w in c], -1
            has = set(at)
            for a, b in zip(at, at[TOPIC_MIN - 1:]):
                t = self.talk[a]
                if self.talk[b] != t or b - a > 2 * REACH:
                    continue
                end = min(a + REACH, last[t])
                for i in range(max(b - REACH, first[t], done + 1), end + 1):
                    if i not in has and self.talk[i] == t:
                        near[i] += x
                done = max(done, end)
        return near

    def support(self, rec: dict[str, Any]) -> list[dict[str, Any]]:
        """Step 3: the user's messages around a sent entry, in its talk, nearest first. For a reply the message it answers comes first."""
        if not self.users:
            return []
        k = self._answers(rec)
        if self.strong is not None and self.user_talk[k] not in self.strong:
            return []
        near = [k] + [j for d in range(1, THIRD_EACH_WAY + 1) for j in (k - d, k + d) if 0 <= j < len(self.users) and self.user_talk[j] == self.user_talk[k]]
        return [self.users[j] for j in near if self.users[j]["record_id"] != rec["record_id"]
                and self.strength.get(self.users[j]["record_id"], -1.0) >= THIRD_LEAST * self.least]

    def part(self, text: str, max_chars: int) -> str:
        """The sentences that match the new message best, in their own order."""
        pieces = _pieces(text)
        value = [math.fsum(self.rare[w] for w in set(words_of(p)) if w in self.rare) for p in pieces]       # fsum: the order must not matter
        order = sorted(range(len(pieces)), key=lambda k: (-value[k], k))
        if order and value[order[0]] > 0:
            order = [k for k in order if value[k] > 0]                              # only what matches; nothing to fill it up
        keep, used = [], 0
        for k in order:
            cost = len(pieces[k]) + 5
            if keep and used + cost > max_chars:
                continue
            keep.append(k)
            used += cost
        out = _joined(pieces, sorted(keep))
        return out if len(out) <= max_chars else out[: max_chars - 4].rstrip() + " ..."


# ----------------------------------------------------------------------------------------------------------
# Picking
# ----------------------------------------------------------------------------------------------------------

ADD_TOKENS = 3000           # the limit for what is picked from the memory, per message
CODING_ADD_TOKENS = 2300    # ... in a project with code: the code needs the room
KEEP_SHORT = 800            # more than one exchange is kept while together they are no bigger than this
KEEP_LIMIT = 6000           # an exchange bigger than this isn't kept whole; it can still be picked from
REPEAT_MIN_CHARS = 25
USER_WHOLE_TOKENS, USER_PART_CHARS = 150, 400       # a message of the user over this goes out as its matching sentences, up to this many characters
BIG_TOKENS, BIG_PART_CHARS = 1000, 2000             # ... and a very long one gets more room
SYSTEM_TEXT = (
    "You are in a running conversation with the user. Below, under FROM MEMORY, are earlier messages of this project that may help, "
    "oldest first, each with its time. \"User\" is what the user said. \"AI, unverified\" is from an earlier reply: a note, not a "
    "fact. When two things the user said disagree, the later one holds; if it isn't clear which one holds, ask."
)


def limits() -> tuple[int, int]:
    """ADD_TOKENS and KEEP_LIMIT, made smaller when the model's window is small. At the normal window of 60k nothing changes."""
    room = max(1000, int((config.MODEL_WINDOW - config.MODEL_NUM_PREDICT) * 0.8))
    return min(ADD_TOKENS, room // 4), min(KEEP_LIMIT, room // 2)


def _line(item: dict[str, Any]) -> str:
    at = item["created_at_utc"][:16].replace("T", " ")
    who = "AI, unverified" if item["origin"] == "model" else "User"
    notes = (", part" if item["delivery_mode"] == "part" else "") + (", may conflict with the new message" if item.get("conflict") else "")
    return f"[{who}, {at}{notes}] {item['delivered_content']}"


def _pieces(text: str) -> list[str]:
    return [p.strip() for p in PIECE_RE.split(text) if p.strip()]


def _joined(pieces: list[str], keep: list[int]) -> str:
    return "".join(("" if n == 0 else " " if k == keep[n - 1] + 1 else " ... ") + pieces[k] for n, k in enumerate(keep))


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
    return _joined(pieces, keep)


# What a note with its code left out says besides these words, a file name and line numbers decides whether it says anything.
POINTING = "reference refer change changed needed need context file files code line lines here below above see attached paste pasted current version full excerpt part snippet look done updated new just only"
_WHERE = re.compile(r"[\w.-]*(?:[/\\][\w.-]+)+\.\w{1,6}\b|\b[\w-]+(?:\.[\w-]+)*\.(?:cs|py|jsx?|tsx?|java|c|cc|cpp|hpp|h|html|css|json|xml|ya?ml|md|txt|sql|sh|toml|ini|csproj)\b"
                    r"|\blines? \d+(?:\s*(?:-|to)\s*\d+)?", re.I)
_POINTING = frozenset(_split(POINTING))


def _says_nothing(rec: dict[str, Any]) -> bool:
    """A note whose code was left out and that only pointed at it: "For reference, `Core/X.cs` lines 1-80. No change needed; just context."
    One word beyond that ("`X.cs` throws on an empty list") and it stays."""
    text = rec["original_content"]
    return CODE_LEFT_OUT in text and _POINTING.issuperset(subject_words(_WHERE.sub(" ", text.replace(CODE_LEFT_OUT, " "))))


class Picker:
    """Step 2 first, strongest first; then step 3 around what was sent. At most self.most tokens."""

    def __init__(self, weighing: Weighing, newer: list, kept: list[dict[str, Any]], prompt: str) -> None:
        self.weighing, self.newer = weighing, newer
        self.by_id = {r["record_id"]: r for r in weighing.records}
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
        words = counts_of(rec["original_content"])[0].keys()
        return [self.by_id[cid] for at, cid, attrs in self.newer if at > rec["created_at_utc"] and cid in self.by_id and any(names(a, words) for a in attrs)]

    def _text(self, rec: dict[str, Any]) -> tuple[str, str]:
        """What of an entry goes out, and whether it is the whole. A reply always goes whole: the weighing lets only one through."""
        if rec["origin"] == "model":
            return rec["original_content"].strip(), "whole"
        text = current_text(rec, self.newer).strip()
        size = estimate_tokens(text)
        if size > BIG_TOKENS:
            return self.weighing.part(_without(text, self.said), BIG_PART_CHARS), "part"
        if size > USER_WHOLE_TOKENS and "```" not in text:
            return self.weighing.part(_without(text, self.said), USER_PART_CHARS), "part"
        return text, "whole"

    def add(self, rec: dict[str, Any], conflict: bool = False, text: str | None = None, order: int = 2) -> bool:
        rid, mode = rec["record_id"], "whole"
        if rid in self.have:
            return False
        if text is None:
            if _says_nothing(rec):                                          # never sent, and nothing is looked for around it. It stays in the weighing:
                return False                                                # without these notes the gate takes weak matches for strong ones
            text, mode = self._text(rec)
        new = _without(text, self.said) if text else ""
        if not new:                                                         # corrected, or said elsewhere
            return False
        item = dict(rec, delivered_content=text, delivery_mode=mode, transform_id=None, conflict=conflict, original_tokens_est=estimate_tokens(rec["original_content"]),
                    retrieval_score=round(self.weighing.strength.get(rid, 0.0), 3), matched_tokens=sorted(set(self.weighing.query) & counts_of(rec["original_content"])[0].keys()), order=order)
        cost = estimate_tokens(_line(dict(item, delivered_content=new))) + 1
        if self.used + cost > self.most:
            return False
        self.items.append(item)
        self.used += cost
        self.have.add(rid)
        if rec["origin"] == "user":
            self.said |= _sentences(new)
        return True

    def fill(self, must: set[str]) -> list[dict[str, Any]]:
        for rec in self.weighing.hits:
            if rec["record_id"] in must:
                self.add(rec, conflict=True)
        start, sent = self.used, []
        for rec in self.weighing.order:
            for newer in self.corrections_of(rec):
                self.add(newer)
            if self.add(rec):
                sent.append(rec)
        most, self.most = self.most, min(self.most, self.used + max(THIRD_MIN, int((self.used - start) * THIRD_SHARE)))
        for rec in sent:
            for other in self.weighing.support(rec):
                self.add(other, order=3)
        self.most = most
        said, out = self.base, []
        for item in sorted(self.items, key=lambda i: i["created_at_utc"], reverse=True):     # the newest copy stays
            text = _without(item["delivered_content"], said)
            if not text:
                continue
            if item["origin"] == "user":
                said = said | _sentences(text)
            out.append(dict(item, delivered_content=text, delivery_mode=item["delivery_mode"] if text == item["delivered_content"] else "part", delivered_tokens_est=estimate_tokens(text)))
        return out[::-1]                                                    # read in the order they were said


def names(attr: Any, words: Any) -> bool:
    """Whether a text with these words talks about what a correction corrects."""
    return bool(attr.core) and all(_stem(w) in words for w in attr.core)


def _last_exchanges(by_exchange: dict[str, dict[str, Any]], exclude_exchange_id: str) -> list[dict[str, Any]]:
    """The last exchange as it was said, and the ones before it while they are short."""
    done = sorted((e["user"]["created_at_utc"], ex) for ex, e in by_exchange.items() if ex != exclude_exchange_id and "user" in e and "reply" in e)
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
SELECTION_VERSION = "gate.v9"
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


def _without_code(rec: dict[str, Any], coding: bool = False) -> dict[str, Any]:
    if "```" not in rec["original_content"] or not (rec["origin"] == "model" or (coding and rec.get("info_type") == filing.REFERENCE_TYPE)):
        return rec
    return dict(rec, original_content=CODE_BLOCK_RE.sub(CODE_LEFT_OUT, rec["original_content"]))


def _plain(text: str) -> str:
    return " ".join(text.split())


_one_at_a_time = threading.Lock()       # the page and the user's own apps can ask at the same moment, and SAME belongs to one message


def select_and_build_context(*args: Any, **kw: Any) -> dict[str, Any]:
    with _one_at_a_time:
        return _select_and_build_context(*args, **kw)


def _select_and_build_context(store: Any, user_prompt: str, task_id: str, exclude_exchange_id: str, **kw: Any) -> dict[str, Any]:
    t0 = time.perf_counter()
    everything, held = hold.records(store, (task_id, task_id + FILES_TASK_SUFFIX))      # this project and its code; other projects are held but not looked at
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
    if coding or has_code:
        pool = [_without_code(r, coding) for r in pool]
        pool = [r for r in pool if _plain(r["original_content"].replace(CODE_LEFT_OUT, ""))]
        # The same text twice (a request sent again, code and all) goes out once: what is in the prompt already, or else the newest copy.
        newest = {_plain(r["original_content"]): r["record_id"] for r in pool}
        pool = [r for r in pool if newest[_plain(r["original_content"])] == r["record_id"] and _plain(r["original_content"]) != _plain(user_prompt)]
    query = code_query("\n\n".join([user_prompt] + [r["original_content"] for r in followed])) if coding else user_prompt
    now = next((r["created_at_utc"] for r in everything if r["exchange_id"] == exclude_exchange_id), "")
    weighing = Weighing(pool, query, chat=not (coding or has_code), now=now)
    # A whole new request stands on its own; what was said just before it can still be picked.
    kept = [] if coding and not is_short(user_prompt) else _last_exchanges(by_exchange, exclude_exchange_id)
    picker = Picker(weighing, newer, kept, user_prompt)
    if coding or has_code:
        picker.most = min(picker.most, CODING_ADD_TOKENS)
    for rec in followed:
        text = _still_holds(rec, newer)
        size = estimate_tokens(text)
        if text and size <= REQUEST_MAX_TOKENS:
            picker.most += size + 30                                        # it doesn't take the room of the rest
            picker.add(rec, text=text)
    items = picker.fill(set(kw.get("must_include_ids") or []))

    # The user's rules: only when the user pressed the button for this message. The gate reads what the AI is about to get anyway, and
    # adds only the rules that aren't in it word for word.
    context = "\n".join([r["original_content"] for r in kept] + [user_prompt])
    rules = gate_rules.for_message(task_id, context)
    front = gate_rules.block(rules)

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
    if front:                                                               # at the very front, so the start of the request stays the same
        if messages:
            messages[0]["content"] = front + "\n\n" + messages[0]["content"]
        else:
            messages.append({"role": "system", "content": front})
    messages += [{"role": "user" if r["origin"] == "user" else "assistant", "content": r["original_content"]} for r in kept]
    messages.append({"role": "user", "content": user_prompt})
    store.mark_records_accessed([i["record_id"] for i in items])

    old = store.get_records_by_ids(kw.get("superseded_this_turn_ids") or []) if kw.get("superseded_this_turn_ids") else []
    whole = [i for i in items if i["delivery_mode"] == "whole"]
    request, raw = sum(estimate_tokens(m["content"]) for m in messages), sum(estimate_tokens(r["original_content"]) for r in pool)
    added = sum(estimate_tokens(_line(i)) + 1 for i in items)
    third = sum(estimate_tokens(_line(i)) + 1 for i in items if i["order"] == 3)
    meta = {
        "gate_elapsed_ms": round((time.perf_counter() - t0) * 1000, 2), "task_scope": task_id, "token_budget": picker.most,
        "candidates_scanned": len(pool), "selected_count": len(items), "selected_record_ids": [i["record_id"] for i in items],
        "superseded_historical_count": 0, "superseded_historical_ids": [], "superseded_historical_skipped": len(old),
        "verbatim_count": len(whole), "transformed_count": len(items) - len(whole), "filtered_counts": {"not_sent": len(pool) - len(items) - len(kept)},
        "stale_echo_details": [], "query_tokens": sorted(weighing.query), "raw_candidate_tokens_est": raw,
        "raw_selected_tokens_est": sum(i["original_tokens_est"] for i in items), "delivered_context_tokens_est": added,
        "context_reduction_pct": round((1 - min(1.0, request / raw)) * 100, 1) if raw else 0.0, "cache_hits": 0, "cache_misses": 0,
        "v9": {"version": SELECTION_VERSION, "coding": coding, "follow_up": len(followed), "added_tokens": added, "third_order_tokens": third, "request_tokens": request,
               "kept_exchanges": len(kept) // 2, "subject_words": sorted(weighing.subject), "everyday_words": sorted(set(weighing.query) - set(weighing.subject)),
               "rules": {"asked": rules["asked"], "sent": len(rules["send"]), "already_there": len(rules["already"]), "already_ids": [r["id"] for r in rules["already"]],
                         "tokens": estimate_tokens(front) if front else 0},
               **({"hold": held} if held else {}), **({"facts": [r["record_id"] for r in facts]} if general else {})},
    }
    return {"reasoning_messages": messages, "selected_items": items, "historical_superseded_items": [], "excluded_records": [], "gate_meta": meta}
