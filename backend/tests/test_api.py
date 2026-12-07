from fastapi.testclient import TestClient
from backend.app import create_app
from backend.config import Settings


def test_unconfigured_observer_auth_pause_resume(tmp_path):
    cfg = Settings(_env_file=None, rpc_url="", api_token="test-secret", db_path=str(tmp_path / 'api.sqlite3'))
    with TestClient(create_app(cfg)) as client:
        assert client.get('/health').json()['mode'] == 'read_only'
        assert client.get('/v1/dashboard').status_code == 401
        headers = {'Authorization': 'Bearer test-secret'}
        data = client.get('/v1/dashboard', headers=headers).json()
        assert data['health']['status'] == 'NOT_CONFIGURED'
        assert data['execution_enabled'] is False
        assert data['comparison_block'] is None
        assert len(data['strategies'])==9
        assert client.post('/v1/pause', headers=headers).status_code == 404
        assert client.get('/v1/attempts/test/prepared', headers=headers).status_code == 404
        assert client.post('/v1/attempts/test/wallet-submission', headers=headers).status_code == 404


def test_missing_server_token_disables_dashboard(tmp_path):
    cfg = Settings(_env_file=None, rpc_url="", api_token="", db_path=str(tmp_path / 'api.sqlite3'))
    with TestClient(create_app(cfg)) as client:
        assert client.get('/v1/dashboard').status_code == 503
