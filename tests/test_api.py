from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import _process_payload, create_app
from app.services.processor import ProcessOutcome
from app.services.state import SQLiteProcessedStore


class CapturingProcessor:
    def __init__(self) -> None:
        self.payloads: list[dict[str, object]] = []

    async def process_webhook(self, payload: dict[str, object]) -> ProcessOutcome:
        self.payloads.append(payload)
        return ProcessOutcome(status="processed", uuid=str(payload.get("uuid", "")))


class FailingProcessor:
    def __init__(self, state: SQLiteProcessedStore) -> None:
        self.state = state

    async def process_webhook(self, payload: dict[str, object]) -> ProcessOutcome:
        raise RuntimeError(f"boom for {payload['uuid']}")


def test_onlinepbx_webhook_accepts_form_encoded_payload() -> None:
    processor = CapturingProcessor()
    client = TestClient(create_app(processor=processor))

    response = client.post(
        "/webhooks/onlinepbx",
        data={
            "uuid": "form-1",
            "caller": "79990001122",
            "callee": "105",
            "dialog_duration": "61",
            "date": "2026-04-30 11:02:12",
        },
    )

    assert response.status_code == 202
    assert processor.payloads == [
        {
            "uuid": "form-1",
            "caller": "79990001122",
            "callee": "105",
            "dialog_duration": "61",
            "date": "2026-04-30 11:02:12",
        }
    ]


def test_onlinepbx_webhook_accepts_embedded_json_payload_field() -> None:
    processor = CapturingProcessor()
    client = TestClient(create_app(processor=processor))

    response = client.post(
        "/webhooks/onlinepbx",
        data={
            "payload": (
                '{"uuid":"embedded-1","caller":"79990001122","callee":"106",'
                '"dialog_duration":"95","date":"2026-04-30 11:02:17"}'
            )
        },
    )

    assert response.status_code == 202
    assert processor.payloads == [
        {
            "payload": (
                '{"uuid":"embedded-1","caller":"79990001122","callee":"106",'
                '"dialog_duration":"95","date":"2026-04-30 11:02:17"}'
            ),
            "uuid": "embedded-1",
            "caller": "79990001122",
            "callee": "106",
            "dialog_duration": "95",
            "date": "2026-04-30 11:02:17",
        }
    ]


def test_process_payload_schedules_retry_when_processing_fails(tmp_path: Path) -> None:
    state = SQLiteProcessedStore(tmp_path / "state.db")
    processor = FailingProcessor(state)
    payload = {
        "uuid": "retry-me",
        "caller": "79990001122",
        "callee": "106",
        "dialog_duration": "95",
        "date": "2026-04-30 11:02:17",
    }

    asyncio.run(_process_payload(processor, payload))

    with sqlite3.connect(tmp_path / "state.db") as connection:
        row = connection.execute(
            "select queue_key, attempts, last_error from retry_queue where queue_key = ?",
            ("retry-me",),
        ).fetchone()

    assert row == ("retry-me", 1, "Failed to process webhook payload")
