"""
Selection v3, used for ordinary chat. Wraps selection v2 (stage7_experimental_selection.py), which is unchanged.

One change: a message pinned as a standing rule or spec excerpt (selection v1) used to deliver only
its rule or spec sentences, so other facts in the same message never reached the model ("3 deck
ovens" in the message that also set the nut-free rule). It now also delivers its other fact
sentences that are not replaced by a newer correction, in their original order, up to
PINNED_MAX_CHARS for the item. The pinned sentences are always kept.
"""
from __future__ import annotations

from typing import Any

import context_gate as cg
import stage7_experimental_selection as sel_v2
from config import DEFAULT_RETRIEVAL_LIMIT, REASONING_CONTEXT_TOKEN_BUDGET
from stage6_6_experimental_selection import ITEM_OVERHEAD_TOKENS
from stage7_experimental_analyzer import message_facts, split_sentences

SELECTION_V3_VERSION = "stage7.v3_selection.v3"
PINNED_MODES = ("standing_rule", "spec_excerpt")
PINNED_MAX_CHARS = 400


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
    result = sel_v2.select_and_build_context(
        store=store, user_prompt=user_prompt, task_id=task_id, exclude_exchange_id=exclude_exchange_id,
        limit=limit, token_budget=token_budget, cross_task=cross_task, must_include_ids=must_include_ids,
        incoming_conflicts=incoming_conflicts, superseded_this_turn_ids=superseded_this_turn_ids,
        superseding_record_id=superseding_record_id,
    )
    meta: dict[str, Any] = {"version": SELECTION_V3_VERSION, "pinned_facts_added": []}
    newer = None
    items = []
    changed = False
    for item in result["selected_items"]:
        if item.get("delivery_mode") in PINNED_MODES and item.get("origin") == "user":
            if newer is None:
                newer = sel_v2._newer_corrections(store, task_id)
            pinned = set(split_sentences(item["delivered_content"]))
            extra = [f.text for f in message_facts(item["original_content"])
                     if f.text not in pinned and not sel_v2._replaced(f, item, newer)]
            if extra:
                order = split_sentences(item["original_content"])
                used = sum(len(s) + 1 for s in pinned)
                added = []
                for s in extra:
                    if used + len(s) + 1 > PINNED_MAX_CHARS and used > 0:
                        continue
                    added.append(s)
                    used += len(s) + 1
                if added:
                    keep = pinned | set(added)
                    item = dict(item)
                    item["delivered_content"] = " ".join(s for s in order if s in keep)
                    item["delivered_tokens_est"] = cg.estimate_tokens(item["delivered_content"])
                    meta["pinned_facts_added"].append({"record_id": item["record_id"][:8], "sentences": len(added)})
                    changed = True
        items.append(item)

    selection_meta = dict(result.get("selection_meta") or {})
    selection_meta["v3"] = meta
    result["selection_meta"] = selection_meta
    gate_meta = dict(result.get("gate_meta") or {})
    gate_meta["selection"] = selection_meta
    if changed:
        result["selected_items"] = items
        result["reasoning_messages"] = cg.build_organized_reasoning_channel(
            user_prompt=user_prompt,
            selected_items=items,
            incoming_conflicts=incoming_conflicts,
            historical_superseded_items=result.get("historical_superseded_items"),
        )
        gate_meta["delivered_context_tokens_est"] = sum(
            int(i.get("delivered_tokens_est", 0)) + ITEM_OVERHEAD_TOKENS for i in items)
    result["gate_meta"] = gate_meta
    return result
