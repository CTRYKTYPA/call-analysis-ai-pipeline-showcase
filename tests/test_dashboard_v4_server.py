from dashboard_v4 import server


def test_get_sheet_csv_url_builds_main_url_from_spreadsheet_id() -> None:
    cfg = {"spreadsheet_id": "sheet123", "sheet_gid": "0"}
    assert (
        server.get_sheet_csv_url("main", cfg)
        == "https://docs.google.com/spreadsheets/d/sheet123/export?format=csv&gid=0"
    )


def test_build_meta_payload_includes_v4_settings() -> None:
    cfg = {
        "title": "Demo",
        "subtitle": "Dashboard",
        "target_score": 8.5,
        "refresh_interval_seconds": 120,
        "min_client_words": 14,
        "settings_edit_url": "https://example.test/settings",
    }
    payload = server.build_meta_payload(cfg)

    assert payload["title"] == "Demo"
    assert payload["subtitle"] == "Dashboard"
    assert payload["target_score"] == 8.5
    assert payload["refresh_interval_seconds"] == 120
    assert payload["min_client_words"] == 14
    assert payload["settings_edit_url"] == "https://example.test/settings"


def test_load_admin_payload_reads_settings_and_progress(monkeypatch) -> None:
    cfg = {
        "min_client_words": 10,
        "settings_edit_url": "https://example.test/settings",
    }

    def fake_get_sheet_csv_url(kind: str = "main", cfg: dict | None = None) -> str:
        return kind

    def fake_http_get_text(url: str) -> str:
        if url == "settings":
            return "prompt text,60,on,2026-05-07\n"
        if url == "progress":
            return "processed,remaining,errors,started_at\n10,5,1,2026-05-07 12:00\n"
        return ""

    monkeypatch.setattr(server, "get_sheet_csv_url", fake_get_sheet_csv_url)
    monkeypatch.setattr(server, "_http_get_text", fake_http_get_text)

    payload = server.load_admin_payload(cfg)

    assert payload["prompt"] == "prompt text"
    assert payload["min_duration_seconds"] == "60"
    assert payload["analysis_enabled"] == "on"
    assert payload["prompt_changed_at"] == "2026-05-07"
    assert payload["min_client_words"] == 10
    assert payload["progress"] == {
        "processed": "10",
        "remaining": "5",
        "errors": "1",
        "started_at": "2026-05-07 12:00",
    }
