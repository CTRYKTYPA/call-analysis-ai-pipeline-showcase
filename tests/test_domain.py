from pathlib import Path

import pytest

from app.domain import (
    LEGACY_REQUIRED_COLUMNS,
    REQUIRED_COLUMNS,
    V4_REQUIRED_COLUMNS,
    AnalysisResult,
    build_result_row,
    get_required_columns,
    load_managers,
    normalize_onlinepbx_payload,
    should_skip_call,
)


def test_v4_required_columns_match_extended_google_sheet_header() -> None:
    assert REQUIRED_COLUMNS == V4_REQUIRED_COLUMNS
    assert V4_REQUIRED_COLUMNS == [
        "дата",
        "менеджер",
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
        "uuid_звонка",
        "направление",
        "номер_клиента",
        "статус",
        "ценность_продления",
        "использование_скрипта",
    ]


def test_legacy_required_columns_match_original_google_sheet_header() -> None:
    assert LEGACY_REQUIRED_COLUMNS == [
        "дата",
        "менеджер",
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


def test_get_required_columns_supports_legacy_and_v4() -> None:
    assert get_required_columns("legacy") == LEGACY_REQUIRED_COLUMNS
    assert get_required_columns("v4") == V4_REQUIRED_COLUMNS


def test_load_managers_reads_extension_mapping(tmp_path: Path) -> None:
    managers_file = tmp_path / "managers.json"
    managers_file.write_text('{"101": "Ivanova Anna"}', encoding="utf-8")

    assert load_managers(managers_file) == {"101": "Ivanova Anna"}


def test_normalize_payload_detects_inbound_manager_from_callee() -> None:
    payload = {
        "uuid": "call-1",
        "caller": "+79990001122",
        "callee": "101",
        "dialog_duration": 95,
        "date": "2026-04-22 12:10:00",
    }

    event = normalize_onlinepbx_payload(payload, {"101": "Ivanova Anna"})

    assert event.uuid == "call-1"
    assert event.extension == "101"
    assert event.manager == "Ivanova Anna"
    assert event.direction == "входящий"
    assert event.client_number == "+79990001122"


def test_normalize_payload_detects_outbound_manager_from_caller() -> None:
    payload = {
        "uuid": "call-2",
        "caller": "102",
        "callee": "+79990001122",
        "dialog_duration": "181",
        "date": "2026-04-22 12:15:00",
    }

    event = normalize_onlinepbx_payload(payload, {"102": "Kozlov Sergey"})

    assert event.extension == "102"
    assert event.manager == "Kozlov Sergey"
    assert event.direction == "исходящий"
    assert event.client_number == "+79990001122"
    assert event.duration_seconds == 181


def test_normalize_payload_formats_unix_timestamp_date_in_local_offset() -> None:
    payload = {
        "uuid": "call-ts",
        "caller": "101",
        "callee": "+79990001122",
        "dialog_duration": 32,
        "date": "1777616565",
    }

    event = normalize_onlinepbx_payload(payload, {"101": "Ivanova Anna"})

    assert event.date == "2026-05-01 09:22:45"


def test_normalize_payload_supports_onlinepbx_history_record_shape() -> None:
    payload = {
        "uuid": "history-call",
        "caller_id_number": "104",
        "destination_number": "79264475547",
        "user_talk_time": 146,
        "start_stamp": 1777537852,
        "accountcode": "outbound",
        "events": [
            {"type": "transfer", "timestamp": 1777537853, "number": "79264475547"},
            {"type": "user", "timestamp": 1777537852, "uuid": "history-call", "number": "104"},
        ],
    }

    event = normalize_onlinepbx_payload(payload, {"104": "Банщикова Ульяна"})

    assert event.extension == "104"
    assert event.manager == "Банщикова Ульяна"
    assert event.direction == "исходящий"
    assert event.client_number == "79264475547"
    assert event.duration_seconds == 146
    assert event.date == "2026-04-30 11:30:52"


def test_normalize_payload_keeps_unknown_extension_as_manager_name() -> None:
    payload = {
        "uuid": "call-3",
        "caller": "555",
        "callee": "+79990001122",
        "dialog_duration": 40,
        "date": "2026-04-22 12:20:00",
    }

    event = normalize_onlinepbx_payload(payload, {})

    assert event.extension == "555"
    assert event.manager == "555"
    assert event.direction == "исходящий"
    assert event.client_number == "+79990001122"


@pytest.mark.parametrize(
    ("duration", "expected"),
    [
        (29, True),
        (30, False),
        (300, False),
    ],
)
def test_should_skip_call_uses_minimum_duration(duration: int, expected: bool) -> None:
    payload = {
        "uuid": "call-skip",
        "caller": "101",
        "callee": "+79990001122",
        "dialog_duration": duration,
        "date": "2026-04-22 12:20:00",
    }
    event = normalize_onlinepbx_payload(payload, {"101": "Ivanova Anna"})

    assert should_skip_call(event, min_duration_seconds=30) is expected


def test_build_result_row_returns_customer_sheet_columns() -> None:
    event = normalize_onlinepbx_payload(
        {
            "uuid": "call-4",
            "caller": "+79990001122",
            "callee": "101",
            "dialog_duration": 90,
            "date": "2026-04-22 12:30:00",
        },
        {"101": "Ivanova Anna"},
    )
    analysis = AnalysisResult(
        call_type="новый_клиент",
        scores={
            "приветствие": 8,
            "потребность": 6,
            "презентация": 7,
            "акции": 5,
            "возражения": 6,
            "следующий_шаг": 9,
            "тон": 8,
            "энергичность": 7,
            "использование_скрипта": "частично",
            "тема_обращения": None,
            "тональность_клиента": "нейтральная",
            "отзыв_клиента": None,
        },
        total=7.0,
        summary="Клиент интересовался абонементом.",
        main_error="Не уточнили срок покупки.",
        advice="Назначить следующий шаг.",
    )

    row = build_result_row(
        event,
        analysis,
        "Менеджер: Добрый день.\nКлиент: Хочу абонемент.",
        status="состоялся",
    )

    assert list(row.keys()) == REQUIRED_COLUMNS
    assert len(row) == 28
    assert row["дата"] == "2026-04-22 12:30:00"
    assert row["менеджер"] == "Ivanova Anna"
    assert row["длительность_мин"] == 1.5
    assert row["тип_звонка"] == "новый_клиент"
    assert row["итог"] == 7.0
    assert row["приветствие"] == 8
    assert row["решение_вопроса"] is None
    assert row["транскрипт"] == "Менеджер: Добрый день.\nКлиент: Хочу абонемент."
    assert row["uuid_звонка"] == "call-4"
    assert row["направление"] == "входящий"
    assert row["номер_клиента"] == "+79990001122"
    assert row["статус"] == "состоялся"
    assert row["использование_скрипта"] == "частично"


def test_build_result_row_can_return_legacy_columns() -> None:
    event = normalize_onlinepbx_payload(
        {
            "uuid": "call-legacy",
            "caller": "+79990001122",
            "callee": "101",
            "dialog_duration": 90,
            "date": "2026-04-22 12:30:00",
        },
        {"101": "Ivanova Anna"},
    )
    analysis = AnalysisResult(
        call_type="новый_клиент",
        scores={"приветствие": 8, "тон": 7},
        total=7.0,
        summary="Клиент интересовался абонементом.",
        main_error="Не уточнили срок покупки.",
        advice="Назначить следующий шаг.",
    )

    row = build_result_row(
        event,
        analysis,
        "Менеджер: Добрый день.\nКлиент: Хочу абонемент.",
        columns=LEGACY_REQUIRED_COLUMNS,
    )

    assert list(row.keys()) == LEGACY_REQUIRED_COLUMNS
    assert len(row) == 22
    assert row["транскрипт"] == "Менеджер: Добрый день.\nКлиент: Хочу абонемент."
    assert "uuid_звонка" not in row
    assert "статус" not in row
