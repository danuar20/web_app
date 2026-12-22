import io
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app


def client(role=None):
    app = create_app()
    app.config.update(TESTING=True, SECRET_KEY="test-secret", WTF_CSRF_ENABLED=False)
    c = app.test_client()
    if role:
        with c.session_transaction() as sess:
            sess["username"] = "test"
            sess["role"] = role
    return c


def test_live_monitoring_is_admin_only_on_page_and_related_endpoints():
    assert client().get("/live_monitoring").status_code in (302, 401)
    for role in ("viewer", "guest"):
        c = client(role)
        assert c.get("/live_monitoring").status_code in (302, 403)
        assert c.post("/live_monitoring").status_code in (302, 403)
        assert c.get("/live_monitoring/poi-sample").status_code in (302, 403)
        assert c.get("/live_monitoring/progress/00000000000000000000000000000000").status_code in (302, 403)


def test_live_page_renders_for_admin_only_and_sidebar_link_is_hidden_for_viewer():
    admin_response = client("admin").get("/live_monitoring")
    viewer_response = client("viewer").get("/home")
    assert admin_response.status_code == 200
    assert b"Live Monitoring" in admin_response.data
    assert b"/live_monitoring" in admin_response.data
    assert viewer_response.status_code == 200
    assert b"Live Monitoring" not in viewer_response.data


def test_actual_reference_exports_upload_and_report_counts(monkeypatch):
    from app.routes import live_monitoring_routes
    folder = Path("E:/MEAS/Live_mon/10Dec2026_LiveMon")
    files = sorted(folder.glob("*.xlsx"))
    poi = Path("E:/MEAS/Live_mon/poi_live_mon.xlsx")
    assert len(files) == 4 and poi.is_file()
    # Exercise actual workbook parsing/aggregation; isolate unit test from live DB mutations.
    class FakeConnection:
        def close(self):
            pass
    monkeypatch.setattr(live_monitoring_routes, "get_postgres_connection", FakeConnection)
    monkeypatch.setattr(live_monitoring_routes, "stage_dataset_postgres", lambda dataset, filenames, connection: dataset)
    data = {"files": [(io.BytesIO(f.read_bytes()), f.name) for f in files], "poi_file": (io.BytesIO(poi.read_bytes()), poi.name)}
    response = client("admin").post("/live_monitoring", data=data, content_type="multipart/form-data")
    assert response.status_code == 200
    assert b"44533 unique rows" in response.data
    assert b"71 sites" in response.data
    assert b"744 cells" in response.data
    assert b'id="liveFocusGrid"' in response.data
    assert b'id="livePoi"' in response.data
    assert b'id="liveSummary"' in response.data
    for label in (b"Payload", b"Active User", b"DL Thp", b"DL PRB"):
        assert label in response.data


def test_invalid_xlsx_rejected_without_detail_leak():
    response = client("admin").post("/live_monitoring", data={"files": (io.BytesIO(b"not zip"), "fake.xlsx")}, content_type="multipart/form-data")
    assert response.status_code == 400
    assert b"live-error" in response.data
    assert b"BadZipFile" not in response.data


def test_sidebar_link_follows_wpc_and_is_guarded_for_guest():
    source = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    wpc = source.index("WPC Monitoring")
    live = source.index("Live Monitoring", wpc)
    dashboard = source.index("Dashboard", live)
    assert wpc < live < dashboard
    assert source.rfind("{% if session.get('role') != 'guest' %}", 0, live) >= 0
