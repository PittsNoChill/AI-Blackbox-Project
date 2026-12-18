from abc import ABC, abstractmethod
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator
import uuid

from analyzer import (
    classify_message,
    compute_hash,
    extract_claims,
    normalize_text,
    tokenize,
)
from config import BLACKBOX_DB_FILE, DATA_DIR, RAM_CACHE_MAX_RECORDS

LIFECYCLE_STATES = ("active", "archived", "superseded", "forgotten")

SUPPRESSED_REDUNDANCY_STATUSES = {
    "unnecessary_boilerplate",
    "redundant_duplicate",
    "reinforced_constraint",
    "reinforced_confirmation",
}


class BlackboxBackend(ABC):
    """
    Abstract storage interface for Component C (Adaptive Blackbox).
    Allows SQLite to be replaced later with a specialized RAM-pool or C++ engine.
    """

    @abstractmethod
    def store_record(
        self,
        exchange_id: str,
        original_content: str,
        source: str,
        origin: str,
        info_type: str,
        epistemic_status: str,
        task_id: str = "default",
        priority_score: float = 1.0,
        version: int = 1,
        content_hash: str | None = None,
        normalized_content: str | None = None,
        redundancy_status: str = "unique",
        has_conflict: int = 0,
        claims: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Persist a new context record with provenance and lifecycle metadata."""

    @abstractmethod
    def get_active_records_for_task(self, task_id: str) -> list[dict[str, Any]]:
        """Return active (non-superseded, lifecycle_state='active') records in a task."""

    @abstractmethod
    def get_non_active_records_for_task(self, task_id: str) -> list[dict[str, Any]]:
        """Return archived, superseded, or forgotten records in a task for observational re-request detection."""

    @abstractmethod
    def get_candidate_records(
        self,
        task_id: str | None = None,
        exclude_exchange_id: str | None = None,
    ) -> dict[str, Any]:
        """Fetch active candidate records (via RAM cache when available) for gating."""

    @abstractmethod
    def get_records_by_ids(self, record_ids: list[str]) -> list[dict[str, Any]]:
        """Fetch specific records by exact ID (including superseded records for Stage 5.1 grounding)."""

    @abstractmethod
    def get_relationships_for_records(self, record_ids: list[str]) -> list[dict[str, Any]]:
        """Read-only lookup of all relationships touching any of the given record IDs."""

    @abstractmethod
    def get_conflict_partners(self, record_ids: set[str]) -> list[dict[str, Any]]:
        """Fetch active records linked by a 'contradicts' relationship to record_ids."""

    @abstractmethod
    def mark_records_accessed(self, record_ids: list[str]) -> None:
        """Increment access_count and update last_accessed_utc for selected records."""

    @abstractmethod
    def increment_exclusion_counts(self, record_ids: list[str]) -> None:
        """Track how many times retained active records were excluded from reasoning context."""

    @abstractmethod
    def get_or_store_transformation(
        self,
        source_record_id: str,
        transform_type: str,
        transformed_content: str,
        original_chars: int,
    ) -> dict[str, Any]:
        """Cache and persist an auditable transformation linked to source_record_id."""

    @abstractmethod
    def reinforce_record(self, record_id: str, priority_boost: float = 0.25) -> dict[str, Any] | None:
        """Increment reinforcement count and boost priority of a canonical record."""

    @abstractmethod
    def flag_conflict(self, record_id: str) -> None:
        """Mark an existing record as having an active unresolved contradiction."""

    @abstractmethod
    def supersede_record(self, old_record_id: str, new_record_id: str) -> list[str]:
        """Mark an old record (and linked stale model replies) as superseded without deleting."""

    @abstractmethod
    def transition_lifecycle_state(
        self,
        record_id: str,
        target_state: str,
        reason: str,
        policy_actor: str = "authorized_policy",
        exchange_id: str | None = None,
        related_record_ids: list[str] | None = None,
        relationship_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Explicitly transition a record's lifecycle_state without conflating conceptual states."""

    @abstractmethod
    def add_relationship(
        self,
        from_record_id: str,
        to_record_id: str,
        relation_type: str,
    ) -> str:
        """Link two context records."""

    @abstractmethod
    def log_management_event(
        self,
        event_type: str,
        details: dict[str, Any],
        exchange_id: str | None = None,
    ) -> str:
        """Record an internal Management Channel event (never auto-fed to the AI)."""

    @abstractmethod
    def log_lifecycle_event(
        self,
        record_id: str,
        event_type: str,
        reason: str,
        from_state: str | None = None,
        to_state: str | None = None,
        exchange_id: str | None = None,
        related_record_ids: list[str] | None = None,
        relationship_ids: list[str] | None = None,
        details: dict[str, Any] | None = None,
    ) -> str:
        """Record an internal lifecycle observation (Management Channel only)."""

    @abstractmethod
    def log_lifecycle_turn_outcome(self, outcome: dict[str, Any]) -> str:
        """Record per-turn lifecycle feedback metrics (Management Channel only)."""

    @abstractmethod
    def list_recent_records(
        self, limit: int = 20, include_superseded: bool = False
    ) -> list[dict[str, Any]]:
        """List stored records for human inspection."""

    @abstractmethod
    def list_recent_relationships(self, limit: int = 20) -> list[dict[str, Any]]:
        """List recent record relationships for audit inspection."""

    @abstractmethod
    def list_recent_transformations(self, limit: int = 20) -> list[dict[str, Any]]:
        """List recent auditable context transformations."""

    @abstractmethod
    def list_recent_lifecycle_events(self, limit: int = 20) -> list[dict[str, Any]]:
        """List recent lifecycle instrumentation events."""

    @abstractmethod
    def list_recent_lifecycle_outcomes(self, limit: int = 20) -> list[dict[str, Any]]:
        """List recent lifecycle turn outcomes."""

    @abstractmethod
    def list_structured_summaries(self, limit: int = 20) -> list[dict[str, Any]]:
        """List Stage 6.3 provenance-linked structured summaries."""

    @abstractmethod
    def list_lifecycle_executions(self, limit: int = 20) -> list[dict[str, Any]]:
        """List Stage 6.3 execution and compensating rollback audit records."""

    @abstractmethod
    def get_all_records(self) -> list[dict[str, Any]]:
        """Read-only export of all context records ordered deterministically."""

    @abstractmethod
    def get_all_relationships(self) -> list[dict[str, Any]]:
        """Read-only export of all record relationships ordered deterministically."""

    @abstractmethod
    def get_all_transformations(self) -> list[dict[str, Any]]:
        """Read-only export of all context transformations ordered deterministically."""

    @abstractmethod
    def get_all_lifecycle_events(self) -> list[dict[str, Any]]:
        """Read-only export of all lifecycle events ordered deterministically."""

    @abstractmethod
    def get_all_lifecycle_outcomes(self) -> list[dict[str, Any]]:
        """Read-only export of all lifecycle turn outcomes ordered deterministically."""

    @abstractmethod
    def get_lifecycle_summary(self, unused_exclusion_threshold: int = 3) -> dict[str, Any]:
        """Return aggregate lifecycle state counts, event totals, and unused-record counts."""

    @abstractmethod
    def get_stats(self) -> dict[str, Any]:
        """Return storage and cache statistics."""


class SQLiteBlackbox(BlackboxBackend):
    """
    Stage 6.3 Blackbox engine: SQLite persistent storage + in-memory LRU RAM cache.
    Maintains distinct conceptual lifecycle states (active, archived, superseded, forgotten),
    observational Management Channel logs, and Stage 6.3 approval-gated execution & summary tables.
    """

    def __init__(
        self,
        db_path: Path = BLACKBOX_DB_FILE,
        cache_max_records: int = RAM_CACHE_MAX_RECORDS,
    ) -> None:
        self.db_path = db_path
        self.cache_max_records = cache_max_records
        self._ram_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._cache_hits = 0
        self._cache_misses = 0

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._migrate_stage3_schema()
        self._migrate_stage6_1_schema()
        self._migrate_stage6_3_schema()
        self._backfill_stage3_fields()
        self._backfill_stage6_1_fields()
        self._warm_ram_cache()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # Close every connection when its block ends.
        # `with sqlite3.connect(...)` commits or rolls back but never closes, so connections
        # piled up until the process hit the open-file limit (crash after about 150-170
        # messages in one topic). Commit and rollback behaviour is unchanged.
        conn = sqlite3.connect(self.db_path)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS context_records (
                    record_id TEXT PRIMARY KEY,
                    exchange_id TEXT NOT NULL,
                    original_content TEXT NOT NULL,
                    source TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    info_type TEXT NOT NULL,
                    epistemic_status TEXT NOT NULL,
                    task_id TEXT NOT NULL DEFAULT 'default',
                    version INTEGER NOT NULL DEFAULT 1,
                    is_superseded INTEGER NOT NULL DEFAULT 0,
                    superseded_by_id TEXT,
                    priority_score REAL NOT NULL DEFAULT 1.0,
                    access_count INTEGER NOT NULL DEFAULT 0,
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    last_accessed_utc TEXT,
                    content_hash TEXT,
                    normalized_content TEXT,
                    redundancy_status TEXT NOT NULL DEFAULT 'unique',
                    reinforcement_count INTEGER NOT NULL DEFAULT 0,
                    has_conflict INTEGER NOT NULL DEFAULT 0,
                    claims_json TEXT NOT NULL DEFAULT '{}',
                    lifecycle_state TEXT NOT NULL DEFAULT 'active',
                    lifecycle_updated_utc TEXT,
                    lifecycle_reason TEXT,
                    times_excluded INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS record_relationships (
                    relationship_id TEXT PRIMARY KEY,
                    from_record_id TEXT NOT NULL,
                    to_record_id TEXT NOT NULL,
                    relation_type TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    FOREIGN KEY (from_record_id) REFERENCES context_records(record_id),
                    FOREIGN KEY (to_record_id) REFERENCES context_records(record_id)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS context_transformations (
                    transform_id TEXT PRIMARY KEY,
                    source_record_id TEXT NOT NULL,
                    transform_type TEXT NOT NULL,
                    transformed_content TEXT NOT NULL,
                    original_chars INTEGER NOT NULL,
                    transformed_chars INTEGER NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    FOREIGN KEY (source_record_id) REFERENCES context_records(record_id),
                    UNIQUE (source_record_id, transform_type)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS management_events (
                    event_id TEXT PRIMARY KEY,
                    exchange_id TEXT,
                    event_type TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lifecycle_events (
                    event_id TEXT PRIMARY KEY,
                    exchange_id TEXT,
                    record_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    from_state TEXT,
                    to_state TEXT,
                    reason TEXT NOT NULL,
                    related_record_ids_json TEXT NOT NULL DEFAULT '[]',
                    relationship_ids_json TEXT NOT NULL DEFAULT '[]',
                    details_json TEXT NOT NULL DEFAULT '{}',
                    created_at_utc TEXT NOT NULL,
                    FOREIGN KEY (record_id) REFERENCES context_records(record_id)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lifecycle_turn_outcomes (
                    outcome_id TEXT PRIMARY KEY,
                    exchange_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    prompt_tokens INTEGER,
                    output_tokens INTEGER,
                    wall_ms REAL,
                    tokens_per_second REAL,
                    active_selected_count INTEGER NOT NULL DEFAULT 0,
                    excluded_count INTEGER NOT NULL DEFAULT 0,
                    superseded_retrieved_count INTEGER NOT NULL DEFAULT 0,
                    archived_retrieved_count INTEGER NOT NULL DEFAULT 0,
                    rerequested_removed_count INTEGER NOT NULL DEFAULT 0,
                    rerequested_record_ids_json TEXT NOT NULL DEFAULT '[]',
                    unused_active_records_count INTEGER NOT NULL DEFAULT 0,
                    repeatedly_unused_records_count INTEGER NOT NULL DEFAULT 0,
                    possible_reasoning_failure INTEGER NOT NULL DEFAULT 0,
                    failure_cues_json TEXT NOT NULL DEFAULT '[]',
                    details_json TEXT NOT NULL DEFAULT '{}',
                    created_at_utc TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_records_task_active
                ON context_records (task_id, is_superseded, created_at_utc);
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_lifecycle_events_record
                ON lifecycle_events (record_id, event_type, created_at_utc);
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_lifecycle_outcomes_exchange
                ON lifecycle_turn_outcomes (exchange_id, created_at_utc);
                """
            )
            conn.commit()

    def _migrate_stage3_schema(self) -> None:
        stage3_columns = {
            "content_hash": "TEXT",
            "normalized_content": "TEXT",
            "redundancy_status": "TEXT NOT NULL DEFAULT 'unique'",
            "reinforcement_count": "INTEGER NOT NULL DEFAULT 0",
            "has_conflict": "INTEGER NOT NULL DEFAULT 0",
            "claims_json": "TEXT NOT NULL DEFAULT '{}'",
        }
        with self._connect() as conn:
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(context_records);").fetchall()
            }
            for col_name, col_def in stage3_columns.items():
                if col_name not in existing_cols:
                    conn.execute(
                        f"ALTER TABLE context_records ADD COLUMN {col_name} {col_def};"
                    )
            conn.commit()

    def _migrate_stage6_1_schema(self) -> None:
        stage6_columns = {
            "lifecycle_state": "TEXT NOT NULL DEFAULT 'active'",
            "lifecycle_updated_utc": "TEXT",
            "lifecycle_reason": "TEXT",
            "times_excluded": "INTEGER NOT NULL DEFAULT 0",
        }
        with self._connect() as conn:
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(context_records);").fetchall()
            }
            for col_name, col_def in stage6_columns.items():
                if col_name not in existing_cols:
                    conn.execute(
                        f"ALTER TABLE context_records ADD COLUMN {col_name} {col_def};"
                    )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_records_lifecycle_state
                ON context_records (task_id, lifecycle_state, is_superseded);
                """
            )
            conn.commit()

    def _migrate_stage6_3_schema(self) -> None:
        """Non-destructively add Stage 6.3 plan, approval, execution, and structured summary tables."""
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS structured_summaries (
                    summary_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    source_record_ids_json TEXT NOT NULL,
                    source_provenance_json TEXT NOT NULL,
                    confirmed_user_facts_json TEXT NOT NULL,
                    model_commentary_json TEXT NOT NULL,
                    conflicts_and_corrections_json TEXT NOT NULL,
                    uncertainty_and_confidence_json TEXT NOT NULL,
                    evaluator_version TEXT NOT NULL,
                    plan_id TEXT,
                    operation_id TEXT,
                    approval_id TEXT,
                    execution_id TEXT,
                    created_at_utc TEXT NOT NULL,
                    rolled_back_at_utc TEXT,
                    rollback_execution_id TEXT
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lifecycle_execution_plans (
                    plan_id TEXT PRIMARY KEY,
                    evaluator_version TEXT NOT NULL,
                    input_snapshot_sha256 TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    operation_count INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending_review',
                    created_at_utc TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lifecycle_approvals (
                    approval_id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL,
                    operation_id TEXT NOT NULL,
                    operation_type TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    reviewer TEXT NOT NULL,
                    rationale TEXT NOT NULL,
                    affected_record_ids_json TEXT NOT NULL,
                    expected_state_sha256 TEXT NOT NULL,
                    invalidation_reason TEXT,
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    FOREIGN KEY (plan_id) REFERENCES lifecycle_execution_plans(plan_id)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lifecycle_executions (
                    execution_id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL,
                    operation_id TEXT NOT NULL,
                    approval_id TEXT,
                    operation_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    affected_record_ids_json TEXT NOT NULL,
                    pre_state_json TEXT NOT NULL,
                    post_state_json TEXT NOT NULL,
                    created_summary_id TEXT,
                    compensates_execution_id TEXT,
                    rolled_back_by_execution_id TEXT,
                    integrity_check_result TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    executed_at_utc TEXT NOT NULL,
                    FOREIGN KEY (plan_id) REFERENCES lifecycle_execution_plans(plan_id)
                );
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_summaries_task_status
                ON structured_summaries (task_id, status, created_at_utc);
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_approvals_plan_op
                ON lifecycle_approvals (plan_id, operation_id, decision);
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_executions_plan_op
                ON lifecycle_executions (plan_id, operation_id, status);
                """
            )
            conn.commit()

    def _backfill_stage3_fields(self) -> None:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT record_id, original_content, origin, info_type
                FROM context_records
                WHERE content_hash IS NULL OR normalized_content IS NULL;
                """
            ).fetchall()
            if not rows:
                return

            now_utc = datetime.now(timezone.utc).isoformat()
            for row in rows:
                norm = normalize_text(row["original_content"])
                c_hash = compute_hash(norm)
                new_type = classify_message(row["original_content"], origin=row["origin"])
                claims = (
                    extract_claims(row["original_content"])
                    if row["origin"] != "model" and new_type != "question"
                    else {}
                )
                priority = 0.3 if new_type == "question" else (0.6 if row["origin"] == "model" else 1.0)
                conn.execute(
                    """
                    UPDATE context_records
                    SET content_hash = ?,
                        normalized_content = ?,
                        info_type = ?,
                        claims_json = ?,
                        priority_score = ?,
                        updated_at_utc = ?
                    WHERE record_id = ?;
                    """,
                    (
                        c_hash,
                        norm,
                        new_type,
                        json.dumps(claims, ensure_ascii=False),
                        priority,
                        now_utc,
                        row["record_id"],
                    ),
                )
            conn.commit()

    def _backfill_stage6_1_fields(self) -> None:
        now_utc = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE context_records
                SET lifecycle_state = 'superseded',
                    lifecycle_updated_utc = COALESCE(lifecycle_updated_utc, updated_at_utc, ?),
                    lifecycle_reason = COALESCE(lifecycle_reason, 'backfill_superseded')
                WHERE is_superseded = 1 AND lifecycle_state != 'superseded';
                """,
                (now_utc,),
            )
            conn.execute(
                """
                UPDATE context_records
                SET lifecycle_state = 'active',
                    lifecycle_updated_utc = COALESCE(lifecycle_updated_utc, created_at_utc, ?),
                    lifecycle_reason = COALESCE(lifecycle_reason, 'backfill_active')
                WHERE is_superseded = 0 AND (lifecycle_state IS NULL OR lifecycle_state = '');
                """,
                (now_utc,),
            )
            conn.execute(
                """
                UPDATE context_records
                SET lifecycle_updated_utc = COALESCE(lifecycle_updated_utc, created_at_utc, ?),
                    lifecycle_reason = COALESCE(lifecycle_reason, 'backfill_active')
                WHERE lifecycle_updated_utc IS NULL;
                """,
                (now_utc,),
            )
            conn.commit()

    def _cache_put(self, record: dict[str, Any]) -> None:
        rid = record["record_id"]
        if rid in self._ram_cache:
            self._ram_cache.move_to_end(rid)
        self._ram_cache[rid] = dict(record)
        while len(self._ram_cache) > self.cache_max_records:
            self._ram_cache.popitem(last=False)

    def _cache_remove(self, record_id: str) -> None:
        self._ram_cache.pop(record_id, None)

    def refresh_ram_cache(self) -> None:
        """Reload active records into the RAM cache after transactional execution or rollback."""
        self._ram_cache.clear()
        self._warm_ram_cache()

    def _warm_ram_cache(self) -> None:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM context_records
                WHERE is_superseded = 0 AND lifecycle_state = 'active'
                ORDER BY created_at_utc DESC
                LIMIT ?;
                """,
                (self.cache_max_records,),
            ).fetchall()
        for row in reversed(rows):
            self._cache_put(dict(row))

    def store_record(
        self,
        exchange_id: str,
        original_content: str,
        source: str,
        origin: str,
        info_type: str,
        epistemic_status: str,
        task_id: str = "default",
        priority_score: float = 1.0,
        version: int = 1,
        content_hash: str | None = None,
        normalized_content: str | None = None,
        redundancy_status: str = "unique",
        has_conflict: int = 0,
        claims: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        record_id = str(uuid.uuid4())
        now_utc = datetime.now(timezone.utc).isoformat()
        norm = normalized_content if normalized_content is not None else normalize_text(original_content)
        c_hash = content_hash if content_hash is not None else compute_hash(norm)
        claims_json = json.dumps(claims or {}, ensure_ascii=False)

        record = {
            "record_id": record_id,
            "exchange_id": exchange_id,
            "original_content": original_content,
            "source": source,
            "origin": origin,
            "info_type": info_type,
            "epistemic_status": epistemic_status,
            "task_id": task_id,
            "version": version,
            "is_superseded": 0,
            "superseded_by_id": None,
            "priority_score": priority_score,
            "access_count": 0,
            "created_at_utc": now_utc,
            "updated_at_utc": now_utc,
            "last_accessed_utc": None,
            "content_hash": c_hash,
            "normalized_content": norm,
            "redundancy_status": redundancy_status,
            "reinforcement_count": 0,
            "has_conflict": has_conflict,
            "claims_json": claims_json,
            "lifecycle_state": "active",
            "lifecycle_updated_utc": now_utc,
            "lifecycle_reason": f"initial_retention:{info_type}",
            "times_excluded": 0,
        }

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO context_records (
                    record_id, exchange_id, original_content, source, origin,
                    info_type, epistemic_status, task_id, version, is_superseded,
                    superseded_by_id, priority_score, access_count,
                    created_at_utc, updated_at_utc, last_accessed_utc,
                    content_hash, normalized_content, redundancy_status,
                    reinforcement_count, has_conflict, claims_json,
                    lifecycle_state, lifecycle_updated_utc, lifecycle_reason,
                    times_excluded
                ) VALUES (
                    :record_id, :exchange_id, :original_content, :source, :origin,
                    :info_type, :epistemic_status, :task_id, :version, :is_superseded,
                    :superseded_by_id, :priority_score, :access_count,
                    :created_at_utc, :updated_at_utc, :last_accessed_utc,
                    :content_hash, :normalized_content, :redundancy_status,
                    :reinforcement_count, :has_conflict, :claims_json,
                    :lifecycle_state, :lifecycle_updated_utc, :lifecycle_reason,
                    :times_excluded
                );
                """,
                record,
            )
            conn.commit()

        self._cache_put(record)
        return record

    def get_active_records_for_task(self, task_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM context_records
                WHERE is_superseded = 0 AND lifecycle_state = 'active' AND task_id = ?
                ORDER BY created_at_utc DESC;
                """,
                (task_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_non_active_records_for_task(self, task_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM context_records
                WHERE task_id = ?
                  AND (lifecycle_state != 'active' OR is_superseded = 1)
                ORDER BY created_at_utc DESC;
                """,
                (task_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_candidate_records(
        self,
        task_id: str | None = None,
        exclude_exchange_id: str | None = None,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            if task_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM context_records
                    WHERE is_superseded = 0 AND lifecycle_state = 'active' AND task_id = ?
                    ORDER BY created_at_utc DESC;
                    """,
                    (task_id,),
                ).fetchall()
                total_active_other_tasks = conn.execute(
                    """
                    SELECT COUNT(*) FROM context_records
                    WHERE is_superseded = 0 AND lifecycle_state = 'active' AND task_id != ?;
                    """,
                    (task_id,),
                ).fetchone()[0]
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM context_records
                    WHERE is_superseded = 0 AND lifecycle_state = 'active'
                    ORDER BY created_at_utc DESC;
                    """
                ).fetchall()
                total_active_other_tasks = 0

        records: list[dict[str, Any]] = []
        run_hits = 0
        run_misses = 0
        for row in rows:
            if exclude_exchange_id and row["exchange_id"] == exclude_exchange_id:
                continue
            rid = row["record_id"]
            if rid in self._ram_cache:
                rec = dict(self._ram_cache[rid])
                self._ram_cache.move_to_end(rid)
                run_hits += 1
                self._cache_hits += 1
            else:
                rec = dict(row)
                run_misses += 1
                self._cache_misses += 1
            records.append(rec)

        return {
            "records": records,
            "excluded_other_task_count": total_active_other_tasks,
            "cache_hits": run_hits,
            "cache_misses": run_misses,
        }

    def get_records_by_ids(self, record_ids: list[str]) -> list[dict[str, Any]]:
        unique_ids = list(dict.fromkeys(rid for rid in record_ids if rid))
        if not unique_ids:
            return []
        placeholders = ", ".join(["?"] * len(unique_ids))
        query = (
            f"SELECT * FROM context_records "
            f"WHERE record_id IN ({placeholders}) "
            f"ORDER BY created_at_utc ASC;"
        )
        with self._connect() as conn:
            rows = conn.execute(query, unique_ids).fetchall()
        return [dict(row) for row in rows]

    def get_relationships_for_records(self, record_ids: list[str]) -> list[dict[str, Any]]:
        unique_ids = list(dict.fromkeys(rid for rid in record_ids if rid))
        if not unique_ids:
            return []
        placeholders = ", ".join(["?"] * len(unique_ids))
        query = (
            f"SELECT * FROM record_relationships "
            f"WHERE from_record_id IN ({placeholders}) "
            f"   OR to_record_id IN ({placeholders}) "
            f"ORDER BY created_at_utc ASC, relationship_id ASC;"
        )
        with self._connect() as conn:
            rows = conn.execute(query, unique_ids + unique_ids).fetchall()
        return [dict(row) for row in rows]

    def get_conflict_partners(self, record_ids: set[str]) -> list[dict[str, Any]]:
        if not record_ids:
            return []
        partners: dict[str, dict[str, Any]] = {}
        with self._connect() as conn:
            for rid in record_ids:
                rows = conn.execute(
                    """
                    SELECT c.*
                    FROM record_relationships r
                    JOIN context_records c
                      ON (c.record_id = r.to_record_id AND r.from_record_id = ?)
                      OR (c.record_id = r.from_record_id AND r.to_record_id = ?)
                    WHERE r.relation_type = 'contradicts'
                      AND c.is_superseded = 0
                      AND c.lifecycle_state = 'active';
                    """,
                    (rid, rid),
                ).fetchall()
                for row in rows:
                    pid = row["record_id"]
                    if pid not in record_ids:
                        partners[pid] = dict(row)
        return list(partners.values())

    def mark_records_accessed(self, record_ids: list[str]) -> None:
        if not record_ids:
            return
        now_utc = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            for rid in record_ids:
                conn.execute(
                    """
                    UPDATE context_records
                    SET access_count = access_count + 1,
                        last_accessed_utc = ?,
                        updated_at_utc = ?
                    WHERE record_id = ?;
                    """,
                    (now_utc, now_utc, rid),
                )
                if rid in self._ram_cache:
                    self._ram_cache[rid]["access_count"] = int(
                        self._ram_cache[rid].get("access_count", 0)
                    ) + 1
                    self._ram_cache[rid]["last_accessed_utc"] = now_utc
                    self._ram_cache[rid]["updated_at_utc"] = now_utc
            conn.commit()

    def increment_exclusion_counts(self, record_ids: list[str]) -> None:
        unique_ids = list(dict.fromkeys(rid for rid in record_ids if rid))
        if not unique_ids:
            return
        with self._connect() as conn:
            for rid in unique_ids:
                conn.execute(
                    """
                    UPDATE context_records
                    SET times_excluded = times_excluded + 1
                    WHERE record_id = ?;
                    """,
                    (rid,),
                )
                if rid in self._ram_cache:
                    self._ram_cache[rid]["times_excluded"] = int(
                        self._ram_cache[rid].get("times_excluded", 0)
                    ) + 1
            conn.commit()

    def get_or_store_transformation(
        self,
        source_record_id: str,
        transform_type: str,
        transformed_content: str,
        original_chars: int,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT * FROM context_transformations
                WHERE source_record_id = ? AND transform_type = ?;
                """,
                (source_record_id, transform_type),
            ).fetchone()
            if existing is not None:
                return dict(existing)

            record = {
                "transform_id": str(uuid.uuid4()),
                "source_record_id": source_record_id,
                "transform_type": transform_type,
                "transformed_content": transformed_content,
                "original_chars": original_chars,
                "transformed_chars": len(transformed_content),
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
            }
            conn.execute(
                """
                INSERT INTO context_transformations (
                    transform_id, source_record_id, transform_type,
                    transformed_content, original_chars, transformed_chars,
                    created_at_utc
                ) VALUES (
                    :transform_id, :source_record_id, :transform_type,
                    :transformed_content, :original_chars, :transformed_chars,
                    :created_at_utc
                );
                """,
                record,
            )
            conn.commit()
            return record

    def reinforce_record(self, record_id: str, priority_boost: float = 0.25) -> dict[str, Any] | None:
        now_utc = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM context_records WHERE record_id = ?;",
                (record_id,),
            ).fetchone()
            if row is None:
                return None
            new_count = int(row["reinforcement_count"]) + 1
            new_priority = round(min(2.5, float(row["priority_score"]) + priority_boost), 3)
            conn.execute(
                """
                UPDATE context_records
                SET reinforcement_count = ?, priority_score = ?, updated_at_utc = ?
                WHERE record_id = ?;
                """,
                (new_count, new_priority, now_utc, record_id),
            )
            conn.commit()
            updated = dict(row)
            updated["reinforcement_count"] = new_count
            updated["priority_score"] = new_priority
            updated["updated_at_utc"] = now_utc
        self._cache_put(updated)
        return updated

    def flag_conflict(self, record_id: str) -> None:
        now_utc = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE context_records
                SET has_conflict = 1, updated_at_utc = ?
                WHERE record_id = ?;
                """,
                (now_utc, record_id),
            )
            conn.commit()
        if record_id in self._ram_cache:
            self._ram_cache[record_id]["has_conflict"] = 1
            self._ram_cache[record_id]["updated_at_utc"] = now_utc

    def supersede_record(self, old_record_id: str, new_record_id: str) -> list[str]:
        now_utc = datetime.now(timezone.utc).isoformat()
        cascaded_model_ids: list[str] = []
        settled_ids: list[str] = []
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE context_records
                SET is_superseded = 1,
                    superseded_by_id = ?,
                    has_conflict = 0,
                    lifecycle_state = 'superseded',
                    lifecycle_updated_utc = ?,
                    lifecycle_reason = 'superseded_by_correction',
                    updated_at_utc = ?
                WHERE record_id = ?;
                """,
                (new_record_id, now_utc, now_utc, old_record_id),
            )
            child_rows = conn.execute(
                """
                SELECT r.from_record_id
                FROM record_relationships r
                JOIN context_records c ON c.record_id = r.from_record_id
                WHERE r.to_record_id = ?
                  AND r.relation_type = 'response_to'
                  AND c.origin = 'model'
                  AND c.is_superseded = 0
                  AND c.lifecycle_state = 'active';
                """,
                (old_record_id,),
            ).fetchall()
            for child in child_rows:
                cid = child["from_record_id"]
                conn.execute(
                    """
                    UPDATE context_records
                    SET is_superseded = 1,
                        superseded_by_id = ?,
                        lifecycle_state = 'superseded',
                        lifecycle_updated_utc = ?,
                        lifecycle_reason = 'cascaded_stale_model_reply',
                        updated_at_utc = ?
                    WHERE record_id = ?;
                    """,
                    (new_record_id, now_utc, now_utc, cid),
                )
                cascaded_model_ids.append(cid)
            # A record that conflicted with the replaced one, and with nothing else that is still active, is settled.
            partners = """
                SELECT c.record_id
                FROM record_relationships r
                JOIN context_records c
                  ON c.record_id = CASE WHEN r.from_record_id = :rid THEN r.to_record_id ELSE r.from_record_id END
                WHERE r.relation_type = 'contradicts'
                  AND :rid IN (r.from_record_id, r.to_record_id)
                  AND c.record_id != :rid
                  AND c.is_superseded = 0
                  AND c.lifecycle_state = 'active';
            """
            for partner in conn.execute(partners, {"rid": old_record_id}).fetchall():
                pid = partner["record_id"]
                if conn.execute(partners, {"rid": pid}).fetchone() is None:
                    conn.execute(
                        "UPDATE context_records SET has_conflict = 0, updated_at_utc = ? WHERE record_id = ?;",
                        (now_utc, pid),
                    )
                    settled_ids.append(pid)
            conn.commit()

        self._cache_remove(old_record_id)
        for cid in cascaded_model_ids:
            self._cache_remove(cid)
        for pid in settled_ids:
            if pid in self._ram_cache:
                self._ram_cache[pid]["has_conflict"] = 0
                self._ram_cache[pid]["updated_at_utc"] = now_utc
        return cascaded_model_ids

    def transition_lifecycle_state(
        self,
        record_id: str,
        target_state: str,
        reason: str,
        policy_actor: str = "authorized_policy",
        exchange_id: str | None = None,
        related_record_ids: list[str] | None = None,
        relationship_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        if target_state not in LIFECYCLE_STATES:
            raise ValueError(f"Invalid lifecycle state: {target_state}")

        now_utc = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM context_records WHERE record_id = ?;",
                (record_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Record not found: {record_id}")

            from_state = row["lifecycle_state"]
            new_is_superseded = 1 if target_state == "superseded" else 0
            conn.execute(
                """
                UPDATE context_records
                SET lifecycle_state = ?,
                    is_superseded = ?,
                    lifecycle_updated_utc = ?,
                    lifecycle_reason = ?,
                    updated_at_utc = ?
                WHERE record_id = ?;
                """,
                (target_state, new_is_superseded, now_utc, reason, now_utc, record_id),
            )
            conn.commit()
            updated = dict(row)
            updated["lifecycle_state"] = target_state
            updated["is_superseded"] = new_is_superseded
            updated["lifecycle_updated_utc"] = now_utc
            updated["lifecycle_reason"] = reason
            updated["updated_at_utc"] = now_utc

        if target_state == "active":
            self._cache_put(updated)
        else:
            self._cache_remove(record_id)

        event_map = {
            "archived": "archived",
            "superseded": "marked_superseded",
            "forgotten": "forgotten",
            "active": "reactivated",
        }
        event_id = self.log_lifecycle_event(
            record_id=record_id,
            event_type=event_map[target_state],
            reason=reason,
            from_state=from_state,
            to_state=target_state,
            exchange_id=exchange_id,
            related_record_ids=related_record_ids,
            relationship_ids=relationship_ids,
            details={"policy_actor": policy_actor},
        )
        return {
            "record": updated,
            "from_state": from_state,
            "to_state": target_state,
            "event_id": event_id,
        }

    def add_relationship(
        self,
        from_record_id: str,
        to_record_id: str,
        relation_type: str,
    ) -> str:
        relationship_id = str(uuid.uuid4())
        now_utc = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO record_relationships (
                    relationship_id, from_record_id, to_record_id,
                    relation_type, created_at_utc
                ) VALUES (?, ?, ?, ?, ?);
                """,
                (relationship_id, from_record_id, to_record_id, relation_type, now_utc),
            )
            conn.commit()
        return relationship_id

    def log_management_event(
        self,
        event_type: str,
        details: dict[str, Any],
        exchange_id: str | None = None,
    ) -> str:
        event_id = str(uuid.uuid4())
        now_utc = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO management_events (
                    event_id, exchange_id, event_type, details_json, created_at_utc
                ) VALUES (?, ?, ?, ?, ?);
                """,
                (
                    event_id,
                    exchange_id,
                    event_type,
                    json.dumps(details, ensure_ascii=False),
                    now_utc,
                ),
            )
            conn.commit()
        return event_id

    def log_lifecycle_event(
        self,
        record_id: str,
        event_type: str,
        reason: str,
        from_state: str | None = None,
        to_state: str | None = None,
        exchange_id: str | None = None,
        related_record_ids: list[str] | None = None,
        relationship_ids: list[str] | None = None,
        details: dict[str, Any] | None = None,
    ) -> str:
        event_id = str(uuid.uuid4())
        now_utc = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO lifecycle_events (
                    event_id, exchange_id, record_id, event_type,
                    from_state, to_state, reason,
                    related_record_ids_json, relationship_ids_json,
                    details_json, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    event_id,
                    exchange_id,
                    record_id,
                    event_type,
                    from_state,
                    to_state,
                    reason,
                    json.dumps(related_record_ids or [], ensure_ascii=False),
                    json.dumps(relationship_ids or [], ensure_ascii=False),
                    json.dumps(details or {}, ensure_ascii=False),
                    now_utc,
                ),
            )
            conn.commit()
        return event_id

    def log_lifecycle_turn_outcome(self, outcome: dict[str, Any]) -> str:
        outcome_id = str(uuid.uuid4())
        now_utc = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO lifecycle_turn_outcomes (
                    outcome_id, exchange_id, task_id,
                    prompt_tokens, output_tokens, wall_ms, tokens_per_second,
                    active_selected_count, excluded_count,
                    superseded_retrieved_count, archived_retrieved_count,
                    rerequested_removed_count, rerequested_record_ids_json,
                    unused_active_records_count, repeatedly_unused_records_count,
                    possible_reasoning_failure, failure_cues_json,
                    details_json, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    outcome_id,
                    outcome["exchange_id"],
                    outcome["task_id"],
                    outcome.get("prompt_tokens"),
                    outcome.get("output_tokens"),
                    outcome.get("wall_ms"),
                    outcome.get("tokens_per_second"),
                    int(outcome.get("active_selected_count", 0)),
                    int(outcome.get("excluded_count", 0)),
                    int(outcome.get("superseded_retrieved_count", 0)),
                    int(outcome.get("archived_retrieved_count", 0)),
                    int(outcome.get("rerequested_removed_count", 0)),
                    json.dumps(outcome.get("rerequested_record_ids", []), ensure_ascii=False),
                    int(outcome.get("unused_active_records_count", 0)),
                    int(outcome.get("repeatedly_unused_records_count", 0)),
                    1 if outcome.get("possible_reasoning_failure") else 0,
                    json.dumps(outcome.get("failure_cues", []), ensure_ascii=False),
                    json.dumps(outcome.get("details", {}), ensure_ascii=False),
                    now_utc,
                ),
            )
            conn.commit()
        return outcome_id

    def list_recent_records(
        self, limit: int = 20, include_superseded: bool = False
    ) -> list[dict[str, Any]]:
        where_clause = "" if include_superseded else "WHERE is_superseded = 0 AND lifecycle_state = 'active'"
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM context_records
                {where_clause}
                ORDER BY created_at_utc DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_recent_relationships(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM record_relationships
                ORDER BY created_at_utc DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_recent_transformations(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM context_transformations
                ORDER BY created_at_utc DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_recent_lifecycle_events(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM lifecycle_events
                ORDER BY created_at_utc DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_recent_lifecycle_outcomes(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM lifecycle_turn_outcomes
                ORDER BY created_at_utc DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_structured_summaries(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM structured_summaries
                ORDER BY created_at_utc DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_lifecycle_executions(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM lifecycle_executions
                ORDER BY executed_at_utc DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_all_records(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM context_records ORDER BY created_at_utc ASC, record_id ASC;"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_all_relationships(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM record_relationships ORDER BY created_at_utc ASC, relationship_id ASC;"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_all_transformations(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM context_transformations ORDER BY created_at_utc ASC, transform_id ASC;"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_all_lifecycle_events(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM lifecycle_events ORDER BY created_at_utc ASC, event_id ASC;"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_all_lifecycle_outcomes(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM lifecycle_turn_outcomes ORDER BY created_at_utc ASC, outcome_id ASC;"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_lifecycle_summary(self, unused_exclusion_threshold: int = 3) -> dict[str, Any]:
        with self._connect() as conn:
            state_counts = {state: 0 for state in LIFECYCLE_STATES}
            for row in conn.execute(
                "SELECT lifecycle_state, COUNT(*) AS cnt FROM context_records GROUP BY lifecycle_state;"
            ).fetchall():
                state_counts[row["lifecycle_state"]] = int(row["cnt"])

            event_counts: dict[str, int] = {}
            for row in conn.execute(
                "SELECT event_type, COUNT(*) AS cnt FROM lifecycle_events GROUP BY event_type;"
            ).fetchall():
                event_counts[row["event_type"]] = int(row["cnt"])

            unused_active = conn.execute(
                """
                SELECT COUNT(*) FROM context_records
                WHERE lifecycle_state = 'active' AND is_superseded = 0 AND access_count = 0;
                """
            ).fetchone()[0]
            repeatedly_unused = conn.execute(
                """
                SELECT COUNT(*) FROM context_records
                WHERE lifecycle_state = 'active'
                  AND is_superseded = 0
                  AND access_count = 0
                  AND times_excluded >= ?;
                """,
                (unused_exclusion_threshold,),
            ).fetchone()[0]
            outcomes_count = conn.execute(
                "SELECT COUNT(*) FROM lifecycle_turn_outcomes;"
            ).fetchone()[0]
            flagged_failures = conn.execute(
                "SELECT COUNT(*) FROM lifecycle_turn_outcomes WHERE possible_reasoning_failure = 1;"
            ).fetchone()[0]

        return {
            "state_counts": state_counts,
            "event_counts": event_counts,
            "total_lifecycle_events": sum(event_counts.values()),
            "unused_active_records": int(unused_active),
            "repeatedly_unused_records": int(repeatedly_unused),
            "turn_outcomes_recorded": int(outcomes_count),
            "possible_reasoning_failures_observed": int(flagged_failures),
        }

    def get_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            total_records = conn.execute(
                "SELECT COUNT(*) FROM context_records;"
            ).fetchone()[0]
            active_records = conn.execute(
                "SELECT COUNT(*) FROM context_records WHERE is_superseded = 0 AND lifecycle_state = 'active';"
            ).fetchone()[0]
            archived_records = conn.execute(
                "SELECT COUNT(*) FROM context_records WHERE lifecycle_state = 'archived';"
            ).fetchone()[0]
            superseded_records = conn.execute(
                "SELECT COUNT(*) FROM context_records WHERE lifecycle_state = 'superseded';"
            ).fetchone()[0]
            forgotten_records = conn.execute(
                "SELECT COUNT(*) FROM context_records WHERE lifecycle_state = 'forgotten';"
            ).fetchone()[0]
            conflicting_records = conn.execute(
                "SELECT COUNT(*) FROM context_records WHERE is_superseded = 0 AND lifecycle_state = 'active' AND has_conflict = 1;"
            ).fetchone()[0]
            reinforced_records = conn.execute(
                "SELECT COUNT(*) FROM context_records WHERE is_superseded = 0 AND lifecycle_state = 'active' AND reinforcement_count > 0;"
            ).fetchone()[0]
            total_relationships = conn.execute(
                "SELECT COUNT(*) FROM record_relationships;"
            ).fetchone()[0]
            total_transformations = conn.execute(
                "SELECT COUNT(*) FROM context_transformations;"
            ).fetchone()[0]
            total_summaries = conn.execute(
                "SELECT COUNT(*) FROM structured_summaries;"
            ).fetchone()[0]
            total_executions = conn.execute(
                "SELECT COUNT(*) FROM lifecycle_executions;"
            ).fetchone()[0]
            total_events = conn.execute(
                "SELECT COUNT(*) FROM management_events;"
            ).fetchone()[0]
            total_lifecycle_events = conn.execute(
                "SELECT COUNT(*) FROM lifecycle_events;"
            ).fetchone()[0]

        return {
            "db_path": str(self.db_path),
            "total_records": total_records,
            "active_records": active_records,
            "archived_records": archived_records,
            "superseded_records": superseded_records,
            "forgotten_records": forgotten_records,
            "conflicting_records": conflicting_records,
            "reinforced_records": reinforced_records,
            "total_relationships": total_relationships,
            "total_transformations": total_transformations,
            "total_structured_summaries": total_summaries,
            "total_lifecycle_executions": total_executions,
            "total_management_events": total_events,
            "total_lifecycle_events": total_lifecycle_events,
            "ram_cache_size": len(self._ram_cache),
            "ram_cache_capacity": self.cache_max_records,
        }
