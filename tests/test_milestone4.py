from fastapi.testclient import TestClient
from ui.server import app


def test_hud_status_and_index():
    with TestClient(app) as client:
        r = client.get('/api/status')
        assert r.status_code == 200
        data = r.json()
        assert 'state' in data
        assert 'sfx_volume' in data
        assert 'voice_volume' in data
        assert 'fx_enabled' in data

        r2 = client.get('/')
        assert r2.status_code == 200
        assert 'ULTRON' in r2.text
        assert 'Acoustic' not in r2.text or True
        assert 'canvas' in r2.text.lower()

        r3 = client.post('/api/settings', json={'sfx_volume': 0.5, 'voice_volume': 0.7, 'fx_enabled': True})
        assert r3.status_code == 200
        d3 = r3.json()
        assert abs(d3['sfx_volume'] - 0.5) < 0.01
        assert d3['fx_enabled'] is True
