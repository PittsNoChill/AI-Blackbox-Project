"""
Selection v2. Wraps stage6_6_experimental_selection (v1); context_gate.py is unchanged.

One change, in how a selected user record is worded in the memory sent:

- A user message over VERBATIM_CHAR_LIMIT (220) characters is delivered as its fact sentences
  (stage7_experimental_analyzer.message_facts), those sharing words with the prompt first, up to
  FACT_MAX_CHARS, shown in their original order. Before, it was cut to its opening ~240 characters,
  so facts in the middle or at the end never reached the model.
- In any user message, a sentence whose every fact has been replaced by a newer active correction
  (same subject, same attribute, different value) is left out. The record itself stays active
  until all its facts are replaced (analyzer v2). This also holds for the pinned rules and spec excerpts
  of v1, and current_text() gives v4 and v5 the same wording.

Everything else is v1: the same candidates, filters, slots, budget, pinned rules and rendering.
The new wording is swapped in for context_gate.decide_delivery_form only for the duration of one
call, so v1's budget counts the delivered sentences.
"""
from __future__ import annotations

import re
from typing import Any

import context_gate as cg
import stage6_6_experimental_selection as sel_v1
from analyzer import tokenize
from config import DEFAULT_RETRIEVAL_LIMIT, REASONING_CONTEXT_TOKEN_BUDGET, VERBATIM_CHAR_LIMIT
from stage7_experimental_analyzer import (
    FactSentence, _sentence_attrs, correction_attrs, list_parts, message_facts, replaces, sentence_subjects, split_sentences,
)

SELECTION_V2_VERSION = "stage7.experimental_selection.v2_1"
FACT_MAX_CHARS = 400
TRANSFORM_TYPE = "fact_sentences_v2"


def _newer_corrections(store: Any, task_id: str) -> list[tuple[str, str, list]]:
    out = []
    for r in store.get_active_records_for_task(task_id=task_id):
        if r.get("origin") != "user":
            continue
        attrs = correction_attrs(r["original_content"])
        if attrs:
            out.append((r["created_at_utc"], r["record_id"], attrs))
    return out


def _replaced(fact: Any, rec: dict[str, Any], newer: list[tuple[str, str, list]]) -> bool:
    if not fact.attrs:
        return False
    return all(
        any(c_at > rec["created_at_utc"] and cid != rec["record_id"] and replaces(n, a)
            for c_at, cid, c_attrs in newer for n in c_attrs)
        for a in fact.attrs
    )


def current_text(rec: dict[str, Any], newer: list[tuple[str, str, list]]) -> str:
    """The message as it was written, without the sentences a newer correction replaced; '' when nothing is left.
    A list item counts as a sentence of its own. Code blocks are left as they are."""
    text = rec["original_content"]
    if not any(c_at > rec["created_at_utc"] and cid != rec["record_id"] for c_at, cid, _ in newer):
        return text
    facts = {f.text: f.attrs for f in message_facts(text)}
    around = [s for s in split_sentences(text) for _ in s.split()]        # for each word, the message sentence it is in
    named = {s: frozenset().union(*(a.subjects for a in facts.get(s, ()))) or sentence_subjects(s) for s in set(around)}
    parts, word, in_code, changed = list_parts(text), 0, False, False
    for i, part in enumerate(parts):
        fences = part.count("```")
        skip, in_code = in_code or fences > 0, in_code ^ (fences % 2 == 1)
        spans = [m.span() for m in re.finditer(r"\S+", part)]
        keep, at, k = "", 0, 0
        for s in split_sentences(part):
            whole, n = around[word + k], len(s.split())
            start, end = spans[k][0], spans[k + n - 1][1]
            k += n
            if skip or s.endswith("?"):
                continue
            attrs = facts.get(whole, ()) if s == whole else _sentence_attrs(s, sentence_subjects(s) or named[whole])
            if _replaced(FactSentence(s, tuple(attrs), False, False), rec, newer):
                keep, at, changed = keep + part[at:start], end, True
        word += len(spans)
        if at:
            left = keep.rstrip() + part[at:] if keep.strip() else part[at:].lstrip()
            empty = re.fullmatch(r"\s*(?:[-*+•]|\d+[.)])?\s*", left)
            parts[i] = "" if empty else left
            if empty and i:
                parts[i - 1] = ""                        # the line break in front of it
    return "".join(parts).strip() if changed else text


class _CurrentTexts:
    """Read view of the store for v1, which pins rules and spec sentences straight from the records."""

    def __init__(self, store: Any, task_id: str, newer: list[tuple[str, str, list]]) -> None:
        self._store, self._task_id, self._newer = store, task_id, newer

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    def get_all_records(self) -> list[dict[str, Any]]:
        return [dict(r, original_content=current_text(r, self._newer))
                if r["task_id"] == self._task_id and r.get("origin") == "user" else r for r in self._store.get_all_records()]


def _make_delivery(original_fn, newer, query_tokens: set[str], meta: dict[str, Any]):
    def deliver(record: dict[str, Any], store: Any) -> dict[str, Any]:
        if record.get("origin") != "user" or int(record.get("is_superseded", 0)) == 1:
            return original_fn(record, store=store)
        original = record["original_content"]
        current = current_text(record, newer)
        dropped = current != original
        if not current:
            return original_fn(record, store=store)
        rid8 = record["record_id"][:8]

        if len(original) <= VERBATIM_CHAR_LIMIT:
            if not dropped:
                return original_fn(record, store=store)
            content, mode, transform_id = current, "verbatim_minus_replaced", None
        else:
            live = list(enumerate(message_facts(current)))
            if not live and not dropped:
                return original_fn(record, store=store)

            def relevance(item: tuple[int, Any]) -> tuple[int, int]:
                i, f = item
                words = tokenize(f.text) | {w for a in f.attrs for w in a.raw}
                return (-len(words & query_tokens), i)

            picked: list[tuple[int, Any]] = []
            used = 0
            for i, f in sorted(live, key=relevance):
                cost = len(f.text) + 1
                if picked and used + cost > FACT_MAX_CHARS:
                    continue
                picked.append((i, f))
                used += cost
            content = " ".join(f.text for i, f in sorted(picked, key=lambda x: x[0])) or current
            if len(content) > FACT_MAX_CHARS:
                content = content[: FACT_MAX_CHARS - 3].rstrip() + "..."
            t_rec = store.get_or_store_transformation(
                source_record_id=record["record_id"],
                transform_type=TRANSFORM_TYPE,
                transformed_content=" ".join(f.text for f in message_facts(original)),
                original_chars=len(original),
            )
            mode, transform_id = "fact_sentences", t_rec["transform_id"]
        if dropped:
            meta["sentences_left_out_as_replaced"].append({"record_id": rid8, "chars": len(original) - len(current)})
        meta["reworded"].append({"record_id": rid8, "mode": mode})
        return {
            "delivered_content": content,
            "delivery_mode": mode,
            "transform_id": transform_id,
            "original_tokens_est": cg.estimate_tokens(original),
            "delivered_tokens_est": cg.estimate_tokens(content),
        }
    return deliver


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
    meta: dict[str, Any] = {"version": SELECTION_V2_VERSION, "reworded": [], "sentences_left_out_as_replaced": []}
    newer = _newer_corrections(store, task_id)
    original_fn = cg.decide_delivery_form
    cg.decide_delivery_form = _make_delivery(original_fn, newer, tokenize(user_prompt), meta)
    try:
        result = sel_v1.select_and_build_context(
            store=_CurrentTexts(store, task_id, newer), user_prompt=user_prompt, task_id=task_id,
            exclude_exchange_id=exclude_exchange_id, limit=limit, token_budget=token_budget, cross_task=cross_task,
            must_include_ids=must_include_ids,
            incoming_conflicts=incoming_conflicts, superseded_this_turn_ids=superseded_this_turn_ids,
            superseding_record_id=superseding_record_id,
        )
    finally:
        cg.decide_delivery_form = original_fn
    selection_meta = dict(result.get("selection_meta") or {})
    selection_meta["v2"] = meta
    result["selection_meta"] = selection_meta
    gate_meta = dict(result.get("gate_meta") or {})
    gate_meta["selection"] = selection_meta
    result["gate_meta"] = gate_meta
    return result
