"""
Lifecycle logging v2. Subclasses lifecycle.LifecycleManager, which is unchanged.

Before, every turn wrote one "entered_active_context" or "excluded_from_active_context" event for
every candidate record, so the log grew with the square of the conversation (33,657 events after
400 messages). Now such an event is written only when a record's decision, or its exclusion reason,
differs from the last one logged for it. "retrieved_again" is written when a record re-enters
context after being out. The per-record access and exclusion counters are updated exactly as
before, so totals per record stay available. Supersession, retention and historical-grounding
events are unchanged.
"""
from __future__ import annotations

from typing import Any

from lifecycle import LifecycleManager

LIFECYCLE_V2_VERSION = "stage7.experimental_lifecycle.v2"
DECISION_EVENTS = ("entered_active_context", "excluded_from_active_context")
_CHUNK = 400


class ChangeOnlyLifecycleManager(LifecycleManager):

    def _last_decisions(self, record_ids: list[str]) -> dict[str, tuple[str, str]] | None:
        connect = getattr(self.store, "_connect", None)
        if connect is None:
            return None
        out: dict[str, tuple[str, str]] = {}
        ids = sorted(set(record_ids))
        with connect() as conn:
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
        selected_ids = [i["record_id"] for i in selected_items]
        selected_set = set(selected_ids)
        last = self._last_decisions(selected_ids + [e["record_id"] for e in excluded_records])
        if last is None:  # a store without SQLite access: log as before
            return super().record_context_decisions(
                exchange_id, user_record_id, selected_items, historical_superseded_items, excluded_records)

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
                         "logging": LIFECYCLE_V2_VERSION},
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
                         "logging": LIFECYCLE_V2_VERSION},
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
            "lifecycle_logging": LIFECYCLE_V2_VERSION,
        }
