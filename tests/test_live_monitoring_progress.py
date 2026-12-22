"""Progress tests use no database and no invented KPI measurements."""
import sys
import uuid
from pathlib import Path
import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.services import live_monitoring_progress as store
from app.routes import live_monitoring_routes as routes

@pytest.fixture
def app(tmp_path):
    app = Flask(__name__, instance_path=str(tmp_path))
    app.config.update(TESTING=True, SECRET_KEY="unit-test")
    app.register_blueprint(routes.live_monitoring)
    app.add_url_rule('/login', endpoint='auth.login', view_func=lambda: 'login')
    return app

def logged(app, role="admin"):
    client = app.test_client()
    with client.session_transaction() as session:
        session['username'] = 'progress-test'
        session['role'] = role
        session['live_progress_owner'] = 'session-one'
    return client

def test_store_rejects_duplicate_and_foreign_overwrite(app):
    token = str(uuid.uuid4())
    with app.app_context():
        store.create(token, 'owner-a', 4)
        with pytest.raises(ValueError):
            store.create(token, 'owner-b', 4)
        assert store.read(token)['owner'] == 'owner-a'

def test_route_auth_owner_and_no_private_fields(app):
    token = str(uuid.uuid4())
    with app.app_context():
        store.create(token, 'progress-test:session-one', 4)
        store.update(token, 'progress-test:session-one', 'Parsing measurements', 1, 4)
    assert app.test_client().get('/live_monitoring/progress/' + token).status_code == 302
    assert logged(app, 'guest').get('/live_monitoring/progress/' + token).status_code == 403
    client = logged(app)
    response = client.get('/live_monitoring/progress/' + token)
    assert response.status_code == 200
    assert set(response.json) == {'stage','completed','total','elapsed_seconds','status'}
    assert response.json['completed'] == 1
    with client.session_transaction() as session:
        session['live_progress_owner'] = 'another-session'
    assert client.get('/live_monitoring/progress/' + token).status_code == 404
    assert client.get('/live_monitoring/progress/not-a-uuid').status_code == 404
    assert client.get('/live_monitoring/progress/' + str(uuid.uuid4())).status_code == 404
