from typing import Any

from analyzer import parse_claims_json, tokenize
from blackbox import BlackboxBackend, LIFECYCLE_STATES

REPEATEDLY_UNUSED_EXCLUSION_THRESHOLD = 3
REREQUEST_MIN_SHARED_TOKENS = 2
REREQUEST_MIN_OVERLAP_RATIO = 0.35

REREQUEST_CLASSIFICATIONS = (
    "satisfied_historical_reference",
    "genuine_unmet_rerequest",
    "ambiguous_reference",
)

# Strictly observational cues for future feedback evaluation (never alters reasoning or policy)
MISSING_CONTEXT_FAILURE_CUES = (
    "i don't have any record",
    "i do not have any record",
    "i don't have any earlier details",
    "i do not have any earlier details",
    "no prior context",
    "no memory of previous",
    "no memory of prior",
    "i don't have any context about",
    "i don't have any information about",
    "nothing of mine to correct",
    "without knowing what",
)

LOGGING_VERSION = "stage7.experimental_lifecycle.v2"
DECISION_EVENTS = ("entered_active_context", "excluded_from_active_context")
_CHUNK = 400


def detect_missing_context_cues(assistant_content: str) -> list[str]:
    """Observational check for signs that missing context affected a response."""
    low = " ".join(assistant_content.lower().split())
    return [cue for cue in MISSING_CONTEXT_FAILURE_CUES if cue in low]


class LifecycleManager:
    """
    Component B \u2014 Stage 6.1/6.2 Context Lifecycle Instrumentation Manager (Observational Only).

    Records lifecycle events, 3-way post-removal re-request classifications, and
    turn-level feedback metrics strictly inside the Management Channel.
    Does NOT alter retrieval, retention, prompt construction, or perform autonomous
    archival/forgetting/consolidation.
    """

    def __init__(self, store: BlackboxBackend) -> None:
        self.store = store

    def record_retention(
        self,
        record: dict[str, Any],
        exchange_id: str,
        reason: str,
        related_record_ids: list[str] | None = None,
        relationship_ids: list[str] | None = None,
    ) -> str:
        """Record when a new item is retained in persistent storage (active state)."""
        return self.store.log_lifecycle_event(
            record_id=record["record_id"],
            event_type="retained",
            from_state=None,
            to_state=record.get("lifecycle_state", "active"),
            reason=reason,
            exchange_id=exchange_id,
            related_record_ids=related_record_ids,
            relationship_ids=relationship_ids,
            details={
                "origin": record["origin"],
                "info_type": record["info_type"],
                "redundancy_status": record.get("redundancy_status", "unique"),
                "task_id": record["task_id"],
                "version": record.get("version", 1),
            },
        )

    def record_supersession(
        self,
        old_record_id: str,
        new_record_id: str,
        exchange_id: str,
        reason: str,
        relationship_id: str,
        cascaded_model_ids: list[str] | None = None,
    ) -> list[str]:
        """Record supersession transitions for the primary record and any cascaded model replies."""
        event_ids: list[str] = []
        event_ids.append(
            self.store.log_lifecycle_event(
                record_id=old_record_id,
                event_type="marked_superseded",
                from_state="active",
                to_state="superseded",
                reason=reason,
                exchange_id=exchange_id,
                related_record_ids=[new_record_id],
                relationship_ids=[relationship_id],
                details={"cascaded_model_count": len(cascaded_model_ids or [])},
            )
        )
        for mid in cascaded_model_ids or []:
            event_ids.append(
                self.store.log_lifecycle_event(
                    record_id=mid,
                    event_type="marked_superseded",
                    from_state="active",
                    to_state="superseded",
                    reason="cascaded_stale_model_reply",
                    exchange_id=exchange_id,
                    related_record_ids=[old_record_id, new_record_id],
                    relationship_ids=[relationship_id],
                    details={"triggered_by_parent": old_record_id},
                )
            )
        return event_ids

    def _last_decisions(self, record_ids: list[str]) -> dict[str, tuple[str, str]]:
        """What was last written about each record: entered or excluded, and why."""
        out: dict[str, tuple[str, str]] = {}
        ids = sorted(set(record_ids))
        with self.store._connect() as conn:
            for i in range(0, len(ids), _CHUNK):
                chunk = ids[i:i + _CHUNK]
                marks = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"""
                    SELECT record_id, event_type, reason FROM lifecycle_events
                    WHERE rowid IN (
                        SELECT MAX(rowid) FROM lifecycle_events
                        WHERE event_type IN (?, ?) AND record_id IN ({marks})
                        GROUP BY record_id
                    );
                    """,
                    (*DECISION_EVENTS, *chunk),
                ).fetchall()
                for row in rows:
                    out[row["record_id"]] = (row["event_type"], row["reason"])
        return out

    def record_context_decisions(
        self,
        exchange_id: str,
        user_record_id: str,
        selected_items: list[dict[str, Any]],
        historical_superseded_items: list[dict[str, Any]],
        excluded_records: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Writes an event only when a record enters or leaves what is sent, or is left out for another reason. One event per record and
        message would let the log grow with the square of the conversation. The counters per record stay complete."""
        selected_ids = [i["record_id"] for i in selected_items]
        selected_set = set(selected_ids)
        last = self._last_decisions(selected_ids + [e["record_id"] for e in excluded_records])

        entered = retrieved_again = excluded_logged = unchanged = 0
        for item in selected_items:
            rid = item["record_id"]
            if last.get(rid, ("",))[0] == "entered_active_context":
                unchanged += 1
                continue
            state = item.get("lifecycle_state", "active")
            prior = int(item.get("access_count", 0))
            self.store.log_lifecycle_event(
                record_id=rid, event_type="entered_active_context", from_state=state, to_state=state,
                reason="selected_by_adaptive_gate", exchange_id=exchange_id, related_record_ids=[user_record_id],
                details={"retrieval_score": item.get("retrieval_score"), "delivery_mode": item.get("delivery_mode"),
                         "transform_id": item.get("transform_id"), "prior_access_count": prior,
                         "logging": LOGGING_VERSION},
            )
            entered += 1
            if prior >= 1:
                self.store.log_lifecycle_event(
                    record_id=rid, event_type="retrieved_again", from_state=state, to_state=state,
                    reason="re_retrieved_into_active_context", exchange_id=exchange_id,
                    related_record_ids=[user_record_id],
                    details={"prior_access_count": prior, "delivery_mode": item.get("delivery_mode")},
                )
                retrieved_again += 1

        for item in historical_superseded_items:
            self.store.log_lifecycle_event(
                record_id=item["record_id"], event_type="retrieved_again", from_state="superseded",
                to_state="superseded", reason="correction_turn_historical_grounding", exchange_id=exchange_id,
                related_record_ids=[user_record_id],
                details={"superseded_by_id": item.get("superseded_by_id"), "delivery_mode": item.get("delivery_mode"),
                         "is_historical_reference_only": True},
            )
            retrieved_again += 1

        excluded_ids: list[str] = []
        for ex in excluded_records:
            rid = ex["record_id"]
            excluded_ids.append(rid)
            if rid in selected_set:
                continue
            if last.get(rid) == ("excluded_from_active_context", ex["reason"]):
                unchanged += 1
                continue
            state = ex.get("lifecycle_state", "active")
            self.store.log_lifecycle_event(
                record_id=rid, event_type="excluded_from_active_context", from_state=state, to_state=state,
                reason=ex["reason"], exchange_id=exchange_id,
                related_record_ids=[user_record_id] + list(ex.get("related_record_ids", [])),
                details={"detail": ex.get("detail", ""), "retrieval_score": ex.get("retrieval_score"),
                         "logging": LOGGING_VERSION},
            )
            excluded_logged += 1
        if excluded_ids:
            self.store.increment_exclusion_counts(excluded_ids)

        return {
            "entered_active_count": entered,
            "retrieved_again_count": retrieved_again,
            "excluded_count": len(excluded_ids),
            "excluded_logged_count": excluded_logged,
            "unchanged_not_logged": unchanged,
            "lifecycle_logging": LOGGING_VERSION,
        }

    def _trace_replacement_chain(
        self,
        start_record: dict[str, Any],
        records_cache: dict[str, dict[str, Any]],
        max_hops: int = 10,
    ) -> tuple[list[str], dict[str, Any] | None, list[str]]:
        """
        Follow explicit superseded_by_id and 'supersedes' relationship ID links
        to locate the terminal replacement record without relying on keyword heuristics.
        Returns (chain_ids, terminal_record, relationship_ids).
        """
        chain_ids: list[str] = []
        rel_ids_used: list[str] = []
        visited: set[str] = {start_record["record_id"]}
        current = start_record

        for _ in range(max_hops):
            next_id = current.get("superseded_by_id")
            rels = self.store.get_relationships_for_records([current["record_id"]])
            for rel in rels:
                if (
                    rel["relation_type"] == "supersedes"
                    and rel["to_record_id"] == current["record_id"]
                ):
                    if not next_id:
                        next_id = rel["from_record_id"]
                    if rel["from_record_id"] == next_id and rel["relationship_id"] not in rel_ids_used:
                        rel_ids_used.append(rel["relationship_id"])

            if not next_id or next_id in visited:
                break

            visited.add(next_id)
            chain_ids.append(next_id)
            if next_id not in records_cache:
                fetched = self.store.get_records_by_ids([next_id])
                if not fetched:
                    return chain_ids, None, rel_ids_used
                records_cache[next_id] = fetched[0]
            current = records_cache[next_id]

        terminal = records_cache.get(chain_ids[-1]) if chain_ids else None
        return chain_ids, terminal, rel_ids_used

    def _find_active_contradictions(
        self,
        record: dict[str, Any],
        records_cache: dict[str, dict[str, Any]],
    ) -> tuple[list[str], list[str], bool]:
        """
        Inspect whether a delivered replacement record currently has an unresolved
        contradiction (has_conflict=1 or an active 'contradicts' partner record).
        Returns (active_partner_ids, contradiction_rel_ids, has_unresolved_conflict).
        """
        rid = record["record_id"]
        rels = self.store.get_relationships_for_records([rid])
        partner_ids: list[str] = []
        contradiction_rel_ids: list[str] = []

        for rel in rels:
            if rel["relation_type"] != "contradicts":
                continue
            other_id = (
                rel["to_record_id"]
                if rel["from_record_id"] == rid
                else rel["from_record_id"]
            )
            if other_id not in records_cache:
                fetched = self.store.get_records_by_ids([other_id])
                if fetched:
                    records_cache[other_id] = fetched[0]
            partner = records_cache.get(other_id)
            if (
                partner is not None
                and partner.get("lifecycle_state") == "active"
                and int(partner.get("is_superseded", 0)) == 0
            ):
                if other_id not in partner_ids:
                    partner_ids.append(other_id)
                if rel["relationship_id"] not in contradiction_rel_ids:
                    contradiction_rel_ids.append(rel["relationship_id"])

        has_conflict = int(record.get("has_conflict", 0)) == 1 or bool(partner_ids)
        return partner_ids, contradiction_rel_ids, has_conflict

    def detect_post_removal_rerequests(
        self,
        exchange_id: str,
        task_id: str,
        user_record_id: str,
        user_prompt: str,
        info_type: str,
        delivered_record_ids: set[str],
        superseded_this_turn_ids: set[str],
    ) -> list[dict[str, Any]]:
        """
        Stage 6.2 refined observational detector.
        Preserves every raw 'post_removal_rerequest' event while classifying each match into:
        - satisfied_historical_reference: superseded record whose uncontradicted active
          replacement was delivered in delivered_record_ids.
        - genuine_unmet_rerequest: archived/forgotten/superseded record requested without
          a delivered active replacement or covering record.
        - ambiguous_reference: delivered replacement has a newer unresolved contradiction,
          evidence is partial/indirect, or multiple matched records have conflicting or
          incomplete delivery evidence.
        Never injects non-active records into the Reasoning Channel.
        """
        query_tokens = tokenize(user_prompt)
        if not query_tokens or info_type in ("boilerplate", "correction"):
            return []

        non_active = self.store.get_non_active_records_for_task(task_id=task_id)
        candidates: list[dict[str, Any]] = []

        for rec in non_active:
            rid = rec["record_id"]
            if (
                rid in delivered_record_ids
                or rid in superseded_this_turn_ids
                or rec["origin"] not in ("user", "external")
                or rec.get("info_type") in ("question", "boilerplate")
            ):
                continue

            rec_tokens = tokenize(rec["original_content"])
            shared = sorted(query_tokens.intersection(rec_tokens))
            overlap_ratio = len(shared) / len(query_tokens)

            rec_claims = parse_claims_json(rec.get("claims_json"))
            matched_claim_keys = sorted(
                k for k in rec_claims if set(k.split("_")).intersection(query_tokens)
            )

            if (
                len(shared) >= REREQUEST_MIN_SHARED_TOKENS
                and overlap_ratio >= REREQUEST_MIN_OVERLAP_RATIO
            ) or (info_type == "question" and matched_claim_keys and len(shared) >= 1):
                candidates.append(
                    {
                        "record": rec,
                        "shared_tokens": shared,
                        "overlap_ratio": round(overlap_ratio, 3),
                        "matched_claim_keys": matched_claim_keys,
                    }
                )

        if not candidates:
            return []

        records_cache: dict[str, dict[str, Any]] = {
            c["record"]["record_id"]: c["record"] for c in candidates
        }
        delivered_records = self.store.get_records_by_ids(sorted(delivered_record_ids))
        for drec in delivered_records:
            records_cache[drec["record_id"]] = drec

        preliminary: list[dict[str, Any]] = []

        for cand in candidates:
            rec = cand["record"]
            rid = rec["record_id"]
            state = rec.get("lifecycle_state", "superseded")
            shared = cand["shared_tokens"]
            matched_claim_keys = cand["matched_claim_keys"]
            rec_claims = parse_claims_json(rec.get("claims_json"))

            chain_ids, terminal_rep, sup_rel_ids = self._trace_replacement_chain(
                start_record=rec,
                records_cache=records_cache,
            )
            delivered_in_chain = [cid for cid in chain_ids if cid in delivered_record_ids]

            # Identify delivered active user records NOT in the ID chain that overlap this record
            indirect_delivered_ids: list[str] = []
            for drec in delivered_records:
                did = drec["record_id"]
                if did in chain_ids or drec["origin"] not in ("user", "external"):
                    continue
                d_tokens = tokenize(drec["original_content"])
                d_claims = parse_claims_json(drec.get("claims_json"))
                shared_with_rec_and_query = set(shared).intersection(d_tokens)
                shared_claim_keys = set(rec_claims.keys()).intersection(d_claims.keys())
                if shared_claim_keys or len(shared_with_rec_and_query) >= 2:
                    indirect_delivered_ids.append(did)

            active_contradiction_ids: list[str] = []
            contradiction_rel_ids: list[str] = []
            replacement_has_conflict = False
            terminal_id = terminal_rep["record_id"] if terminal_rep else None

            if terminal_rep is not None and terminal_id in delivered_record_ids:
                (
                    active_contradiction_ids,
                    contradiction_rel_ids,
                    replacement_has_conflict,
                ) = self._find_active_contradictions(terminal_rep, records_cache)

            if state == "superseded":
                if (
                    terminal_rep is not None
                    and terminal_id in delivered_record_ids
                    and terminal_rep.get("lifecycle_state") == "active"
                    and int(terminal_rep.get("is_superseded", 0)) == 0
                ):
                    if replacement_has_conflict:
                        classification = "ambiguous_reference"
                        partner_short = [pid[:8] for pid in active_contradiction_ids]
                        delivered_partners = [
                            pid[:8] for pid in active_contradiction_ids if pid in delivered_record_ids
                        ]
                        classification_reason = (
                            f"Superseded record {rid[:8]} has delivered replacement {terminal_id[:8]}, "
                            f"but that replacement has active unresolved contradiction(s) {partner_short} "
                            f"(delivered_partners={delivered_partners}); cannot treat as permanently satisfied."
                        )
                    else:
                        classification = "satisfied_historical_reference"
                        classification_reason = (
                            f"Superseded record {rid[:8]} is satisfied by delivered active replacement "
                            f"{terminal_id[:8]} with no active contradictions."
                        )
                elif delivered_in_chain:
                    classification = "ambiguous_reference"
                    classification_reason = (
                        f"Intermediate replacement(s) {[c[:8] for c in delivered_in_chain]} were delivered "
                        f"for superseded record {rid[:8]}, but terminal replacement "
                        f"{(terminal_id[:8] if terminal_id else 'missing')} was not delivered."
                    )
                elif indirect_delivered_ids:
                    classification = "ambiguous_reference"
                    classification_reason = (
                        f"Superseded record {rid[:8]} had no delivered ID-linked replacement, "
                        f"but delivered record(s) {[i[:8] for i in indirect_delivered_ids]} partially overlap the query."
                    )
                elif not chain_ids or terminal_rep is None:
                    classification = "ambiguous_reference"
                    classification_reason = (
                        f"Superseded record {rid[:8]} has incomplete replacement-chain metadata; "
                        f"cannot confirm whether replacement was delivered."
                    )
                else:
                    classification = "genuine_unmet_rerequest"
                    classification_reason = (
                        f"Superseded record {rid[:8]} matched the query and neither its replacement "
                        f"chain {[c[:8] for c in chain_ids]} nor any covering record was delivered."
                    )
            else:
                # Archived or forgotten records
                if (
                    terminal_rep is not None
                    and terminal_id in delivered_record_ids
                    and terminal_rep.get("lifecycle_state") == "active"
                ):
                    if replacement_has_conflict:
                        classification = "ambiguous_reference"
                        classification_reason = (
                            f"{state.capitalize()} record {rid[:8]} links to delivered replacement "
                            f"{terminal_id[:8]} which has an active unresolved contradiction."
                        )
                    else:
                        classification = "satisfied_historical_reference"
                        classification_reason = (
                            f"{state.capitalize()} record {rid[:8]} is covered by delivered explicit "
                            f"replacement {terminal_id[:8]}."
                        )
                elif indirect_delivered_ids:
                    classification = "ambiguous_reference"
                    classification_reason = (
                        f"{state.capitalize()} record {rid[:8]} has no ID-linked replacement, and "
                        f"delivered record(s) {[i[:8] for i in indirect_delivered_ids]} provide only "
                        f"incomplete or indirect evidence."
                    )
                else:
                    classification = "genuine_unmet_rerequest"
                    classification_reason = (
                        f"{state.capitalize()} record {rid[:8]} matched the query with no active "
                        f"replacement and no covering record delivered in the Reasoning Channel."
                    )

            preliminary.append(
                {
                    "record": rec,
                    "record_id": rid,
                    "lifecycle_state": state,
                    "shared_tokens": shared,
                    "overlap_ratio": cand["overlap_ratio"],
                    "matched_claim_keys": matched_claim_keys,
                    "replacement_chain_ids": chain_ids,
                    "terminal_replacement_id": terminal_id,
                    "delivered_replacement_ids": delivered_in_chain,
                    "indirect_delivered_ids": indirect_delivered_ids,
                    "active_contradiction_ids": active_contradiction_ids,
                    "relationship_ids": list(dict.fromkeys(sup_rel_ids + contradiction_rel_ids)),
                    "initial_classification": classification,
                    "classification": classification,
                    "classification_reason": classification_reason,
                }
            )

        # Second pass: detect multi-record conflicting or incomplete delivery evidence for the same query
        if len(preliminary) >= 2:
            initial_classes = {p["initial_classification"] for p in preliminary}
            distinct_satisfied_terminals = {
                p["terminal_replacement_id"]
                for p in preliminary
                if p["initial_classification"] == "satisfied_historical_reference"
                and p["terminal_replacement_id"]
            }

            has_mixed_delivery = (
                "satisfied_historical_reference" in initial_classes
                and (
                    "genuine_unmet_rerequest" in initial_classes
                    or "ambiguous_reference" in initial_classes
                )
            )
            has_split_replacements = len(distinct_satisfied_terminals) > 1
            has_unmet_plus_delivered = (
                "genuine_unmet_rerequest" in initial_classes
                and bool(delivered_record_ids)
                and len(preliminary) >= 2
                and len({p["lifecycle_state"] for p in preliminary}) >= 2
            )

            if has_mixed_delivery or has_split_replacements or has_unmet_plus_delivered:
                all_matched_short = [p["record_id"][:8] for p in preliminary]
                for p in preliminary:
                    if p["classification"] != "ambiguous_reference":
                        p["classification"] = "ambiguous_reference"
                        p["classification_reason"] = (
                            f"Query matched multiple non-active records {all_matched_short} with "
                            f"conflicting or incomplete delivery evidence "
                            f"(initial={p['initial_classification']}; {p['classification_reason']})"
                        )

        # Persist EVERY raw observational signal with its classification and provenance
        results: list[dict[str, Any]] = []
        for item in preliminary:
            rid = item["record_id"]
            state = item["lifecycle_state"]
            related_ids = list(
                dict.fromkeys(
                    [user_record_id]
                    + item["replacement_chain_ids"]
                    + item["active_contradiction_ids"]
                    + item["indirect_delivered_ids"]
                )
            )
            event_id = self.store.log_lifecycle_event(
                record_id=rid,
                event_type="post_removal_rerequest",
                from_state=state,
                to_state=state,
                reason=f"{item['classification']}:{state}",
                exchange_id=exchange_id,
                related_record_ids=related_ids,
                relationship_ids=item["relationship_ids"],
                details={
                    "classification": item["classification"],
                    "initial_classification": item["initial_classification"],
                    "classification_reason": item["classification_reason"],
                    "replacement_chain_ids": item["replacement_chain_ids"],
                    "terminal_replacement_id": item["terminal_replacement_id"],
                    "delivered_replacement_ids": item["delivered_replacement_ids"],
                    "indirect_delivered_ids": item["indirect_delivered_ids"],
                    "active_contradiction_ids": item["active_contradiction_ids"],
                    "delivered_record_ids_snapshot": sorted(delivered_record_ids),
                    "shared_tokens": item["shared_tokens"],
                    "overlap_ratio": item["overlap_ratio"],
                    "matched_claim_keys": item["matched_claim_keys"],
                    "prompt_info_type": info_type,
                },
            )
            results.append(
                {
                    "record_id": rid,
                    "lifecycle_state": state,
                    "classification": item["classification"],
                    "initial_classification": item["initial_classification"],
                    "classification_reason": item["classification_reason"],
                    "replacement_chain_ids": item["replacement_chain_ids"],
                    "terminal_replacement_id": item["terminal_replacement_id"],
                    "delivered_replacement_ids": item["delivered_replacement_ids"],
                    "active_contradiction_ids": item["active_contradiction_ids"],
                    "shared_tokens": item["shared_tokens"],
                    "overlap_ratio": item["overlap_ratio"],
                    "event_id": event_id,
                }
            )

        return results

    def record_turn_outcome(
        self,
        exchange_id: str,
        task_id: str,
        telemetry: dict[str, Any],
        assistant_content: str,
        selected_items: list[dict[str, Any]],
        historical_superseded_items: list[dict[str, Any]],
        excluded_records: list[dict[str, Any]],
        rerequested_matches: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """
        Persist turn-level observational metrics inside the Management Channel.
        Counts only genuine_unmet_rerequest items in rerequested_removed_count while
        preserving full 3-way classification breakdowns in details_json.
        """
        failure_cues = detect_missing_context_cues(assistant_content)
        summary = self.store.get_lifecycle_summary(
            unused_exclusion_threshold=REPEATEDLY_UNUSED_EXCLUSION_THRESHOLD
        )

        archived_retrieved = sum(
            1 for item in selected_items if item.get("lifecycle_state") == "archived"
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

        outcome = {
            "exchange_id": exchange_id,
            "task_id": task_id,
            "prompt_tokens": telemetry.get("prompt_eval_count"),
            "output_tokens": telemetry.get("eval_count"),
            "wall_ms": telemetry.get("client_elapsed_ms"),
            "tokens_per_second": telemetry.get("tokens_per_second"),
            "active_selected_count": len(selected_items),
            "excluded_count": len(excluded_records),
            "superseded_retrieved_count": len(historical_superseded_items),
            "archived_retrieved_count": archived_retrieved,
            "rerequested_removed_count": len(genuine_unmet),
            "rerequested_record_ids": [m["record_id"] for m in genuine_unmet],
            "unused_active_records_count": summary["unused_active_records"],
            "repeatedly_unused_records_count": summary["repeatedly_unused_records"],
            "possible_reasoning_failure": bool(failure_cues),
            "failure_cues": failure_cues,
            "details": {
                "rerequest_signals_total": len(rerequested_matches),
                "rerequest_classification_counts": {
                    "satisfied_historical_reference": len(satisfied_refs),
                    "genuine_unmet_rerequest": len(genuine_unmet),
                    "ambiguous_reference": len(ambiguous_refs),
                },
                "satisfied_historical_ids": [m["record_id"] for m in satisfied_refs],
                "ambiguous_reference_ids": [m["record_id"] for m in ambiguous_refs],
                "rerequested_states": [m["lifecycle_state"] for m in rerequested_matches],
                "state_counts_snapshot": summary["state_counts"],
            },
        }
        outcome_id = self.store.log_lifecycle_turn_outcome(outcome)
        outcome["outcome_id"] = outcome_id
        return outcome

    def archive_record(
        self,
        record_id: str,
        reason: str,
        policy_actor: str = "authorized_manual",
        exchange_id: str | None = None,
    ) -> dict[str, Any]:
        """Authorized explicit transition to archived state (never autonomous in Stage 6.1/6.2)."""
        return self.store.transition_lifecycle_state(
            record_id=record_id,
            target_state="archived",
            reason=reason,
            policy_actor=policy_actor,
            exchange_id=exchange_id,
        )

    def forget_record(
        self,
        record_id: str,
        reason: str,
        policy_actor: str = "authorized_manual",
        exchange_id: str | None = None,
    ) -> dict[str, Any]:
        """Authorized explicit transition to forgotten state (preserves audit provenance)."""
        return self.store.transition_lifecycle_state(
            record_id=record_id,
            target_state="forgotten",
            reason=reason,
            policy_actor=policy_actor,
            exchange_id=exchange_id,
        )
