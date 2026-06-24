from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.domain import (
    AnalysisResult,
    TranscriptionResult,
    build_result_row,
    load_managers,
    normalize_onlinepbx_payload,
    should_skip_call,
)
from app.services.retry import retry_async
from app.services.runtime_settings import RuntimeSettingsProvider
from app.services.state import SQLiteProcessedStore


class PBXClient(Protocol):
    async def get_record(self, uuid: str) -> dict[str, object] | None: ...
    async def download_recording(self, uuid: str) -> bytes: ...


class Transcriber(Protocol):
    async def transcribe(self, audio: bytes) -> str: ...


class Analyzer(Protocol):
    async def analyze(self, transcript: str, prompt: str, metadata: dict[str, str]) -> AnalysisResult: ...


class ResultSink(Protocol):
    async def append_row(self, row: dict[str, object]) -> None: ...


@dataclass(frozen=True)
class ProcessorConfig:
    managers_path: Path
    result_columns: tuple[str, ...]
    time_offset: str = "+0300"
    recording_delay_seconds: float = 180.0
    retry_attempts: int = 3
    retry_delay_seconds: float = 1.0
    max_transcript_chars: int = 24000
    min_client_words: int = 10
    write_skipped_rows: bool = True


@dataclass(frozen=True)
class ProcessOutcome:
    status: str
    uuid: str
    reason: str | None = None


class CallProcessor:
    def __init__(
        self,
        *,
        config: ProcessorConfig,
        pbx: PBXClient,
        transcriber: Transcriber,
        analyzer: Analyzer,
        sink: ResultSink,
        state: SQLiteProcessedStore,
        settings_provider: RuntimeSettingsProvider,
    ) -> None:
        self.config = config
        self.pbx = pbx
        self.transcriber = transcriber
        self.analyzer = analyzer
        self.sink = sink
        self.state = state
        self.settings_provider = settings_provider

    async def process_webhook(
        self,
        payload: dict[str, object],
        *,
        status_override: str | None = None,
        skip_recording_delay: bool = False,
    ) -> ProcessOutcome:
        managers = load_managers(self.config.managers_path)
        runtime_settings = await asyncio.to_thread(self.settings_provider.load)
        event = normalize_onlinepbx_payload(payload, managers, self.config.time_offset)

        if event.uuid and not self.state.claim_processing(event.uuid):
            return ProcessOutcome(status="skipped", uuid=event.uuid, reason="duplicate")

        try:
            if should_skip_call(event, runtime_settings.min_duration_seconds):
                if self.config.write_skipped_rows:
                    row = build_result_row(
                        event,
                        transcript=None,
                        status=status_override or "не состоялся",
                        columns=self.config.result_columns,
                    )
                    await retry_async(
                        lambda: self.sink.append_row(row),
                        attempts=self.config.retry_attempts,
                        delay_seconds=self.config.retry_delay_seconds,
                    )
                    if event.uuid:
                        self.state.mark_processed(event.uuid)
                    return ProcessOutcome(status="processed", uuid=event.uuid, reason="short_call")
                if event.uuid:
                    self.state.release_processing(event.uuid)
                return ProcessOutcome(status="skipped", uuid=event.uuid, reason="short_call")

            canonical_payload = await _enrich_payload_from_history(self.pbx, payload)
            event = normalize_onlinepbx_payload(canonical_payload, managers, self.config.time_offset)

            if self.config.recording_delay_seconds > 0 and not skip_recording_delay:
                await asyncio.sleep(self.config.recording_delay_seconds)

            audio = await retry_async(
                lambda: self.pbx.download_recording(event.uuid),
                attempts=self.config.retry_attempts,
                delay_seconds=self.config.retry_delay_seconds,
            )
            transcript = await retry_async(
                lambda: self.transcriber.transcribe(audio),
                attempts=self.config.retry_attempts,
                delay_seconds=self.config.retry_delay_seconds,
            )
            transcript_data = _coerce_transcription_result(transcript)
            trimmed_transcript = _trim_transcript(transcript_data.text, self.config.max_transcript_chars)

            if self.config.min_client_words > 0 and transcript_data.client_words < self.config.min_client_words:
                if self.config.write_skipped_rows:
                    row = build_result_row(
                        event,
                        transcript=trimmed_transcript,
                        status=status_override or "не состоялся",
                        columns=self.config.result_columns,
                    )
                    await retry_async(
                        lambda: self.sink.append_row(row),
                        attempts=self.config.retry_attempts,
                        delay_seconds=self.config.retry_delay_seconds,
                    )
                    if event.uuid:
                        self.state.mark_processed(event.uuid)
                    return ProcessOutcome(status="processed", uuid=event.uuid, reason="low_client_words")
                if event.uuid:
                    self.state.release_processing(event.uuid)
                return ProcessOutcome(status="skipped", uuid=event.uuid, reason="low_client_words")

            if not runtime_settings.analysis_enabled:
                row = build_result_row(
                    event,
                    transcript=trimmed_transcript,
                    status=status_override or "состоялся",
                    columns=self.config.result_columns,
                )
                await retry_async(
                    lambda: self.sink.append_row(row),
                    attempts=self.config.retry_attempts,
                    delay_seconds=self.config.retry_delay_seconds,
                )
                if event.uuid:
                    self.state.mark_processed(event.uuid)
                return ProcessOutcome(status="processed", uuid=event.uuid, reason="analysis_disabled")

            metadata = {
                "uuid": event.uuid,
                "manager": event.manager,
                "extension": event.extension,
                "direction": event.direction,
                "date": event.date,
            }
            analysis = await retry_async(
                lambda: self.analyzer.analyze(trimmed_transcript, runtime_settings.prompt, metadata),
                attempts=self.config.retry_attempts,
                delay_seconds=self.config.retry_delay_seconds,
            )
            row = build_result_row(
                event,
                analysis,
                trimmed_transcript,
                status=status_override or "состоялся",
                columns=self.config.result_columns,
            )
            await retry_async(
                lambda: self.sink.append_row(row),
                attempts=self.config.retry_attempts,
                delay_seconds=self.config.retry_delay_seconds,
            )
            self.state.mark_processed(event.uuid)
            return ProcessOutcome(status="processed", uuid=event.uuid)
        except Exception:
            if event.uuid:
                self.state.release_processing(event.uuid)
            raise


def _trim_transcript(transcript: str, max_chars: int) -> str:
    if len(transcript) <= max_chars:
        return transcript
    return transcript[:max_chars].rsplit(" ", 1)[0]


def _coerce_transcription_result(value: str | TranscriptionResult) -> TranscriptionResult:
    if isinstance(value, TranscriptionResult):
        return value
    return TranscriptionResult(text=str(value), client_words=_count_prefixed_words(str(value), "Клиент:"))


async def _enrich_payload_from_history(pbx: PBXClient, payload: dict[str, object]) -> dict[str, object]:
    uuid = str(payload.get("uuid") or "").strip()
    if not uuid:
        return payload

    record = await pbx.get_record(uuid)
    if not isinstance(record, dict):
        return payload

    merged = dict(payload)
    merged.update(record)
    if "start_stamp" in record or "end_stamp" in record:
        merged.pop("date", None)
    return merged


def _count_prefixed_words(transcript: str, prefix: str) -> int:
    count = 0
    for line in transcript.splitlines():
        if not line.startswith(prefix):
            continue
        text = line[len(prefix) :].strip()
        count += len([token for token in text.replace("\xa0", " ").split() if token])
    return count
