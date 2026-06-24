from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from io import BytesIO
from typing import Any
from urllib.parse import quote

import httpx

from app.domain import TranscriptionResult


class YandexSpeechKitClient:
    def __init__(
        self,
        *,
        api_key: str,
        folder_id: str,
        bucket_name: str,
        access_key_id: str,
        secret_access_key: str,
        storage_endpoint: str = "https://storage.yandexcloud.net",
        speech_endpoint: str = "https://stt.api.cloud.yandex.net/stt/v3/recognizeFileAsync",
        operations_endpoint: str = "https://stt.api.cloud.yandex.net/stt/v3/getRecognition",
        delete_endpoint: str = "https://stt.api.cloud.yandex.net/stt/v3/deleteRecognition",
        language_code: str = "ru-RU",
        recognition_model: str = "",
        audio_encoding: str = "MP3",
        object_prefix: str = "call-recordings",
        poll_interval_seconds: float = 5.0,
        max_poll_attempts: int = 120,
        verify_ssl: bool = True,
        http_client: httpx.AsyncClient | None = None,
        storage_client: Any | None = None,
    ) -> None:
        self.api_key = api_key
        self.folder_id = folder_id
        self.bucket_name = bucket_name
        self.storage_endpoint = storage_endpoint.rstrip("/")
        self.speech_endpoint = speech_endpoint
        self.operations_endpoint = operations_endpoint.rstrip("/")
        self.delete_endpoint = delete_endpoint.rstrip("/")
        self.language_code = language_code
        self.recognition_model = recognition_model or "general"
        self.audio_encoding = audio_encoding
        self.object_prefix = object_prefix.strip("/")
        self.poll_interval_seconds = poll_interval_seconds
        self.max_poll_attempts = max_poll_attempts
        self.verify_ssl = verify_ssl
        self.http_client = http_client or httpx.AsyncClient(timeout=300, verify=verify_ssl)
        self.storage_client = storage_client or _build_storage_client(
            endpoint_url=self.storage_endpoint,
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
        )

    async def transcribe(self, audio: bytes) -> TranscriptionResult:
        object_key = self._build_object_key(audio)
        await asyncio.to_thread(
            self.storage_client.upload_fileobj,
            BytesIO(audio),
            self.bucket_name,
            object_key,
        )
        audio_uri = f"{self.storage_endpoint}/{self.bucket_name}/{quote(object_key)}"
        operation_id: str | None = None
        try:
            if self._is_v2_mode():
                operation_id = await self._start_recognition_v2(audio_uri)
                payload = await self._wait_for_operation_v2(operation_id)
                text = _extract_transcript_v2(payload)
                return TranscriptionResult(text=text, client_words=0)
            operation_id = await self._start_recognition(audio_uri)
            events = await self._wait_for_recognition(operation_id)
            return _build_transcription_result(events)
        finally:
            if operation_id and not self._is_v2_mode():
                await self._delete_recognition(operation_id)
            try:
                await asyncio.to_thread(
                    self.storage_client.delete_object,
                    Bucket=self.bucket_name,
                    Key=object_key,
                )
            except Exception:
                pass

    def _build_object_key(self, _audio: bytes) -> str:
        prefix = f"{self.object_prefix}/" if self.object_prefix else ""
        extension = self.audio_encoding.lower()
        return f"{prefix}{uuid.uuid4()}.{extension}"

    async def _start_recognition(self, audio_uri: str) -> str:
        response = await self.http_client.post(
            self.speech_endpoint,
            headers=self._base_headers(),
            json={
                "uri": audio_uri,
                "recognitionModel": _build_recognition_model(
                    language_code=self.language_code,
                    model=self.recognition_model,
                    audio_encoding=self.audio_encoding,
                ),
            },
        )
        response.raise_for_status()
        payload = response.json()
        operation_id = payload.get("id")
        if not operation_id:
            raise RuntimeError("Yandex SpeechKit did not return operation id")
        return str(operation_id)

    async def _start_recognition_v2(self, audio_uri: str) -> str:
        response = await self.http_client.post(
            self.speech_endpoint,
            headers={
                "Authorization": f"Api-Key {self.api_key}",
                "Content-Type": "application/json",
            },
            json={
                "config": {
                    "specification": _build_specification_v2(
                        self.language_code,
                        self.recognition_model,
                        self.audio_encoding,
                    )
                },
                "audio": {"uri": audio_uri},
            },
        )
        response.raise_for_status()
        payload = response.json()
        operation_id = payload.get("id")
        if not operation_id:
            raise RuntimeError("Yandex SpeechKit did not return operation id")
        return str(operation_id)

    async def _wait_for_recognition(self, operation_id: str) -> list[dict[str, Any]]:
        last_events: list[dict[str, Any]] = []
        for attempt in range(self.max_poll_attempts):
            response = await self.http_client.get(
                self.operations_endpoint,
                headers=self._base_headers(),
                params={"operationId": operation_id},
            )
            response.raise_for_status()
            events = _parse_json_stream(response.text)
            if events:
                last_events = events
                if _recognition_is_closed(events):
                    return events
            if attempt + 1 < self.max_poll_attempts and self.poll_interval_seconds > 0:
                await asyncio.sleep(self.poll_interval_seconds)
        if last_events:
            return last_events
        raise TimeoutError(f"Timed out waiting for Yandex SpeechKit operation {operation_id}")

    async def _wait_for_operation_v2(self, operation_id: str) -> dict[str, Any]:
        for attempt in range(self.max_poll_attempts):
            response = await self.http_client.get(
                f"{self.operations_endpoint}/{operation_id}",
                headers={"Authorization": f"Api-Key {self.api_key}"},
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("done") is True:
                if "error" in payload:
                    raise RuntimeError(f"Yandex SpeechKit operation failed: {payload['error']}")
                return payload.get("response") or {}
            if attempt + 1 < self.max_poll_attempts and self.poll_interval_seconds > 0:
                await asyncio.sleep(self.poll_interval_seconds)
        raise TimeoutError(f"Timed out waiting for Yandex SpeechKit operation {operation_id}")

    async def _delete_recognition(self, operation_id: str) -> None:
        try:
            response = await self.http_client.delete(
                self.delete_endpoint,
                headers=self._base_headers(),
                params={"operationId": operation_id},
            )
            response.raise_for_status()
        except Exception:
            pass

    def _base_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Api-Key {self.api_key}",
            "x-folder-id": self.folder_id,
            "Content-Type": "application/json",
        }

    def _is_v2_mode(self) -> bool:
        return "/speech/stt/v2/" in self.speech_endpoint


def _build_storage_client(*, endpoint_url: str, access_key_id: str, secret_access_key: str) -> Any:
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:  # pragma: no cover - optional runtime dependency
        raise RuntimeError("Install boto3 to use Yandex Object Storage") from exc

    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        region_name="ru-central1",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def _build_recognition_model(*, language_code: str, model: str, audio_encoding: str) -> dict[str, Any]:
    return {
        "model": model,
        "audioFormat": {"containerAudio": {"containerAudioType": audio_encoding}},
        "audioProcessingType": "FULL_DATA",
        "textNormalization": {"textNormalization": "TEXT_NORMALIZATION_ENABLED"},
        "languageRestriction": {
            "restrictionType": "WHITELIST",
            "languageCode": [language_code],
        },
        "speakerLabeling": {"speakerLabeling": "SPEAKER_LABELING_ENABLED"},
    }


def _build_specification_v2(language_code: str, model: str, audio_encoding: str) -> dict[str, Any]:
    specification: dict[str, Any] = {
        "languageCode": language_code,
        "audioEncoding": audio_encoding,
    }
    if model:
        specification["model"] = model
    return specification


def _parse_json_stream(payload: str) -> list[dict[str, Any]]:
    decoder = json.JSONDecoder()
    index = 0
    events: list[dict[str, Any]] = []
    while index < len(payload):
        while index < len(payload) and payload[index].isspace():
            index += 1
        if index >= len(payload):
            break
        event, next_index = decoder.raw_decode(payload, index)
        if isinstance(event, dict):
            events.append(event)
        index = next_index
    return events


def _recognition_is_closed(events: list[dict[str, Any]]) -> bool:
    for event in events:
        status = event.get("statusCode")
        if isinstance(status, dict) and status.get("codeType") == "CLOSED":
            return True
    return False


def _extract_transcript_v2(payload: dict[str, Any]) -> str:
    lines: list[str] = []
    for chunk in payload.get("chunks") or []:
        if not isinstance(chunk, dict):
            continue
        alternatives = chunk.get("alternatives") or []
        if not alternatives:
            continue
        alternative = alternatives[0]
        if not isinstance(alternative, dict):
            continue
        text = alternative.get("text")
        if text:
            lines.append(str(text))
    return "\n".join(lines)


@dataclass(frozen=True)
class _Utterance:
    index: int
    channel_tag: str
    text: str
    start_ms: int


def _build_transcription_result(events: list[dict[str, Any]]) -> TranscriptionResult:
    utterances = _extract_utterances(events)
    if not utterances:
        return TranscriptionResult(text="", client_words=0)

    manager_tag = _resolve_manager_tag(utterances)
    lines: list[str] = []
    client_words = 0
    for utterance in utterances:
        speaker = "Менеджер" if utterance.channel_tag == manager_tag else "Клиент"
        lines.append(f"{speaker}: {utterance.text}")
        if speaker == "Клиент":
            client_words += _count_words(utterance.text)
    return TranscriptionResult(text="\n".join(lines), client_words=client_words)


def _extract_utterances(events: list[dict[str, Any]]) -> list[_Utterance]:
    utterances_by_index: dict[int, _Utterance] = {}
    event_counter = 0
    for event in events:
        final = event.get("final")
        if isinstance(final, dict):
            utterance = _build_utterance(final, event, _event_index(event, event_counter))
            if utterance is not None:
                utterances_by_index[utterance.index] = utterance
        refinement = event.get("finalRefinement")
        if isinstance(refinement, dict):
            utterance = _build_refined_utterance(refinement, event, utterances_by_index)
            if utterance is not None:
                utterances_by_index[utterance.index] = utterance
        event_counter += 1
    return sorted(utterances_by_index.values(), key=lambda item: (item.start_ms, item.index))


def _build_utterance(final: dict[str, Any], event: dict[str, Any], index: int) -> _Utterance | None:
    alternatives = final.get("alternatives")
    if not isinstance(alternatives, list) or not alternatives:
        return None
    alternative = alternatives[0]
    if not isinstance(alternative, dict):
        return None
    text = str(alternative.get("text") or "").strip()
    if not text:
        return None
    channel_tag = str(event.get("channelTag") or "0")
    start_ms = _extract_start_ms(alternative)
    return _Utterance(index=index, channel_tag=channel_tag, text=text, start_ms=start_ms)


def _build_refined_utterance(
    refinement: dict[str, Any],
    event: dict[str, Any],
    utterances_by_index: dict[int, _Utterance],
) -> _Utterance | None:
    normalized = refinement.get("normalizedText")
    if not isinstance(normalized, dict):
        return None
    final_index = refinement.get("finalIndex")
    try:
        index = int(final_index)
    except (TypeError, ValueError):
        return None
    base = utterances_by_index.get(index)
    if base is None:
        base = _build_utterance(normalized, event, index)
        if base is None:
            return None
    alternatives = normalized.get("alternatives")
    if not isinstance(alternatives, list) or not alternatives:
        return base
    alternative = alternatives[0]
    if not isinstance(alternative, dict):
        return base
    text = str(alternative.get("text") or "").strip()
    if not text:
        return base
    start_ms = _extract_start_ms(alternative) or base.start_ms
    return _Utterance(index=index, channel_tag=base.channel_tag, text=text, start_ms=start_ms)


def _event_index(event: dict[str, Any], default_index: int) -> int:
    audio_cursors = event.get("audioCursors")
    if isinstance(audio_cursors, dict):
        final_index = audio_cursors.get("finalIndex")
        try:
            return int(final_index)
        except (TypeError, ValueError):
            pass
    return default_index


def _extract_start_ms(alternative: dict[str, Any]) -> int:
    words = alternative.get("words")
    if isinstance(words, list):
        for word in words:
            if not isinstance(word, dict):
                continue
            start_ms = word.get("startTimeMs")
            try:
                return int(start_ms)
            except (TypeError, ValueError):
                continue
    return 0


def _resolve_manager_tag(utterances: list[_Utterance]) -> str:
    greeting_tags: dict[str, int] = {}
    for utterance in utterances:
        if utterance.start_ms > 10_000:
            continue
        lowered = utterance.text.lower()
        if any(greeting in lowered for greeting in ("здравствуйте", "добрый день", "доброе утро", "добрый вечер")):
            greeting_tags[utterance.channel_tag] = greeting_tags.get(utterance.channel_tag, 0) + 1
    if greeting_tags:
        return max(greeting_tags, key=greeting_tags.get)
    return utterances[0].channel_tag


def _count_words(text: str) -> int:
    return len([token for token in text.replace("\xa0", " ").split() if token])
