from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import BackgroundTasks, FastAPI, Request

from app.config import Settings
from app.dependencies import build_processor
from app.services.processor import CallProcessor


def create_app(processor: CallProcessor | None = None, settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    _setup_logging(settings.log_file)
    call_processor = processor or build_processor(settings)

    app = FastAPI(title="Call Analysis Webhook Service")
    app.state.retry_task = None

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/webhooks/onlinepbx", status_code=202)
    async def onlinepbx_webhook(
        request: Request,
        background_tasks: BackgroundTasks,
    ) -> dict[str, str]:
        payload = await _parse_payload(request)
        background_tasks.add_task(_process_payload, call_processor, payload)
        return {"status": "accepted"}

    @app.on_event("startup")
    async def startup_retry_worker() -> None:
        if not hasattr(call_processor, "state"):
            return
        app.state.retry_task = asyncio.create_task(_retry_failed_payloads_loop(call_processor, settings))

    @app.on_event("shutdown")
    async def shutdown_retry_worker() -> None:
        task = app.state.retry_task
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    return app


async def _process_payload(processor: CallProcessor, payload: dict[str, object]) -> None:
    try:
        await processor.process_webhook(payload)
    except Exception:
        logging.exception("Failed to process webhook payload")
        _schedule_retry_if_supported(processor, payload, "Failed to process webhook payload")


async def _retry_failed_payloads_loop(processor: CallProcessor, settings: Settings) -> None:
    state = getattr(processor, "state", None)
    if state is None:
        return

    while True:
        try:
            queued_items = state.claim_due_retries(
                limit=settings.failed_payload_batch_size,
                claim_ttl_seconds=settings.failed_payload_claim_ttl_seconds,
            )
            for item in queued_items:
                attempts = int(item.get("attempts", 0))
                queue_key = str(item["queue_key"])
                payload = dict(item["payload"])
                if attempts > settings.failed_payload_max_attempts:
                    logging.error(
                        "Dropping retry payload after %s attempts: queue_key=%s",
                        attempts,
                        queue_key,
                    )
                    state.delete_retry(queue_key)
                    continue
                try:
                    await processor.process_webhook(payload, skip_recording_delay=True)
                except Exception:
                    logging.exception("Retry processing failed for queue_key=%s", queue_key)
                    _schedule_retry_if_supported(
                        processor,
                        payload,
                        f"Retry processing failed for queue_key={queue_key}",
                        delay_seconds=settings.failed_payload_retry_delay_seconds,
                    )
                else:
                    state.delete_retry(queue_key)
        except Exception:
            logging.exception("Retry worker loop failed")

        await asyncio.sleep(settings.failed_payload_scan_interval_seconds)


def _schedule_retry_if_supported(
    processor: CallProcessor,
    payload: dict[str, object],
    error_message: str,
    *,
    delay_seconds: float = 300.0,
) -> None:
    state = getattr(processor, "state", None)
    if state is None or not hasattr(state, "enqueue_retry"):
        return
    try:
        state.enqueue_retry(payload, error_message, delay_seconds=delay_seconds)
    except Exception:
        logging.exception("Failed to schedule retry payload")


async def _parse_payload(request: Request) -> dict[str, object]:
    payload: dict[str, object] = dict(request.query_params)
    body = await request.body()
    if not body:
        return payload

    parsed = _parse_json_bytes(body)
    if isinstance(parsed, dict):
        payload.update(parsed)
        return _merge_embedded_payload(payload)

    text = body.decode("utf-8", errors="replace").strip()
    if not text:
        return payload

    form_payload = _parse_form_encoded(text)
    if form_payload:
        payload.update(form_payload)
        return _merge_embedded_payload(payload)

    parsed_text = _parse_json_text(text)
    if isinstance(parsed_text, dict):
        payload.update(parsed_text)
        return _merge_embedded_payload(payload)

    payload["raw_body"] = text
    return payload


def _parse_json_bytes(body: bytes) -> dict[str, object] | None:
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_json_text(text: str) -> dict[str, object] | None:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_form_encoded(text: str) -> dict[str, object]:
    parsed = parse_qs(text, keep_blank_values=True)
    result: dict[str, object] = {}
    for key, values in parsed.items():
        if not values:
            continue
        result[key] = values if len(values) > 1 else values[0]
    return result


def _merge_embedded_payload(payload: dict[str, object]) -> dict[str, object]:
    for key in ("payload", "data", "body"):
        value = payload.get(key)
        if not isinstance(value, str):
            continue
        parsed = _parse_json_text(value)
        if isinstance(parsed, dict):
            merged = dict(payload)
            merged.update(parsed)
            return merged
    return payload


def _setup_logging(log_file: Path) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=log_file,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


app = create_app()
