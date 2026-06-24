import asyncio
import threading

from app.sinks.google_sheets import GoogleSheetsSink


class FakeWorksheet:
    def __init__(self, header: list[str], columns: dict[int, list[str]]) -> None:
        self._header = header
        self._columns = columns

    def row_values(self, _index: int) -> list[str]:
        return list(self._header)

    def col_values(self, index: int) -> list[str]:
        return list(self._columns[index])


def run(coro):
    return asyncio.run(coro)


def test_existing_uuids_reads_uuid_column_by_header_name() -> None:
    sink = GoogleSheetsSink.__new__(GoogleSheetsSink)
    sink._worksheet = FakeWorksheet(
        ["дата", "менеджер", "uuid_звонка", "статус"],
        {
            3: ["uuid_звонка", "one", "", "two", " three "],
        },
    )

    assert sink.existing_uuids() == {"one", "two", "three"}


def test_append_row_runs_gspread_call_off_main_thread() -> None:
    class AppendWorksheet(FakeWorksheet):
        def __init__(self) -> None:
            super().__init__(["col"], {})
            self.thread_names: list[str] = []

        def append_row(self, _values, value_input_option="RAW") -> None:  # noqa: ARG002
            self.thread_names.append(threading.current_thread().name)

    sink = GoogleSheetsSink.__new__(GoogleSheetsSink)
    sink._columns = ["col"]
    sink._worksheet = AppendWorksheet()

    main_thread = threading.current_thread().name
    run(sink.append_row({"col": "value"}))

    assert sink._worksheet.thread_names
    assert sink._worksheet.thread_names[0] != main_thread
