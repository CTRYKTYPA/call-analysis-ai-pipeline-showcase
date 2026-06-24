from __future__ import annotations

import argparse
import asyncio

from app.config import Settings
from app.dependencies import build_pbx_client, build_processor
from app.integrations.local_recordings import LocalRecordingClient
from app.services.processor import CallProcessor, ProcessOutcome


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Batch process OnlinePBX calls or local MP3 recordings.")
    parser.add_argument("--from", dest="date_from", help="Start date, for example 2026-03-01")
    parser.add_argument("--to", dest="date_to", help="End date, for example 2026-03-31")
    parser.add_argument(
        "--recordings",
        nargs="+",
        help="Local MP3 files or directories named like 2026-04-21_[19_02_19]_79852768580_106.mp3",
    )
    args = parser.parse_args(argv)
    if args.recordings:
        if args.date_from or args.date_to:
            parser.error("--recordings cannot be combined with --from/--to")
        return args
    if not args.date_from or not args.date_to:
        parser.error("--from and --to are required unless --recordings is used")
    return args


def build_runtime_settings(settings: Settings, args: argparse.Namespace) -> Settings:
    if args.recordings:
        return settings.model_copy(update={"recording_delay_seconds": 0})
    return settings


async def run_batch(
    processor: CallProcessor,
    pbx,
    date_from: str,
    date_to: str,
) -> list[ProcessOutcome]:
    outcomes: list[ProcessOutcome] = []
    for record in await pbx.list_records(date_from, date_to):
        outcomes.append(await processor.process_webhook(record))
    return outcomes


async def main_async(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = build_runtime_settings(Settings(), args)
    pbx = LocalRecordingClient(args.recordings) if args.recordings else build_pbx_client(settings)
    processor = build_processor(settings, pbx=pbx)
    outcomes = await run_batch(processor, pbx, args.date_from or "", args.date_to or "")
    processed = sum(1 for outcome in outcomes if outcome.status == "processed")
    skipped = len(outcomes) - processed
    print(f"Processed: {processed}; skipped: {skipped}; total: {len(outcomes)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(main_async(argv))


if __name__ == "__main__":
    raise SystemExit(main())
