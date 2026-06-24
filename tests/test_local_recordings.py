import asyncio
from pathlib import Path

from app.integrations.local_recordings import LocalRecordingClient, parse_recording_filename


def run(coro):
    return asyncio.run(coro)


def test_parse_recording_filename_builds_onlinepbx_like_payload() -> None:
    payload = parse_recording_filename(
        Path("2026-04-21_[19_02_19]_79852768580_106.mp3"),
        duration_seconds=75,
    )

    assert payload == {
        "uuid": "2026-04-21_[19_02_19]_79852768580_106",
        "caller": "79852768580",
        "callee": "106",
        "dialog_duration": 75,
        "date": "2026-04-21 19:02:19",
    }


def test_local_recording_client_lists_records_and_downloads_audio(tmp_path: Path) -> None:
    audio_file = tmp_path / "2026-04-21_[10_22_19]_79266144978_100.mp3"
    audio_file.write_bytes(b"audio")
    client = LocalRecordingClient([tmp_path], default_duration_seconds=60)

    records = run(client.list_records("", ""))
    audio = run(client.download_recording(records[0]["uuid"]))

    assert records == [
        {
            "uuid": "2026-04-21_[10_22_19]_79266144978_100",
            "caller": "79266144978",
            "callee": "100",
            "dialog_duration": 60,
            "date": "2026-04-21 10:22:19",
        }
    ]
    assert audio == b"audio"


def test_local_recording_client_skips_duplicate_copy_suffix(tmp_path: Path) -> None:
    first = tmp_path / "2026-04-21_[15_27_45]_79055126655_105.mp3"
    duplicate = tmp_path / "2026-04-21_[15_27_45]_79055126655_105 (1).mp3"
    first.write_bytes(b"first")
    duplicate.write_bytes(b"duplicate")
    client = LocalRecordingClient([tmp_path], default_duration_seconds=60)

    records = run(client.list_records("", ""))
    audio = run(client.download_recording(records[0]["uuid"]))

    assert len(records) == 1
    assert records[0]["uuid"] == "2026-04-21_[15_27_45]_79055126655_105"
    assert audio == b"first"
