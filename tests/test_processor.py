import asyncio
import threading
from pathlib import Path

import pytest

from app.domain import AnalysisResult, LEGACY_REQUIRED_COLUMNS, REQUIRED_COLUMNS, TranscriptionResult
from app.services.processor import CallProcessor, ProcessorConfig
from app.services.runtime_settings import RuntimeSettings
from app.services.state import SQLiteProcessedStore


def run(coro):
    return asyncio.run(coro)


class FakePBX:
    def __init__(self, *, delay_seconds: float = 0.0) -> None:
        self.downloaded: list[str] = []
        self.records: dict[str, dict[str, object]] = {}
        self.delay_seconds = delay_seconds

    async def download_recording(self, uuid: str) -> bytes:
        self.downloaded.append(uuid)
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        return b"mp3-bytes"

    async def get_record(self, uuid: str) -> dict[str, object] | None:
        return self.records.get(uuid)


class FakeSTT:
    def __init__(self) -> None:
        self.audio: list[bytes] = []
        self.result: str | TranscriptionResult = TranscriptionResult(
            text="Менеджер: Добрый день. Клиент: Хочу купить абонемент на полгода, узнать цены и время визита.",
            client_words=11,
        )

    async def transcribe(self, audio: bytes) -> str | TranscriptionResult:
        self.audio.append(audio)
        return self.result


class FakeAI:
    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.manager_names: list[str] = []

    async def analyze(self, transcript: str, prompt: str, metadata: dict[str, str]) -> AnalysisResult:
        self.prompts.append(prompt)
        self.manager_names.append(metadata["manager"])
        return AnalysisResult(
            call_type="новый_клиент",
            scores={"приветствие": 8, "тон": 7},
            total=7.5,
            summary="Короткое резюме.",
            main_error="Нет следующего шага.",
            advice="Назначить встречу.",
        )


class FakeSink:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.rows: list[dict[str, object]] = []

    async def append_row(self, row: dict[str, object]) -> None:
        if self.fail:
            raise RuntimeError("table is unavailable")
        self.rows.append(row)


class FakeSettingsProvider:
    def __init__(self, prompt: str = "Оцени звонок строго в JSON.", min_duration_seconds: int = 60) -> None:
        self.prompt = prompt
        self.min_duration_seconds = min_duration_seconds
        self.analysis_enabled = True

    def load(self) -> RuntimeSettings:
        return RuntimeSettings(
            prompt=self.prompt,
            min_duration_seconds=self.min_duration_seconds,
            analysis_enabled=self.analysis_enabled,
        )


class ThreadAwareSettingsProvider(FakeSettingsProvider):
    def __init__(self, prompt: str = "Оцени звонок строго в JSON.", min_duration_seconds: int = 60) -> None:
        super().__init__(prompt=prompt, min_duration_seconds=min_duration_seconds)
        self.thread_names: list[str] = []

    def load(self) -> RuntimeSettings:
        self.thread_names.append(threading.current_thread().name)
        return super().load()


@pytest.fixture
def config_files(tmp_path: Path) -> tuple[Path, Path]:
    managers = tmp_path / "managers.json"
    prompt = tmp_path / "prompt.txt"
    managers.write_text('{"101": "Ivanova Anna"}', encoding="utf-8")
    prompt.write_text("Оцени звонок строго в JSON.", encoding="utf-8")
    return managers, prompt


def make_processor(
    tmp_path: Path,
    config_files: tuple[Path, Path],
    *,
    sink: FakeSink | None = None,
    pbx: FakePBX | None = None,
    settings_provider: FakeSettingsProvider | None = None,
) -> tuple[CallProcessor, FakePBX, FakeSTT, FakeAI, FakeSink, SQLiteProcessedStore, FakeSettingsProvider]:
    managers, prompt = config_files
    pbx = pbx or FakePBX()
    stt = FakeSTT()
    ai = FakeAI()
    table_sink = sink or FakeSink()
    store = SQLiteProcessedStore(tmp_path / "state.db")
    runtime_settings = settings_provider or FakeSettingsProvider(prompt=prompt.read_text(encoding="utf-8"))
    processor = CallProcessor(
        config=ProcessorConfig(
            managers_path=managers,
            result_columns=tuple(REQUIRED_COLUMNS),
            recording_delay_seconds=0,
            min_client_words=10,
            write_skipped_rows=True,
        ),
        pbx=pbx,
        transcriber=stt,
        analyzer=ai,
        sink=table_sink,
        state=store,
        settings_provider=runtime_settings,
    )
    return processor, pbx, stt, ai, table_sink, store, runtime_settings


def test_short_calls_are_skipped_before_recording_download(
    tmp_path: Path,
    config_files: tuple[Path, Path],
) -> None:
    settings_provider = FakeSettingsProvider(min_duration_seconds=60)
    processor, pbx, stt, ai, sink, store, _settings = make_processor(
        tmp_path,
        config_files,
        settings_provider=settings_provider,
    )

    outcome = run(
        processor.process_webhook(
            {
                "uuid": "short-call",
                "caller": "+79990001122",
                "callee": "101",
                "dialog_duration": 29,
                "date": "2026-04-22 13:00:00",
            }
        )
    )

    assert outcome.status == "processed"
    assert outcome.reason == "short_call"
    assert pbx.downloaded == []
    assert stt.audio == []
    assert ai.prompts == []
    assert len(sink.rows) == 1
    assert sink.rows[0]["статус"] == "не состоялся"
    assert store.is_processed("short-call") is True


def test_duplicate_calls_are_not_processed_twice(
    tmp_path: Path,
    config_files: tuple[Path, Path],
) -> None:
    processor, pbx, _stt, _ai, sink, store, _settings = make_processor(tmp_path, config_files)
    payload = {
        "uuid": "same-call",
        "caller": "+79990001122",
        "callee": "101",
        "dialog_duration": 60,
        "date": "2026-04-22 13:05:00",
    }

    first = run(processor.process_webhook(payload))
    second = run(processor.process_webhook(payload))

    assert first.status == "processed"
    assert second.status == "skipped"
    assert second.reason == "duplicate"
    assert pbx.downloaded == ["same-call"]
    assert len(sink.rows) == 1
    assert store.is_processed("same-call") is True


def test_prompt_and_managers_are_reloaded_for_each_call(
    tmp_path: Path,
    config_files: tuple[Path, Path],
) -> None:
    managers, prompt = config_files
    settings_provider = FakeSettingsProvider(prompt=prompt.read_text(encoding="utf-8"))
    processor, _pbx, _stt, ai, sink, _store, _settings = make_processor(
        tmp_path,
        config_files,
        settings_provider=settings_provider,
    )

    run(
        processor.process_webhook(
            {
                "uuid": "call-one",
                "caller": "+79990001122",
                "callee": "101",
                "dialog_duration": 60,
                "date": "2026-04-22 13:10:00",
            }
        )
    )
    managers.write_text('{"101": "Updated Manager"}', encoding="utf-8")
    settings_provider.prompt = "Новый промпт без перезапуска."
    run(
        processor.process_webhook(
            {
                "uuid": "call-two",
                "caller": "+79990001122",
                "callee": "101",
                "dialog_duration": 60,
                "date": "2026-04-22 13:15:00",
            }
        )
    )

    assert ai.prompts == ["Оцени звонок строго в JSON.", "Новый промпт без перезапуска."]
    assert ai.manager_names == ["Ivanova Anna", "Updated Manager"]
    assert sink.rows[1]["менеджер"] == "Updated Manager"


def test_call_is_not_marked_processed_when_sink_append_fails(
    tmp_path: Path,
    config_files: tuple[Path, Path],
) -> None:
    failing_sink = FakeSink(fail=True)
    processor, _pbx, _stt, _ai, _sink, store, _settings = make_processor(
        tmp_path,
        config_files,
        sink=failing_sink,
    )

    with pytest.raises(RuntimeError, match="table is unavailable"):
        run(
            processor.process_webhook(
                {
                    "uuid": "failed-call",
                    "caller": "+79990001122",
                    "callee": "101",
                    "dialog_duration": 60,
                    "date": "2026-04-22 13:20:00",
                }
            )
        )

    assert store.is_processed("failed-call") is False


def test_processor_uses_history_record_start_time_for_webhook_date(
    tmp_path: Path,
    config_files: tuple[Path, Path],
) -> None:
    processor, pbx, _stt, _ai, sink, _store, _settings = make_processor(tmp_path, config_files)
    pbx.records["history-backed-call"] = {
        "uuid": "history-backed-call",
        "caller_id_number": "+79990001122",
        "destination_number": "101",
        "user_talk_time": 118,
        "start_stamp": 1777892598,
        "end_stamp": 1777892728,
        "accountcode": "inbound",
    }

    outcome = run(
        processor.process_webhook(
            {
                "uuid": "history-backed-call",
                "caller": "+79990001122",
                "callee": "101",
                "dialog_duration": 130,
                "date": "1777892728",
            }
        )
    )

    assert outcome.status == "processed"
    assert sink.rows[0][REQUIRED_COLUMNS[0]] == "2026-05-04 14:03:18"


def test_concurrent_duplicate_webhooks_process_only_once(
    tmp_path: Path,
    config_files: tuple[Path, Path],
) -> None:
    slow_pbx = FakePBX(delay_seconds=0.05)
    processor, pbx, _stt, _ai, sink, store, _settings = make_processor(
        tmp_path,
        config_files,
        pbx=slow_pbx,
    )
    payload = {
        "uuid": "concurrent-call",
        "caller": "+79990001122",
        "callee": "101",
        "dialog_duration": 90,
        "date": "2026-04-22 13:25:00",
    }

    async def run_both():
        return await asyncio.gather(
            processor.process_webhook(payload),
            processor.process_webhook(payload),
        )

    first, second = run(run_both())

    assert {first.status, second.status} == {"processed", "skipped"}
    assert {first.reason, second.reason} == {None, "duplicate"}
    assert pbx.downloaded == ["concurrent-call"]
    assert len(sink.rows) == 1
    assert store.is_processed("concurrent-call") is True
    assert (
        sink.rows[0]["транскрипт"]
        == "Менеджер: Добрый день. Клиент: Хочу купить абонемент на полгода, узнать цены и время визита."
    )


def test_calls_with_too_few_client_words_skip_gigachat(
    tmp_path: Path,
    config_files: tuple[Path, Path],
) -> None:
    processor, _pbx, stt, ai, sink, store, _settings = make_processor(tmp_path, config_files)
    stt.result = TranscriptionResult(text="Менеджер: Алло.\nКлиент: Да.", client_words=1)

    outcome = run(
        processor.process_webhook(
            {
                "uuid": "silent-call",
                "caller": "+79990001122",
                "callee": "101",
                "dialog_duration": 120,
                "date": "2026-04-22 13:30:00",
            }
        )
    )

    assert outcome.status == "processed"
    assert outcome.reason == "low_client_words"
    assert ai.prompts == []
    assert sink.rows[0]["статус"] == "не состоялся"
    assert store.is_processed("silent-call") is True


def test_historical_batch_processing_skips_recording_delay(
    tmp_path: Path,
    config_files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    processor, _pbx, _stt, _ai, sink, store, _settings = make_processor(tmp_path, config_files)
    processor.config = ProcessorConfig(
        managers_path=processor.config.managers_path,
        result_columns=processor.config.result_columns,
        recording_delay_seconds=180,
        min_client_words=processor.config.min_client_words,
        write_skipped_rows=processor.config.write_skipped_rows,
    )

    async def fail_sleep(_seconds: float) -> None:
        raise AssertionError("historical batch should not sleep before downloading recordings")

    monkeypatch.setattr("app.services.processor.asyncio.sleep", fail_sleep)

    outcome = run(
        processor.process_webhook(
            {
                "uuid": "history-no-delay",
                "caller": "+79990001122",
                "callee": "101",
                "dialog_duration": 120,
                "date": "2026-04-22 13:30:00",
            },
            status_override="исторический",
            skip_recording_delay=True,
        )
    )

    assert outcome.status == "processed"
    assert "исторический" in sink.rows[0].values()
    assert store.is_processed("history-no-delay") is True


def test_processor_can_write_legacy_schema_rows(
    tmp_path: Path,
    config_files: tuple[Path, Path],
) -> None:
    managers, prompt = config_files
    pbx = FakePBX()
    stt = FakeSTT()
    ai = FakeAI()
    sink = FakeSink()
    store = SQLiteProcessedStore(tmp_path / "state.db")
    runtime_settings = FakeSettingsProvider(prompt=prompt.read_text(encoding="utf-8"))
    processor = CallProcessor(
        config=ProcessorConfig(
            managers_path=managers,
            result_columns=tuple(LEGACY_REQUIRED_COLUMNS),
            recording_delay_seconds=0,
            min_client_words=0,
            write_skipped_rows=False,
        ),
        pbx=pbx,
        transcriber=stt,
        analyzer=ai,
        sink=sink,
        state=store,
        settings_provider=runtime_settings,
    )

    outcome = run(
        processor.process_webhook(
            {
                "uuid": "legacy-call",
                "caller": "+79990001122",
                "callee": "101",
                "dialog_duration": 90,
                "date": "2026-04-22 13:35:00",
            }
        )
    )

    assert outcome.status == "processed"
    assert list(sink.rows[0].keys()) == LEGACY_REQUIRED_COLUMNS
    assert sink.rows[0]["телефон"] == "+79990001122"
    assert "uuid_звонка" not in sink.rows[0]
    assert "статус" not in sink.rows[0]


def test_runtime_settings_load_runs_off_main_thread(
    tmp_path: Path,
    config_files: tuple[Path, Path],
) -> None:
    settings_provider = ThreadAwareSettingsProvider(min_duration_seconds=60)
    processor, _pbx, _stt, _ai, sink, _store, _settings = make_processor(
        tmp_path,
        config_files,
        settings_provider=settings_provider,
    )
    processor.config = ProcessorConfig(
        managers_path=processor.config.managers_path,
        result_columns=processor.config.result_columns,
        recording_delay_seconds=0,
        min_client_words=processor.config.min_client_words,
        write_skipped_rows=False,
    )

    outcome = run(
        processor.process_webhook(
            {
                "uuid": "thread-aware-short-call",
                "caller": "+79990001122",
                "callee": "101",
                "dialog_duration": 10,
                "date": "2026-04-22 13:40:00",
            }
        )
    )

    assert outcome.status == "skipped"
    assert outcome.reason == "short_call"
    assert settings_provider.thread_names
    assert settings_provider.thread_names[0] != threading.current_thread().name
    assert sink.rows == []
