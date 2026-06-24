import asyncio
from datetime import datetime

from app.services.processor import ProcessOutcome
from recent_recovery import compute_recent_range, run_recent_recovery


def run(coro):
    return asyncio.run(coro)


class TrackingPBX:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []

    async def list_records(self, date_from: str, date_to: str) -> list[dict[str, object]]:
        self.requests.append((date_from, date_to))
        return [{"uuid": "one"}, {"uuid": "two"}]


class TrackingProcessor:
    def __init__(self) -> None:
        self.calls: list[tuple[dict[str, object], str | None, bool]] = []

    async def process_webhook(
        self,
        payload: dict[str, object],
        *,
        status_override: str | None = None,
        skip_recording_delay: bool = False,
    ) -> ProcessOutcome:
        self.calls.append((payload, status_override, skip_recording_delay))
        return ProcessOutcome(status="processed", uuid=str(payload.get("uuid") or ""))


def test_compute_recent_range_uses_today_and_previous_day_for_two_day_window() -> None:
    now = datetime(2026, 5, 22, 14, 30, 0)

    assert compute_recent_range(now=now, lookback_days=2) == ("2026-05-21", "2026-05-22")


def test_run_recent_recovery_uses_live_processing_mode() -> None:
    pbx = TrackingPBX()
    processor = TrackingProcessor()

    result = run(
        run_recent_recovery(
            processor,
            pbx,
            now=datetime(2026, 5, 22, 14, 30, 0),
            lookback_days=2,
            concurrency=2,
        )
    )

    assert result == {"processed": 2, "errors": 0, "total": 2}
    assert pbx.requests == [("2026-05-21", "2026-05-22")]
    assert processor.calls == [
        ({"uuid": "one"}, None, True),
        ({"uuid": "two"}, None, True),
    ]
