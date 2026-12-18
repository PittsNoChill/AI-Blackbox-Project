from datetime import datetime, timezone
import re
import time
from typing import Any

from analyzer import extract_claims, parse_claims_json, tokenize
from blackbox import BlackboxBackend, SUPPRESSED_REDUNDANCY_STATUSES
from config import (
    DEFAULT_RETRIEVAL_LIMIT,
    MIN_RELEVANCE_SCORE,
    REASONING_CONTEXT_TOKEN_BUDGET,
    SUMMARY_MAX_CHARS,
    VERBATIM_CHAR_LIMIT,
)

NEWLINE = chr(10)
SENTENCE_SPLIT_PATTERN = re.compile(r"(?<=[.!?]) +")
MAX_HISTORICAL_SUPERSEDED_ITEMS = 3

TYPE_WEIGHTS = {
    "correction": 3.5,
    "constraint": 3.0,
    "confirmation": 2.5,
    "statement": 2.0,
    "model_response": 0.6,
}

BROAD_SUMMARY_CUES = (
    "summarize", "summary", "overview", "recap", "status",
    "requirements", "everything", "all constraints", "so far", "current plan",
)


def estimate_tokens(text: str) -> int:
    """Fast local token approximation (~4 chars per token) for budget allocation."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def clean_markdown(text: str) -> str:
    """Remove visual markdown formatting while preserving factual text."""
    cleaned = text.replace("**", "").replace("__", "").replace("`", "")
    lines = []
    for raw_line in cleaned.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith("- ") or stripped.startswith("* "):
            stripped = stripped[2:].strip()
        lines.append(stripped)
    return " ".join(lines)


def normalize_for_reasoning(record: dict[str, Any]) -> str:
    """
    Normalize a verbose user statement into concise plain text with extracted
    structured claims appended when present. Original record stays intact in SQLite.
    """
    collapsed = clean_markdown(record["original_content"])
    claims = parse_claims_json(record.get("claims_json"))
    if len(collapsed) > SUMMARY_MAX_CHARS:
        sentences = SENTENCE_SPLIT_PATTERN.split(collapsed)
        selected: list[str] = []
        total = 0
        for sent in sentences:
            if total + len(sent) + 1 > SUMMARY_MAX_CHARS and selected:
                break
            selected.append(sent)
            total += len(sent) + 1
        collapsed = " ".join(selected)
        if len(collapsed) > SUMMARY_MAX_CHARS:
            collapsed = collapsed[: SUMMARY_MAX_CHARS - 3].rstrip() + "..."

    if claims:
        claim_pairs = ", ".join(f"{k}={v}" for k, v in sorted(claims.items()))
        return f"{collapsed} [claims: {claim_pairs}]"
    return collapsed


def summarize_model_response(text: str, max_chars: int = SUMMARY_MAX_CHARS) -> str:
    """
    Deterministically compress a verbose model reply into a short summary
    preserving its lead conclusion and key open question, stripping filler.
    """
    cleaned = clean_markdown(text)
    if len(cleaned) <= max_chars:
        return cleaned

    sentences = [s.strip() for s in SENTENCE_SPLIT_PATTERN.split(cleaned) if s.strip()]
    if not sentences:
        return cleaned[: max_chars - 3].rstrip() + "..."

    picked: list[str] = [sentences[0]]
    used = len(sentences[0])

    question_sentences = [s for s in sentences[1:] if s.endswith("?")]
    if question_sentences:
        q_sent = question_sentences[0]
        if used + len(q_sent) + 14 <= max_chars:
            picked.append("Open question: " + q_sent)
            used += len(q_sent) + 15
    elif len(sentences) > 1:
        next_sent = sentences[1]
        if used + len(next_sent) + 1 <= max_chars:
            picked.append(next_sent)

    summary = " ".join(picked)
    if len(summary) > max_chars:
        summary = summary[: max_chars - 3].rstrip() + "..."
    return summary


def collect_active_confirmed_claims(records: list[dict[str, Any]]) -> dict[str, set[str]]:
    """
    Gather all active claim values from confirmed user/external records in the task
    (excluding suppressed duplicates) to detect stale unverified model echoes.
    """
    active_claims: dict[str, set[str]] = {}
    for rec in records:
        if rec["origin"] not in ("user", "external"):
            continue
        if rec.get("redundancy_status") in SUPPRESSED_REDUNDANCY_STATUSES:
            continue
        if rec.get("info_type") in ("question", "boilerplate"):
            continue
        claims = parse_claims_json(rec.get("claims_json"))
        for key, val in claims.items():
            active_claims.setdefault(key, set()).add(val)
    return active_claims


def is_stale_model_echo(
    record: dict[str, Any],
    active_user_claims: dict[str, set[str]],
) -> tuple[bool, str]:
    """
    Detect whether an unverified model reply echoes an older claim value
    that no longer matches any active confirmed user claim.
    """
    if record["origin"] != "model" or not active_user_claims:
        return False, ""
    model_claims = extract_claims(record["original_content"])
    for key, model_val in model_claims.items():
        if key in active_user_claims and model_val not in active_user_claims[key]:
            expected = "/".join(sorted(active_user_claims[key]))
            return True, f"{key}={model_val} conflicts with active user claim {key}={expected}"
    return False, ""


def compute_recency_bonus(created_at_utc: str, now_dt: datetime) -> float:
    """Small recency tie-breaker (up to +1.0 for fresh records, decaying over 30 days)."""
    try:
        rec_dt = datetime.fromisoformat(created_at_utc)
        age_hours = max(0.0, (now_dt - rec_dt).total_seconds() / 3600.0)
        return round(max(0.0, 1.0 - (age_hours / (24.0 * 30.0))), 3)
    except ValueError:
        return 0.0


def decide_delivery_form(
    record: dict[str, Any],
    store: BlackboxBackend,
) -> dict[str, Any]:
    """
    Decide whether to deliver a record unchanged (verbatim) or transformed
    (normalized or summarized). Every transformation is persisted in SQLite
    and traceable back to source_record_id.
    """
    original = record["original_content"]
    orig_len = len(original)

    if record["origin"] == "model":
        if orig_len <= VERBATIM_CHAR_LIMIT:
            delivered = clean_markdown(original)
            delivery_mode = "verbatim"
            transform_id = None
        else:
            delivered = summarize_model_response(original, max_chars=SUMMARY_MAX_CHARS)
            t_rec = store.get_or_store_transformation(
                source_record_id=record["record_id"],
                transform_type="summary",
                transformed_content=delivered,
                original_chars=orig_len,
            )
            delivery_mode = "summarized"
            transform_id = t_rec["transform_id"]
    elif orig_len <= VERBATIM_CHAR_LIMIT:
        delivered = original.strip()
        delivery_mode = "verbatim"
        transform_id = None
    else:
        delivered = normalize_for_reasoning(record)
        t_rec = store.get_or_store_transformation(
            source_record_id=record["record_id"],
            transform_type="normalized",
            transformed_content=delivered,
            original_chars=orig_len,
        )
        delivery_mode = "normalized"
        transform_id = t_rec["transform_id"]

    return {
        "delivered_content": delivered,
        "delivery_mode": delivery_mode,
        "transform_id": transform_id,
        "original_tokens_est": estimate_tokens(original),
        "delivered_tokens_est": estimate_tokens(delivered),
    }


def classify_section(item: dict[str, Any]) -> str:
    if int(item.get("has_conflict", 0)) == 1:
        return "FLAGGED CONTRADICTIONS"
    if item["origin"] == "model":
        return "PRIOR MODEL NOTES (UNVERIFIED)"
    if item.get("info_type") in ("correction", "constraint", "confirmation"):
        return "ACTIVE CONSTRAINTS & DECISIONS"
    return "RELEVANT TASK CONTEXT"


def build_organized_reasoning_channel(
    user_prompt: str,
    selected_items: list[dict[str, Any]],
    incoming_conflicts: list[dict[str, Any]] | None = None,
    historical_superseded_items: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """
    Build the clean, organized Reasoning Channel message sent to Ollama.
    Identical to Stage 5.1 \u2014 zero lifecycle or management metadata enters here.
    """
    historical_items = historical_superseded_items or []
    if not selected_items and not incoming_conflicts and not historical_items:
        return [{"role": "user", "content": user_prompt}]

    any_conflict = bool(incoming_conflicts) or any(
        int(item.get("has_conflict", 0)) == 1 for item in selected_items
    )

    lines = [
        "Selected context from local adaptive memory (each item is traceable via source_id).",
        "Treat origin=user items as confirmed user input; treat origin=model items as unverified prior model notes.",
    ]
    if any_conflict:
        lines.append(
            "IMPORTANT: Items under [FLAGGED CONTRADICTIONS] conflict. "
            "Do NOT silently pick one; point out the conflict and ask the user to clarify."
        )
    if historical_items:
        lines.append(
            "IMPORTANT: Items under [HISTORICAL CONTEXT (SUPERSEDED BY THIS TURN - NOT CURRENT)] "
            "are outdated records being replaced by the user's current correction. "
            "Use them ONLY to understand what changed; NEVER treat them as current active values."
        )
    lines.append("")

    section_order = [
        "FLAGGED CONTRADICTIONS",
        "ACTIVE CONSTRAINTS & DECISIONS",
        "RELEVANT TASK CONTEXT",
        "PRIOR MODEL NOTES (UNVERIFIED)",
    ]

    grouped: dict[str, list[dict[str, Any]]] = {name: [] for name in section_order}
    for item in selected_items:
        grouped[classify_section(item)].append(item)

    counter = 1
    for sec_name in section_order:
        items = grouped[sec_name]
        if not items:
            continue
        lines.append(f"=== {sec_name} ===")
        for item in items:
            flags: list[str] = []
            if int(item.get("version", 1)) > 1:
                flags.append(f"CORRECTED v{item['version']}")
            if int(item.get("reinforcement_count", 0)) > 0:
                flags.append(f"REINFORCED x{item['reinforcement_count']}")
            if int(item.get("has_conflict", 0)) == 1:
                flags.append("CONFLICT FLAGGED")
            flag_str = (" | flags=" + ",".join(flags)) if flags else ""

            header = (
                f"[{counter}] source_id={item['record_id'][:8]} | "
                f"delivery={item['delivery_mode']} | "
                f"origin={item['origin']} | "
                f"type={item['info_type']} | "
                f"status={item['epistemic_status']}"
                f"{flag_str}"
            )
            lines.append(header)
            lines.append(item["delivered_content"])
            lines.append("")
            counter += 1

    if historical_items:
        lines.append("=== HISTORICAL CONTEXT (SUPERSEDED BY THIS TURN - NOT CURRENT) ===")
        for item in historical_items:
            flags = ["SUPERSEDED BY THIS TURN"]
            if int(item.get("reinforcement_count", 0)) > 0:
                flags.append(f"WAS REINFORCED x{item['reinforcement_count']}")
            sup_by = str(item.get("superseded_by_id") or "")[:8]
            sup_str = f" | superseded_by={sup_by}" if sup_by else ""

            header = (
                f"[{counter}] source_id={item['record_id'][:8]} | "
                f"time={item['created_at_utc']} | "
                f"delivery={item['delivery_mode']} | "
                f"origin={item['origin']} | "
                f"type={item['info_type']} | "
                f"status=superseded_historical"
                f"{sup_str} | "
                f"flags={','.join(flags)}"
            )
            lines.append(header)
            lines.append(item["delivered_content"])
            lines.append("")
            counter += 1

    system_context = NEWLINE.join(lines).strip()
    return [
        {"role": "system", "content": system_context},
        {"role": "user", "content": user_prompt},
    ]


def select_and_build_context(
    store: BlackboxBackend,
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
    """
    Stage 5.1 / 6.1 Adaptive Context Gate pipeline.
    Selection, scoring, budgeting, and Reasoning Channel formatting are unchanged
    from Stage 5.1; Stage 6.1 only records per-record exclusion reasons in Management output.
    """
    t0 = time.perf_counter()
    query_tokens = tokenize(user_prompt)
    query_lower = " ".join(user_prompt.lower().split())
    is_broad_query = any(cue in query_lower for cue in BROAD_SUMMARY_CUES)
    must_ids = set(must_include_ids or [])
    now_dt = datetime.now(timezone.utc)

    fetch_task = None if cross_task else task_id
    fetched = store.get_candidate_records(
        task_id=fetch_task,
        exclude_exchange_id=exclude_exchange_id,
    )
    candidates = fetched["records"]
    active_user_claims = collect_active_confirmed_claims(candidates)

    filtered_counts: dict[str, int] = {
        "other_task": int(fetched["excluded_other_task_count"]),
        "suppressed_redundancy": 0,
        "low_value_question": 0,
        "stale_model_echo": 0,
        "below_threshold": 0,
        "over_token_budget": 0,
    }
    excluded_records: list[dict[str, Any]] = []
    stale_echo_details: list[dict[str, str]] = []
    scored_candidates: list[dict[str, Any]] = []

    for rec in candidates:
        rid = rec["record_id"]
        forced = rid in must_ids
        rec_state = rec.get("lifecycle_state", "active")

        if not forced and rec.get("redundancy_status") in SUPPRESSED_REDUNDANCY_STATUSES:
            filtered_counts["suppressed_redundancy"] += 1
            excluded_records.append(
                {
                    "record_id": rid,
                    "lifecycle_state": rec_state,
                    "reason": "suppressed_redundancy",
                    "detail": f"redundancy_status={rec.get('redundancy_status')}",
                }
            )
            continue

        if not forced and rec.get("info_type") == "question":
            filtered_counts["low_value_question"] += 1
            excluded_records.append(
                {
                    "record_id": rid,
                    "lifecycle_state": rec_state,
                    "reason": "low_value_question",
                    "detail": "prior question excluded from active reasoning",
                }
            )
            continue

        stale, stale_reason = is_stale_model_echo(rec, active_user_claims)
        if not forced and stale:
            filtered_counts["stale_model_echo"] += 1
            stale_echo_details.append({"record_id": rid[:8], "reason": stale_reason})
            excluded_records.append(
                {
                    "record_id": rid,
                    "lifecycle_state": rec_state,
                    "reason": "stale_model_echo",
                    "detail": stale_reason,
                }
            )
            continue

        content_tokens = tokenize(rec["original_content"])
        matched_tokens = sorted(query_tokens.intersection(content_tokens))
        overlap_ratio = (len(matched_tokens) / len(query_tokens)) if query_tokens else 0.0

        rec_claims = parse_claims_json(rec.get("claims_json"))
        claim_match_bonus = 0.0
        for key in rec_claims:
            key_words = set(key.split("_"))
            if key_words.intersection(query_tokens):
                claim_match_bonus += 2.0

        task_bonus = 2.5 if rec["task_id"] == task_id else -2.0
        origin_bonus = 2.5 if rec["origin"] in ("user", "external") else 0.0
        type_bonus = TYPE_WEIGHTS.get(rec.get("info_type", "statement"), 1.0)
        reinforce_bonus = min(3.0, int(rec.get("reinforcement_count", 0)) * 0.9)
        conflict_bonus = 4.0 if int(rec.get("has_conflict", 0)) == 1 else 0.0
        recency_bonus = compute_recency_bonus(rec["created_at_utc"], now_dt)
        broad_bonus = (
            2.0
            if is_broad_query
            and rec["origin"] in ("user", "external")
            and rec["task_id"] == task_id
            else 0.0
        )
        forced_bonus = 10.0 if forced else 0.0

        if not forced and not matched_tokens and claim_match_bonus == 0.0 and broad_bonus == 0.0:
            filtered_counts["below_threshold"] += 1
            excluded_records.append(
                {
                    "record_id": rid,
                    "lifecycle_state": rec_state,
                    "reason": "below_threshold",
                    "detail": "no lexical or claim overlap with prompt",
                }
            )
            continue

        raw_score = (
            (overlap_ratio * 10.0)
            + claim_match_bonus
            + task_bonus
            + origin_bonus
            + type_bonus
            + reinforce_bonus
            + conflict_bonus
            + recency_bonus
            + broad_bonus
            + forced_bonus
        ) * float(rec.get("priority_score", 1.0))

        if not forced and rec["origin"] == "model" and overlap_ratio < 0.25 and not is_broad_query:
            filtered_counts["below_threshold"] += 1
            excluded_records.append(
                {
                    "record_id": rid,
                    "lifecycle_state": rec_state,
                    "reason": "below_threshold",
                    "detail": f"model overlap_ratio={round(overlap_ratio, 3)} below 0.25",
                    "retrieval_score": round(raw_score, 3),
                }
            )
            continue

        score = round(raw_score, 3)
        if not forced and score < MIN_RELEVANCE_SCORE:
            filtered_counts["below_threshold"] += 1
            excluded_records.append(
                {
                    "record_id": rid,
                    "lifecycle_state": rec_state,
                    "reason": "below_threshold",
                    "detail": f"score={score} below min={MIN_RELEVANCE_SCORE}",
                    "retrieval_score": score,
                }
            )
            continue

        enriched = dict(rec)
        enriched["retrieval_score"] = score
        enriched["matched_tokens"] = matched_tokens
        scored_candidates.append(enriched)

    scored_candidates.sort(
        key=lambda r: (
            1 if int(r.get("has_conflict", 0)) == 1 or r["record_id"] in must_ids else 0,
            r["retrieval_score"],
            r["created_at_utc"],
        ),
        reverse=True,
    )

    shortlist = scored_candidates[:limit]
    for dropped in scored_candidates[limit:]:
        excluded_records.append(
            {
                "record_id": dropped["record_id"],
                "lifecycle_state": dropped.get("lifecycle_state", "active"),
                "reason": "over_retrieval_limit",
                "detail": f"ranked beyond limit={limit}",
                "retrieval_score": dropped.get("retrieval_score"),
            }
        )

    shortlist_ids = {r["record_id"] for r in shortlist}
    conflict_seeds = {
        r["record_id"]
        for r in shortlist
        if int(r.get("has_conflict", 0)) == 1 or r["record_id"] in must_ids
    }
    for partner in store.get_conflict_partners(conflict_seeds):
        pid = partner["record_id"]
        if pid not in shortlist_ids and partner["exchange_id"] != exclude_exchange_id:
            partner_item = dict(partner)
            partner_item["retrieval_score"] = 99.0
            partner_item["matched_tokens"] = ["conflict_partner"]
            shortlist.append(partner_item)
            shortlist_ids.add(pid)

    selected_items: list[dict[str, Any]] = []
    tokens_used = 0
    raw_tokens_of_selected = 0
    raw_tokens_of_candidates = sum(estimate_tokens(r["original_content"]) for r in candidates)
    verbatim_count = 0
    transformed_count = 0

    for item in shortlist:
        delivery = decide_delivery_form(item, store=store)
        item_tokens = delivery["delivered_tokens_est"] + 18
        is_protected = int(item.get("has_conflict", 0)) == 1 or item["record_id"] in must_ids

        model_notes_already = sum(1 for x in selected_items if x["origin"] == "model")
        if item["origin"] == "model" and model_notes_already >= 1 and not is_protected:
            filtered_counts["over_token_budget"] += 1
            excluded_records.append(
                {
                    "record_id": item["record_id"],
                    "lifecycle_state": item.get("lifecycle_state", "active"),
                    "reason": "over_token_budget",
                    "detail": "capped to 1 prior model note",
                    "retrieval_score": item.get("retrieval_score"),
                }
            )
            continue

        if not is_protected and selected_items and (tokens_used + item_tokens > token_budget):
            filtered_counts["over_token_budget"] += 1
            excluded_records.append(
                {
                    "record_id": item["record_id"],
                    "lifecycle_state": item.get("lifecycle_state", "active"),
                    "reason": "over_token_budget",
                    "detail": f"exceeded token_budget={token_budget}",
                    "retrieval_score": item.get("retrieval_score"),
                }
            )
            continue

        final_item = dict(item)
        final_item.update(delivery)
        selected_items.append(final_item)
        tokens_used += item_tokens
        raw_tokens_of_selected += delivery["original_tokens_est"]
        if delivery["delivery_mode"] == "verbatim":
            verbatim_count += 1
        else:
            transformed_count += 1

    store.mark_records_accessed([item["record_id"] for item in selected_items])

    historical_superseded_items: list[dict[str, Any]] = []
    historical_skipped = 0
    if superseded_this_turn_ids and superseding_record_id:
        raw_superseded = store.get_records_by_ids(superseded_this_turn_ids)
        for rec in raw_superseded:
            if (
                int(rec.get("is_superseded", 0)) != 1
                or rec.get("superseded_by_id") != superseding_record_id
                or rec.get("task_id") != task_id
                or rec.get("exchange_id") == exclude_exchange_id
                or rec.get("origin") not in ("user", "external")
                or rec.get("info_type") in ("question", "boilerplate")
                or rec.get("redundancy_status") in SUPPRESSED_REDUNDANCY_STATUSES
            ):
                historical_skipped += 1
                continue

            if len(historical_superseded_items) >= MAX_HISTORICAL_SUPERSEDED_ITEMS:
                historical_skipped += 1
                continue

            delivery = decide_delivery_form(rec, store=store)
            hist_item = dict(rec)
            hist_item.update(delivery)
            hist_item["is_superseded_historical"] = True
            historical_superseded_items.append(hist_item)
            if delivery["delivery_mode"] == "verbatim":
                verbatim_count += 1
            else:
                transformed_count += 1

    reasoning_messages = build_organized_reasoning_channel(
        user_prompt=user_prompt,
        selected_items=selected_items,
        incoming_conflicts=incoming_conflicts,
        historical_superseded_items=historical_superseded_items,
    )

    delivered_system_tokens = (
        estimate_tokens(reasoning_messages[0]["content"])
        if len(reasoning_messages) > 1
        else 0
    )
    gate_elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

    savings_vs_candidates_pct = (
        round((1.0 - (delivered_system_tokens / raw_tokens_of_candidates)) * 100, 1)
        if raw_tokens_of_candidates > 0
        else 0.0
    )

    gate_meta = {
        "gate_elapsed_ms": gate_elapsed_ms,
        "task_scope": "all_tasks" if cross_task else task_id,
        "token_budget": token_budget,
        "candidates_scanned": len(candidates),
        "selected_count": len(selected_items),
        "selected_record_ids": [r["record_id"] for r in selected_items],
        "superseded_historical_count": len(historical_superseded_items),
        "superseded_historical_ids": [r["record_id"] for r in historical_superseded_items],
        "superseded_historical_skipped": historical_skipped,
        "verbatim_count": verbatim_count,
        "transformed_count": transformed_count,
        "filtered_counts": filtered_counts,
        "stale_echo_details": stale_echo_details,
        "query_tokens": sorted(query_tokens),
        "raw_candidate_tokens_est": raw_tokens_of_candidates,
        "raw_selected_tokens_est": raw_tokens_of_selected,
        "delivered_context_tokens_est": delivered_system_tokens,
        "context_reduction_pct": savings_vs_candidates_pct,
        "cache_hits": fetched["cache_hits"],
        "cache_misses": fetched["cache_misses"],
    }

    return {
        "reasoning_messages": reasoning_messages,
        "selected_items": selected_items,
        "historical_superseded_items": historical_superseded_items,
        "excluded_records": excluded_records,
        "gate_meta": gate_meta,
    }
