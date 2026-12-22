import io
from email.message import Message
from urllib.error import HTTPError
from unittest.mock import patch
import pytest
from app.services.live_monitoring_drive import LiveMonitoringDriveError, download_drive_files, parse_drive_links


def test_parse_multiple_links():
    assert parse_drive_links("https://drive.google.com/file/d/Abc_123-xyz/view?usp=sharing\nhttps://drive.google.com/open?id=anotherID123") == ["Abc_123-xyz", "anotherID123"]

@pytest.mark.parametrize("link", ["http://drive.google.com/file/d/Abc123456789/view", "https://evil.example/file/d/Abc123456789/view", "https://drive.google.com/file/d/short/view", "https://drive.google.com/open?id=x&id=y", "https://user@drive.google.com/file/d/Abc123456789/view"])
def test_rejects_invalid_links(link):
    with pytest.raises(LiveMonitoringDriveError): parse_drive_links(link)


def fake_response(body, headers=None):
    from urllib.response import addinfourl
    msg = Message()
    for key, value in (headers or {}).items(): msg[key] = value
    return addinfourl(io.BytesIO(body), msg, "https://drive.google.com/uc", 200)


def test_download_returns_name_and_bytes():
    with patch("app.services.live_monitoring_drive.build_opener") as opener:
        opener.return_value.open.return_value = fake_response(b"xlsx", {"Content-Disposition": 'attachment; filename="report.xlsx"'})
        assert download_drive_files("https://drive.google.com/file/d/Abc_123-xyz/view") == [("report.xlsx", b"xlsx")]
        assert opener.return_value.open.call_args.kwargs["timeout"] == 30


def test_refuses_unsafe_redirect():
    headers = Message(); headers["Location"] = "https://127.0.0.1/steal"
    error = HTTPError("https://drive.google.com/uc", 302, "redirect", headers, None)
    with patch("app.services.live_monitoring_drive.build_opener") as opener:
        opener.return_value.open.side_effect = error
        with pytest.raises(LiveMonitoringDriveError, match="unsafe redirect"):
            download_drive_files("https://drive.google.com/file/d/Abc_123-xyz/view")


def test_confirmation_page_is_reported():
    with patch("app.services.live_monitoring_drive.build_opener") as opener:
        opener.return_value.open.return_value = fake_response(b"<html>confirm</html>", {"Content-Type": "text/html"})
        with pytest.raises(LiveMonitoringDriveError, match="confirmation/access"):
            download_drive_files("https://drive.google.com/file/d/Abc_123-xyz/view")


def test_parse_public_folder_uses_rendered_file_entry_ids():
    folder = "https://drive.google.com/drive/folders/1vHiKvkRlWbNtQdTJlJMYLfrQRmcDbbxP?usp=sharing"
    listing = fake_response(
        b'<div class="flip-entry" id="entry-FileId_123456789"><span>one.xlsx</span></div>'
        b'<div data-id="UnrelatedId_123456789"></div>'
        b'<div id="entry-OtherId_123456789" class="icon flip-entry"><span>two.xlsx</span></div>'
    )
    with patch("app.services.live_monitoring_drive.build_opener") as opener:
        opener.return_value.open.return_value = listing
        assert parse_drive_links(folder) == ["FileId_123456789", "OtherId_123456789"]
        assert "embeddedfolderview" in opener.return_value.open.call_args.args[0].full_url


def test_parse_public_folder_rejects_unscoped_data_id():
    folder = "https://drive.google.com/drive/folders/1vHiKvkRlWbNtQdTJlJMYLfrQRmcDbbxP"
    listing = fake_response(b'<div data-id="UnrelatedId_123456789"></div>')
    with patch("app.services.live_monitoring_drive.build_opener") as opener:
        opener.return_value.open.return_value = listing
        with pytest.raises(LiveMonitoringDriveError, match="empty, inaccessible"):
            parse_drive_links(folder)


def test_download_drive_service_signature_accepts_route_progress_callback():
    # Route integration calls download_drive_files(links, progress=callback).
    with patch("app.services.live_monitoring_drive._download_one", return_value=("a.xlsx", b"a")):
        progress = []
        assert download_drive_files(
            "https://drive.google.com/file/d/Abc_123-xyz/view",
            progress=lambda done, total: progress.append((done, total)),
        ) == [("a.xlsx", b"a")]
        assert progress == [(1, 1)]


def test_download_reports_per_file_progress():
    links = "https://drive.google.com/file/d/Abc_123-xyz/view\nhttps://drive.google.com/file/d/anotherID123/view"
    with patch("app.services.live_monitoring_drive._download_one", side_effect=[("a.xlsx", b"a"), ("b.xlsx", b"b")]):
        reports = []
        assert download_drive_files(links, progress=lambda done, total: reports.append((done, total))) == [("a.xlsx", b"a"), ("b.xlsx", b"b")]
        assert reports == [(1, 2), (2, 2)]


def test_download_is_bounded():
    with patch("app.services.live_monitoring_drive.MAX_FILE_BYTES", 4), patch("app.services.live_monitoring_drive.build_opener") as opener:
        opener.return_value.open.return_value = fake_response(b"12345")
        with pytest.raises(LiveMonitoringDriveError, match="byte limit"):
            download_drive_files("https://drive.google.com/file/d/Abc_123-xyz/view")
