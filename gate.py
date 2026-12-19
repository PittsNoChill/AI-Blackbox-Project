import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from analyzer import analyze_incoming_message
from blackbox import BlackboxBackend, SQLiteBlackbox
from config import (
    DEFAULT_MODEL,
    DEFAULT_RETRIEVAL_LIMIT,
    DEFAULT_TASK_ID,
    EXCHANGE_LOG_FILE,
    LOGS_DIR,
    REASONING_CONTEXT_TOKEN_BUDGET,
)
from context_gate import select_and_build_context
from config import GATE_PROFILE

# Which version of the gate to use, see config.py. Each one wraps the one before it; "core" keeps the functions imported above.
if GATE_PROFILE == "stage6_6_ec":
    from stage6_6_experimental_analyzer import experimental_analyze_incoming_message as analyze_incoming_message  # noqa: F811
    from stage6_6_experimental_selection import select_and_build_context  # noqa: F811
elif GATE_PROFILE == "stage7_v2":
    # v2: wraps the add-ons above.
    from stage7_experimental_analyzer import analyze_incoming_message_v2 as analyze_incoming_message  # noqa: F811
    from stage7_experimental_selection import select_and_build_context  # noqa: F811
elif GATE_PROFILE == "stage7_v4":
    # v4: coding memory (reference filing, decision items) over v2.
    from stage7_v4_coding_memory import analyze_incoming_message_v4 as analyze_incoming_message  # noqa: F811
    from stage7_v4_coding_memory import select_and_build_context  # noqa: F811
elif GATE_PROFILE == "stage7_v5":
    # v5: follow-up turns over v4.
    from stage7_v4_coding_memory import analyze_incoming_message_v4 as analyze_incoming_message  # noqa: F811
    from stage7_v5_followup import select_and_build_context  # noqa: F811
elif GATE_PROFILE == "stage7_v6":
    # v6: keep by default with a running window, for chat. Coding turns go to v5.
    from stage7_v4_coding_memory import analyze_incoming_message_v4 as analyze_incoming_message  # noqa: F811
    from stage7_v6_window import select_and_build_context  # noqa: F811
elif GATE_PROFILE == "stage7_v7":
    # v7: v6 with far less text, for chat. Coding turns go to v5.
    from stage7_v4_coding_memory import analyze_incoming_message_v4 as analyze_incoming_message  # noqa: F811
    from stage7_v7_light import select_and_build_context  # noqa: F811
elif GATE_PROFILE == "stage7_v8":
    # v8: one selection for chat and coding.
    from stage7_v4_coding_memory import analyze_incoming_message_v4 as analyze_incoming_message  # noqa: F811
    from stage7_v8_one import select_and_build_context  # noqa: F811
elif GATE_PROFILE != "core":
    raise ValueError(f"Unknown GATE_PROFILE {GATE_PROFILE!r}; use 'stage7_v8', 'stage7_v7', 'stage7_v6', 'stage7_v5', 'stage7_v4', 'stage7_v2', 'stage6_6_ec' or 'core'.")
from lifecycle import LifecycleManager
if GATE_PROFILE in ("stage7_v2", "stage7_v4", "stage7_v5", "stage7_v6", "stage7_v7", "stage7_v8"):
    from stage7_experimental_lifecycle import ChangeOnlyLifecycleManager as LifecycleManager  # noqa: F811
from ollama_client import send_chat


def append_exchange_log(record: dict[str, Any], log_file: Path = EXCHANGE_LOG_FILE) -> Path:
    """
    Appends one immutable JSON record to the exchange log.
    Uses print(..., file=handle) to guarantee a real line break after every record.
    """
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("a", encoding="utf-8") as handle:
        print(json.dumps(record, ensure_ascii=False), file=handle)
    return log_file


def process_prompt(
    user_prompt: str,
    model: str = DEFAULT_MODEL,
    bypass: bool = False,
    task_id: str = DEFAULT_TASK_ID,
    retrieval_limit: int = DEFAULT_RETRIEVAL_LIMIT,
    token_budget: int = REASONING_CONTEXT_TOKEN_BUDGET,
    cross_task: bool = False,
    blackbox: BlackboxBackend | None = None,
    log_file: Path = EXCHANGE_LOG_FILE,
) -> dict[str, Any]:
    """
    Two-channel exchange across Components A, B, and C with Stage 6.1/6.2
    observational lifecycle instrumentation (strictly Management Channel only).
    """
    exchange_id = str(uuid.uuid4())
    timestamp_utc = datetime.now(timezone.utc).isoformat()
    management_notes: list[str] = []
    selected_items: list[dict[str, Any]] = []
    historical_superseded_items: list[dict[str, Any]] = []
    excluded_records: list[dict[str, Any]] = []
    rerequested_matches: list[dict[str, Any]] = []
    analysis_summary: dict[str, Any] = {}
    lifecycle_summary: dict[str, Any] = {}
    gate_meta: dict[str, Any] = {
        "gate_elapsed_ms": 0.0,
        "task_scope": task_id,
        "token_budget": token_budget,
        "candidates_scanned": 0,
        "selected_count": 0,
        "selected_record_ids": [],
        "superseded_historical_count": 0,
        "superseded_historical_ids": [],
        "superseded_historical_skipped": 0,
        "verbatim_count": 0,
        "transformed_count": 0,
        "filtered_counts": {},
        "stale_echo_details": [],
        "query_tokens": [],
        "raw_candidate_tokens_est": 0,
        "raw_selected_tokens_est": 0,
        "delivered_context_tokens_est": 0,
        "context_reduction_pct": 0.0,
        "cache_hits": 0,
        "cache_misses": 0,
    }
    stored_ids: dict[str, Any] = {
        "user_record_id": None,
        "model_record_id": None,
        "relationship_ids": [],
        "superseded_ids": [],
        "cascaded_model_superseded_ids": [],
        "contradicted_ids": [],
        "reinforced_id": None,
    }

    if bypass:
        mode = "bypass"
        reasoning_messages = [{"role": "user", "content": user_prompt}]
        management_notes.append(
            "Direct bypass enabled: skipped blackbox analysis, adaptive gating, lifecycle logging, and storage."
        )
    else:
        mode = "gated"
        store = blackbox if blackbox is not None else SQLiteBlackbox()
        lifecycle_mgr = LifecycleManager(store)

        t_analyze = time.perf_counter()
        active_task_records = store.get_active_records_for_task(task_id=task_id)
        analysis = analyze_incoming_message(
            content=user_prompt,
            origin="user",
            active_same_task_records=active_task_records,
        )
        analysis_elapsed_ms = round((time.perf_counter() - t_analyze) * 1000, 2)
        management_notes.extend(analysis["notes"])

        user_record = store.store_record(
            exchange_id=exchange_id,
            original_content=user_prompt,
            source="cli_prompt",
            origin="user",
            info_type=analysis["info_type"],
            epistemic_status="confirmed",
            task_id=task_id,
            priority_score=analysis["priority_score"],
            version=analysis["version"],
            content_hash=analysis["content_hash"],
            normalized_content=analysis["normalized_content"],
            redundancy_status=analysis["redundancy_status"],
            has_conflict=analysis["has_conflict"],
            claims=analysis["claims"],
        )
        uid = user_record["record_id"]
        stored_ids["user_record_id"] = uid

        user_related_ids: list[str] = []
        user_rel_ids: list[str] = []

        if analysis["duplicate_of_id"] and analysis["duplicate_relation"]:
            rel_id = store.add_relationship(
                from_record_id=uid,
                to_record_id=analysis["duplicate_of_id"],
                relation_type=analysis["duplicate_relation"],
            )
            stored_ids["relationship_ids"].append(rel_id)
            user_related_ids.append(analysis["duplicate_of_id"])
            user_rel_ids.append(rel_id)

        if analysis["reinforce_target_id"]:
            target_id = analysis["reinforce_target_id"]
            store.reinforce_record(target_id)
            rel_id = store.add_relationship(
                from_record_id=uid,
                to_record_id=target_id,
                relation_type="reinforces",
            )
            stored_ids["reinforced_id"] = target_id
            stored_ids["relationship_ids"].append(rel_id)
            user_related_ids.append(target_id)
            user_rel_ids.append(rel_id)
            store.log_management_event(
                event_type="constraint_reinforced",
                details={"source_record_id": uid, "target_record_id": target_id},
                exchange_id=exchange_id,
            )

        must_include_ids: list[str] = []
        for conflict in analysis["contradictions"]:
            cid = conflict["record_id"]
            store.flag_conflict(cid)
            rel_id = store.add_relationship(
                from_record_id=uid,
                to_record_id=cid,
                relation_type="contradicts",
            )
            stored_ids["contradicted_ids"].append(cid)
            stored_ids["relationship_ids"].append(rel_id)
            user_related_ids.append(cid)
            user_rel_ids.append(rel_id)
            must_include_ids.append(cid)
            store.log_management_event(
                event_type="contradiction_detected",
                details={
                    "new_record_id": uid,
                    "existing_record_id": cid,
                    "reason": conflict["reason"],
                },
                exchange_id=exchange_id,
            )

        for target in analysis["supersede_targets"]:
            old_id = target["record_id"]
            cascaded = store.supersede_record(old_record_id=old_id, new_record_id=uid)
            rel_id = store.add_relationship(
                from_record_id=uid,
                to_record_id=old_id,
                relation_type="supersedes",
            )
            stored_ids["superseded_ids"].append(old_id)
            stored_ids["cascaded_model_superseded_ids"].extend(cascaded)
            stored_ids["relationship_ids"].append(rel_id)
            user_related_ids.append(old_id)
            user_rel_ids.append(rel_id)
            store.log_management_event(
                event_type="record_superseded",
                details={
                    "new_record_id": uid,
                    "old_record_id": old_id,
                    "cascaded_model_ids": cascaded,
                    "reason": target["reason"],
                },
                exchange_id=exchange_id,
            )
            lifecycle_mgr.record_supersession(
                old_record_id=old_id,
                new_record_id=uid,
                exchange_id=exchange_id,
                reason=target["reason"],
                relationship_id=rel_id,
                cascaded_model_ids=cascaded,
            )

        lifecycle_mgr.record_retention(
            record=user_record,
            exchange_id=exchange_id,
            reason=f"retained_user_{analysis['info_type']}:{analysis['redundancy_status']}",
            related_record_ids=user_related_ids,
            relationship_ids=user_rel_ids,
        )

        analysis_summary = {
            "analysis_elapsed_ms": analysis_elapsed_ms,
            "info_type": analysis["info_type"],
            "redundancy_status": analysis["redundancy_status"],
            "version": analysis["version"],
            "has_conflict": bool(analysis["has_conflict"]),
            "claims": analysis["claims"],
            "reinforced_id": stored_ids["reinforced_id"],
            "contradictions": analysis["contradictions"],
            "supersede_targets": analysis["supersede_targets"],
            "notes": analysis["notes"],
        }

        gated = select_and_build_context(
            store=store,
            user_prompt=user_prompt,
            task_id=task_id,
            exclude_exchange_id=exchange_id,
            limit=retrieval_limit,
            token_budget=token_budget,
            cross_task=cross_task,
            must_include_ids=must_include_ids,
            incoming_conflicts=analysis["contradictions"],
            superseded_this_turn_ids=stored_ids["superseded_ids"],
            superseding_record_id=uid,
        )
        reasoning_messages = gated["reasoning_messages"]
        selected_items = gated["selected_items"]
        historical_superseded_items = gated["historical_superseded_items"]
        excluded_records = gated["excluded_records"]
        gate_meta = {**gated["gate_meta"], "gate_profile": GATE_PROFILE}
        if "selection_meta" in gated:
            gate_meta["selection_meta"] = gated["selection_meta"]

        store.log_management_event(
            event_type="adaptive_gate_executed",
            details=gate_meta,
            exchange_id=exchange_id,
        )

        decision_counts = lifecycle_mgr.record_context_decisions(
            exchange_id=exchange_id,
            user_record_id=uid,
            selected_items=selected_items,
            historical_superseded_items=historical_superseded_items,
            excluded_records=excluded_records,
        )
        delivered_ids = {r["record_id"] for r in selected_items} | {
            r["record_id"] for r in historical_superseded_items
        }
        rerequested_matches = lifecycle_mgr.detect_post_removal_rerequests(
            exchange_id=exchange_id,
            task_id=task_id,
            user_record_id=uid,
            user_prompt=user_prompt,
            info_type=analysis["info_type"],
            delivered_record_ids=delivered_ids,
            superseded_this_turn_ids=set(stored_ids["superseded_ids"]),
        )
        genuine_unmet = [
            m for m in rerequested_matches if m.get("classification") == "genuine_unmet_rerequest"
        ]
        satisfied_refs = [
            m for m in rerequested_matches if m.get("classification") == "satisfied_historical_reference"
        ]
        ambiguous_refs = [
            m for m in rerequested_matches if m.get("classification") == "ambiguous_reference"
        ]
        lifecycle_summary = {
            **decision_counts,
            "rerequest_signals_total": len(rerequested_matches),
            "rerequested_removed_count": len(genuine_unmet),
            "rerequested_removed_ids": [m["record_id"] for m in genuine_unmet],
            "rerequest_classifications": {
                "satisfied_historical_reference": len(satisfied_refs),
                "genuine_unmet_rerequest": len(genuine_unmet),
                "ambiguous_reference": len(ambiguous_refs),
            },
            "rerequest_details": rerequested_matches,
        }

    result = send_chat(messages=reasoning_messages, model=model)

    if not bypass:
        model_record = store.store_record(
            exchange_id=exchange_id,
            original_content=result["assistant_content"],
            source=f"ollama:{result['model']}",
            origin="model",
            info_type="model_response",
            epistemic_status="uncertain",
            task_id=task_id,
            priority_score=0.6,
            redundancy_status="unique",
        )
        rel_id = store.add_relationship(
            from_record_id=model_record["record_id"],
            to_record_id=stored_ids["user_record_id"],
            relation_type="response_to",
        )
        stored_ids["model_record_id"] = model_record["record_id"]
        stored_ids["relationship_ids"].append(rel_id)
        store.log_management_event(
            event_type="exchange_stored",
            details={"task_id": task_id, **stored_ids},
            exchange_id=exchange_id,
        )

        lifecycle_mgr.record_retention(
            record=model_record,
            exchange_id=exchange_id,
            reason="retained_model_response_uncertain",
            related_record_ids=[stored_ids["user_record_id"]],
            relationship_ids=[rel_id],
        )
        turn_outcome = lifecycle_mgr.record_turn_outcome(
            exchange_id=exchange_id,
            task_id=task_id,
            telemetry=result["telemetry"],
            assistant_content=result["assistant_content"],
            selected_items=selected_items,
            historical_superseded_items=historical_superseded_items,
            excluded_records=excluded_records,
            rerequested_matches=rerequested_matches,
        )
        lifecycle_summary["outcome_id"] = turn_outcome["outcome_id"]
        lifecycle_summary["possible_reasoning_failure"] = turn_outcome["possible_reasoning_failure"]
        lifecycle_summary["unused_active_records_count"] = turn_outcome["unused_active_records_count"]
        lifecycle_summary["repeatedly_unused_records_count"] = turn_outcome["repeatedly_unused_records_count"]

    log_record = {
        "schema_version": "stage6.2.v1",
        "exchange_id": exchange_id,
        "timestamp_utc": timestamp_utc,
        "mode": mode,
        "task_id": task_id,
        "model": result["model"],
        "provenance": {
            "input_origin": "user",
            "input_epistemic_status": "confirmed",
            "output_origin": "model",
            "output_epistemic_status": "uncertain",
        },
        "original_messages": {
            "user_prompt": user_prompt,
            "assistant_content": result["assistant_content"],
            "assistant_thinking": result["assistant_thinking"],
        },
        "reasoning_channel_sent": reasoning_messages,
        "management_channel": {
            "analysis": analysis_summary,
            "notes": management_notes,
            "adaptive_gate": gate_meta,
            "lifecycle": lifecycle_summary,
            "stored_records": stored_ids,
            "telemetry": result["telemetry"],
        },
        "raw_ollama_response": result["raw_response"],
    }

    log_path = append_exchange_log(log_record, log_file=log_file)

    return {
        "exchange_id": exchange_id,
        "timestamp_utc": timestamp_utc,
        "mode": mode,
        "task_id": task_id,
        "model": result["model"],
        "assistant_content": result["assistant_content"],
        "assistant_thinking": result["assistant_thinking"],
        "analysis": analysis_summary,
        "selected_items": selected_items,
        "historical_superseded_items": historical_superseded_items,
        "reasoning_messages": reasoning_messages,
        "gate_meta": gate_meta,
        "lifecycle": lifecycle_summary,
        "stored_ids": stored_ids,
        "telemetry": result["telemetry"],
        "log_path": str(log_path),
    }
