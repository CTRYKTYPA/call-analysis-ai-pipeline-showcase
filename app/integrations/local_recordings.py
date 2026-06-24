from __future__ import annotations

import re
from pathlib import Path
from typing import Any


RECORDING_NAME_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})_\[(?P<time>\d{2}_\d{2}_\d{2})]_(?P<client>\d+)_(?P<extension>\d+)(?: \(\d+\))?\.mp3$",
    re.IGNORECASE,
)


class LocalRecordingClient:
    def __init__(self, paths: list[str | Path], *, default_duration_seconds: int = 30) -> None:
        self.paths = [Path(path) for path in paths]
        self.default_duration_seconds = default_duration_seconds
        self._files_by_uuid: dict[str, Path] = {}

    async def list_records(self, _date_from: str, _date_to: str) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for file_path in self._expand_files():
            duration = _read_mp3_duration_seconds(file_path) or self.default_duration_seconds
            payload = parse_recording_filename(file_path, duration_seconds=duration)
            uuid = str(payload["uuid"])
            if uuid in self._files_by_uuid:
                continue
            self._files_by_uuid[uuid] = file_path
            records.append(payload)
        return records

    async def download_recording(self, uuid: str) -> bytes:
        return self._files_by_uuid[uuid].read_bytes()

    def _expand_files(self) -> list[Path]:
        files: list[Path] = []
        for path in self.paths:
            if path.is_dir():
                files.extend(sorted(path.glob("*.mp3"), key=_recording_sort_key))
            elif path.is_file():
                files.append(path)
        return [file for file in files if RECORDING_NAME_RE.match(file.name)]


def parse_recording_filename(path: str | Path, *, duration_seconds: int) -> dict[str, Any]:
    file_path = Path(path)
    match = RECORDING_NAME_RE.match(file_path.name)
    if not match:
        raise ValueError(f"Unsupported recording filename: {file_path.name}")

    call_date = match.group("date")
    call_time = match.group("time").replace("_", ":")
    return {
        "uuid": _recording_uuid(file_path),
        "caller": match.group("client"),
        "callee": match.group("extension"),
        "dialog_duration": int(duration_seconds),
        "date": f"{call_date} {call_time}",
    }


def _recording_uuid(path: Path) -> str:
    return re.sub(r" \(\d+\)$", "", path.stem)


def _recording_sort_key(path: Path) -> tuple[str, int, str]:
    copy_suffix = re.search(r" \((\d+)\)$", path.stem)
    copy_index = int(copy_suffix.group(1)) if copy_suffix else 0
    return (_recording_uuid(path), copy_index, path.name)


def _read_mp3_duration_seconds(path: Path) -> int | None:
    try:
        from mutagen.mp3 import MP3
    except ImportError:
        return None

    try:
        audio = MP3(path)
    except Exception:
        return None
    return max(1, round(audio.info.length))
