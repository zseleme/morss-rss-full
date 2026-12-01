import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from morss import requestlog


@pytest.fixture
def fake_supabase(monkeypatch):
    rows = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.headers['apikey'] == 'key'
            assert self.headers['Authorization'] == 'Bearer key'
            length = int(self.headers['Content-Length'])
            rows.extend(json.loads(self.rfile.read(length)))
            self.send_response(201)
            self.end_headers()

        def do_GET(self):
            out = sorted(rows, key=lambda r: r['ts'], reverse=True)[:50]
            self.send_response(200)
            self.send_header('Content-Range', '0-%d/%d' % (len(out) - 1, len(rows)))
            self.end_headers()
            self.wfile.write(json.dumps(out).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(requestlog, 'SUPABASE_URL', 'http://127.0.0.1:%d' % server.server_port)
    monkeypatch.setattr(requestlog, 'SUPABASE_KEY', 'key')
    yield rows
    server.shutdown()


def wait_for(rows, n):
    for _ in range(50):
        if len(rows) >= n:
            return
        time.sleep(0.05)


def test_saves_and_reads_from_supabase(fake_supabase):
    requestlog.add('https://a.example/feed', True, '1.2.3.4', ts=1000)
    requestlog.add('https://b.example/feed', False, '5.6.7.8', ts=2000)
    wait_for(fake_supabase, 2)

    entries, total, source = requestlog.recent()
    assert source == 'supabase'
    assert total == 2
    assert [e['url'] for e in entries] == ['https://b.example/feed', 'https://a.example/feed']
    assert entries[0]['ok'] is False
    assert abs(entries[0]['ts'] - 2000) < 1


def test_falls_back_to_memory_when_supabase_is_down(monkeypatch):
    monkeypatch.setattr(requestlog, 'SUPABASE_URL', 'http://127.0.0.1:9')
    monkeypatch.setattr(requestlog, 'SUPABASE_KEY', 'key')
    monkeypatch.setattr(requestlog, 'SUPABASE_TIMEOUT', 1)
    requestlog.add('https://c.example/feed', True, '9.9.9.9')

    entries, total, source = requestlog.recent()
    assert 'Supabase' in source
    assert total is None
    assert entries[0]['url'] == 'https://c.example/feed'


def test_memory_only_without_config(monkeypatch):
    monkeypatch.setattr(requestlog, 'SUPABASE_URL', '')
    requestlog.add('https://d.example/feed', True, '1.1.1.1')
    entries, _, source = requestlog.recent()
    assert source == 'memória'
    assert entries[0]['url'] == 'https://d.example/feed'


@pytest.mark.parametrize('value', [
    '2026-12-01T18:00:00+00:00',
    '2026-12-01T18:00:00.123+00:00',
    '2026-12-01T18:00:00.12345Z',
])
def test_parse_ts(value):
    assert int(requestlog._parse_ts(value)) == 1796148000
