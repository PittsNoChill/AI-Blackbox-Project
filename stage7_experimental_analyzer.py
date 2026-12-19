"""
Analyzer v2. Wraps stage6_6_experimental_analyzer (v1); analyzer.py is unchanged.

Three changes, all by word patterns, none judging what the user meant:

1. Facts apart from questions. A message is split into sentences. Sentences ending in "?" and
   sentences holding no fact are set aside. If fact sentences remain, the message is analyzed and
   filed from those sentences only, so "Our supplier is X. Which supplier delivers?" is a fact.
2. Correction cues scoped to a fact sentence. A cue ("instead of", "correction:", ...) counts only
   inside a sentence that states a fact. Elsewhere it is ignored.
3. Replacement limited to the same subject and attribute. A correction sentence replaces an earlier
   fact only when both name the same attribute with a different value and their subjects (a named
   project or place) do not differ. An earlier record is marked replaced only when every fact in it
   has been replaced, by this correction or a newer one. Otherwise it stays active, and selection v2
   leaves its replaced sentences out of the memory sent. Topic-word overlap never replaces anything.

The fact patterns live here and are shared with stage7_experimental_selection.py (v2).
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from functools import lru_cache
from typing import Any, Iterator, NamedTuple

import analyzer
from analyzer import STOPWORDS, compute_hash, extract_claims, normalize_text
from stage6_6_experimental_analyzer import experimental_analyze_incoming_message
from stage6_6_experimental_selection import STANDING_CUES

ANALYZER_V2_VERSION = "stage7.experimental_analyzer.v2_2"
CORRECTION_CUES = analyzer.CORRECTION_CUES          # the original cue list, used per sentence

MONTHS = {
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep",
    "sept", "oct", "nov", "dec",
}
DAYS = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}
# Attribute words that say how a value is measured, not what it is about.
GENERIC_ATTR_WORDS = {
    "date", "number", "count", "total", "amount", "current", "new", "main", "final", "exact",
    "overall", "level", "value", "cap", "planned", "expected", "full", "actual",
}
# Words that never name an attribute on their own.
BAD_ATTR_WORDS = STOPWORDS | {
    "it", "this", "that", "these", "those", "one", "thing", "things", "plan", "idea", "goal",
    "point", "problem", "issue", "question", "reason", "answer", "way", "rest", "same", "other",
    "first", "last", "next", "only", "whole", "something", "everything", "nothing", "part",
    "most", "some", "all", "each", "both", "lot", "kind", "sort", "fact", "truth", "hope",
}
VALUE_PREPOSITIONS = (
    "to ", "in ", "on ", "at ", "about ", "with ", "from ", "like ", "by ", "for ", "of ",
    "than ", "under ", "over ", "near ", "into ", "not ", "going ", "being ",
)
VALUE_FILLER = {
    "now", "about", "around", "roughly", "approximately", "the", "a", "an", "our", "just", "only",
    "still", "exactly", "new", "currently", "total", "of",
}
COUNT_UNITS = {
    "am", "pm", "a", "p", "hour", "hours", "minute", "minutes", "min", "mins", "second", "seconds",
    "day", "days", "week", "weeks", "month", "months", "year", "years", "percent", "times", "k",
    "thousand", "million", "billion", "th", "st", "nd", "rd", "o", "words", "word", "characters",
}
ROLE_NOUNS = (
    "baker|chef|cook|manager|lead|owner|director|supervisor|engineer|developer|designer|contact|"
    "admin|administrator|coordinator|accountant|architect|officer|head|captain|organizer|organiser|"
    "editor|host|sponsor|treasurer|secretary|president|chair|maintainer|reviewer"
)
NOT_A_NAME = {"The", "Our", "This", "That", "It", "He", "She", "They", "We", "I", "There", "Its", "Their", "My", "A", "An"}

NAME = r"(?:[A-Z][\w'&-]*(?:\s+[A-Z][\w'&-]*){0,3})"
VALUE = r"(?P<value>(?:[^,;!?]|(?<=\d),(?=\d))+?)"
VALUE_END = (
    r"(?=\s+(?:because|since|but|unless|so|as|until|which|while|starting|from now|like we)\b"
    r"|\s+and\s+(?:the|our|its|their|it|we|it's)\b|[;!?]|,(?!\d)|(?<!\d),|\.(?:\s|$)|$)"
)
VERB = (
    r"(?:is now|are now|is set to|will now be|will be|will become|has moved to|has changed to|"
    r"is|are|becomes|stays|remains|moves to|moved to|changes to|changed to|goes to)"
)
DET = r"(?:[Tt]he|[Oo]ur|[Ii]ts|[Tt]heir|[Mm]y)"

# "the <attribute> [for|at <Name>] is <value>"
ATTR_IS_RE = re.compile(
    rf"\b{DET}\s+(?:(?P<pre>{NAME})\s+)?(?P<attr>[a-z][\w-]*(?:\s+[a-z][\w-]*){{0,2}}?)"
    rf"(?:\s+(?:for|at|of|in)\s+(?:the\s+)?(?P<subj>{NAME}))?"
    rf"\s+{VERB}\s+{VALUE}{VALUE_END}"
)
# "4 deck ovens", "22 seats"
COUNT_RE = re.compile(r"(?<![\w$.,:/-])(?P<num>\d{1,6})\s+(?P<noun>[a-z][a-z-]*(?:\s+[a-z][a-z-]*)?)")
# "Priya Nandakumar will be head baker"
ROLE_RE = re.compile(
    rf"\b(?P<who>[A-Z][a-z]+(?:\s+[A-Z][a-z]+){{0,2}})\s+(?:will be|is now|is|becomes|will become|remains)\s+"
    rf"(?:the\s+|our\s+|a\s+|an\s+)?(?P<role>(?:[a-z]+\s+){{0,2}}(?:{ROLE_NOUNS}))\b"
)
# "6 am to 2 pm"
TIME = r"\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)"
HOURS_RE = re.compile(rf"(?i)\b(?P<value>{TIME}\s*(?:to|until|-|–)\s*{TIME})")
# "switching our flour supplier from X to Y"
SWITCH_RE = re.compile(
    r"\b(?:switch(?:ing|ed)?|chang(?:e|ing|ed)|mov(?:e|ing|ed))\s+(?:our|the|its|their)\s+"
    r"(?P<attr>[a-z][\w-]*(?:\s+[a-z][\w-]*){0,2}?)\s+from\s+(?P<old>.+?)\s+to\s+"
    r"(?P<value>[^,;!?]+?)(?=\s+(?:starting|because|since|from|on|in)\b|[,;!?]|\.(?:\s|$)|$)"
)
PROJECT_RE = re.compile(r"\bProject\s+([A-Z][\w-]*)")
PLACE_SUFFIX_RE = re.compile(
    rf"\b({NAME})\s+(?:shop|location|site|store|branch|office|kitchen|team|project|account|venue|building)\b"
)
BUSINESS_RE = re.compile(
    r"\b((?:[A-Z][\w'&-]*\s+){1,3}(?:Cafe|Café|Bakery|Restaurant|Bar|Bistro|Diner|Kitchen|Store|Shop|"
    r"Hotel|Studio|Clinic|School|Market|Gym|Salon))\b"
)
PLACE_NAME_RE = re.compile(
    r"\b((?:[A-Z][\w'-]*\s+){1,3}(?:Avenue|Street|Road|Square|Park|Plaza|Lane|Boulevard|Drive|Center|Centre|"
    r"Mall|Tower|Campus|Place|Quay|Wharf|Row|Court))\b"
)
PREP_NAME_RE = re.compile(rf"\b(?:at|for|in)\s+(?:the\s+)?({NAME})")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[\"'(\[]?[A-Z0-9$])")
LINE_BREAK_RE = re.compile(r"\s*\n\s*")
LIST_ITEM_RE = re.compile(r"(?:[-*+•]|#+)\s|```")
NUMBERED_RE = re.compile(r"(\d{1,3})[.)]\s")
LINE_GOES_ON_RE = re.compile(
    r"(?i)(?:,|\b(?:is|are|was|were|be|has|have|had|will|must|may|can|should|not|never|the|a|an|our|their|its|his|her|my|your|this|"
    r"that|and|or|but|than|from|to|of|at|in|on|by|for|with|about|under|over|near|until|only|now|around|between|after|before))$"
)
WRAP_MIN_CHARS = 50
SWITCH_IMPLIES_CORRECTION = True
# Rule cues, matched as whole words. Stricter than analyzer.CONSTRAINT_CUES, whose substring matches
# ("limit" in "limited", "always", "remember") made filler look like rules.
RULE_CUES = tuple(STANDING_CUES) + (
    "must", "never", "do not", "may not", "not allowed", "is required", "are required", "strictly",
    "hard cap", "hard limit", "at most", "at least", "no later than", "is forbidden", "are forbidden",
)
RULE_CUE_RE = re.compile(r"\b(?:" + "|".join(re.escape(c.strip()) for c in RULE_CUES) + r")\b")
# Single-word values that describe a state rather than set a fact.
BAD_VALUES = {
    "done", "ready", "over", "fine", "good", "great", "small", "big", "large", "open", "closed", "finished",
    "complete", "available", "possible", "important", "easy", "hard", "better", "worse", "settled", "busy",
    "quiet", "nice", "bright", "simple", "friendly", "full", "empty", "short", "long", "same", "different",
}
VALUE_STARTERS_REJECTED = ("made ", "done ", "used ", "kept ", "based ", "still ", "very ", "really ", "quite ")


class Attr(NamedTuple):
    name: str
    core: frozenset
    raw: frozenset
    value: str
    vnorm: tuple
    subjects: frozenset


class FactSentence(NamedTuple):
    text: str
    attrs: tuple
    is_correction: bool
    is_rule: bool


# ----------------------------------------------------------------------
# Patterns
# ----------------------------------------------------------------------

# A code block, from ``` to the closing ``` or to the end of the message. Used by correction_attrs.
CODE_BLOCK_RE = re.compile(r"```.*?(?:```|\Z)", re.S)


def split_sentences(text: str) -> list[str]:
    collapsed = " ".join((text or "").split())
    return [s.strip() for s in SENTENCE_SPLIT_RE.split(collapsed) if s.strip()]


def list_parts(text: str) -> list[str]:
    """The text cut at blank lines, list items and lines that start afresh, so one item never speaks for its neighbours. A
    sentence wrapped onto the next line stays whole. Joined together the parts are the text again, line breaks included."""
    text = text or ""
    breaks = list(LINE_BREAK_RE.finditer(text))
    parts, start, line, number = [], 0, 0, NUMBERED_RE.match(text.lstrip())
    number = int(number.group(1)) if number else 0
    for i, m in enumerate(breaks):
        before = text[line:m.start()]
        line = m.end()
        after = text[line:breaks[i + 1].start() if i + 1 < len(breaks) else len(text)]
        item = NUMBERED_RE.match(after)                 # "3. ..." after "2. ..." is a list item; a stray "28. Our ..." is not
        if item and int(item.group(1)) in (1, number + 1):
            number = int(item.group(1))
        else:
            item = None
        if item or not _wrapped(before, after, m.group(0)):
            parts += [text[start:m.start()], m.group(0)]
            start = m.end()
    return [p for p in parts + [text[start:]] if p]


def _wrapped(before: str, after: str, gap: str) -> bool:
    """Whether the line break sits inside a sentence."""
    if gap.count("\n") > 1 or LIST_ITEM_RE.match(after) or before.endswith((".", "!", "?", ":", ";", "```")):
        return False
    if after[:1].islower() or LINE_GOES_ON_RE.search(before):
        return True
    if after[:1].isdigit() and before.lower().split(" ")[-1] in MONTHS:
        return True
    # A wrapped line is long, and the next word would not have fitted on the longer of the two.
    return len(before) >= WRAP_MIN_CHARS and len(before) + 1 + len(after.split(" ", 1)[0]) > len(after)


def _singular(word: str) -> str:
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _attr_words(name: str) -> tuple[frozenset, frozenset]:
    words = [_singular(w) for w in re.findall(r"[a-z]+", name.lower())]
    raw = frozenset(w for w in words if w not in STOPWORDS)
    core = frozenset(w for w in raw if w not in GENERIC_ATTR_WORDS)
    return core, raw


def _same_name(a: frozenset, b: frozenset) -> bool:
    """"opening date" and "opening" name the same attribute; "stack size" and "grid size" do not."""
    return bool(a and b) and (a <= b or b <= a)


def normalize_value(value: str) -> tuple:
    low = value.lower().replace(",", "")
    nums = tuple(re.findall(r"\d+(?:\.\d+)?", low))
    words = tuple(w for w in re.findall(r"[a-z]+", low) if w not in VALUE_FILLER)
    return (nums, ()) if nums else ((), words)


def _clean_subject(name: str) -> str | None:
    words = name.strip().split()
    while words and words[0] in NOT_A_NAME:
        words = words[1:]
    if words and words[0] == "Project" and len(words) > 1:
        words = words[1:]
    if not words:
        return None
    low = " ".join(words).lower()
    if low in MONTHS or low in DAYS or words[0].lower() in MONTHS or words[0].lower() in DAYS:
        return None
    return low


def sentence_subjects(sentence: str) -> frozenset:
    found: set[str] = set()
    for rx in (PROJECT_RE, PLACE_SUFFIX_RE, BUSINESS_RE, PLACE_NAME_RE, PREP_NAME_RE):
        for m in rx.findall(sentence):
            s = _clean_subject(m)
            if s:
                found.add(s)
    # "harbor street bakery" also covers "harbor street": keep both, they intersect by design below.
    return frozenset(found)


def _make_attr(name: str, value: str, subjects: frozenset) -> Attr | None:
    value = value.strip(" .\"'")
    core, raw = _attr_words(name)
    if not raw or not value:
        return None
    if raw <= BAD_ATTR_WORDS or (core and core <= BAD_ATTR_WORDS):
        return None
    if value.lower().startswith(VALUE_PREPOSITIONS) or value.lower().startswith(VALUE_STARTERS_REJECTED):
        return None
    if value.lower() in BAD_VALUES:
        return None
    if len(value.split()) > 8:
        return None
    return Attr(" ".join(sorted(raw)), core, raw, value, normalize_value(value), subjects)


def _sentence_attrs(sentence: str, subjects: frozenset) -> list[Attr]:
    attrs: list[Attr] = []

    def add(a: Attr | None) -> None:
        if a is None:
            return
        for b in attrs:
            if (_same_name(a.core, b.core) or a.raw == b.raw) and a.subjects == b.subjects:
                return
        attrs.append(a)

    for m in SWITCH_RE.finditer(sentence):
        add(_make_attr(m.group("attr"), m.group("value"), subjects))
    for m in ATTR_IS_RE.finditer(sentence):
        own = set(subjects)
        for g in ("pre", "subj"):
            if m.group(g):
                s = _clean_subject(m.group(g))
                if s:
                    own.add(s)
        add(_make_attr(m.group("attr"), m.group("value"), frozenset(own)))
    for m in ROLE_RE.finditer(sentence):
        if m.group("who").split()[0] in NOT_A_NAME:
            continue
        add(_make_attr(m.group("role"), m.group("who"), subjects))
    for m in HOURS_RE.finditer(sentence):
        add(_make_attr("hours", m.group("value"), subjects))
    for m in COUNT_RE.finditer(sentence):
        before = sentence[:m.start()].split()
        if before and before[-1].lower().strip(".,") in MONTHS:
            continue
        words = m.group("noun").split()
        if words[0] in STOPWORDS or words[0] in COUNT_UNITS:
            continue
        if len(words) == 2 and (words[1] in STOPWORDS or words[1] in COUNT_UNITS):
            words = words[:1]
        add(_make_attr(" ".join(words), m.group("num"), subjects))
    for key, val in extract_claims(sentence).items():
        add(_make_attr(key.replace("_", " "), val, subjects))
    return attrs


@lru_cache(maxsize=8192)
def message_facts(text: str) -> tuple[FactSentence, ...]:
    """Fact sentences of one message, in order. Question sentences never count."""
    sents = split_sentences(text)
    per_sentence_subjects = [sentence_subjects(s) for s in sents]
    # A sentence with no subject inherits the message's subject, if exactly one is named in the
    # sentences that state facts or ask the question; filler never lends its subject.
    counted: set[str] = set()
    for s, subj in zip(sents, per_sentence_subjects):
        low = " ".join(s.lower().split())
        if s.endswith("?") or RULE_CUE_RE.search(low) or _sentence_attrs(s, frozenset()):
            counted |= subj
    inherited = frozenset(counted) if len(counted) == 1 else frozenset()
    facts: list[FactSentence] = []
    for s, subj in zip(sents, per_sentence_subjects):
        if s.endswith("?"):
            continue
        attrs = _sentence_attrs(s, subj or inherited)
        low = " " + " ".join(s.lower().split()) + " "
        is_rule = bool(RULE_CUE_RE.search(low))
        if not attrs and not is_rule:
            continue
        cue = any(c in low for c in CORRECTION_CUES)
        switch = bool(SWITCH_RE.search(s)) and SWITCH_IMPLIES_CORRECTION
        facts.append(FactSentence(s, tuple(attrs), bool(attrs) and (cue or switch), is_rule))
    return tuple(facts)


def correction_attrs(text: str) -> list[Attr]:
    """The new values a message gives when it corrects something; every lookup of corrections goes through here.
    Code blocks are left out first. C# words such as "override" are on the list of correction words, and a number near a name like
    `cap` was read as the new value. Only the code is skipped, so a correction typed next to pasted code still counts."""
    return [a for f in message_facts(CODE_BLOCK_RE.sub("\n\n", text or "")) if f.is_correction for a in f.attrs]


def same_attribute(a: Attr, b: Attr) -> bool:
    if a.subjects and b.subjects and a.subjects.isdisjoint(b.subjects):
        return False
    if a.core and b.core:
        return _same_name(a.core, b.core)
    return bool(a.raw & b.raw)


def replaces(new: Attr, old: Attr) -> bool:
    return same_attribute(new, old) and new.vnorm != old.vnorm


# ----------------------------------------------------------------------
# Replacement targets
# ----------------------------------------------------------------------

def _substantive(rec: dict[str, Any]) -> bool:
    return rec.get("origin") == "user" and rec.get("info_type") not in ("question", "boilerplate")


def compute_targets(new_attrs: list[Attr], records: list[dict[str, Any]]) -> tuple[list[dict], list[dict]]:
    """Full targets (every fact replaced) and partial ones (some facts replaced). A rule with no value is a fact too, and
    nothing here replaces it, so its record stays active."""
    newer = [
        (r["created_at_utc"], r["record_id"], correction_attrs(r["original_content"]))
        for r in records if _substantive(r)
    ]
    full, partial = [], []
    for rec in records:
        if not _substantive(rec):
            continue
        facts = message_facts(rec["original_content"])
        rec_attrs = [a for f in facts for a in f.attrs]
        if not rec_attrs:
            continue
        now = [a for a in rec_attrs if any(replaces(n, a) for n in new_attrs)]
        if not now:
            continue
        earlier = [
            a for a in rec_attrs
            if any(c_at > rec["created_at_utc"] and cid != rec["record_id"] and replaces(n, a)
                   for c_at, cid, c_attrs in newer for n in c_attrs)
        ]
        replaced = {id(a) for a in now} | {id(a) for a in earlier}
        entry = {
            "record_id": rec["record_id"],
            "old_version": int(rec.get("version", 1)),
            "reason": "same subject and attribute: " + ", ".join(sorted({a.name for a in now})),
            "replaced_attributes": sorted({a.name for a in rec_attrs if id(a) in replaced}),
            "kept_attributes": sorted({a.name for a in rec_attrs if id(a) not in replaced}),
        }
        rules_left = any(not f.attrs for part in list_parts(rec["original_content"]) for f in message_facts(part))
        (full if len(replaced) == len(rec_attrs) and not rules_left else partial).append(entry)
    return full, partial


# ----------------------------------------------------------------------
# The analyzer
# ----------------------------------------------------------------------

@contextmanager
def _cues_off() -> Iterator[None]:
    """Let analyzer.py file the text without its whole-message cue rule; v2 decides corrections."""
    saved = analyzer.CORRECTION_CUES
    analyzer.CORRECTION_CUES = ()
    try:
        yield
    finally:
        analyzer.CORRECTION_CUES = saved


def analyze_incoming_message_v2(
    content: str,
    origin: str,
    active_same_task_records: list[dict[str, Any]],
) -> dict[str, Any]:
    if origin != "user":
        res = experimental_analyze_incoming_message(content, origin, active_same_task_records)
        res["analyzer_v2"] = {"version": ANALYZER_V2_VERSION, "filed_from": "unchanged_non_user"}
        return res

    facts = message_facts(content)
    text = " ".join(f.text for f in facts) if facts else content
    with _cues_off():
        res = experimental_analyze_incoming_message(text, origin, active_same_task_records)
    res["normalized_content"] = normalize_text(content)
    res["content_hash"] = compute_hash(res["normalized_content"])
    meta: dict[str, Any] = {
        "version": ANALYZER_V2_VERSION,
        "filed_from": "fact_sentences" if facts else "whole_message",
        "fact_sentences": len(facts),
        "correction_sentences": sum(1 for f in facts if f.is_correction),
        "attributes": sorted({a.name for f in facts for a in f.attrs}),
        "replaced_full": [],
        "replaced_partial": [],
    }

    new_attrs = correction_attrs(content)               # not from `facts`, which still holds the code blocks
    if new_attrs:
        full, partial = compute_targets(new_attrs, active_same_task_records)
        res["info_type"] = "correction"
        meta["replaced_full"] = full
        meta["replaced_partial"] = partial
        if full or partial:
            versions = [t["old_version"] for t in full + partial]
            res.update({
                "redundancy_status": "correction",
                "priority_score": 1.25,
                "version": max(versions) + 1,
                "has_conflict": 0,
                "duplicate_of_id": None,
                "duplicate_relation": None,
                "reinforce_target_id": None,
                "contradictions": [],
                "supersede_targets": [
                    {"record_id": t["record_id"], "reason": t["reason"], "old_version": t["old_version"]} for t in full
                ],
            })
            res["notes"] = [
                f"v2 correction: replaces every fact of {len(full)} record(s) "
                f"{[t['record_id'][:8] for t in full]}; replaces some facts of {len(partial)} record(s) "
                f"{[t['record_id'][:8] for t in partial]}, which stay active with those sentences left out of memory."
            ]
        else:
            res["notes"] = list(res.get("notes", [])) + ["v2 correction: no earlier fact with the same subject and attribute."]
    else:
        res["supersede_targets"] = []
    if facts and text != content:
        res["notes"] = list(res.get("notes", [])) + [f"v2: filed from {len(facts)} fact sentence(s); other sentences set aside."]
    res["analyzer_v2"] = meta
    return res
