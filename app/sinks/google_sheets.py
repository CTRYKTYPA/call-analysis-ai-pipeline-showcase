from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.domain import REQUIRED_COLUMNS
from app.services.runtime_settings import RuntimeSettings


@dataclass(frozen=True)
class BatchProgress:
    processed: int
    remaining: int
    errors: int
    started_at: str


class GoogleSheetsSink:
    def __init__(
        self,
        *,
        service_account_file: str | Path,
        spreadsheet_id: str,
        worksheet_name: str,
        columns=REQUIRED_COLUMNS,
        settings_worksheet_name: str = "Настройки",
        progress_worksheet_name: str = "Прогресс_пакет",
    ) -> None:
        try:
            import gspread
            from gspread.exceptions import WorksheetNotFound
        except ImportError as exc:  # pragma: no cover - optional production dependency
            raise RuntimeError("Install sheets dependencies with: pip install '.[sheets]'") from exc

        self._worksheet_not_found = WorksheetNotFound
        self._columns = list(columns)
        self._client = gspread.service_account(filename=str(service_account_file))
        self._spreadsheet = self._client.open_by_key(spreadsheet_id)
        self._worksheet = self._get_or_create_worksheet(worksheet_name)
        self._settings_worksheet = self._get_or_create_worksheet(settings_worksheet_name)
        self._progress_worksheet = self._get_or_create_worksheet(progress_worksheet_name)
        self._ensure_header()
        self._ensure_progress_sheet()

    async def append_row(self, row: dict[str, object]) -> None:
        values = [row.get(column) for column in self._columns]
        await asyncio.to_thread(
            self._worksheet.append_row,
            values,
            value_input_option="USER_ENTERED",
        )

    def load_runtime_settings(
        self,
        *,
        prompt_fallback: str,
        min_duration_fallback: int,
        analysis_enabled_fallback: bool = True,
    ) -> RuntimeSettings:
        prompt = self._settings_worksheet.acell("A1").value or prompt_fallback
        min_duration_raw = self._settings_worksheet.acell("B1").value
        analysis_raw = self._settings_worksheet.acell("C1").value
        min_duration = _parse_int(min_duration_raw, min_duration_fallback)
        analysis_enabled = _parse_bool(analysis_raw, analysis_enabled_fallback)
        return RuntimeSettings(
            prompt=prompt,
            min_duration_seconds=min_duration,
            analysis_enabled=analysis_enabled,
        )

    def existing_uuids(self) -> set[str]:
        header = self._worksheet.row_values(1)
        normalized_header = [str(value or "").strip().lower() for value in header]
        candidates = ("uuid_звонка", "uuid_Р·РІРѕРЅРєР°", "uuid")
        column_index = None
        for candidate in candidates:
            needle = str(candidate or "").strip().lower()
            for index, current in enumerate(normalized_header, start=1):
                if current == needle:
                    column_index = index
                    break
            if column_index is not None:
                break
        if column_index is None:
            return set()
        values = self._worksheet.col_values(column_index)
        return {value.strip() for value in values[1:] if isinstance(value, str) and value.strip()}

    def write_batch_progress(self, progress: BatchProgress) -> None:
        self._progress_worksheet.update(
            range_name="A1:D2",
            values=[
                ["обработано", "осталось", "ошибок", "последний_запуск"],
                [progress.processed, progress.remaining, progress.errors, progress.started_at],
            ],
            value_input_option="USER_ENTERED",
        )

    def _ensure_header(self) -> None:
        current_header = self._worksheet.row_values(1)
        expected_header = self._columns
        if current_header[: len(expected_header)] != expected_header:
            self._worksheet.update(range_name="A1", values=[expected_header], value_input_option="RAW")

    def _ensure_progress_sheet(self) -> None:
        current = self._progress_worksheet.get("A1:D2")
        if current and current[0][:4] == ["обработано", "осталось", "ошибок", "последний_запуск"]:
            return
        self._progress_worksheet.update(
            range_name="A1:D2",
            values=[["обработано", "осталось", "ошибок", "последний_запуск"], [0, 0, 0, ""]],
            value_input_option="RAW",
        )

    def _get_or_create_worksheet(self, title: str):
        try:
            return self._spreadsheet.worksheet(title)
        except self._worksheet_not_found:
            return self._spreadsheet.add_worksheet(title=title, rows=1000, cols=64)


def _parse_int(value: Any, fallback: int) -> int:
    if value in (None, ""):
        return fallback
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return fallback


def _parse_bool(value: Any, fallback: bool) -> bool:
    if value in (None, ""):
        return fallback
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on", "вкл", "включено", "enabled", "да"}:
        return True
    if text in {"0", "false", "no", "off", "выкл", "выключено", "disabled", "нет"}:
        return False
    return fallback
