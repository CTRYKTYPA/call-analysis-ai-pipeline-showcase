from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


LEGACY_REQUIRED_COLUMNS = [
    "дата",
    "менеджер",
    "телефон",
    "длительность_мин",
    "тип_звонка",
    "итог",
    "приветствие",
    "потребность",
    "презентация",
    "акции",
    "возражения",
    "следующий_шаг",
    "тон",
    "энергичность",
    "решение_вопроса",
    "инициатива",
    "резюме",
    "главная_ошибка",
    "совет",
    "тема_обращения",
    "тональность_клиента",
    "отзыв_клиента",
    "транскрипт",
]

V4_REQUIRED_COLUMNS = [
    *LEGACY_REQUIRED_COLUMNS,
    "uuid_звонка",
    "направление",
    "номер_клиента",
    "статус",
    "ценность_продления",
    "использование_скрипта",
]

REQUIRED_COLUMNS = V4_REQUIRED_COLUMNS


@dataclass(frozen=True)
class CallEvent:
    uuid: str
    caller: str
    callee: str
    duration_seconds: int
    date: str
    extension: str
    manager: str
    direction: str
    client_number: str


@dataclass(frozen=True)
class AnalysisResult:
    call_type: str | None = None
    scores: dict[str, Any] = field(default_factory=dict)
    total: float | int | None = None
    summary: str | None = None
    main_error: str | None = None
    advice: str | None = None


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    client_words: int = 0


def load_managers(path: str | Path) -> dict[str, str]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {str(extension): str(name) for extension, name in data.items()}


def normalize_onlinepbx_payload(
    payload: dict[str, Any],
    managers: dict[str, str],
    time_offset: str = "+0300",
) -> CallEvent:
    caller = str(payload.get("caller") or payload.get("caller_id_number") or "").strip()
    callee = str(payload.get("callee") or payload.get("destination_number") or "").strip()
    duration = _parse_duration(
        payload.get(
            "dialog_duration",
            payload.get("call_duration", payload.get("user_talk_time", payload.get("duration", 0))),
        )
    )
    direction_hint = _map_direction(payload.get("direction") or payload.get("accountcode"))

    if caller in managers:
        extension = caller
        direction = "исходящий"
        client_number = callee
    elif callee in managers:
        extension = callee
        direction = "входящий"
        client_number = caller
    else:
        event_extension = _extract_event_extension(payload.get("events"), managers)
        if event_extension:
            extension = event_extension
            direction = direction_hint or _infer_direction_from_extension(caller, callee, extension)
            client_number = _infer_client_number(caller, callee, extension, direction)
        else:
            extension, direction, client_number = _fallback_participants(caller, callee, direction_hint)

    return CallEvent(
        uuid=str(payload.get("uuid", "")).strip(),
        caller=caller,
        callee=callee,
        duration_seconds=duration,
        date=_normalize_date(payload, time_offset),
        extension=extension,
        manager=managers.get(extension, extension),
        direction=direction,
        client_number=client_number,
    )


def should_skip_call(event: CallEvent, min_duration_seconds: int) -> bool:
    return event.duration_seconds < min_duration_seconds


def build_result_row(
    event: CallEvent,
    analysis: AnalysisResult | None = None,
    transcript: str | None = None,
    status: str = "состоялся",
    columns: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    analysis = analysis or AnalysisResult()
    values = analysis.scores
    output_columns = list(columns or REQUIRED_COLUMNS)
    row = {
        "дата": event.date,
        "менеджер": event.manager,
        "телефон": event.client_number,
        "длительность_мин": round(event.duration_seconds / 60, 2),
        "тип_звонка": analysis.call_type,
        "итог": analysis.total,
        "приветствие": values.get("приветствие"),
        "потребность": values.get("потребность"),
        "презентация": values.get("презентация"),
        "акции": values.get("акции"),
        "возражения": values.get("возражения"),
        "следующий_шаг": values.get("следующий_шаг"),
        "тон": values.get("тон"),
        "энергичность": values.get("энергичность"),
        "решение_вопроса": values.get("решение_вопроса"),
        "инициатива": values.get("инициатива"),
        "резюме": analysis.summary,
        "главная_ошибка": analysis.main_error,
        "совет": analysis.advice,
        "тема_обращения": values.get("тема_обращения"),
        "тональность_клиента": values.get("тональность_клиента"),
        "отзыв_клиента": values.get("отзыв_клиента"),
        "транскрипт": transcript,
        "uuid_звонка": event.uuid,
        "направление": event.direction,
        "номер_клиента": event.client_number,
        "статус": status,
        "ценность_продления": values.get("ценность_продления"),
        "использование_скрипта": values.get("использование_скрипта"),
    }
    return {column: row[column] for column in output_columns}


def get_required_columns(schema: str) -> list[str]:
    if schema == "legacy":
        return list(LEGACY_REQUIRED_COLUMNS)
    if schema == "v4":
        return list(V4_REQUIRED_COLUMNS)
    raise ValueError(f"Unsupported output schema: {schema}")


def _parse_duration(value: Any) -> int:
    if value is None or value == "":
        return 0
    return int(float(value))


def _extract_event_extension(events: Any, managers: dict[str, str]) -> str | None:
    if not isinstance(events, list):
        return None
    for event in events:
        if not isinstance(event, dict):
            continue
        number = str(event.get("number") or "").strip()
        if number in managers:
            return number
    return None


def _normalize_date(payload: dict[str, Any], time_offset: str) -> str:
    for key in ("date", "start_stamp", "end_stamp"):
        formatted = _format_date_value(payload.get(key), time_offset)
        if formatted:
            return formatted
    return ""


def _format_date_value(value: Any, time_offset: str) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return _format_timestamp(float(value), time_offset)

    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return _format_timestamp(float(text), time_offset)

    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text

    if parsed.tzinfo is None:
        return parsed.strftime("%Y-%m-%d %H:%M:%S")
    return parsed.astimezone(_parse_timezone(time_offset)).strftime("%Y-%m-%d %H:%M:%S")


def _format_timestamp(value: float, time_offset: str) -> str:
    timestamp = value / 1000.0 if abs(value) >= 1_000_000_000_000 else value
    dt = datetime.fromtimestamp(timestamp, tz=timezone.utc).astimezone(_parse_timezone(time_offset))
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _parse_timezone(time_offset: str) -> timezone:
    text = time_offset.strip()
    if not text:
        return timezone.utc
    if len(text) == 6 and text[3] == ":":
        text = text[:3] + text[4:]
    if len(text) != 5 or text[0] not in "+-" or not text[1:].isdigit():
        return timezone.utc
    sign = -1 if text[0] == "-" else 1
    hours = int(text[1:3])
    minutes = int(text[3:5])
    return timezone(sign * timedelta(hours=hours, minutes=minutes))


def _map_direction(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    if text in {"incoming", "inbound", "входящий"}:
        return "входящий"
    if text in {"outgoing", "outbound", "исходящий"}:
        return "исходящий"
    return None


def _infer_direction_from_extension(caller: str, callee: str, extension: str) -> str:
    if extension == caller:
        return "исходящий"
    if extension == callee:
        return "входящий"
    return "неизвестно"


def _infer_client_number(caller: str, callee: str, extension: str, direction: str) -> str:
    if direction == "исходящий":
        return callee if callee != extension else caller
    if direction == "входящий":
        return caller if caller != extension else callee
    return callee if caller == extension else caller


def _fallback_participants(caller: str, callee: str, direction_hint: str | None = None) -> tuple[str, str, str]:
    if _looks_like_extension(caller):
        return caller, "исходящий", callee
    if _looks_like_extension(callee):
        return callee, "входящий", caller
    if direction_hint == "исходящий":
        return caller or callee, direction_hint, callee or caller
    if direction_hint == "входящий":
        return callee or caller, direction_hint, caller or callee
    return caller or callee, "неизвестно", callee or caller


def _looks_like_extension(value: str) -> bool:
    return value.isdigit() and 2 <= len(value) <= 6


