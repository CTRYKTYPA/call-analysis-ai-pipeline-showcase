from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app.services.state import SQLiteProcessedStore


def test_claim_processing_reclaims_stale_processing_rows(tmp_path: Path) -> None:
    store = SQLiteProcessedStore(tmp_path / "state.db", processing_ttl_seconds=60)

    assert store.claim_processing("stale-uuid") is True

    with sqlite3.connect(tmp_path / "state.db") as connection:
        connection.execute(
            """
            update processed_calls
            set processed_at = datetime('now', '-2 hours')
            where uuid = ?
            """,
            ("stale-uuid",),
        )
        connection.commit()

    assert store.claim_processing("stale-uuid") is True


def test_claim_processing_keeps_fresh_processing_rows_locked(tmp_path: Path) -> None:
    store = SQLiteProcessedStore(tmp_path / "state.db", processing_ttl_seconds=3600)

    assert store.claim_processing("fresh-uuid") is True
    assert store.claim_processing("fresh-uuid") is False


def test_retry_queue_persists_payload_and_claims_due_item(tmp_path: Path) -> None:
    store = SQLiteProcessedStore(tmp_path / "state.db", processing_ttl_seconds=3600)
    payload = {"uuid": "retry-uuid", "caller": "+79990001122", "dialog_duration": 120}

    store.enqueue_retry(payload, "temporary failure", delay_seconds=0)

    with sqlite3.connect(tmp_path / "state.db") as connection:
        row = connection.execute(
            "select payload_json, attempts, last_error from retry_queue where queue_key = ?",
            ("retry-uuid",),
        ).fetchone()

    assert row is not None
    assert json.loads(row[0]) == payload
    assert row[1] == 1
    assert row[2] == "temporary failure"

    claimed = store.claim_due_retries(limit=10, claim_ttl_seconds=60)

    assert claimed == [
        {
            "queue_key": "retry-uuid",
            "payload": payload,
            "attempts": 1,
        }
    ]


def test_retry_queue_increments_attempts_and_can_be_cleared(tmp_path: Path) -> None:
    store = SQLiteProcessedStore(tmp_path / "state.db", processing_ttl_seconds=3600)
    payload = {"uuid": "retry-uuid", "caller": "+79990001122", "dialog_duration": 120}

    store.enqueue_retry(payload, "first failure", delay_seconds=0)
    store.enqueue_retry(payload, "second failure", delay_seconds=0)

    claimed = store.claim_due_retries(limit=10, claim_ttl_seconds=60)

    assert claimed[0]["attempts"] == 2

    store.delete_retry("retry-uuid")

    assert store.claim_due_retries(limit=10, claim_ttl_seconds=60) == []
