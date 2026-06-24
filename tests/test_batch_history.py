import asyncio

from app.services.processor import ProcessOutcome
from batch_history import fetch_history_records, iter_week_ranges, run_history_batch


def run(coro):
    return asyncio.run(coro)


class FakePBX:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []

    async def list_records(self, date_from: str, date_to: str) -> list[dict[str, object]]:
        self.requests.append((date_from, date_to))
        if (date_from, date_to) == ("2026-01-01", "2026-01-07"):
            return [{"uuid": "one"}, {"uuid": "two"}]
        return [{"uuid": "two"}, {"uuid": "three"}]


class FakeProcessor:
    def __init__(self, *, delay_seconds: float = 0.0) -> None:
        self.calls: list[tuple[dict[str, object], str | None, bool]] = []
        self.delay_seconds = delay_seconds
        self.in_flight = 0
        self.max_in_flight = 0
        self.state = None

    async def process_webhook(
        self,
        payload: dict[str, object],
        *,
        status_override: str | None = None,
        skip_recording_delay: bool = False,
    ) -> ProcessOutcome:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        self.calls.append((payload, status_override, skip_recording_delay))
        self.in_flight -= 1
        return ProcessOutcome(status="processed", uuid=str(payload.get("uuid") or ""))


class FakeSink:
    def __init__(self, existing: set[str] | None = None) -> None:
        self._existing = existing or set()

    def existing_uuids(self) -> set[str]:
        return set(self._existing)


class FakeProgressSink(FakeSink):
    def __init__(self, existing: set[str] | None = None) -> None:
        super().__init__(existing=existing)
        self.progress_updates: list[tuple[int, int, int, str]] = []

    def write_batch_progress(self, progress) -> None:
        self.progress_updates.append(
            (progress.processed, progress.remaining, progress.errors, progress.started_at)
        )


def test_iter_week_ranges_splits_long_period_into_non_overlapping_weeks() -> None:
    assert iter_week_ranges("2026-01-01", "2026-01-20") == [
        ("2026-01-01", "2026-01-07"),
        ("2026-01-08", "2026-01-14"),
        ("2026-01-15", "2026-01-20"),
    ]


def test_fetch_history_records_deduplicates_same_uuid_between_chunks() -> None:
    pbx = FakePBX()

    records = run(fetch_history_records(pbx, "2026-01-01", "2026-01-14"))

    assert [record["uuid"] for record in records] == ["one", "two", "three"]
    assert pbx.requests == [("2026-01-01", "2026-01-07"), ("2026-01-08", "2026-01-14")]


def test_run_history_batch_skips_existing_sheet_uuids_and_marks_rows_historical() -> None:
    pbx = FakePBX()
    processor = FakeProcessor()
    sink = FakeSink(existing={"two"})

    result = run(run_history_batch(processor, pbx, sink, "2026-01-01", "2026-01-14"))

    assert result == {"processed": 2, "errors": 0, "total": 3}
    assert [(payload["uuid"], status, skip_delay) for payload, status, skip_delay in processor.calls] == [
        ("one", "исторический", True),
        ("three", "исторический", True),
    ]


def test_run_history_batch_writes_progress_at_start_and_finish() -> None:
    pbx = FakePBX()
    processor = FakeProcessor()
    sink = FakeProgressSink(existing={"two"})

    result = run(run_history_batch(processor, pbx, sink, "2026-01-01", "2026-01-14"))

    assert result == {"processed": 2, "errors": 0, "total": 3}
    assert len(sink.progress_updates) == 2
    assert sink.progress_updates[0][0:3] == (0, 2, 0)
    assert sink.progress_updates[-1][0:3] == (2, 0, 0)


class ManyRecordsPBX:
    async def list_records(self, _date_from: str, _date_to: str) -> list[dict[str, object]]:
        return [{"uuid": str(index)} for index in range(8)]


def test_run_history_batch_processes_records_concurrently() -> None:
    pbx = ManyRecordsPBX()
    processor = FakeProcessor(delay_seconds=0.01)
    sink = FakeSink()

    result = run(
        run_history_batch(
            processor,
            pbx,
            sink,
            "2026-01-01",
            "2026-01-01",
            concurrency=4,
        )
    )

    assert result == {"processed": 8, "errors": 0, "total": 8}
    assert processor.max_in_flight > 1


class RetryAwareState:
    def __init__(self) -> None:
        self.items: list[tuple[dict[str, object], str]] = []

    def enqueue_retry(self, payload: dict[str, object], error_message: str, *, delay_seconds: int | float) -> None:
        self.items.append((payload, error_message))


class FailingHistoryProcessor(FakeProcessor):
    def __init__(self) -> None:
        super().__init__()
        self.state = RetryAwareState()

    async def process_webhook(
        self,
        payload: dict[str, object],
        *,
        status_override: str | None = None,
        skip_recording_delay: bool = False,
    ) -> ProcessOutcome:
        raise RuntimeError(f"failed for {payload['uuid']}")


def test_run_history_batch_schedules_retry_for_failed_records() -> None:
    pbx = FakePBX()
    processor = FailingHistoryProcessor()
    sink = FakeSink()

    result = run(run_history_batch(processor, pbx, sink, "2026-01-01", "2026-01-07"))

    assert result == {"processed": 0, "errors": 2, "total": 2}
    assert [item[0]["uuid"] for item in processor.state.items] == ["one", "two"]
