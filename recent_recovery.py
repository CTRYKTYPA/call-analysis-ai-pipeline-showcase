from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta

from app.config import Settings
from app.dependencies import build_pbx_client, build_processor
from batch_history import fetch_history_records


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Recover missed recent OnlinePBX calls from history without touching webhook flow."
    )
    parser.add_argument(
        "--lookback-days",
        dest="lookback_days",
        type=int,
        default=2,
        help="How many recent calendar days to scan, including today.",
    )
    parser.add_argument(
        "--concurrency",
        dest="concurrency",
        type=int,
        default=4,
        help="Number of recent calls to process in parallel.",
    )
    return parser.parse_args(argv)


def compute_recent_range(*, now: datetime | None = None, lookback_days: int) -> tuple[str, str]:
    current = now or datetime.now()
    days = max(1, lookback_days)
    end = current.date()
    start = end - timedelta(days=days - 1)
    return start.isoformat(), end.isoformat()


async def run_recent_recovery(
    processor,
    pbx,
    *,
    now: datetime | None = None,
    lookback_days: int = 2,
    concurrency: int = 4,
) -> dict[str, int]:
    date_from, date_to = compute_recent_range(now=now, lookback_days=lookback_days)
    records = await fetch_history_records(pbx, date_from, date_to)

    processed = 0
    errors = 0
    queue: asyncio.Queue[dict[str, object]] = asyncio.Queue()
    for record in records:
        queue.put_nowait(record)

    counters_lock = asyncio.Lock()

    async def worker() -> None:
        nonlocal processed, errors
        while True:
            try:
                record = queue.get_nowait()
            except asyncio.QueueEmpty:
                return

            try:
                outcome = await processor.process_webhook(
                    record,
                    skip_recording_delay=True,
                )
                processed_delta = 1 if outcome.status == "processed" else 0
                error_delta = 0
            except Exception:
                error_delta = 1
                processed_delta = 0
            finally:
                queue.task_done()

            async with counters_lock:
                processed += processed_delta
                errors += error_delta

    worker_count = max(1, min(concurrency, max(queue.qsize(), 1)))
    workers = [asyncio.create_task(worker()) for _ in range(worker_count)]
    await queue.join()
    await asyncio.gather(*workers)

    return {"processed": processed, "errors": errors, "total": len(records)}


async def main_async(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = Settings()
    pbx = build_pbx_client(settings)
    processor = build_processor(settings, pbx=pbx)
    result = await run_recent_recovery(
        processor,
        pbx,
        lookback_days=args.lookback_days,
        concurrency=args.concurrency,
    )
    print(
        f"Recent recovery finished: processed={result['processed']}; "
        f"errors={result['errors']}; total candidates={result['total']}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(main_async(argv))


if __name__ == "__main__":
    raise SystemExit(main())
