# This file is part of morss
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU Affero General Public License as published by the Free
# Software Foundation, either version 3 of the License, or (at your option) any
# later version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE. See the GNU Affero General Public License for more
# details.
#
# You should have received a copy of the GNU Affero General Public License along
# with this program. If not, see <https://www.gnu.org/licenses/>.

""" Log of the feed requests shown on /status.

Always kept in memory (last 50). When SUPABASE_URL and SUPABASE_KEY are set,
every entry is also sent to a Supabase table (through its REST API), so the
history survives machine stops, restarts and deploys. Writes happen in a
background thread: a slow or unreachable Supabase never delays a feed. """

import json
import os
import queue
import threading
import time
from collections import deque
from datetime import datetime, timezone

try:
    from urllib.request import Request, urlopen
except ImportError:  # python 2
    from urllib2 import Request, urlopen

from .morss import log

SUPABASE_URL = os.getenv('SUPABASE_URL', '').rstrip('/')
# stray whitespace (pasted secret, file with a trailing newline) would hide
# the 'eyJ' prefix and make http.client reject the header value
SUPABASE_KEY = os.getenv('SUPABASE_KEY', '').strip()
SUPABASE_TABLE = os.getenv('SUPABASE_TABLE', 'morss_requests')
SUPABASE_TIMEOUT = float(os.getenv('SUPABASE_TIMEOUT', 5))

LOG_SIZE = 50

_memory = deque(maxlen=LOG_SIZE)
_queue = queue.Queue(maxsize=1000)
_worker = None
_worker_lock = threading.Lock()


def enabled():
    return bool(SUPABASE_URL and SUPABASE_KEY)


def _endpoint(query=''):
    return '%s/rest/v1/%s%s' % (SUPABASE_URL, SUPABASE_TABLE, query)


def _headers(extra=None):
    headers = {
        'apikey': SUPABASE_KEY,
        'Content-Type': 'application/json',
    }
    # new keys (sb_secret_...) are not JWTs: Supabase rejects them in the
    # Authorization header. Only legacy service_role keys (JWTs) go there.
    if SUPABASE_KEY.startswith('eyJ'):
        headers['Authorization'] = 'Bearer ' + SUPABASE_KEY
    if extra:
        headers.update(extra)
    return headers


def _row(entry):
    return {
        'ts': datetime.fromtimestamp(entry['ts'], timezone.utc).isoformat(),
        'url': str(entry['url'])[:2000],
        'ok': bool(entry['ok']),
        'ip': str(entry['ip'])[:100],
    }


def _send(rows):
    data = json.dumps(rows).encode('utf-8')
    req = Request(_endpoint(), data=data, headers=_headers({'Prefer': 'return=minimal'}))
    req.get_method = lambda: 'POST'
    urlopen(req, timeout=SUPABASE_TIMEOUT).read()


def _run():
    while True:
        rows = [_queue.get()]
        # batch whatever piled up meanwhile
        while len(rows) < 50:
            try:
                rows.append(_queue.get_nowait())
            except queue.Empty:
                break

        try:
            _send(rows)
        except Exception as e:
            log('supabase: could not save %d request(s): %r' % (len(rows), e))


def _ensure_worker():
    global _worker

    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run, name='supabase-log', daemon=True)
            _worker.start()


def add(url, ok, ip, ts=None):
    entry = {'ts': ts or time.time(), 'url': url, 'ok': ok, 'ip': ip}
    _memory.append(entry)

    if enabled():
        _ensure_worker()
        try:
            _queue.put_nowait(_row(entry))
        except queue.Full:
            log('supabase: queue full, request not saved')


def _parse_ts(value):
    value = str(value)
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    # postgres may send 1-5 fractional digits, older pythons want 0, 3 or 6
    if '.' in value:
        head, _, tail = value.partition('.')
        digits = ''
        while tail and tail[0].isdigit():
            digits, tail = digits + tail[0], tail[1:]
        value = head + '.' + digits.ljust(6, '0')[:6] + tail
    return datetime.fromisoformat(value).timestamp()


def recent():
    """ Returns (entries newest first, total count or None, source label). """

    if enabled():
        try:
            query = '?select=ts,url,ok,ip&order=ts.desc&limit=%d' % LOG_SIZE
            req = Request(_endpoint(query), headers=_headers({'Prefer': 'count=exact'}))
            resp = urlopen(req, timeout=SUPABASE_TIMEOUT)
            rows = json.loads(resp.read().decode('utf-8'))

            total = None
            content_range = resp.headers.get('Content-Range', '')  # "0-49/1234"
            if '/' in content_range:
                try:
                    total = int(content_range.rsplit('/', 1)[1])
                except ValueError:
                    pass

            entries = [{
                'ts': _parse_ts(row['ts']),
                'url': row.get('url', ''),
                'ok': row.get('ok', False),
                'ip': row.get('ip', ''),
            } for row in rows]

            return entries, total, 'supabase'

        except Exception as e:
            log('supabase: could not read requests: %r' % e)
            entries = list(reversed(list(_memory)))
            return entries, None, 'memória (Supabase indisponível)'

    return list(reversed(list(_memory))), None, 'memória'
