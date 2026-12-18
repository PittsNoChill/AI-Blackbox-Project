"""
Selection v1. Wraps context_gate.select_and_build_context, which is unchanged. The wrapper asks the original for a wide candidate list (OVERFETCH records, no token budget), then:

1. Conflict relevance. A flagged conflict is delivered only if the prompt shares a topic word with
   it (project names and generic words do not count), if this turn created it, or if the prompt
   asks about conflicts. A left-out conflict stays flagged in the blackbox and is listed in
   last_meta with the reason.
2. Project scope. If the prompt names one or more projects ("Project Atlas") and does not ask for
   a comparison, records that name only other projects are left out. Records that name no project
   stay eligible.
3. Refill. The remaining records fill the usual slots (5) and token budget (350) in the original
   order: conflicts with both sides together, then by score, at most one model note.
4. Standing rules. User sentences that state a project-wide rule are pinned on every turn, outside
   the 5 slots and up to a small cap, as excerpts of those sentences only. A sentence counts as a
   standing rule when it contains one of STANDING_CUES ("hard rule", "whole project", ...).
5. Spec recovery. When the latest tool output reports errors that name a type, and that type is
   declared in the code files or named in backticks by the user, the user sentences that name it
   (earliest and latest record) are added as excerpts, outside the 5 slots, up to a small cap.

All five rules match words; none of them judges content. The output is rendered with the original
build_organized_reasoning_channel, so the presentation is unchanged where the selection is.
"""
import re
from typing import Any

import context_gate as cg
from analyzer import tokenize
from blackbox import SUPPRESSED_REDUNDANCY_STATUSES
from config import DEFAULT_RETRIEVAL_LIMIT, REASONING_CONTEXT_TOKEN_BUDGET

SELECTION_VERSION = "stage6.6.experimental_selection.v1"
OVERFETCH = 40
ITEM_OVERHEAD_TOKENS = 18            # the same per-item overhead context_gate counts
STANDING_MAX_RULES = 3
STANDING_MAX_TOKENS = 160
SPEC_MAX_RECORDS = 2
SPEC_MAX_TOKENS = 220

STANDING_CUES = (
    "hard rule", "whole project", "every later change", "from now on", "going forward",
    "for all future", "all code", "nothing under",
)
COMPARISON_CUES = (
    "compare", "comparison", "versus", " vs ", " vs.", "both projects", "across projects",
    "all projects", "each project", "difference between", "other project",
)
CONFLICT_REQUEST_CUES = ("conflict", "contradict", "disagree", "unresolved")
GENERIC_TOPIC_WORDS = {
    "project", "projects", "confirmed", "confirm", "user", "current", "answer", "short", "sentence",
    "sentences", "one", "two", "three", "our", "we", "please", "what", "which", "is", "are",
}
PROJECT_RE = re.compile(r"\bProject\s+([A-Z][A-Za-z0-9_-]*)")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
QUOTED_IDENT_RE = re.compile(r"'([A-Za-z_][A-Za-z0-9_]*)(?:\.[A-Za-z_][A-Za-z0-9_]*)*'")
ERROR_FILE_RE = re.compile(r"(?:Core/)?([A-Za-z_][A-Za-z0-9_]*)\.cs\(\d+,\d+\): error")
BACKTICK_IDENT_RE = re.compile(r"`([A-Z][A-Za-z0-9_]*)")
DECLARED_TYPE_RE = re.compile(r"\b(?:class|struct|enum|interface|record)\s+([A-Za-z_][A-Za-z0-9_]*)")
FILES_TASK_SUFFIX = "::files"        # as stage6_6_experimental_code_context.files_task_id

last_meta: dict[str, Any] = {}


# ----------------------------------------------------------------------
# Word matching helpers
# ----------------------------------------------------------------------

def project_names(text: str) -> set[str]:
    return {m.lower() for m in PROJECT_RE.findall(text or "")}


def sentences(text: str) -> list[str]:
    return [s for s in SENTENCE_SPLIT_RE.split(" ".join((text or "").split())) if s]


def standing_rule_sentences(text: str) -> list[str]:
    return [s for s in sentences(text) if any(cue in s.lower() for cue in STANDING_CUES)]


def is_standing_rule(text: str) -> bool:
    return bool(standing_rule_sentences(text))


def _topic_words(text: str, names: set[str]) -> set[str]:
    return tokenize(text) - names - GENERIC_TOPIC_WORDS


def _tokens(text: str) -> int:
    return cg.estimate_tokens(text) + ITEM_OVERHEAD_TOKENS


def _usable(rec: dict[str, Any], exclude_exchange_id: str) -> bool:
    return (
        rec.get("origin") == "user"
        and rec.get("exchange_id") != exclude_exchange_id
        and int(rec.get("is_superseded", 0)) == 0
        and rec.get("lifecycle_state", "active") == "active"
        and rec.get("redundancy_status") not in SUPPRESSED_REDUNDANCY_STATUSES
    )


def _excerpt_item(rec: dict[str, Any], picked: list[str], mode: str, as_constraint: bool) -> dict[str, Any]:
    item = dict(rec)
    item["delivered_content"] = " ".join(picked)
    item["delivery_mode"] = mode
    item["delivered_tokens_est"] = cg.estimate_tokens(item["delivered_content"])
    item["original_tokens_est"] = cg.estimate_tokens(rec["original_content"])
    item["transform_id"] = None
    if as_constraint:
        item["original_info_type"] = rec.get("info_type")
        item["info_type"] = "constraint"
    return item


# ----------------------------------------------------------------------
# Rules 4 and 5: pinned excerpts
# ----------------------------------------------------------------------

def _standing_rules(task_records: list[dict[str, Any]], exclude_exchange_id: str) -> list[tuple[dict[str, Any], list[str]]]:
    found = []
    for rec in sorted(task_records, key=lambda r: r["created_at_utc"]):
        if _usable(rec, exclude_exchange_id):
            picked = standing_rule_sentences(rec["original_content"])
            if picked:
                found.append((rec, picked))
    # Keep the newest rules that fit, shown oldest first.
    kept, used = [], 0
    for rec, picked in reversed(found):
        cost = _tokens(" ".join(picked))
        if len(kept) >= STANDING_MAX_RULES or used + cost > STANDING_MAX_TOKENS:
            continue
        kept.append((rec, picked))
        used += cost
    return list(reversed(kept))


def _latest_tool_output(task_records: list[dict[str, Any]], exclude_exchange_id: str) -> str:
    outs = [r for r in task_records if r.get("info_type") == "tool_output" and r.get("exchange_id") != exclude_exchange_id]
    return max(outs, key=lambda r: r["created_at_utc"])["original_content"] if outs else ""


def _declared_types(store: Any, task_id: str) -> set[str]:
    declared: set[str] = set()
    for rec in store.get_all_records():
        if rec["task_id"] == task_id + FILES_TASK_SUFFIX and rec.get("info_type") == "code_file" \
                and int(rec.get("is_superseded", 0)) == 0:
            declared |= set(DECLARED_TYPE_RE.findall(rec["original_content"]))
    return declared


def _spec_targets(feedback: str, declared: set[str], user_backticked: set[str]) -> list[str]:
    if "error" not in feedback.lower():
        return []
    named = set(QUOTED_IDENT_RE.findall(feedback)) | set(ERROR_FILE_RE.findall(feedback))
    named = {n for n in named if len(n) >= 3 and n[0].isupper() and not n.endswith("Tests")}
    first = sorted(n for n in named if n in declared)
    second = sorted(n for n in named if n not in declared and n in user_backticked)
    return first + second


def _spec_excerpts(task_records: list[dict[str, Any]], exclude_exchange_id: str, store: Any,
                   task_id: str) -> tuple[list[tuple[dict[str, Any], list[str]]], list[str]]:
    feedback = _latest_tool_output(task_records, exclude_exchange_id)
    if not feedback:
        return [], []
    users = sorted((r for r in task_records if _usable(r, exclude_exchange_id)), key=lambda r: r["created_at_utc"])
    backticked = {m for r in users for m in BACKTICK_IDENT_RE.findall(r["original_content"])}
    targets = _spec_targets(feedback, _declared_types(store, task_id), backticked)
    picked: list[tuple[dict[str, Any], list[str]]] = []
    used = 0
    for name in targets:
        word = re.compile(r"\b" + re.escape(name) + r"\b")
        mentions = [r for r in users if word.search(r["original_content"])]
        for rec in ([mentions[0], mentions[-1]] if len(mentions) > 1 else mentions):
            if any(rec["record_id"] == p[0]["record_id"] for p in picked):
                continue
            sents = [s for s in sentences(rec["original_content"]) if word.search(s)]
            cost = _tokens(" ".join(sents))
            if len(picked) >= SPEC_MAX_RECORDS or used + cost > SPEC_MAX_TOKENS:
                break
            picked.append((rec, sents))
            used += cost
    return picked, targets


# ----------------------------------------------------------------------
# The wrapper
# ----------------------------------------------------------------------

def select_and_build_context(
    store: Any,
    user_prompt: str,
    task_id: str,
    exclude_exchange_id: str,
    limit: int = DEFAULT_RETRIEVAL_LIMIT,
    token_budget: int = REASONING_CONTEXT_TOKEN_BUDGET,
    cross_task: bool = False,
    must_include_ids: list[str] | None = None,
    incoming_conflicts: list[dict[str, Any]] | None = None,
    superseded_this_turn_ids: list[str] | None = None,
    superseding_record_id: str | None = None,
) -> dict[str, Any]:
    original = cg.select_and_build_context
    wide = original(
        store=store, user_prompt=user_prompt, task_id=task_id, exclude_exchange_id=exclude_exchange_id,
        limit=OVERFETCH, token_budget=10 ** 9, cross_task=cross_task, must_include_ids=must_include_ids,
        incoming_conflicts=incoming_conflicts, superseded_this_turn_ids=superseded_this_turn_ids,
        superseding_record_id=superseding_record_id,
    )
    must = set(must_include_ids or [])
    prompt_lower = " " + " ".join(user_prompt.lower().split()) + " "
    prompt_projects = project_names(user_prompt)
    comparison = len(prompt_projects) >= 2 or any(c in prompt_lower for c in COMPARISON_CUES)
    wants_conflicts = any(c in prompt_lower for c in CONFLICT_REQUEST_CUES)
    prompt_topic = _topic_words(user_prompt, prompt_projects)
    meta: dict[str, Any] = {
        "version": SELECTION_VERSION, "prompt_projects": sorted(prompt_projects), "comparison": comparison,
        "excluded_unrelated_conflicts": [], "excluded_other_project": [], "standing_rules": [],
        "spec_targets": [], "spec_excerpts": [],
    }

    task_records = [r for r in store.get_all_records() if r["task_id"] == task_id]

    # Rules 4 and 5: pinned excerpts, merged per record.
    pinned: dict[str, dict[str, Any]] = {}
    for rec, picked in _standing_rules(task_records, exclude_exchange_id):
        pinned[rec["record_id"]] = {"rec": rec, "sents": list(picked), "mode": "standing_rule"}
        meta["standing_rules"].append({"record_id": rec["record_id"][:8], "sentences": picked})
    specs, targets = _spec_excerpts(task_records, exclude_exchange_id, store, task_id)
    meta["spec_targets"] = targets
    for rec, picked in specs:
        meta["spec_excerpts"].append({"record_id": rec["record_id"][:8], "sentences": picked})
        if rec["record_id"] in pinned:
            entry = pinned[rec["record_id"]]
            order = sentences(rec["original_content"])
            entry["sents"] = [s for s in order if s in set(entry["sents"]) | set(picked)]
        else:
            pinned[rec["record_id"]] = {"rec": rec, "sents": list(picked), "mode": "spec_excerpt"}
    pinned_items = [
        _excerpt_item(e["rec"], e["sents"], e["mode"], as_constraint=(e["mode"] == "standing_rule"))
        for e in pinned.values()
    ]

    # Rules 1 and 2: filter the wide list, keeping its order.
    pool: list[dict[str, Any]] = []
    for item in wide["selected_items"]:
        rid = item["record_id"]
        if rid in pinned:
            continue
        names = project_names(item.get("original_content", ""))
        if prompt_projects and not comparison and names and not (names & prompt_projects) and rid not in must:
            meta["excluded_other_project"].append({"record_id": rid[:8], "projects": sorted(names)})
            continue
        if int(item.get("has_conflict", 0)) == 1 and rid not in must and not wants_conflicts:
            if not (_topic_words(item.get("original_content", ""), names) & prompt_topic):
                meta["excluded_unrelated_conflicts"].append({"record_id": rid[:8], "reason": "no topic word shared with the prompt"})
                continue
        pool.append(item)

    # Both sides of any delivered conflict travel together.
    kept_ids = {i["record_id"] for i in pool}
    seeds = {i["record_id"] for i in pool if int(i.get("has_conflict", 0)) == 1 or i["record_id"] in must}
    for partner in store.get_conflict_partners(seeds) if seeds else []:
        pid = partner["record_id"]
        if pid in kept_ids or pid in pinned or partner.get("exchange_id") == exclude_exchange_id:
            continue
        item = dict(partner)
        item["retrieval_score"] = 99.0
        item["matched_tokens"] = ["conflict_partner"]
        item.update(cg.decide_delivery_form(item, store=store))
        pool.append(item)
        kept_ids.add(pid)

    # Rule 3: refill to the slot limit and token budget.
    selected: list[dict[str, Any]] = []
    used = 0
    regular = 0
    for item in pool:
        protected = int(item.get("has_conflict", 0)) == 1 or item["record_id"] in must
        cost = int(item.get("delivered_tokens_est", cg.estimate_tokens(item["delivered_content"]))) + ITEM_OVERHEAD_TOKENS
        if not protected:
            if regular >= limit:
                continue
            if selected and used + cost > token_budget:
                continue
            regular += 1
        selected.append(item)
        used += cost

    final = pinned_items + selected
    result = dict(wide)
    result["selected_items"] = final
    result["reasoning_messages"] = cg.build_organized_reasoning_channel(
        user_prompt=user_prompt,
        selected_items=final,
        incoming_conflicts=incoming_conflicts,
        historical_superseded_items=wide["historical_superseded_items"],
    )
    gate_meta = dict(wide.get("gate_meta") or {})
    gate_meta["delivered_context_tokens_est"] = sum(
        int(i.get("delivered_tokens_est", 0)) + ITEM_OVERHEAD_TOKENS for i in final)
    gate_meta["selection"] = meta
    result["gate_meta"] = gate_meta
    result["selection_meta"] = meta
    last_meta.clear()
    last_meta.update(meta)
    return result
