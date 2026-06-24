from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

import httpx


class OnlinePBXClient:
    def __init__(
        self,
        *,
        base_url: str,
        domain: str,
        api_key: str,
        time_offset: str = "+0300",
        http_client: httpx.AsyncClient | None = None,
        recording_url_attempts: int = 24,
        recording_url_delay_seconds: float = 15.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.domain = domain.strip("/")
        self.api_key = api_key
        self.time_offset = time_offset
        self.http_client = http_client or httpx.AsyncClient(timeout=60)
        self.recording_url_attempts = recording_url_attempts
        self.recording_url_delay_seconds = recording_url_delay_seconds
        self._auth_header: str | None = None

    async def download_recording(self, uuid: str) -> bytes:
        download_url: str | None = None
        last_payload: Any = None
        for attempt in range(1, self.recording_url_attempts + 1):
            response = await self.http_client.post(
                f"{self.base_url}/{self.domain}/mongo_history/search.json",
                headers=await self._build_api_headers(),
                json={"uuid": uuid, "download": 1},
            )
            response.raise_for_status()
            payload = response.json()
            last_payload = payload
            download_url = _extract_download_url(payload)
            if download_url:
                break
            if attempt < self.recording_url_attempts:
                logging.warning(
                    "OnlinePBX recording url is not ready yet for uuid=%s (attempt %s/%s)",
                    uuid,
                    attempt,
                    self.recording_url_attempts,
                )
                await asyncio.sleep(self.recording_url_delay_seconds)

        if not download_url:
            payload_type = type(last_payload).__name__
            raise RuntimeError(
                f"OnlinePBX did not return recording download url for uuid={uuid} after "
                f"{self.recording_url_attempts} attempts (payload_type={payload_type})"
            )

        recording_response = await self.http_client.get(download_url)
        recording_response.raise_for_status()
        return recording_response.content

    async def get_record(self, uuid: str) -> dict[str, Any] | None:
        response = await self.http_client.post(
            f"{self.base_url}/{self.domain}/mongo_history/search.json",
            headers=await self._build_api_headers(),
            json={"uuid": uuid},
        )
        response.raise_for_status()
        payload = response.json()
        records = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(records, list):
            return None
        for record in records:
            if isinstance(record, dict):
                return record
        return None

    async def list_records(self, date_from: str, date_to: str) -> list[dict[str, Any]]:
        response = await self.http_client.post(
            f"{self.base_url}/{self.domain}/mongo_history/search.json",
            headers=await self._build_api_headers(),
            json=_build_history_range(date_from, date_to),
        )
        response.raise_for_status()
        payload = response.json()
        records = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(records, list):
            return [record for record in records if isinstance(record, dict)]
        return []

    async def aclose(self) -> None:
        await self.http_client.aclose()

    async def _build_api_headers(self) -> dict[str, str]:
        if self._auth_header is None:
            response = await self.http_client.post(
                f"{self.base_url}/{self.domain}/auth.json",
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data={"auth_key": self.api_key},
            )
            response.raise_for_status()
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, dict):
                raise RuntimeError("OnlinePBX auth response does not contain credentials")
            key_id = data.get("key_id")
            key = data.get("key")
            if not isinstance(key_id, str) or not key_id or not isinstance(key, str) or not key:
                raise RuntimeError("OnlinePBX auth response is missing key_id/key")
            self._auth_header = f"{key_id}:{key}"

        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "domain": self.domain,
            "x-pbx-authentication": self._auth_header,
        }


def _build_history_range(date_from: str, date_to: str) -> dict[str, int]:
    start_dt = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    end_dt = datetime.strptime(date_to, "%Y-%m-%d").replace(
        hour=23,
        minute=59,
        second=59,
        tzinfo=timezone.utc,
    )
    return {
        "start_stamp_from": int(start_dt.timestamp()),
        "start_stamp_to": int(end_dt.timestamp()),
    }


def _extract_download_url(payload: Any) -> str | None:
    if isinstance(payload, str):
        return payload if _looks_like_download_url(payload) else None

    if isinstance(payload, dict):
        for key in ("data", "download_url", "record_url", "url", "recording_url", "link"):
            if key in payload:
                found = _extract_download_url(payload[key])
                if found:
                    return found
        for value in payload.values():
            found = _extract_download_url(value)
            if found:
                return found
        return None

    if isinstance(payload, list):
        for item in payload:
            found = _extract_download_url(item)
            if found:
                return found
        return None

    return None


def _looks_like_download_url(value: str) -> bool:
    normalized = value.strip()
    if not normalized.startswith(("http://", "https://")):
        return False
    lowered = normalized.lower()
    return "/download/" in lowered or lowered.endswith(".mp3") or "rec.mp3" in lowered
