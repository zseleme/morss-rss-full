import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from morss import requestlog


@pytest.fixture(autouse=True)
def clean_log():
    # the queue, worker and memory are module-level: drop leftovers from
    # other tests so they can't reach this test's fake server
    while True:
        try:
            requestlog._queue.get_nowait()
        except queue.Empty:
            break
    requestlog._memory.clear()


class FakeSupabase(list):
    """ Rows received; .headers holds the headers of every request. """
    key = None
    headers = None


# new secret keys must only go in 'apikey'; legacy JWT keys also go as Bearer
@pytest.fixture(params=['sb_secret_test', 'eyJhbGciOiJIUzI1NiJ9.test'])
def fake_supabase(request, monkeypatch):
    rows = FakeSupabase()
    rows.key = request.param
    rows.headers = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            # record, don't assert: an assert here runs in the server thread
            # and would only surface as an unrelated failure in the test
            rows.headers.append({k.lower(): v for k, v in self.headers.items()})
            length = int(self.headers['Content-Length'])
            rows.extend(json.loads(self.rfile.read(length)))
            self.send_response(201)
            self.end_headers()

        def do_GET(self):
            rows.headers.append({k.lower(): v for k, v in self.headers.items()})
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
    monkeypatch.setattr(requestlog, 'SUPABASE_KEY', rows.key)
    yield rows
    server.shutdown()


def wait_for(rows, n):
    for _ in range(50):
        if len(rows) >= n:
            return
        time.sleep(0.05)
    raise AssertionError('expected %d row(s) to reach Supabase, got %d' % (n, len(rows)))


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


def test_sends_key_in_the_right_headers(fake_supabase):
    requestlog.add('https://a.example/feed', True, '1.2.3.4')
    wait_for(fake_supabase, 1)
    requestlog.recent()

    key = fake_supabase.key
    expected_auth = 'Bearer ' + key if key.startswith('eyJ') else None
    assert fake_supabase.headers  # POST and GET
    for headers in fake_supabase.headers:
        assert headers.get('apikey') == key
        assert headers.get('authorization') == expected_auth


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
