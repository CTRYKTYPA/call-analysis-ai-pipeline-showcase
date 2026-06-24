from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass
from io import BytesIO
from typing import Any

import httpx

from app.domain import AnalysisResult


@dataclass
class SberToken:
    access_token: str
    expires_at: float | None = None


class SberOAuthClient:
    def __init__(
        self,
        *,
        authorization_key: str,
        scope: str,
        oauth_url: str = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth",
        verify_ssl: bool = True,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.authorization_key = authorization_key
        self.scope = scope
        self.oauth_url = oauth_url
        self.verify_ssl = verify_ssl
        self.http_client = http_client or httpx.AsyncClient(timeout=60, verify=verify_ssl)
        self._token: SberToken | None = None

    async def get_token(self) -> str:
        if self._token is not None and (
            self._token.expires_at is None or time.time() < self._token.expires_at - 60
        ):
            return self._token.access_token

        delay = 1.0
        last_error: Exception | None = None
        for _ in range(4):
            try:
                response = await self.http_client.post(
                    self.oauth_url,
                    headers={
                        "Authorization": f"Basic {self.authorization_key}",
                        "RqUID": str(uuid.uuid4()),
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                    data={"scope": self.scope},
                )
                if response.status_code in {429, 500, 502, 503, 504}:
                    await asyncio.sleep(delay)
                    delay *= 2
                    continue
                response.raise_for_status()
                payload = response.json()
                token = str(payload["access_token"])
                expires_at = payload.get("expires_at")
                expires_at_seconds: float | None = None
                if expires_at is not None:
                    expires_at_seconds = float(expires_at) / 1000.0
                self._token = SberToken(access_token=token, expires_at=expires_at_seconds)
                return token
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                await asyncio.sleep(delay)
                delay *= 2
        assert last_error is not None
        raise last_error

    def invalidate_token(self) -> None:
        self._token = None


class SaluteSpeechClient:
    def __init__(
        self,
        *,
        oauth: SberOAuthClient,
        endpoint: str = "https://smartspeech.sber.ru/rest/v1/speech:recognize",
        async_upload_endpoint: str = "https://smartspeech.sber.ru/rest/v1/data:upload",
        async_recognize_endpoint: str = "https://smartspeech.sber.ru/rest/v1/speech:async_recognize",
        async_task_endpoint: str = "https://smartspeech.sber.ru/rest/v1/task:get",
        async_download_endpoint: str = "https://smartspeech.sber.ru/rest/v1/data:download",
        sync_max_duration_seconds: int = 60,
        poll_interval_seconds: float = 2.0,
        max_poll_attempts: int = 120,
        verify_ssl: bool = True,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.oauth = oauth
        self.endpoint = endpoint
        self.async_upload_endpoint = async_upload_endpoint
        self.async_recognize_endpoint = async_recognize_endpoint
        self.async_task_endpoint = async_task_endpoint
        self.async_download_endpoint = async_download_endpoint
        self.sync_max_duration_seconds = sync_max_duration_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.max_poll_attempts = max_poll_attempts
        self.verify_ssl = verify_ssl
        self.http_client = http_client or httpx.AsyncClient(timeout=300, verify=verify_ssl)

    async def transcribe(self, audio: bytes) -> str:
        token = await self.oauth.get_token()
        metadata = _detect_audio_metadata(audio)
        if int(metadata["duration_seconds"]) <= self.sync_max_duration_seconds:
            return await self._transcribe_sync(token, audio, metadata)
        return await self._transcribe_async(token, audio, metadata)

    async def _transcribe_sync(
        self,
        token: str,
        audio: bytes,
        metadata: dict[str, object],
    ) -> str:
        response = await self.http_client.post(
            self.endpoint,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": str(metadata["content_type"]),
                "Accept": "application/json",
            },
            params={"language": "ru-RU", "diarization": "true"},
            content=audio,
        )
        response.raise_for_status()
        return _extract_transcript(response.json())

    async def _transcribe_async(
        self,
        token: str,
        audio: bytes,
        metadata: dict[str, object],
    ) -> str:
        upload_response = await self.http_client.post(
            self.async_upload_endpoint,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": str(metadata["content_type"]),
                "Accept": "application/json",
            },
            content=audio,
        )
        upload_response.raise_for_status()
        request_file_id = str(upload_response.json()["result"]["request_file_id"])

        create_response = await self.http_client.post(
            self.async_recognize_endpoint,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json={
                "request_file_id": request_file_id,
                "options": {
                    "audio_encoding": str(metadata["audio_encoding"]),
                    "sample_rate": int(metadata["sample_rate"]),
                    "channels_count": int(metadata["channels_count"]),
                },
            },
        )
        create_response.raise_for_status()
        task_id = str(create_response.json()["result"]["id"])
        response_file_id = await self._wait_for_async_result(token, task_id)

        download_response = await self.http_client.get(
            self.async_download_endpoint,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            params={"response_file_id": response_file_id},
        )
        download_response.raise_for_status()
        return _extract_transcript(download_response.json())

    async def _wait_for_async_result(self, token: str, task_id: str) -> str:
        for attempt in range(self.max_poll_attempts):
            response = await self.http_client.get(
                self.async_task_endpoint,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                params={"id": task_id},
            )
            response.raise_for_status()
            payload = response.json().get("result") or {}
            status = str(payload.get("status") or "").upper()
            if status == "DONE":
                response_file_id = payload.get("response_file_id")
                if not response_file_id:
                    raise RuntimeError("SaluteSpeech async task completed without response_file_id")
                return str(response_file_id)
            if status in {"ERROR", "FAILED", "CANCELED", "CANCELLED"}:
                raise RuntimeError(f"SaluteSpeech async task failed with status={status}")
            if attempt + 1 < self.max_poll_attempts and self.poll_interval_seconds > 0:
                await asyncio.sleep(self.poll_interval_seconds)
        raise TimeoutError(f"Timed out waiting for SaluteSpeech task {task_id}")


class GigaChatClient:
    def __init__(
        self,
        *,
        oauth: SberOAuthClient,
        model: str = "GigaChat",
        endpoint: str = "https://gigachat.devices.sberbank.ru/api/v1/chat/completions",
        temperature: float = 0.3,
        verify_ssl: bool = True,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.oauth = oauth
        self.model = model
        self.endpoint = endpoint
        self.temperature = temperature
        self.verify_ssl = verify_ssl
        self.http_client = http_client or httpx.AsyncClient(timeout=180, verify=verify_ssl)

    async def analyze(self, transcript: str, prompt: str, metadata: dict[str, str]) -> AnalysisResult:
        token = await self.oauth.get_token()
        response = await self._send_request(token, transcript, prompt, metadata)
        if response.status_code == 401:
            self.oauth.invalidate_token()
            token = await self.oauth.get_token()
            response = await self._send_request(token, transcript, prompt, metadata)
        response.raise_for_status()
        payload = response.json()
        content = payload["choices"][0]["message"]["content"]
        return self.parse_analysis_response(content)

    async def _send_request(
        self,
        token: str,
        transcript: str,
        prompt: str,
        metadata: dict[str, str],
    ) -> httpx.Response:
        return await self.http_client.post(
            self.endpoint,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={
                "model": self.model,
                "temperature": self.temperature,
                "messages": [
                    {"role": "system", "content": prompt},
                    {
                        "role": "user",
                        "content": (
                            "Верни только JSON по ТЗ. "
                            f"Метаданные: {json.dumps(metadata, ensure_ascii=False)}\n\n"
                            f"Транскрипт:\n{transcript}"
                        ),
                    },
                ],
            },
        )

    @staticmethod
    def parse_analysis_response(content: str) -> AnalysisResult:
        data = json.loads(_extract_json_text(content))
        legacy_scores = data.get("оценки")
        if isinstance(legacy_scores, dict):
            incoming_extra = data.get("входящий_доп") if isinstance(data.get("входящий_доп"), dict) else {}
            merged_scores = dict(legacy_scores)
            merged_scores.update(incoming_extra)
            return AnalysisResult(
                call_type=data.get("тип"),
                scores=merged_scores,
                total=data.get("итог"),
                summary=data.get("резюме"),
                main_error=data.get("главная_ошибка"),
                advice=data.get("совет"),
            )

        scores = {
            key: data.get(key)
            for key in (
                "приветствие",
                "потребность",
                "презентация",
                "акции",
                "возражения",
                "ценность_продления",
                "следующий_шаг",
                "тон",
                "энергичность",
                "решение_вопроса",
                "инициатива",
                "использование_скрипта",
                "тема_обращения",
                "тональность_клиента",
                "отзыв_клиента",
            )
        }
        return AnalysisResult(
            call_type=data.get("тип"),
            scores=scores,
            total=_resolve_total(data, scores),
            summary=data.get("резюме"),
            main_error=data.get("главная_ошибка"),
            advice=data.get("совет"),
        )


def _extract_json_text(content: str) -> str:
    stripped = content.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, flags=re.DOTALL)
    if fenced:
        return fenced.group(1)
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start >= 0 and end >= start:
        return stripped[start : end + 1]
    return stripped


def _resolve_total(data: dict[str, Any], scores: dict[str, Any]) -> float | int | None:
    explicit_total = data.get("итог")
    if isinstance(explicit_total, (int, float)):
        return explicit_total

    numeric_scores: list[float] = []
    for key, value in scores.items():
        if key == "использование_скрипта" or value is None or isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            numeric_scores.append(float(value))
    if not numeric_scores:
        return None
    return round(sum(numeric_scores) / len(numeric_scores), 1)


def _extract_transcript(payload: Any) -> str:
    if isinstance(payload, list):
        lines: list[str] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            for result in item.get("results") or []:
                if not isinstance(result, dict):
                    continue
                text = result.get("normalized_text") or result.get("text")
                if text:
                    lines.append(str(text))
        return "\n".join(lines)
    if isinstance(payload, dict):
        if isinstance(payload.get("text"), str):
            return payload["text"]
        if isinstance(payload.get("result"), str):
            return payload["result"]
        if isinstance(payload.get("results"), list):
            lines: list[str] = []
            for item in payload["results"]:
                if not isinstance(item, dict):
                    continue
                speaker = item.get("speaker") or item.get("speaker_id") or "Спикер"
                text = item.get("text") or item.get("transcript")
                if text:
                    lines.append(f"{speaker}: {text}")
            return "\n".join(lines)
    return str(payload)


def _detect_audio_metadata(audio: bytes) -> dict[str, object]:
    metadata = {
        "duration_seconds": 61,
        "content_type": "audio/mpeg",
        "audio_encoding": "MP3",
        "sample_rate": 8000,
        "channels_count": 1,
    }
    try:
        from mutagen.mp3 import MP3
    except ImportError:
        return metadata

    try:
        info = MP3(BytesIO(audio)).info
    except Exception:
        return metadata

    duration = getattr(info, "length", 0) or 0
    sample_rate = getattr(info, "sample_rate", 8000) or 8000
    channels = getattr(info, "channels", 1) or 1
    metadata["duration_seconds"] = max(1, round(float(duration)))
    metadata["sample_rate"] = int(sample_rate)
    metadata["channels_count"] = int(channels)
    return metadata
