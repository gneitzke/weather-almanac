""" serve.py's /forecast.json: the day-detail file the emitter writes beside
wx.json, served from the DATA directory (never the web root), never cached,
and a JSON 404 while there is none. Over loopback, like test_freshness_health. """
import importlib.util
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SERVE = Path(__file__).parents[1] / 'design/almanac/kiosk/serve.py'


@pytest.fixture
def server(monkeypatch, tmp_path):
    data, web = tmp_path / 'data', tmp_path / 'web'
    data.mkdir()
    web.mkdir()
    (data / 'wx.json').write_text(json.dumps({'ts': int(time.time()), 'obsAgeSec': 30}))
    monkeypatch.setenv('WFP_DATA', str(data / 'wx.json'))
    monkeypatch.setenv('WFP_WEB', str(web))
    monkeypatch.setenv('WFP_PORT', '0')
    spec = importlib.util.spec_from_file_location(f'serve_dd_{id(tmp_path)}', SERVE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    srv = module.Server(('127.0.0.1', 0), module.Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield data, web, f'http://127.0.0.1:{srv.server_address[1]}'
    srv.shutdown()
    srv.server_close()
    thread.join(timeout=5)
    module._close_preferences()


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def test_serves_the_file_beside_wx_json_uncached(server):
    data, _, url = server
    doc = {'version': 1, 'rev': '1-2026113010-abcd1234', 'days': []}
    (data / 'forecast.json').write_text(json.dumps(doc))
    status, headers, body = _get(url + '/forecast.json?rev=1-2026113010-abcd1234')
    assert status == 200 and json.loads(body) == doc
    assert headers['Content-Type'] == 'application/json'
    assert headers['Cache-Control'] == 'no-store'


def test_missing_is_a_json_404(server):
    status, headers, body = _get(server[2] + '/forecast.json')
    assert status == 404 and json.loads(body) == {'error': 'no forecast yet'}
    assert headers['Cache-Control'] == 'no-store'


def test_a_file_in_the_web_root_is_not_what_is_served(server):
    data, web, url = server
    (web / 'forecast.json').write_text(json.dumps({'decoy': True}))
    assert _get(url + '/forecast.json')[0] == 404
    (data / 'forecast.json').write_text(json.dumps({'version': 1}))
    assert json.loads(_get(url + '/forecast.json')[2]) == {'version': 1}
