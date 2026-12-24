from fastapi.testclient import TestClient

from ui.server import app


def test_hud_static_route_integrity():
    with TestClient(app) as client:
        r = client.get('/')
        assert r.status_code == 200
        html = r.text
        # core HUD elements still present
        assert 'ULTRON' in html
        assert 'id="jarvisOrbCanvas"' in html
        assert 'id="statePill"' in html
        assert 'id="confirmCard"' in html
        assert 'id="allowBtn"' in html
        assert 'id="denyBtn"' in html
        assert 'id="sfxVol"' in html
        assert 'id="voiceVol"' in html
        assert 'id="fxToggle"' in html
        # Milestone 6 additions
        assert 'id="modeOrb"' in html
        assert 'id="modeEyes"' in html
        assert 'PK PENDANT' in html
        assert 'CHRONO TICK' in html
        assert 'ultron_visual_mode' in html
        assert 'JarvisAcousticOrb' in html
        assert 'VocalAcousticEngine' in html


def test_sse_state_payload_compatibility():
    with TestClient(app) as client:
        # status endpoint contract
        r = client.get('/api/status')
        assert r.status_code == 200
        data = r.json()
        for key in ('state', 'assistant', 'sfx_volume', 'voice_volume', 'fx_enabled'):
            assert key in data
        assert data['state'] in {'IDLE','LISTENING','THINKING','SPEAKING','AWAITING_CONFIRMATION'}

        # SSE should emit an initial state_changed event with from/to/reason
        with client.stream('GET', '/api/events') as s:
            found = None
            for line in s.iter_lines():
                if not line:
                    continue
                if line.startswith('data: '):
                    import json
                    ev = json.loads(line[6:])
                    if ev.get('type') == 'state_changed':
                        found = ev
                        break
            assert found is not None
            payload = found.get('payload', {})
            assert 'from' in payload
            assert 'to' in payload
            assert 'reason' in payload
            assert payload['to'] in {'IDLE','LISTENING','THINKING','SPEAKING','AWAITING_CONFIRMATION'}
