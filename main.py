import argparse
import sys

from blackbox import SQLiteBlackbox
from config import (
    DEFAULT_MODEL,
    DEFAULT_RETRIEVAL_LIMIT,
    DEFAULT_TASK_ID,
    REASONING_CONTEXT_TOKEN_BUDGET,
)
from gate import process_prompt
from ollama_client import OllamaClientError


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Context Gate: ask a model through a memory filter, or look at what is stored"
    )
    parser.add_argument(
        "prompt",
        nargs="?",
        help="The prompt text to send to the local Ollama model (wrap in quotes).",
    )
    parser.add_argument(
        "--bypass",
        action="store_true",
        help="Send the prompt directly to Ollama, bypassing blackbox analysis, gating, and storage.",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Ollama model name to use (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--task",
        default=DEFAULT_TASK_ID,
        help=f"Task label used to scope and associate stored context (default: {DEFAULT_TASK_ID}).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_RETRIEVAL_LIMIT,
        help=f"With --inspect: how many records to show, at least 15. Otherwise the most items to send, which the current gate version sets by itself (default: {DEFAULT_RETRIEVAL_LIMIT}).",
    )
    parser.add_argument(
        "--budget",
        type=int,
        default=REASONING_CONTEXT_TOKEN_BUDGET,
        help=f"Token budget for what is sent from memory. The current gate version sets its own (default: {REASONING_CONTEXT_TOKEN_BUDGET}).",
    )
    parser.add_argument(
        "--cross-task",
        action="store_true",
        help="Allow the adaptive gate to search across all tasks instead of scoping to --task.",
    )
    parser.add_argument(
        "--show-context",
        action="store_true",
        help="Print the exact organized Reasoning Channel delivered to Ollama.",
    )
    parser.add_argument(
        "--show-thinking",
        action="store_true",
        help="Display model thinking output if the model returns any.",
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="Inspect stored SQLite blackbox records and stats without calling Ollama.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="When used with --inspect, also display non-active records, relationships, and transformations.",
    )
    parser.add_argument(
        "--lifecycle",
        action="store_true",
        help="When used with --inspect, display lifecycle states, events, and turn outcomes.",
    )
    parser.add_argument(
        "--summaries",
        action="store_true",
        help="When used with --inspect, display Stage 6.3 structured summaries and execution audit history.",
    )
    parser.add_argument(
        "--code",
        action="store_true",
        help="Open the live coding session (staged, checked and approved per turn; live_coding.py) "
             "for --task on the live database. Needs an explicit --task.",
    )
    parser.add_argument("--language", choices=("csharp", "cpp", "java", "javascript", "python", "typescript"),
                        help="With --code: the language of a new project (default: csharp).")
    return parser.parse_args()


def run_inspect(
    limit: int,
    include_superseded: bool,
    show_lifecycle: bool,
    show_summaries: bool,
) -> int:
    store = SQLiteBlackbox()
    stats = store.get_stats()
    records = store.list_recent_records(limit=limit, include_superseded=include_superseded)

    print("--- Blackbox Storage Stats ---")
    print(f"Database file        : {stats['db_path']}")
    print(f"Total records        : {stats['total_records']}")
    print(f"Active records       : {stats['active_records']}")
    print(f"Archived records     : {stats['archived_records']}")
    print(f"Superseded records   : {stats['superseded_records']}")
    print(f"Forgotten records    : {stats['forgotten_records']}")
    print(f"Active conflicts     : {stats['conflicting_records']}")
    print(f"Reinforced records   : {stats['reinforced_records']}")
    print(f"Transformations      : {stats['total_transformations']}")
    print(f"Structured summaries : {stats['total_structured_summaries']}")
    print(f"Lifecycle executions : {stats['total_lifecycle_executions']}")
    print(f"Relationships        : {stats['total_relationships']}")
    print(f"Management events    : {stats['total_management_events']}")
    print(f"Lifecycle events     : {stats['total_lifecycle_events']}")
    print(f"RAM cache loaded     : {stats['ram_cache_size']} / {stats['ram_cache_capacity']}")

    scope_label = "all states" if include_superseded else "active only"
    print()
    print(f"--- Context Records ({scope_label}, up to {limit}) ---")
    if not records:
        print("(No records stored yet.)")
    else:
        for rec in records:
            preview = rec["original_content"].replace(chr(10), " ")
            if len(preview) > 96:
                preview = preview[:93] + "..."
            state = str(rec.get("lifecycle_state", "active")).upper()
            conflict_flag = " | CONFLICT" if rec["has_conflict"] else ""
            reinf_flag = (
                f" | reinf=x{rec['reinforcement_count']}"
                if rec["reinforcement_count"] > 0
                else ""
            )
            print(
                f"- [{rec['record_id'][:8]}] {state} | v{rec['version']} | "
                f"task={rec['task_id']} | origin={rec['origin']} | "
                f"type={rec['info_type']} | red={rec['redundancy_status']}"
                f"{reinf_flag}{conflict_flag} | prio={rec['priority_score']} | "
                f"acc={rec['access_count']} excl={rec.get('times_excluded', 0)}"
            )
            if rec.get("claims_json") and rec["claims_json"] != "{}":
                print(f"  claims: {rec['claims_json']}")
            if rec.get("superseded_by_id"):
                print(f"  superseded_by: {rec['superseded_by_id'][:8]}")
            print(f"  {preview}")

    if include_superseded:
        transforms = store.list_recent_transformations(limit=limit)
        print()
        print(f"--- Auditable Transformations (up to {limit}) ---")
        if not transforms:
            print("(No transformations stored yet.)")
        else:
            for tr in transforms:
                print(
                    f"- [{tr['transform_id'][:8]}] source={tr['source_record_id'][:8]} | "
                    f"type={tr['transform_type']} | "
                    f"chars={tr['original_chars']} -> {tr['transformed_chars']}"
                )
                print(f"  {tr['transformed_content']}")

        rels = store.list_recent_relationships(limit=limit)
        print()
        print(f"--- Recent Relationships (up to {limit}) ---")
        if not rels:
            print("(No relationships recorded yet.)")
        else:
            for rel in rels:
                print(
                    f"- {rel['from_record_id'][:8]} --[{rel['relation_type']}]--> "
                    f"{rel['to_record_id'][:8]} ({rel['created_at_utc']})"
                )

    if show_lifecycle:
        lsum = store.get_lifecycle_summary()
        print()
        print("--- Lifecycle Summary (Management Channel Only) ---")
        print(f"State counts        : {lsum['state_counts']}")
        print(f"Event counts        : {lsum['event_counts']}")
        print(f"Unused active recs  : {lsum['unused_active_records']}")
        print(f"Repeatedly unused   : {lsum['repeatedly_unused_records']}")
        print(f"Turn outcomes       : {lsum['turn_outcomes_recorded']}")
        print(f"Failure cues seen   : {lsum['possible_reasoning_failures_observed']}")

        events = store.list_recent_lifecycle_events(limit=limit)
        print()
        print(f"--- Recent Lifecycle Events (up to {limit}) ---")
        if not events:
            print("(No lifecycle events recorded yet.)")
        else:
            for ev in events:
                print(
                    f"- [{ev['event_type']}] rec={ev['record_id'][:8]} | "
                    f"{ev['from_state']} -> {ev['to_state']} | "
                    f"reason={ev['reason']} | related={ev['related_record_ids_json']}"
                )

    if show_summaries:
        summaries = store.list_structured_summaries(limit=limit)
        print()
        print(f"--- Stage 6.3 Structured Summaries (up to {limit}) ---")
        if not summaries:
            print("(No structured summaries created yet.)")
        else:
            for s in summaries:
                print(
                    f"- [{s['summary_id']}] task={s['task_id']} | status={s['status']} | "
                    f"eval={s['evaluator_version']} | approval={s['approval_id']} | "
                    f"created={s['created_at_utc']}"
                )

        execs = store.list_lifecycle_executions(limit=limit)
        print()
        print(f"--- Stage 6.3 Execution & Rollback Audit Trail (up to {limit}) ---")
        if not execs:
            print("(No lifecycle executions recorded yet.)")
        else:
            for ex in execs:
                print(
                    f"- [{ex['execution_id']}] op={ex['operation_type']} | status={ex['status']} | "
                    f"plan={ex['plan_id']} | approval={ex['approval_id']} | "
                    f"integrity={ex['integrity_check_result']}"
                )
    return 0


def main() -> int:
    args = parse_args()

    if args.code:
        # Live coding mode. An explicit --task keeps coding out of the default chat task.
        if not any(a == "--task" or a.startswith("--task=") for a in sys.argv[1:]):
            print("Error: --code needs an explicit --task <name>.", file=sys.stderr)
            return 2
        from live_coding import CodingSession, interactive
        try:
            session = CodingSession(args.task, language=args.language)
        except ValueError as exc:                # the task's name can't have a code folder of its own
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        return interactive(session)

    if args.inspect:
        return run_inspect(
            limit=max(args.limit, 15),
            include_superseded=args.all,
            show_lifecycle=args.lifecycle,
            show_summaries=args.summaries,
        )

    if not args.prompt:
        print("Error: Provide a prompt in quotes, or use --inspect.", file=sys.stderr)
        return 2

    mode_label = "BYPASS" if args.bypass else "GATED"
    print(f"[{mode_label}] Sending prompt to {args.model} (task={args.task})...", flush=True)

    try:
        response = process_prompt(
            user_prompt=args.prompt,
            model=args.model,
            bypass=args.bypass,
            task_id=args.task,
            retrieval_limit=args.limit,
            token_budget=args.budget,
            cross_task=args.cross_task,
        )
    except OllamaClientError as exc:
        print(file=sys.stderr)
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if not args.bypass and response.get("analysis"):
        an = response["analysis"]
        print()
        print("--- Stage 3 Management Analysis ---")
        print(
            f"Type: {an['info_type']} | Redundancy: {an['redundancy_status']} | "
            f"Version: v{an['version']} | Conflict: {an['has_conflict']} | "
            f"Time: {an['analysis_elapsed_ms']} ms"
        )
        if an.get("claims"):
            print(f"Extracted claims : {an['claims']}")
        for note in an.get("notes", []):
            print(f"Note             : {note}")

    if not args.bypass and response.get("gate_meta"):
        gm = response["gate_meta"]
        fc = gm.get("filtered_counts", {})
        print()
        print("--- Stage 4 Adaptive Gate Telemetry ---")
        print(
            f"Scope: {gm['task_scope']} | Scanned: {gm['candidates_scanned']} | "
            f"Selected: {gm['selected_count']} "
            f"(verbatim={gm['verbatim_count']}, transformed={gm['transformed_count']}) | "
            f"Gate time: {gm['gate_elapsed_ms']} ms"
        )
        if gm.get("superseded_historical_count", 0) > 0:
            short_hist = [rid[:8] for rid in gm.get("superseded_historical_ids", [])]
            print(
                f"Historical ctx   : {gm['superseded_historical_count']} record(s) "
                f"[SUPERSEDED BY THIS TURN] {short_hist} "
                f"(skipped {gm.get('superseded_historical_skipped', 0)} redundant/non-user)"
            )
        print(
            f"Filtered out     : other_task={fc.get('other_task', 0)}, "
            f"suppressed={fc.get('suppressed_redundancy', 0)}, "
            f"questions={fc.get('low_value_question', 0)}, "
            f"stale_echo={fc.get('stale_model_echo', 0)}, "
            f"low_score={fc.get('below_threshold', 0)}, "
            f"over_budget={fc.get('over_token_budget', 0)}"
        )
        if gm.get("stale_echo_details"):
            for detail in gm["stale_echo_details"]:
                print(f"Stale echo block : [{detail['record_id']}] {detail['reason']}")
        print(
            f"Context size est : {gm['raw_candidate_tokens_est']} candidate toks -> "
            f"{gm['delivered_context_tokens_est']} delivered toks "
            f"(budget={gm['token_budget']}, reduction={gm['context_reduction_pct']}%)"
        )

    if args.show_context and not args.bypass:
        print()
        print("--- Delivered Reasoning Channel ---")
        msgs = response.get("reasoning_messages", [])
        if len(msgs) > 1:
            print(msgs[0]["content"])
        else:
            print("(No prior context injected.)")

    if args.show_thinking and response["assistant_thinking"]:
        print()
        print("--- Model Thinking ---")
        print(response["assistant_thinking"])

    print()
    print("--- Model Response ---")
    print(response["assistant_content"])

    telemetry = response["telemetry"]
    print()
    print("--- Management Telemetry ---")
    print(f"Exchange ID      : {response['exchange_id']}")
    print(f"Mode             : {response['mode']}")
    print(f"Task             : {response['task_id']}")
    print(f"Wall time        : {telemetry['client_elapsed_ms']} ms")
    print(f"Prompt toks      : {telemetry['prompt_eval_count']}")
    print(f"Output toks      : {telemetry['eval_count']}")
    print(f"Speed            : {telemetry['tokens_per_second']} tok/s")
    print(f"Logged to        : {response['log_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
