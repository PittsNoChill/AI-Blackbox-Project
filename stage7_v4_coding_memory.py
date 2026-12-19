"""
Gate v4: coding memory.

Wraps the v2 analyzer and selection, which are unchanged. Ordinary chat goes to stage7_v3_selection.py.

F1  Pasted code is reference, not claims. A user message with at least REFERENCE_CODE_SHARE of its characters
    inside code fences is filed as info_type "reference": no claims, no contradictions, no supersession, and other
    messages are never compared against it. Applies to every turn.
F2  Decisions lane (coding turns). Earlier user messages that state a rule or decision are delivered as ACTIVE
    CONSTRAINTS, ranked by words shared with the prompt (identifiers split), up to DECISIONS_MAX_TOKENS.
F3  Coding-turn budget. Reference records stay out of memory (the code channel carries code); regular memory gets
    CODING_LIMIT slots and CODING_REGULAR_TOKENS instead of 5 and 350.

A coding turn is a prompt that names a .cs file, holds a code fence or declares a public type or member.
Use: V4 = {"analyze_incoming_message": analyze_incoming_message_v4, "select_and_build_context": select_and_build_context}
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

import context_gate as cg
import stage7_experimental_selection as sel_v2
import stage7_v3_selection as sel_v3
from stage6_6_experimental_selection import ITEM_OVERHEAD_TOKENS, _excerpt_item, sentences
from stage7_experimental_analyzer import analyze_incoming_message_v2

V4_VERSION = "stage7.v4_coding_memory.v1_4"
DECISION_ITEM_MAX_TOKENS = 350
BM25_K1 = 1.2
BM25_B = 0.75
REFERENCE_CODE_SHARE = 0.5
DECISIONS_MAX_TOKENS = 1400
CODING_LIMIT = 8
CODING_REGULAR_TOKENS = 600
REFERENCE_TYPE = "reference"

FENCE_RE = re.compile(r"```.*?(?:```|\Z)", re.S)
CODING_TURN_RE = re.compile(
    r"```|\b[\w./-]+\.cs\b|\bpublic\s+(?:static\s+|sealed\s+|abstract\s+|readonly\s+)*(?:class|struct|enum|interface|record)\b")
# The other languages of code_languages.py. A product such as Node.js is not a file.
OTHER_CODE_RE = re.compile(
    r"(?i:(?<![\w.])(?!(?:node|vue|next|nuxt|nest|three|react|express|discord|chart|d3|p5|alpine|ember|backbone|moment|day|socket\.io)\.js\b)"
    r"[\w./-]*\w[\w-]+\.(?:py|js|mjs|ts|mts|java|cpp|hpp|h)\b(?!\.\w))"
    r"|^[ \t]*(?:async[ \t]+)?def[ \t]+\w+\(|^[ \t]*#include[ \t]*[<\"]|^[ \t]*export[ \t]+(?:default[ \t]+)?(?:async[ \t]+)?(?:function|class|const|interface|type)[ \t]+\w",
    re.M)
DECISION_CUES = (
    r"\brules?\b", r"\bdecided\b", r"\bdecision\b(?! log)", r"\balways\b", r"\bnever\b", r"\bmust\b", r"\bdon'?t\b",
    r"\bdo not\b", r"\bonly\b", r"\bcounts? as\b", r"\bfrom now on\b", r"\bkeep in mind\b", r"\bhow we\b",
    r"\bfull stop\b", r"\bno exceptions?\b", r"\bagreed\b", r"\bnot allowed\b", r"\bhas to\b", r"\bnot measurable\b",
    r"\bthreshold\b", r"\bnothing else\b", r"\bno hard\b",
)
CUE_RE = [re.compile(c, re.I) for c in DECISION_CUES]
HOUSE_RE = re.compile(r"\bhouse rules?\b|\bfor this session\b|\bfor all the\b|\bwhole project\b", re.I)
STOP = set("""the a an and or of to in on for with from by is are was were be been it its this that these those as at we you
i our your their they them he she his her not no yes but if then than so do does did done have has had will would can could
should may might just also any all each every one two three into out over under more less most least very same other such
here there what which who whom whose when where why how about after before between per via new use used using file files
public static class struct enum void return int double string bool var list null true false get set core""".split())
TOKEN_RE = re.compile(r"[a-z][a-z0-9]+")


def code_share(text: str) -> float:
    return sum(len(m.group(0)) for m in FENCE_RE.finditer(text)) / max(1, len(text))


def is_reference(text: str) -> bool:
    return "```" in text and code_share(text) >= REFERENCE_CODE_SHARE


def is_coding_turn(prompt: str) -> bool:
    return bool(CODING_TURN_RE.search(prompt) or OTHER_CODE_RE.search(prompt))


def words(text: str) -> set[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text))
    out = set()
    for w in TOKEN_RE.findall(spaced.lower()):
        if len(w) < 3 or w in STOP:
            continue
        out.add(w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w)
    return out


# ----------------------------------------------------------------------------------------------------------
# F1: analyzer
# ----------------------------------------------------------------------------------------------------------

def analyze_incoming_message_v4(content: str, origin: str, active_same_task_records: list[dict[str, Any]]) -> dict[str, Any]:
    active_same_task_records = [r for r in active_same_task_records if not str(r.get("source", "")).startswith("baseline:")]     # general facts, see baseline.py
    others = [r for r in active_same_task_records if r.get("info_type") != REFERENCE_TYPE]
    if origin != "user" or not is_reference(content):
        res = analyze_incoming_message_v2(content, origin, others)
        res["analyzer_v4"] = {"version": V4_VERSION, "reference": False,
                              "reference_records_ignored": len(active_same_task_records) - len(others)}
        return res
    refs = [r for r in active_same_task_records if r.get("info_type") == REFERENCE_TYPE]
    res = analyze_incoming_message_v2(content, origin, refs)     # duplicate filing among references only
    res["info_type"] = REFERENCE_TYPE
    res["has_conflict"] = False
    res["contradictions"] = []
    res["supersede_targets"] = []
    res["reinforce_target_id"] = None
    res["claims"] = type(res.get("claims") or {})()
    res["notes"] = list(res.get("notes") or []) + [f"v4: filed as reference (code share {code_share(content):.2f})"]
    res["analyzer_v4"] = {"version": V4_VERSION, "reference": True, "code_share": round(code_share(content), 2)}
    return res


# ----------------------------------------------------------------------------------------------------------
# F2 + F3: selection
# ----------------------------------------------------------------------------------------------------------

def _decision_sentences(text: str, prompt_words: set[str]) -> list[str]:
    """The whole message if it fits DECISION_ITEM_MAX_TOKENS; else its sentences with a cue word or a word shared
    with the prompt, in their order, best first until the cap (v4.2)."""
    sents = sentences(text) or [text]
    if cg.estimate_tokens(text) <= DECISION_ITEM_MAX_TOKENS:
        return sents
    scored = []
    for i, s in enumerate(sents):
        v = len(prompt_words & words(s)) + 2 * sum(1 for c in CUE_RE if c.search(s))
        if v > 0:
            scored.append((v, i, s))
    keep, used = set(), 0
    for v, i, s in sorted(scored, key=lambda x: (-x[0], x[1])):
        c = cg.estimate_tokens(s)
        if used + c > DECISION_ITEM_MAX_TOKENS:
            continue
        keep.add(i)
        used += c
    return [s for i, s in enumerate(sents) if i in keep] or [sents[0]]


def _stem(w: str) -> str:
    return w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w


def _decisions(task_records: list[dict[str, Any]], prompt: str, exclude_exchange_id: str) -> list[tuple[dict, float, int]]:
    """Decision candidates ranked by BM25 against the prompt over the task's own user messages."""
    pw = words(prompt)
    corpus, cands = [], []
    for r in task_records:
        if (r.get("origin") != "user" or int(r.get("is_superseded", 0)) == 1 or r.get("lifecycle_state", "active") != "active"
                or r.get("exchange_id") == exclude_exchange_id or r.get("info_type") in (REFERENCE_TYPE, "boilerplate")):
            continue
        text = r["original_content"]
        if "```" in text:
            continue
        corpus.append(words(text))
        cues = sum(1 for c in CUE_RE if c.search(text))
        house = bool(HOUSE_RE.search(text))
        if cues == 0 and not house:
            continue
        if r.get("info_type") == "question" and len(sentences(text)) < 2:
            continue
        cands.append((r, cues, house))
    n = len(corpus)
    df = Counter(w for d in corpus for w in d)
    toks = {r["record_id"]: TOKEN_RE.findall(r["original_content"].lower()) for r, _, _ in cands}
    avg = sum(len(x) for x in toks.values()) / max(1, len(toks))
    found = []
    for r, cues, house in cands:
        tf = Counter(_stem(w) for w in toks[r["record_id"]])
        ln = len(toks[r["record_id"]])
        shared = pw & words(r["original_content"])
        s = 0.0
        for w in shared:
            idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
            f = tf.get(w, 1)
            s += idf * f * (BM25_K1 + 1) / (f + BM25_K1 * (1 - BM25_B + BM25_B * ln / max(1.0, avg)))
        if s <= 0 and not house:
            continue
        found.append((r, round(s + 0.5 * min(cues, 3) + (5 if house else 0), 3), len(shared)))
    found.sort(key=lambda x: (-x[1], x[0]["created_at_utc"]))
    return found


def select_and_build_context(store: Any, user_prompt: str, task_id: str, exclude_exchange_id: str,
                             limit: int = cg.DEFAULT_RETRIEVAL_LIMIT if hasattr(cg, "DEFAULT_RETRIEVAL_LIMIT") else 5,
                             token_budget: int = 350, cross_task: bool = False,
                             must_include_ids: list[str] | None = None, incoming_conflicts: list[dict[str, Any]] | None = None,
                             superseded_this_turn_ids: list[str] | None = None,
                             superseding_record_id: str | None = None) -> dict[str, Any]:
    common = dict(store=store, user_prompt=user_prompt, task_id=task_id, exclude_exchange_id=exclude_exchange_id,
                  cross_task=cross_task, must_include_ids=must_include_ids, incoming_conflicts=incoming_conflicts,
                  superseded_this_turn_ids=superseded_this_turn_ids, superseding_record_id=superseding_record_id)
    if not is_coding_turn(user_prompt):
        res = sel_v3.select_and_build_context(limit=limit, token_budget=token_budget, **common)
        res.setdefault("gate_meta", {})["v4"] = {"version": V4_VERSION, "coding_turn": False}
        return res

    res = sel_v2.select_and_build_context(limit=CODING_LIMIT, token_budget=CODING_REGULAR_TOKENS, **common)
    task_records = [r for r in store.get_all_records() if r["task_id"] == task_id]
    info = {r["record_id"]: r.get("info_type") for r in task_records}
    must = set(must_include_ids or [])

    picked, used = [], 0
    pw = words(user_prompt)
    newer = sel_v2._newer_corrections(store, task_id)
    for rec, score, shared in _decisions(task_records, user_prompt, exclude_exchange_id):
        text = sel_v2.current_text(rec, newer)
        if not text:
            continue
        sents = _decision_sentences(text, pw)
        cost = cg.estimate_tokens(" ".join(sents)) + ITEM_OVERHEAD_TOKENS
        if used + cost > DECISIONS_MAX_TOKENS:
            continue
        picked.append((rec, score, shared, sents))
        used += cost
    picked.sort(key=lambda x: x[0]["created_at_utc"])           # read in the order they were said
    decision_ids = {r["record_id"] for r, _, _, _ in picked}
    decision_items = [_excerpt_item(r, sents, "decision", as_constraint=True) for r, _, _, sents in picked]

    kept, dropped_refs = [], 0
    for item in res["selected_items"]:
        rid = item["record_id"]
        if rid in decision_ids:
            continue
        if info.get(rid) == REFERENCE_TYPE and rid not in must:
            dropped_refs += 1
            continue
        kept.append(item)
    final = decision_items + kept
    out = dict(res)
    out["selected_items"] = final
    out["reasoning_messages"] = cg.build_organized_reasoning_channel(
        user_prompt=user_prompt, selected_items=final, incoming_conflicts=incoming_conflicts,
        historical_superseded_items=res.get("historical_superseded_items") or [])
    meta = {"version": V4_VERSION, "coding_turn": True, "decisions": [
        {"record_id": r["record_id"][:8], "score": s, "shared_words": sh, "sentences": len(se)} for r, s, sh, se in picked],
        "decision_tokens_est": used, "references_left_out": dropped_refs}
    gm = dict(res.get("gate_meta") or {})
    gm["v4"] = meta
    gm["delivered_context_tokens_est"] = sum(int(i.get("delivered_tokens_est", 0)) + ITEM_OVERHEAD_TOKENS for i in final)
    out["gate_meta"] = gm
    return out


V4 = {"analyze_incoming_message": analyze_incoming_message_v4, "select_and_build_context": select_and_build_context}
