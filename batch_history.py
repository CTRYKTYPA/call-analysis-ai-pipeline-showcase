from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta

from app.config import Settings
from app.dependencies import build_pbx_client, build_processor
from app.sinks.google_sheets import BatchProgress


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Batch process OnlinePBX call history.")
    parser.add_argument("--from", dest="date_from", required=True, help="Start date, for example 2026-01-01")
    parser.add_argument("--to", dest="date_to", required=True, help="End date, for example 2026-04-20")
    parser.add_argument(
        "--concurrency",
        dest="concurrency",
        type=int,
        default=4,
        help="Number of historical calls to process in parallel.",
    )
    return parser.parse_args(argv)


async def fetch_history_records(pbx, date_from: str, date_to: str) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    seen_uuids: set[str] = set()
    for chunk_from, chunk_to in iter_week_ranges(date_from, date_to):
        for record in await pbx.list_records(chunk_from, chunk_to):
            uuid = str(record.get("uuid") or "").strip()
            if uuid and uuid in seen_uuids:
                continue
            if uuid:
                seen_uuids.add(uuid)
            records.append(record)
    return records


def iter_week_ranges(date_from: str, date_to: str) -> list[tuple[str, str]]:
    start = datetime.strptime(date_from, "%Y-%m-%d").date()
    end = datetime.strptime(date_to, "%Y-%m-%d").date()
    if end < start:
        raise ValueError("--to cannot be earlier than --from")

    ranges: list[tuple[str, str]] = []
    current = start
    while current <= end:
        chunk_end = min(current + timedelta(days=6), end)
        ranges.append((current.isoformat(), chunk_end.isoformat()))
        current = chunk_end + timedelta(days=1)
    return ranges


async def run_history_batch(
    processor,
    pbx,
    sink,
    date_from: str,
    date_to: str,
    *,
    concurrency: int = 4,
) -> dict[str, int]:
    records = await fetch_history_records(pbx, date_from, date_to)
    existing_uuids = sink.existing_uuids() if hasattr(sink, "existing_uuids") else set()
    started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    processed = 0
    errors = 0
    total = len(records)
    progress_every = 25
    worker_count = max(1, concurrency)

    pending_records: list[dict[str, object]] = []
    for record in records:
        uuid = str(record.get("uuid") or "").strip()
        if uuid and uuid in existing_uuids:
            continue
        pending_records.append(record)

    handled = total - len(pending_records)
    print(
        f"Starting historical batch: total={total}; pending={len(pending_records)}; "
        f"already_present={handled}; concurrency={worker_count}"
    )
    _write_progress_if_needed(sink, processed, total - handled, errors, started_at, force=True)

    if not pending_records:
        print("Historical batch finished immediately: nothing new to import")
        _write_progress_if_needed(sink, processed, 0, errors, started_at, force=True)
        return {"processed": processed, "errors": errors, "total": total}

    queue: asyncio.Queue[dict[str, object]] = asyncio.Queue()
    for record in pending_records:
        queue.put_nowait(record)

    progress_lock = asyncio.Lock()

    async def worker() -> None:
        nonlocal processed, errors, handled
        while True:
            try:
                record = queue.get_nowait()
            except asyncio.QueueEmpty:
                return

            try:
                outcome = await processor.process_webhook(
                    record,
                    status_override="исторический",
                    skip_recording_delay=True,
                )
                processed_delta = 1 if outcome.status == "processed" else 0
                error_delta = 0
            except Exception:
                _schedule_history_retry_if_supported(processor, record)
                processed_delta = 0
                error_delta = 1
            finally:
                queue.task_done()

            async with progress_lock:
                processed += processed_delta
                errors += error_delta
                handled += 1
                should_report = handled % progress_every == 0 or handled == total
                remaining = total - handled
                if should_report:
                    print(
                        f"Progress: processed={processed}; handled={handled}; "
                        f"remaining={remaining}; errors={errors}"
                    )
                    _write_progress_if_needed(
                        sink,
                        processed,
                        remaining,
                        errors,
                        started_at,
                        force=True,
                    )

    workers = [asyncio.create_task(worker()) for _ in range(min(worker_count, len(pending_records)))]
    await queue.join()
    await asyncio.gather(*workers)

    print(f"Historical batch finished: processed={processed}; errors={errors}; total={total}")
    return {"processed": processed, "errors": errors, "total": total}


def _write_progress_if_needed(
    sink,
    processed: int,
    remaining: int,
    errors: int,
    started_at: str,
    *,
    force: bool = False,
) -> None:
    if not hasattr(sink, "write_batch_progress") or not force:
        return
    try:
        sink.write_batch_progress(
            BatchProgress(
                processed=processed,
                remaining=max(remaining, 0),
                errors=errors,
                started_at=started_at,
            )
        )
    except Exception:
        return


def _schedule_history_retry_if_supported(processor, payload: dict[str, object]) -> None:
    state = getattr(processor, "state", None)
    if state is None or not hasattr(state, "enqueue_retry"):
        return
    try:
        state.enqueue_retry(payload, "Historical batch processing failed", delay_seconds=300)
    except Exception:
        return


async def main_async(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = Settings()
    pbx = build_pbx_client(settings)
    processor = build_processor(settings, pbx=pbx)
    if hasattr(processor, "config"):
        processor.config = replace(processor.config, write_skipped_rows=True)
    result = await run_history_batch(
        processor,
        pbx,
        processor.sink,
        args.date_from,
        args.date_to,
        concurrency=args.concurrency,
    )
    print(
        f"Processed: {result['processed']}; errors: {result['errors']}; total candidates: {result['total']}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(main_async(argv))


if __name__ == "__main__":
    raise SystemExit(main())
