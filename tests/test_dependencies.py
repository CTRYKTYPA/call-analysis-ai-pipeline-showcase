from app.config import Settings
from app.domain import LEGACY_REQUIRED_COLUMNS
from app.dependencies import build_processor


def test_build_processor_uses_yandex_transcriber_when_provider_is_yandex(tmp_path) -> None:
    settings = Settings(
        transcriber_provider="yandex",
        sink_type="csv",
        csv_output_path=tmp_path / "calls.csv",
        managers_path=tmp_path / "managers.json",
        prompt_path=tmp_path / "prompt.txt",
        onlinepbx_api_key="pbx-key",
        gigachat_authorization_key="gigachat-key",
        yandex_speech_api_key="yandex-key",
        yandex_bucket_name="fitness-calls-audio",
        yandex_access_key_id="access-key",
        yandex_secret_access_key="secret-key",
    )
    settings.managers_path.write_text("{}", encoding="utf-8")
    settings.prompt_path.write_text("prompt", encoding="utf-8")

    processor = build_processor(settings)

    assert processor.transcriber.__class__.__name__ == "YandexSpeechKitClient"


def test_build_processor_uses_legacy_output_schema_when_requested(tmp_path) -> None:
    settings = Settings(
        sink_type="csv",
        output_schema="legacy",
        csv_output_path=tmp_path / "calls.csv",
        managers_path=tmp_path / "managers.json",
        prompt_path=tmp_path / "prompt.txt",
        onlinepbx_api_key="pbx-key",
        gigachat_authorization_key="gigachat-key",
        salute_authorization_key="speech-key",
    )
    settings.managers_path.write_text("{}", encoding="utf-8")
    settings.prompt_path.write_text("prompt", encoding="utf-8")

    processor = build_processor(settings)

    assert processor.config.result_columns == tuple(LEGACY_REQUIRED_COLUMNS)
