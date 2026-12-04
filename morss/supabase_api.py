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

""" Minimal Supabase (PostgREST) client shared by the request log and the
article store: config, headers, one-shot requests and a background writer
that batches rows so a slow or unreachable Supabase never delays a feed. """

import json
import os
import queue
import sys
import threading

try:
    from urllib.parse import quote
    from urllib.request import Request, urlopen
except ImportError:  # python 2
    from urllib import quote

    from urllib2 import Request, urlopen


def log(txt):
    # always shown (unlike morss.log, which needs DEBUG): a misconfigured or
    # unreachable Supabase must be visible in `fly logs`, it fails silently
    # otherwise (writes happen in the background)
    print('supabase: %s' % txt, file=sys.stderr, flush=True)


URL = os.getenv('SUPABASE_URL', '').rstrip('/')
# stray whitespace (pasted secret, file with a trailing newline) would hide
# the 'eyJ' prefix and make http.client reject the header value
KEY = os.getenv('SUPABASE_KEY', '').strip()
TIMEOUT = float(os.getenv('SUPABASE_TIMEOUT', 5))

BATCH_SIZE = 50


def enabled():
    return bool(URL and KEY)


def headers(extra=None):
    out = {
        'apikey': KEY,
        'Content-Type': 'application/json',
    }
    # new keys (sb_secret_...) are not JWTs: Supabase rejects them in the
    # Authorization header. Only legacy service_role keys (JWTs) go there.
    if KEY.startswith('eyJ'):
        out['Authorization'] = 'Bearer ' + KEY
    if extra:
        out.update(extra)
    return out


def endpoint(table, query=''):
    return '%s/rest/v1/%s%s' % (URL, table, query)


def in_filter(values):
    """ PostgREST `in.(...)` filter value, each item double-quoted (urls are
    full of reserved chars: , . : ( )) and percent-encoded """
    quoted = ['"%s"' % v.replace('\\', '\\\\').replace('"', '\\"') for v in values]
    return quote('in.(%s)' % ','.join(quoted), safe='')


def get(table, query, extra_headers=None, timeout=None):
    """ Returns (decoded json, response headers) """
    req = Request(endpoint(table, query), headers=headers(extra_headers))
    resp = urlopen(req, timeout=timeout or TIMEOUT)
    return json.loads(resp.read().decode('utf-8')), resp.headers


def post(table, rows, query='', prefer='return=minimal'):
    data = json.dumps(rows).encode('utf-8')
    req = Request(endpoint(table, query), data=data, headers=headers({'Prefer': prefer}))
    req.get_method = lambda: 'POST'
    urlopen(req, timeout=TIMEOUT).read()


class BackgroundWriter:
    """ Queues rows and POSTs them in batches from a daemon thread.

    `send(rows)` does the actual write (default: plain insert into `table`);
    `key` (a column name) turns it into an upsert on that column, keeping
    only the last row per key in a batch: postgres refuses to update the same
    row twice in one statement. """

    def __init__(self, table, key=None, send=None, maxsize=1000):
        self.table = table
        self.key = key
        self.send = send or self._send
        self.queue = queue.Queue(maxsize=maxsize)
        self._worker = None
        self._lock = threading.Lock()

    def _send(self, rows):
        if self.key:
            post(self.table, rows, '?on_conflict=' + self.key,
                 prefer='resolution=merge-duplicates,return=minimal')
        else:
            post(self.table, rows)

    def _run(self):
        while True:
            rows = [self.queue.get()]
            # batch whatever piled up meanwhile
            while len(rows) < BATCH_SIZE:
                try:
                    rows.append(self.queue.get_nowait())
                except queue.Empty:
                    break

            if self.key:
                rows = list(dict((row[self.key], row) for row in rows).values())

            try:
                self.send(rows)
            except Exception as e:
                log('could not save %d row(s) to %s: %r' % (len(rows), self.table, e))

    def _ensure_worker(self):
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, name='supabase-' + self.table, daemon=True)
                self._worker.start()

    def put(self, row):
        self._ensure_worker()
        try:
            self.queue.put_nowait(row)
        except queue.Full:
            log('%s queue full, row not saved' % self.table)

    def clear(self):
        while True:
            try:
                self.queue.get_nowait()
            except queue.Empty:
                break
