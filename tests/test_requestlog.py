import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from morss import requestlog, supabase_api


@pytest.fixture(autouse=True)
def clean_log(monkeypatch):
    # the queue, worker and memory are module-level: drop leftovers from
    # other tests so they can't reach this test's fake server
    requestlog._writer.clear()
    requestlog._memory.clear()
    monkeypatch.setitem(requestlog._state, 'legacy', False)


class FakeSupabase(list):
    """ Rows received; .headers holds the headers of every request. """
    key = None
    headers = None
    # columns the table has; None: any
    columns = None


def serve(rows, monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            # record, don't assert: an assert here runs in the server thread
            # and would only surface as an unrelated failure in the test
            rows.headers.append({k.lower(): v for k, v in self.headers.items()})
            length = int(self.headers['Content-Length'])
            received = json.loads(self.rfile.read(length))

            unknown = [k for row in received for k in row if rows.columns is not None and k not in rows.columns]
            if unknown:
                body = json.dumps({'code': 'PGRST204', 'message': "Could not find the '%s' column" % unknown[0]})
                self.send_response(400)
                self.end_headers()
                self.wfile.write(body.encode())
                return

            rows.extend(received)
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
    monkeypatch.setattr(supabase_api, 'URL', 'http://127.0.0.1:%d' % server.server_port)
    monkeypatch.setattr(supabase_api, 'KEY', rows.key)
    return server


# new secret keys must only go in 'apikey'; legacy JWT keys also go as Bearer
@pytest.fixture(params=['sb_secret_test', 'eyJhbGciOiJIUzI1NiJ9.test'])
def fake_supabase(request, monkeypatch):
    rows = FakeSupabase()
    rows.key = request.param
    rows.headers = []
    server = serve(rows, monkeypatch)
    yield rows
    server.shutdown()


@pytest.fixture
def old_table(monkeypatch):
    """ morss_requests created by the first supabase.sql (no new columns) """
    rows = FakeSupabase()
    rows.key = 'sb_secret_test'
    rows.headers = []
    rows.columns = requestlog.BASE_COLUMNS
    server = serve(rows, monkeypatch)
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


def test_saves_request_details(fake_supabase):
    requestlog.add('https://a.example/feed', False, '1.2.3.4', ts=1000, duration_ms=1234, items=7,
                   user_agent='Feedly/1.0 (+https://feedly.com/poller.html; 3 subscribers; )',
                   error="MorssException('Error downloading feed')")
    wait_for(fake_supabase, 1)

    entry = requestlog.recent()[0][0]
    assert entry['duration_ms'] == 1234
    assert entry['items'] == 7
    assert entry['user_agent'].startswith('Feedly/1.0')
    assert entry['error'] == "MorssException('Error downloading feed')"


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


def test_falls_back_to_basic_columns_on_old_table(old_table):
    requestlog.add('https://a.example/feed', True, '1.2.3.4', duration_ms=10, items=3)
    wait_for(old_table, 1)
    assert set(old_table[0]) == set(requestlog.BASE_COLUMNS)

    # remembered: no more failing attempt first
    posts = len(old_table.headers)
    requestlog.add('https://b.example/feed', True, '1.2.3.4', duration_ms=10)
    wait_for(old_table, 2)
    assert len(old_table.headers) == posts + 1

    entries, _, source = requestlog.recent()
    assert source == 'supabase'
    assert entries[0]['duration_ms'] is None


def test_falls_back_to_memory_when_supabase_is_down(monkeypatch):
    monkeypatch.setattr(supabase_api, 'URL', 'http://127.0.0.1:9')
    monkeypatch.setattr(supabase_api, 'KEY', 'key')
    monkeypatch.setattr(supabase_api, 'TIMEOUT', 1)
    requestlog.add('https://c.example/feed', True, '9.9.9.9')

    entries, total, source = requestlog.recent()
    assert 'Supabase' in source
    assert total is None
    assert entries[0]['url'] == 'https://c.example/feed'


def test_memory_only_without_config(monkeypatch):
    monkeypatch.setattr(supabase_api, 'URL', '')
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
