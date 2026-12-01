"""Tests for the 'guest' role: allowlist enforcement, UI visibility, and admin creation."""

import pathlib
import re
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from app import create_app


@pytest.fixture
def app():
    app = create_app()
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def guest_client(client):
    with client.session_transaction() as sess:
        sess["logged_in"] = True
        sess["username"] = "test_guest"
        sess["role"] = "guest"
    return client


@pytest.fixture
def viewer_client(client):
    with client.session_transaction() as sess:
        sess["logged_in"] = True
        sess["username"] = "test_viewer"
        sess["role"] = "viewer"
    return client


@pytest.fixture
def admin_client(client):
    with client.session_transaction() as sess:
        sess["logged_in"] = True
        sess["username"] = "test_admin"
        sess["role"] = "admin"
    return client


# ── Allowed pages & UI visibility for 'guest' ────────────────────────────────

def test_guest_allowed_home_page_and_sidebar_filtering(guest_client):
    resp = guest_client.get("/home")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    # Allowed sidebar links
    assert 'href="/home"' in html
    assert 'href="/kpi_2g_monitoring"' in html
    assert 'href="/kpi_4g_monitoring"' in html
    assert 'href="/kpi_5g_monitoring"' in html

    # Disallowed sidebar links must be hidden
    for hidden_href in [
        'href="/productivity"',
        'href="/city_level"',
        'href="/site_level"',
        'href="/database/postgres"',
        'href="/database/sites_db"',
        'href="/database/query"',
        'href="/wpc_2g_monitoring"',
        'href="/wpc_4g_monitoring"',
        'href="/wpc_5g_monitoring"',
        'href="/dashboard_2g"',
        'href="/dashboard_4g"',
        'href="/dashboard_5g"',
        'href="/unbalance_prb"',
        'href="/optim_2g"',
        'href="/optim_4g"',
        'href="/optim_5g"',
        'href="/okr/summary"',
        'href="/okr/crowdsource"',
        'href="/ta_4g_new"',
        'href="/ta_5g"',
        'href="/pl_monitoring"',
        'href="/coverage_simulation"',
        'href="/okumura_hata"',
        'href="/nettilt3d"',
        'href="/admin/users"',
    ]:
        assert hidden_href not in html, f"Disallowed link {hidden_href} leaked into guest HTML"


@pytest.mark.parametrize("path", [
    "/kpi_2g_monitoring",
    "/kpi_4g_monitoring",
    "/kpi_5g_monitoring",
])
def test_guest_allowed_kpi_monitoring_pages(guest_client, path):
    resp = guest_client.get(path)
    assert resp.status_code == 200


def test_guest_allowed_session_state_api(guest_client):
    resp = guest_client.get("/api/session/state")
    assert resp.status_code == 200


# ── Disallowed pages & APIs for 'guest' ──────────────────────────────────────

@pytest.mark.parametrize("path", [
    "/productivity",
    "/city_level",
    "/site_level",
    "/dashboard_2g",
    "/dashboard_4g",
    "/dashboard_5g",
    "/wpc_2g_monitoring",
    "/wpc_4g_monitoring",
    "/wpc_5g_monitoring",
    "/unbalance_prb",
    "/optim_2g",
    "/optim_4g",
    "/optim_5g",
    "/okr/summary",
    "/okr/crowdsource",
    "/okr/cei",
    "/okr/rhi",
    "/okr/redcov",
    "/okr/ran_capacity",
    "/okr/healthy_site",
    "/ta_4g_new",
    "/ta_5g",
    "/pl_monitoring",
    "/coverage_simulation",
    "/okumura_hata",
    "/nettilt3d",
    "/database/query",
    "/database/postgres",
    "/database/sites_db",
    "/admin/users",
    "/admin/login_logs",
])
def test_guest_blocked_from_disallowed_pages(guest_client, path):
    resp = guest_client.get(path)
    assert resp.status_code == 302
    assert "/home" in resp.headers.get("Location", "")


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/cities"),
    ("GET", "/api/sites"),
    ("GET", "/api/database_status/postgres"),
    ("GET", "/api/query/tables"),
    ("GET", "/api/kpi_4g_hourly"),
    ("GET", "/export/kpi_4g_hourly"),
])
def test_guest_blocked_from_disallowed_apis_with_403_json(guest_client, method, path):
    resp = getattr(guest_client, method.lower())(path)
    assert resp.status_code == 403
    data = resp.get_json()
    assert data["status"] == "error"
    assert "guest" in data["message"].lower()


# ── Regression checks for 'viewer' and 'admin' ───────────────────────────────

def test_viewer_still_sees_productivity_and_is_blocked_from_admin(viewer_client):
    resp = viewer_client.get("/home")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'href="/productivity"' in html
    assert 'href="/dashboard_4g"' in html
    assert 'href="/okr/summary"' in html
    assert 'href="/optim_2g"' not in html
    assert 'href="/admin/users"' not in html

    admin_resp = viewer_client.get("/admin/users")
    assert admin_resp.status_code == 302
    assert "/home" in admin_resp.headers.get("Location", "")


# ── Admin user creation with 'guest' role ────────────────────────────────────

def test_admin_create_user_accepts_guest_role(admin_client):
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.cursor.return_value = mock_cur

    with patch("app.routes.admin_routes.get_connection", return_value=mock_conn):
        resp = admin_client.post(
            "/admin/users/create",
            data={
                "username": "guest_demo",
                "password": "Password123!",
                "role": "guest",
                "full_name": "Guest Demo",
                "max_session": "3",
            },
        )
    assert resp.status_code == 302
    assert "/admin/users" in resp.headers.get("Location", "")

    # Verify the INSERT query received role='guest'
    insert_calls = [
        c for c in mock_cur.execute.call_args_list
        if "INSERT INTO users" in str(c.args[0])
    ]
    assert len(insert_calls) == 1
    params = insert_calls[0].args[1]
    assert "guest" in params


def test_admin_users_template_renders_guest_badge_and_modal_card(admin_client):
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.cursor.return_value = mock_cur
    # First fetchall -> users list; second fetchall -> active sessions; third fetchall -> login logs
    mock_cur.fetchall.side_effect = [
        [(1, "guest_demo", "guest", "Guest Demo", True, 0, None, None, None, 3)],
        [],
        [],
    ]
    mock_cur.description = [
        ("id",), ("username",), ("role",), ("full_name",), ("is_active",),
        ("failed_attempts",), ("locked_until",), ("last_login",), ("created_at",), ("max_session",),
    ]

    with patch("app.routes.admin_routes.get_connection", return_value=mock_conn):
        resp = admin_client.get("/admin/users")

    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "roleGuestCard" in html
    assert 'value="guest"' in html
    assert "Guest" in html


# ── Template JS syntax checks ────────────────────────────────────────────────

@pytest.mark.parametrize("template_name", ["admin_users.html", "home.html", "base.html"])
def test_modified_template_inline_scripts_valid_js(template_name):
    tpl_path = pathlib.Path(__file__).resolve().parent.parent / "templates" / template_name
    text = tpl_path.read_text(encoding="utf-8")
    # Strip Jinja blocks/expressions before checking inline <script> syntax
    cleaned = re.sub(r"\{%.*?%\}", "", text, flags=re.DOTALL)
    cleaned = re.sub(r"\{\{.*?\}\}", "null", cleaned, flags=re.DOTALL)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", cleaned, flags=re.DOTALL | re.IGNORECASE)
    assert scripts, f"Expected inline <script> in {template_name}"
    for idx, script_body in enumerate(scripts):
        proc = subprocess.run(
            ["node", "--check", "-"],
            input=script_body,
            text=True,
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, f"JS syntax error in {template_name} script #{idx}: {proc.stderr}"
