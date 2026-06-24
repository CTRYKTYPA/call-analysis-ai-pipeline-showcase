from __future__ import annotations

from app.config import Settings
from app.domain import get_required_columns
from app.integrations.onlinepbx import OnlinePBXClient
from app.integrations.sber import GigaChatClient, SaluteSpeechClient, SberOAuthClient
from app.integrations.yandex_speech import YandexSpeechKitClient
from app.services.processor import CallProcessor, ProcessorConfig
from app.services.runtime_settings import FileRuntimeSettingsProvider
from app.services.state import SQLiteProcessedStore
from app.sinks.csv_sink import CSVResultSink
from app.sinks.google_sheets import GoogleSheetsSink


def build_pbx_client(settings: Settings) -> OnlinePBXClient:
    return OnlinePBXClient(
        base_url=settings.onlinepbx_base_url,
        domain=settings.onlinepbx_domain,
        api_key=settings.onlinepbx_api_key,
        time_offset=settings.onlinepbx_time_offset,
        recording_url_attempts=settings.recording_url_attempts,
        recording_url_delay_seconds=settings.recording_url_delay_seconds,
    )


def build_processor(settings: Settings | None = None, *, pbx: OnlinePBXClient | None = None) -> CallProcessor:
    settings = settings or Settings()
    pbx_client = pbx or build_pbx_client(settings)
    output_columns = tuple(get_required_columns(settings.output_schema))

    gigachat_oauth = SberOAuthClient(
        authorization_key=settings.gigachat_authorization_key,
        scope=settings.gigachat_scope,
        verify_ssl=settings.sber_verify_ssl,
    )
    transcriber = build_transcriber(settings)
    analyzer = GigaChatClient(
        oauth=gigachat_oauth,
        model=settings.gigachat_model,
        temperature=settings.gigachat_temperature,
        verify_ssl=settings.sber_verify_ssl,
    )

    if settings.sink_type == "google_sheets":
        if settings.google_service_account_file is None or settings.google_spreadsheet_id is None:
            raise ValueError("Google Sheets sink requires service account file and spreadsheet id")
        sink = GoogleSheetsSink(
            service_account_file=settings.google_service_account_file,
            spreadsheet_id=settings.google_spreadsheet_id,
            worksheet_name=settings.google_worksheet_name,
            columns=output_columns,
            settings_worksheet_name=settings.google_settings_worksheet_name,
            progress_worksheet_name=settings.google_progress_worksheet_name,
        )
        if settings.runtime_settings_source == "google_sheets":
            settings_provider = _GoogleSheetsRuntimeSettingsProvider(
                sink=sink,
                prompt_path=settings.prompt_path,
                min_duration_seconds=settings.min_duration_seconds,
            )
        else:
            settings_provider = FileRuntimeSettingsProvider(
                prompt_path=settings.prompt_path,
                min_duration_seconds=settings.min_duration_seconds,
            )
    else:
        sink = CSVResultSink(settings.csv_output_path, columns=output_columns)
        settings_provider = FileRuntimeSettingsProvider(
            prompt_path=settings.prompt_path,
            min_duration_seconds=settings.min_duration_seconds,
        )

    return CallProcessor(
        config=ProcessorConfig(
            managers_path=settings.managers_path,
            result_columns=output_columns,
            time_offset=settings.onlinepbx_time_offset,
            recording_delay_seconds=settings.recording_delay_seconds,
            retry_attempts=settings.retry_attempts,
            retry_delay_seconds=settings.retry_delay_seconds,
            max_transcript_chars=settings.max_transcript_chars,
            min_client_words=settings.min_client_words,
            write_skipped_rows=settings.write_skipped_rows,
        ),
        pbx=pbx_client,
        transcriber=transcriber,
        analyzer=analyzer,
        sink=sink,
        state=SQLiteProcessedStore(settings.state_db_path),
        settings_provider=settings_provider,
    )


def build_transcriber(settings: Settings):
    if settings.transcriber_provider == "yandex":
        return YandexSpeechKitClient(
            api_key=settings.yandex_speech_api_key,
            folder_id=settings.yandex_folder_id,
            bucket_name=settings.yandex_bucket_name,
            access_key_id=settings.yandex_access_key_id,
            secret_access_key=settings.yandex_secret_access_key,
            storage_endpoint=settings.yandex_storage_endpoint,
            speech_endpoint=settings.yandex_speech_endpoint,
            operations_endpoint=settings.yandex_operations_endpoint,
            delete_endpoint=settings.yandex_delete_endpoint,
            language_code=settings.yandex_language_code,
            recognition_model=settings.yandex_recognition_model,
            audio_encoding=settings.yandex_audio_encoding,
            object_prefix=settings.yandex_object_prefix,
            poll_interval_seconds=settings.yandex_poll_interval_seconds,
            max_poll_attempts=settings.yandex_max_poll_attempts,
            verify_ssl=settings.sber_verify_ssl,
        )

    speech_oauth = SberOAuthClient(
        authorization_key=settings.salute_authorization_key,
        scope=settings.salute_scope,
        verify_ssl=settings.sber_verify_ssl,
    )
    return SaluteSpeechClient(
        oauth=speech_oauth,
        verify_ssl=settings.sber_verify_ssl,
    )


class _GoogleSheetsRuntimeSettingsProvider:
    def __init__(
        self,
        *,
        sink: GoogleSheetsSink,
        prompt_path,
        min_duration_seconds: int,
    ) -> None:
        self.sink = sink
        self.prompt_path = prompt_path
        self.min_duration_seconds = min_duration_seconds

    def load(self):
        return self.sink.load_runtime_settings(
            prompt_fallback=self.prompt_path.read_text(encoding="utf-8"),
            min_duration_fallback=self.min_duration_seconds,
        )
