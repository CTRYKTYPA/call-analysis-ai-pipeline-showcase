from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any


class SQLiteProcessedStore:
    def __init__(self, path: str | Path, *, processing_ttl_seconds: int = 1800) -> None:
        self.path = Path(path)
        self.processing_ttl_seconds = processing_ttl_seconds
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._release_stale_processing()

    def is_processed(self, uuid: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "select 1 from processed_calls where uuid = ? and status = 'processed' limit 1",
                (uuid,),
            ).fetchone()
        return row is not None

    def claim_processing(self, uuid: str) -> bool:
        try:
            with self._connect() as connection:
                connection.execute(
                    "insert into processed_calls(uuid, status) values (?, 'processing')",
                    (uuid,),
                )
                connection.commit()
        except sqlite3.IntegrityError:
            if not self._reclaim_processing(uuid):
                return False
            with self._connect() as connection:
                connection.execute(
                    "insert into processed_calls(uuid, status) values (?, 'processing')",
                    (uuid,),
                )
                connection.commit()
        return True

    def mark_processed(self, uuid: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                update processed_calls
                set status = 'processed',
                    processed_at = current_timestamp
                where uuid = ?
                """,
                (uuid,),
            )
            connection.commit()

    def release_processing(self, uuid: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "delete from processed_calls where uuid = ? and status = 'processing'",
                (uuid,),
            )
            connection.commit()

    def _init_schema(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                create table if not exists processed_calls (
                    uuid text primary key,
                    status text not null default 'processed',
                    processed_at datetime default current_timestamp
                )
                """
            )
            columns = {
                row[1] for row in connection.execute("pragma table_info(processed_calls)").fetchall()
            }
            if "status" not in columns:
                connection.execute(
                    "alter table processed_calls add column status text not null default 'processed'"
                )
            connection.execute(
                """
                create table if not exists retry_queue (
                    queue_key text primary key,
                    payload_json text not null,
                    attempts integer not null default 0,
                    next_retry_at datetime not null default current_timestamp,
                    last_error text,
                    created_at datetime default current_timestamp,
                    updated_at datetime default current_timestamp
                )
                """
            )
            connection.commit()

    def enqueue_retry(self, payload: dict[str, Any], error_message: str, *, delay_seconds: int | float) -> None:
        queue_key = self._queue_key_for_payload(payload)
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        modifier = self._seconds_modifier(delay_seconds)
        with self._connect() as connection:
            connection.execute(
                """
                insert into retry_queue(queue_key, payload_json, attempts, next_retry_at, last_error)
                values (?, ?, 1, datetime('now', ?), ?)
                on conflict(queue_key) do update set
                    payload_json = excluded.payload_json,
                    attempts = retry_queue.attempts + 1,
                    next_retry_at = datetime('now', ?),
                    last_error = excluded.last_error,
                    updated_at = current_timestamp
                """,
                (queue_key, payload_json, modifier, error_message, modifier),
            )
            connection.commit()

    def claim_due_retries(
        self,
        *,
        limit: int,
        claim_ttl_seconds: int | float,
    ) -> list[dict[str, Any]]:
        modifier = self._seconds_modifier(claim_ttl_seconds)
        with self._connect() as connection:
            rows = connection.execute(
                """
                select queue_key, payload_json, attempts
                from retry_queue
                where next_retry_at <= current_timestamp
                order by next_retry_at asc, created_at asc
                limit ?
                """,
                (limit,),
            ).fetchall()
            if not rows:
                return []
            for queue_key, _payload_json, _attempts in rows:
                connection.execute(
                    """
                    update retry_queue
                    set next_retry_at = datetime('now', ?),
                        updated_at = current_timestamp
                    where queue_key = ?
                    """,
                    (modifier, queue_key),
                )
            connection.commit()

        claimed: list[dict[str, Any]] = []
        for queue_key, payload_json, attempts in rows:
            claimed.append(
                {
                    "queue_key": str(queue_key),
                    "payload": json.loads(payload_json),
                    "attempts": int(attempts),
                }
            )
        return claimed

    def delete_retry(self, queue_key: str) -> None:
        with self._connect() as connection:
            connection.execute("delete from retry_queue where queue_key = ?", (queue_key,))
            connection.commit()

    def _reclaim_processing(self, uuid: str) -> bool:
        with self._connect() as connection:
            deleted = connection.execute(
                """
                delete from processed_calls
                where uuid = ?
                  and status = 'processing'
                  and processed_at < datetime('now', ?)
                """,
                (uuid, self._processing_ttl_modifier()),
            ).rowcount
            connection.commit()
        if deleted:
            logging.warning("Reclaimed stale processing row for uuid=%s", uuid)
        return deleted > 0

    def _release_stale_processing(self) -> None:
        with self._connect() as connection:
            deleted = connection.execute(
                """
                delete from processed_calls
                where status = 'processing'
                  and processed_at < datetime('now', ?)
                """,
                (self._processing_ttl_modifier(),),
            ).rowcount
            connection.commit()
        if deleted:
            logging.warning("Released %s stale processing rows on startup", deleted)

    def _processing_ttl_modifier(self) -> str:
        return f"-{self.processing_ttl_seconds} seconds"

    def _seconds_modifier(self, seconds: int | float) -> str:
        return f"+{max(int(seconds), 0)} seconds"

    def _queue_key_for_payload(self, payload: dict[str, Any]) -> str:
        uuid = str(payload.get("uuid") or "").strip()
        if uuid:
            return uuid
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)
