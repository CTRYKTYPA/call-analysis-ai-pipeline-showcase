import asyncio
import threading
from pathlib import Path

import httpx

from app.domain import LEGACY_REQUIRED_COLUMNS, REQUIRED_COLUMNS
from app.integrations.onlinepbx import OnlinePBXClient
from app.integrations.sber import GigaChatClient, SaluteSpeechClient, SberOAuthClient, SberToken
from app.integrations.yandex_speech import YandexSpeechKitClient
from app.sinks.csv_sink import CSVResultSink


def run(coro):
    return asyncio.run(coro)


class FakeOAuth:
    async def get_token(self) -> str:
        return "test-token"


class FakeStorageClient:
    def __init__(self) -> None:
        self.uploads: list[tuple[str, str, bytes]] = []
        self.deleted: list[tuple[str, str]] = []
        self.upload_threads: list[str] = []
        self.delete_threads: list[str] = []

    def upload_fileobj(self, fileobj, bucket: str, key: str) -> None:
        self.upload_threads.append(threading.current_thread().name)
        self.uploads.append((bucket, key, fileobj.read()))

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        self.delete_threads.append(threading.current_thread().name)
        self.deleted.append((Bucket, Key))


def test_sber_oauth_reuses_non_expired_token_and_refreshes_expired_one() -> None:
    requests: list[httpx.Request] = []
    payloads = [
        {"access_token": "token-1", "expires_at": 4102444800000},
        {"access_token": "token-2", "expires_at": 4102444800000},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=payloads.pop(0))

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    oauth = SberOAuthClient(
        authorization_key="key",
        scope="scope",
        http_client=http_client,
    )

    first = run(oauth.get_token())
    second = run(oauth.get_token())
    oauth._token = SberToken(access_token="expired", expires_at=1)  # type: ignore[attr-defined]
    third = run(oauth.get_token())

    assert first == "token-1"
    assert second == "token-1"
    assert third == "token-2"
    assert len(requests) == 2
    run(http_client.aclose())


def test_gigachat_retries_once_after_401_and_refreshes_token() -> None:
    requests: list[httpx.Request] = []

    class RefreshingOAuth:
        def __init__(self) -> None:
            self.tokens = ["token-1", "token-2"]
            self.invalidations = 0

        async def get_token(self) -> str:
            return self.tokens.pop(0)

        def invalidate_token(self) -> None:
            self.invalidations += 1

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(401, json={"message": "expired"})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"тип":"новый_клиент","приветствие":8,"тон":7,'
                                '"итог":7.5,"резюме":"ok","главная_ошибка":"none","совет":"next"}'
                            )
                        }
                    }
                ]
            },
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    oauth = RefreshingOAuth()
    client = GigaChatClient(oauth=oauth, http_client=http_client)

    result = run(client.analyze("транскрипт", "промпт", {"uuid": "1"}))

    assert result.call_type == "новый_клиент"
    assert oauth.invalidations == 1
    assert requests[0].headers["authorization"] == "Bearer token-1"
    assert requests[1].headers["authorization"] == "Bearer token-2"
    run(http_client.aclose())


def test_onlinepbx_download_uses_new_auth_and_history_api() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/auth.json"):
            return httpx.Response(200, json={"status": "1", "data": {"key_id": "kid", "key": "secret"}})
        if request.url.path.endswith("/mongo_history/search.json"):
            return httpx.Response(
                200,
                json={"status": "1", "data": "https://api2.onlinepbx.ru/calls-records/download/test/rec.mp3"},
            )
        return httpx.Response(200, content=b"mp3-data")

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = OnlinePBXClient(
        base_url="https://api2.onlinepbx.ru",
        domain="pbx3626.onpbx.ru",
        api_key="api-key",
        http_client=http_client,
    )

    content = run(client.download_recording("uuid-123"))

    assert content == b"mp3-data"
    assert requests[0].method == "POST"
    assert requests[0].url.path == "/pbx3626.onpbx.ru/auth.json"
    assert requests[1].method == "POST"
    assert requests[1].url.path == "/pbx3626.onpbx.ru/mongo_history/search.json"
    assert requests[1].headers["x-pbx-authentication"] == "kid:secret"
    assert requests[1].headers["domain"] == "pbx3626.onpbx.ru"
    assert requests[1].content.decode("utf-8") == '{"uuid":"uuid-123","download":1}'
    assert requests[2].method == "GET"
    assert requests[2].url.path == "/calls-records/download/test/rec.mp3"
    run(http_client.aclose())


def test_onlinepbx_download_waits_until_recording_url_appears() -> None:
    requests: list[httpx.Request] = []
    history_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal history_attempts
        requests.append(request)
        if request.url.path.endswith("/auth.json"):
            return httpx.Response(200, json={"status": "1", "data": {"key_id": "kid", "key": "secret"}})
        if request.url.path.endswith("/mongo_history/search.json"):
            history_attempts += 1
            if history_attempts < 3:
                return httpx.Response(200, json={"status": "1", "data": []})
            return httpx.Response(
                200,
                json={"status": "1", "data": "https://api2.onlinepbx.ru/calls-records/download/test/rec.mp3"},
            )
        return httpx.Response(200, content=b"mp3-data")

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = OnlinePBXClient(
        base_url="https://api2.onlinepbx.ru",
        domain="pbx3626.onpbx.ru",
        api_key="api-key",
        http_client=http_client,
        recording_url_attempts=3,
        recording_url_delay_seconds=0,
    )

    content = run(client.download_recording("uuid-123"))

    assert content == b"mp3-data"
    assert [request.url.path for request in requests] == [
        "/pbx3626.onpbx.ru/auth.json",
        "/pbx3626.onpbx.ru/mongo_history/search.json",
        "/pbx3626.onpbx.ru/mongo_history/search.json",
        "/pbx3626.onpbx.ru/mongo_history/search.json",
        "/calls-records/download/test/rec.mp3",
    ]
    run(http_client.aclose())


def test_onlinepbx_list_records_uses_new_history_api() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/auth.json"):
            return httpx.Response(200, json={"status": "1", "data": {"key_id": "kid", "key": "secret"}})
        return httpx.Response(200, json={"status": "1", "data": [{"uuid": "uuid-1"}, {"uuid": "uuid-2"}]})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = OnlinePBXClient(
        base_url="https://api2.onlinepbx.ru",
        domain="pbx3626.onpbx.ru",
        api_key="api-key",
        http_client=http_client,
    )

    records = run(client.list_records("2026-03-01", "2026-03-31"))

    assert records == [{"uuid": "uuid-1"}, {"uuid": "uuid-2"}]
    assert requests[0].method == "POST"
    assert requests[0].url.path == "/pbx3626.onpbx.ru/auth.json"
    assert requests[1].method == "POST"
    assert requests[1].url.path == "/pbx3626.onpbx.ru/mongo_history/search.json"
    assert requests[1].headers["x-pbx-authentication"] == "kid:secret"
    assert requests[1].headers["domain"] == "pbx3626.onpbx.ru"
    assert requests[1].content.decode("utf-8") == '{"start_stamp_from":1772323200,"start_stamp_to":1775001599}'
    run(http_client.aclose())


def test_gigachat_parses_plain_json_analysis_response() -> None:
    result = GigaChatClient.parse_analysis_response(
        '{"тип":"новый_клиент","приветствие":8,"тон":6,"использование_скрипта":"частично","итог":7.2,'
        '"резюме":"ok","главная_ошибка":"none","совет":"next","тональность_клиента":"нейтральная"}'
    )

    assert result.call_type == "новый_клиент"
    assert result.scores["приветствие"] == 8
    assert result.scores["использование_скрипта"] == "частично"
    assert result.total == 7.2
    assert result.summary == "ok"
    assert result.main_error == "none"
    assert result.advice == "next"
    assert result.scores["тональность_клиента"] == "нейтральная"


def test_gigachat_parses_fenced_json_analysis_response() -> None:
    result = GigaChatClient.parse_analysis_response(
        """
        ```json
        {
          "тип": "входящий_вопрос",
          "решение_вопроса": 9,
          "итог": 9,
          "резюме": "Вопрос решен.",
          "главная_ошибка": "нет",
          "совет": "сохранить темп",
          "тема_обращения": "расписание",
          "тональность_клиента": "позитивная"
        }
        ```
        """
    )

    assert result.call_type == "входящий_вопрос"
    assert result.scores["решение_вопроса"] == 9
    assert result.scores["тема_обращения"] == "расписание"
    assert result.scores["тональность_клиента"] == "позитивная"


def test_gigachat_parses_legacy_nested_json_analysis_response() -> None:
    result = GigaChatClient.parse_analysis_response(
        '{"тип":"входящий_вопрос","оценки":{"решение_вопроса":9},"итог":9,'
        '"резюме":"Вопрос решен.","главная_ошибка":"нет","совет":"сохранить темп",'
        '"входящий_доп":{"тема_обращения":"расписание","тональность_клиента":"позитивная"}}'
    )

    assert result.call_type == "входящий_вопрос"
    assert result.scores["решение_вопроса"] == 9
    assert result.scores["тема_обращения"] == "расписание"
    assert result.scores["тональность_клиента"] == "позитивная"


def test_sber_clients_allow_ssl_verification_override() -> None:
    oauth = SberOAuthClient(
        authorization_key="key",
        scope="scope",
        verify_ssl=False,
    )
    stt = SaluteSpeechClient(oauth=oauth, verify_ssl=False)
    giga = GigaChatClient(oauth=oauth, verify_ssl=False)

    assert oauth.verify_ssl is False
    assert stt.verify_ssl is False
    assert giga.verify_ssl is False


def test_salutespeech_sync_request_uses_raw_audio_body_for_short_audio(monkeypatch) -> None:
    requests: list[httpx.Request] = []
    audio = b"short-audio"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"text": "short transcript"})

    monkeypatch.setattr(
        "app.integrations.sber._detect_audio_metadata",
        lambda _audio: {
            "duration_seconds": 42,
            "content_type": "audio/mpeg",
            "audio_encoding": "MP3",
            "sample_rate": 8000,
            "channels_count": 1,
        },
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = SaluteSpeechClient(
        oauth=FakeOAuth(),
        http_client=http_client,
    )

    transcript = run(client.transcribe(audio))

    assert transcript == "short transcript"
    assert requests[0].method == "POST"
    assert requests[0].url.path == "/rest/v1/speech:recognize"
    assert requests[0].headers["authorization"] == "Bearer test-token"
    assert requests[0].headers["content-type"] == "audio/mpeg"
    assert requests[0].url.params["language"] == "ru-RU"
    assert requests[0].url.params["diarization"] == "true"
    assert requests[0].content == audio
    run(http_client.aclose())


def test_salutespeech_async_flow_uses_upload_task_poll_and_download(monkeypatch) -> None:
    requests: list[httpx.Request] = []
    task_polls = 0
    audio = b"long-audio"

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal task_polls
        requests.append(request)
        if request.url.path == "/rest/v1/data:upload":
            assert request.headers["content-type"] == "audio/mpeg"
            assert request.content == audio
            return httpx.Response(200, json={"status": 200, "result": {"request_file_id": "request-file"}})
        if request.url.path == "/rest/v1/speech:async_recognize":
            assert request.headers["content-type"] == "application/json"
            assert request.read().decode("utf-8") == (
                '{"request_file_id":"request-file","options":{"audio_encoding":"MP3","sample_rate":8000,"channels_count":1}}'
            )
            return httpx.Response(200, json={"status": 200, "result": {"id": "task-id", "status": "NEW"}})
        if request.url.path == "/rest/v1/task:get":
            task_polls += 1
            if task_polls == 1:
                return httpx.Response(200, json={"status": 200, "result": {"id": "task-id", "status": "NEW"}})
            return httpx.Response(
                200,
                json={"status": 200, "result": {"id": "task-id", "status": "DONE", "response_file_id": "response-file"}},
            )
        if request.url.path == "/rest/v1/data:download":
            assert request.url.params["response_file_id"] == "response-file"
            return httpx.Response(
                200,
                json=[
                    {
                        "results": [
                            {"text": "privet", "normalized_text": "Privet."},
                            {"text": "mir", "normalized_text": "Mir."},
                        ]
                    },
                    {"results": [{"text": "test", "normalized_text": "Test."}]},
                ],
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    monkeypatch.setattr(
        "app.integrations.sber._detect_audio_metadata",
        lambda _audio: {
            "duration_seconds": 181,
            "content_type": "audio/mpeg",
            "audio_encoding": "MP3",
            "sample_rate": 8000,
            "channels_count": 1,
        },
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = SaluteSpeechClient(
        oauth=FakeOAuth(),
        http_client=http_client,
    )

    transcript = run(client.transcribe(audio))

    assert transcript == "Privet.\nMir.\nTest."
    assert [request.url.path for request in requests] == [
        "/rest/v1/data:upload",
        "/rest/v1/speech:async_recognize",
        "/rest/v1/task:get",
        "/rest/v1/task:get",
        "/rest/v1/data:download",
    ]
    run(http_client.aclose())


def test_yandex_async_flow_uploads_audio_polls_recognition_and_deletes_object() -> None:
    requests: list[httpx.Request] = []
    polls = 0
    storage_client = FakeStorageClient()

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal polls
        requests.append(request)
        if request.method == "POST":
            assert request.headers["authorization"] == "Api-Key yandex-key"
            assert request.headers["x-folder-id"] == "folder-id"
            body = request.read().decode("utf-8")
            assert '"uri":"https://storage.yandexcloud.net/fitness-calls-audio/call-recordings/test-object.mp3"' in body
            assert '"speakerLabeling":{"speakerLabeling":"SPEAKER_LABELING_ENABLED"}' in body
            return httpx.Response(200, json={"id": "operation-1"})
        if request.method == "DELETE":
            return httpx.Response(200, json={})
        polls += 1
        if polls == 1:
            return httpx.Response(200, text='{"statusCode":{"codeType":"WORKING","message":"wait"}}')
        return httpx.Response(
            200,
            text=(
                '{"audioCursors":{"finalIndex":"0"},"channelTag":"1","final":{"alternatives":[{"text":"Здравствуйте","words":[{"startTimeMs":"0"}]}]}}\n'
                '{"channelTag":"1","finalRefinement":{"finalIndex":"0","normalizedText":{"alternatives":[{"text":"Здравствуйте","words":[{"startTimeMs":"0"}]}]}}}\n'
                '{"audioCursors":{"finalIndex":"1"},"channelTag":"0","final":{"alternatives":[{"text":"Хочу продлить карту","words":[{"startTimeMs":"3000"}]}]}}\n'
                '{"channelTag":"0","finalRefinement":{"finalIndex":"1","normalizedText":{"alternatives":[{"text":"Хочу продлить карту","words":[{"startTimeMs":"3000"}]}]}}}\n'
                '{"statusCode":{"codeType":"CLOSED","message":"done"}}'
            ),
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = YandexSpeechKitClient(
        api_key="yandex-key",
        folder_id="folder-id",
        bucket_name="fitness-calls-audio",
        access_key_id="access-key",
        secret_access_key="secret-key",
        poll_interval_seconds=0,
        max_poll_attempts=5,
        http_client=http_client,
        storage_client=storage_client,
    )
    client._build_object_key = lambda _audio: "call-recordings/test-object.mp3"  # type: ignore[method-assign]

    transcript = run(client.transcribe(b"mp3-audio"))

    assert transcript.text == "Менеджер: Здравствуйте\nКлиент: Хочу продлить карту"
    assert transcript.client_words == 3
    assert storage_client.uploads == [("fitness-calls-audio", "call-recordings/test-object.mp3", b"mp3-audio")]
    assert storage_client.deleted == [("fitness-calls-audio", "call-recordings/test-object.mp3")]
    assert storage_client.upload_threads
    assert storage_client.delete_threads
    assert storage_client.upload_threads[0] != threading.current_thread().name
    assert storage_client.delete_threads[0] != threading.current_thread().name
    assert [request.url.path for request in requests] == [
        "/stt/v3/recognizeFileAsync",
        "/stt/v3/getRecognition",
        "/stt/v3/getRecognition",
        "/stt/v3/deleteRecognition",
    ]
    run(http_client.aclose())


def test_yandex_v2_mode_keeps_legacy_transcription_flow() -> None:
    requests: list[httpx.Request] = []
    polls = 0
    storage_client = FakeStorageClient()

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal polls
        requests.append(request)
        if request.method == "POST":
            body = request.read().decode("utf-8")
            assert '"audioEncoding":"MP3"' in body
            return httpx.Response(200, json={"id": "operation-v2"})
        polls += 1
        if polls == 1:
            return httpx.Response(200, json={"done": False})
        return httpx.Response(
            200,
            json={
                "done": True,
                "response": {
                    "chunks": [
                        {"alternatives": [{"text": "Привет"}]},
                        {"alternatives": [{"text": "Мир"}]},
                    ]
                },
            },
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = YandexSpeechKitClient(
        api_key="yandex-key",
        folder_id="folder-id",
        bucket_name="fitness-calls-audio",
        access_key_id="access-key",
        secret_access_key="secret-key",
        speech_endpoint="https://transcribe.api.cloud.yandex.net/speech/stt/v2/longRunningRecognize",
        operations_endpoint="https://operation.api.cloud.yandex.net/operations",
        poll_interval_seconds=0,
        max_poll_attempts=5,
        http_client=http_client,
        storage_client=storage_client,
    )
    client._build_object_key = lambda _audio: "call-recordings/test-object.mp3"  # type: ignore[method-assign]

    transcript = run(client.transcribe(b"mp3-audio"))

    assert transcript.text == "Привет\nМир"
    assert transcript.client_words == 0
    assert [request.url.path for request in requests] == [
        "/speech/stt/v2/longRunningRecognize",
        "/operations/operation-v2",
        "/operations/operation-v2",
    ]
    run(http_client.aclose())


def test_csv_sink_appends_header_and_rows(tmp_path: Path) -> None:
    sink = CSVResultSink(tmp_path / "calls.csv")
    row = {column: None for column in REQUIRED_COLUMNS}
    row["дата"] = "2026-04-22 13:30:00"

    run(sink.append_row(row))

    text = (tmp_path / "calls.csv").read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    assert lines[0].split(";") == REQUIRED_COLUMNS
    assert "2026-04-22 13:30:00" in lines[1]
    assert len(lines[1].split(";")) == len(REQUIRED_COLUMNS)


def test_csv_sink_supports_legacy_columns(tmp_path: Path) -> None:
    sink = CSVResultSink(tmp_path / "legacy-calls.csv", columns=LEGACY_REQUIRED_COLUMNS)
    row = {column: None for column in REQUIRED_COLUMNS}
    row["дата"] = "2026-04-22 13:30:00"
    row["транскрипт"] = "Менеджер: Добрый день."
    row["uuid_звонка"] = "must-not-be-written"

    run(sink.append_row(row))

    text = (tmp_path / "legacy-calls.csv").read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    assert lines[0].split(";") == LEGACY_REQUIRED_COLUMNS
    assert len(lines[1].split(";")) == len(LEGACY_REQUIRED_COLUMNS)
    assert "must-not-be-written" not in lines[1]
