import asyncio

import pytest
from fastapi.testclient import TestClient

from analyzer import build_runtime_settings, parse_args, run_batch
from app.config import Settings
from app.api import create_app
from app.services.processor import ProcessOutcome


def run(coro):
    return asyncio.run(coro)


class FakeProcessor:
    def __init__(self) -> None:
        self.payloads: list[dict[str, object]] = []

    async def process_webhook(self, payload: dict[str, object]) -> ProcessOutcome:
        self.payloads.append(payload)
        return ProcessOutcome(status="processed", uuid=str(payload["uuid"]))


class FakeBatchPBX:
    async def list_records(self, date_from: str, date_to: str) -> list[dict[str, object]]:
        assert date_from == "2026-03-01"
        assert date_to == "2026-03-31"
        return [
            {"uuid": "one", "caller": "101", "callee": "+7999", "dialog_duration": 60, "date": "2026-03-01"},
            {"uuid": "two", "caller": "101", "callee": "+7888", "dialog_duration": 45, "date": "2026-03-02"},
        ]


def test_health_endpoint_returns_ok() -> None:
    client = TestClient(create_app(processor=FakeProcessor()))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_onlinepbx_webhook_accepts_payload_and_starts_processing() -> None:
    processor = FakeProcessor()
    client = TestClient(create_app(processor=processor))
    payload = {
        "uuid": "webhook-call",
        "caller": "+79990001122",
        "callee": "101",
        "dialog_duration": 60,
        "date": "2026-04-22 14:00:00",
    }

    response = client.post("/webhooks/onlinepbx", json=payload)

    assert response.status_code == 202
    assert response.json() == {"status": "accepted"}
    assert processor.payloads == [payload]


def test_batch_processing_runs_records_through_processor() -> None:
    processor = FakeProcessor()

    outcomes = run(run_batch(processor, FakeBatchPBX(), "2026-03-01", "2026-03-31"))

    assert [outcome.uuid for outcome in outcomes] == ["one", "two"]
    assert [payload["uuid"] for payload in processor.payloads] == ["one", "two"]


def test_cli_requires_from_and_to_dates() -> None:
    with pytest.raises(SystemExit):
        parse_args(["--from", "2026-03-01"])

    args = parse_args(["--from", "2026-03-01", "--to", "2026-03-31"])

    assert args.date_from == "2026-03-01"
    assert args.date_to == "2026-03-31"
    assert args.recordings is None


def test_cli_accepts_local_recordings_mode() -> None:
    args = parse_args(["--recordings", "C:\\Users\\qwerty\\Downloads"])

    assert args.recordings == ["C:\\Users\\qwerty\\Downloads"]
    assert args.date_from is None
    assert args.date_to is None


def test_local_recordings_mode_disables_recording_delay() -> None:
    settings = Settings(
        recording_delay_seconds=180,
        onlinepbx_api_key="x",
        salute_authorization_key="y",
        gigachat_authorization_key="z",
    )
    args = parse_args(["--recordings", "C:\\Users\\qwerty\\Downloads"])

    runtime = build_runtime_settings(settings, args)

    assert runtime.recording_delay_seconds == 0
