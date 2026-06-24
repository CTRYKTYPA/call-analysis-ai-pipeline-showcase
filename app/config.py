from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="CALL_ANALYZER_",
        extra="ignore",
    )

    managers_path: Path = Path("config/managers.json")
    prompt_path: Path = Path("prompt.txt")
    state_db_path: Path = Path("data/state.db")
    log_file: Path = Path("logs/errors.log")

    min_duration_seconds: int = 60
    min_client_words: int = 10
    recording_delay_seconds: float = 180.0
    recording_url_attempts: int = 24
    recording_url_delay_seconds: float = 15.0
    failed_payload_retry_delay_seconds: float = 300.0
    failed_payload_scan_interval_seconds: float = 30.0
    failed_payload_claim_ttl_seconds: float = 300.0
    failed_payload_batch_size: int = 5
    failed_payload_max_attempts: int = 288
    retry_attempts: int = 3
    retry_delay_seconds: float = 1.0
    max_transcript_chars: int = 24000
    write_skipped_rows: bool = True

    onlinepbx_base_url: str = "https://api2.onlinepbx.ru"
    onlinepbx_domain: str = ""
    onlinepbx_api_key: str = ""
    onlinepbx_time_offset: str = "+0300"

    transcriber_provider: Literal["salute", "yandex"] = "salute"

    salute_authorization_key: str = ""
    salute_scope: str = "SALUTE_SPEECH_PERS"

    yandex_speech_api_key: str = ""
    yandex_folder_id: str = ""
    yandex_bucket_name: str = ""
    yandex_storage_endpoint: str = "https://storage.yandexcloud.net"
    yandex_access_key_id: str = ""
    yandex_secret_access_key: str = ""
    yandex_speech_endpoint: str = "https://stt.api.cloud.yandex.net/stt/v3/recognizeFileAsync"
    yandex_operations_endpoint: str = "https://stt.api.cloud.yandex.net/stt/v3/getRecognition"
    yandex_delete_endpoint: str = "https://stt.api.cloud.yandex.net/stt/v3/deleteRecognition"
    yandex_language_code: str = "ru-RU"
    yandex_recognition_model: str = ""
    yandex_audio_encoding: str = "MP3"
    yandex_object_prefix: str = "call-recordings"
    yandex_poll_interval_seconds: float = 5.0
    yandex_max_poll_attempts: int = 120

    gigachat_authorization_key: str = ""
    gigachat_scope: str = "GIGACHAT_API_B2B"
    gigachat_model: str = "GigaChat"
    gigachat_temperature: float = 0.3
    sber_verify_ssl: bool = True

    sink_type: Literal["csv", "google_sheets"] = "csv"
    runtime_settings_source: Literal["file", "google_sheets"] = "google_sheets"
    output_schema: Literal["legacy", "v4"] = "v4"
    csv_output_path: Path = Path("data/call_results.csv")
    google_service_account_file: Path | None = None
    google_spreadsheet_id: str | None = None
    google_worksheet_name: str = Field(default="Лист1")
    google_settings_worksheet_name: str = "Настройки"
    google_progress_worksheet_name: str = "Прогресс_пакет"
