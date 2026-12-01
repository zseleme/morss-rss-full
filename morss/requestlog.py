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

import os
import time
from collections import deque
from datetime import datetime, timezone

try:
    from urllib.error import HTTPError
except ImportError:  # python 2
    from urllib2 import HTTPError

from . import supabase_api

SUPABASE_TABLE = os.getenv('SUPABASE_TABLE', 'morss_requests')

LOG_SIZE = 50

# columns of the first version of the table: rows are cut down to these when
# the newer ones don't exist yet (supabase.sql not re-run after an upgrade)
BASE_COLUMNS = ('ts', 'url', 'ok', 'ip')

_memory = deque(maxlen=LOG_SIZE)
_state = {'legacy': False}


def enabled():
    return supabase_api.enabled()


def _row(entry):
    return {
        'ts': datetime.fromtimestamp(entry['ts'], timezone.utc).isoformat(),
        'url': str(entry['url'])[:2000],
        'ok': bool(entry['ok']),
        'ip': str(entry['ip'])[:100],
        'duration_ms': entry.get('duration_ms'),
        'items': entry.get('items'),
        'user_agent': (entry.get('user_agent') or '')[:300] or None,
        'error': (entry.get('error') or '')[:500] or None,
    }


def _is_missing_column(error):
    # PostgREST: PGRST204 "Could not find the 'x' column of 'y' in the schema cache"
    if not isinstance(error, HTTPError) or error.code != 400:
        return False
    try:
        return 'PGRST204' in error.read().decode('utf-8', 'replace')
    except Exception:
        return False


def _send(rows):
    if _state['legacy']:
        rows = [dict((k, row[k]) for k in BASE_COLUMNS) for row in rows]

    try:
        supabase_api.post(SUPABASE_TABLE, rows)

    except Exception as e:
        if _state['legacy'] or not _is_missing_column(e):
            raise

        # keep logging the basics rather than losing every request
        supabase_api.log('%s lacks the new columns, run supabase.sql again; saving the basic ones only' % SUPABASE_TABLE)
        _state['legacy'] = True
        _send(rows)


_writer = supabase_api.BackgroundWriter(SUPABASE_TABLE, send=_send)


def add(url, ok, ip, ts=None, duration_ms=None, items=None, user_agent=None, error=None):
    entry = {'ts': ts or time.time(), 'url': url, 'ok': ok, 'ip': ip,
             'duration_ms': duration_ms, 'items': items,
             'user_agent': user_agent, 'error': error}
    _memory.append(entry)

    if enabled():
        _writer.put(_row(entry))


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
            # select=*: works whether or not the newer columns exist yet
            query = '?select=*&order=ts.desc&limit=%d' % LOG_SIZE
            rows, headers = supabase_api.get(SUPABASE_TABLE, query, {'Prefer': 'count=exact'})

            total = None
            content_range = headers.get('Content-Range', '')  # "0-49/1234"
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
                'duration_ms': row.get('duration_ms'),
                'items': row.get('items'),
                'user_agent': row.get('user_agent'),
                'error': row.get('error'),
            } for row in rows]

            return entries, total, 'supabase'

        except Exception as e:
            supabase_api.log('could not read requests: %r' % e)
            entries = list(reversed(list(_memory)))
            return entries, None, 'memória (Supabase indisponível)'

    return list(reversed(list(_memory))), None, 'memória'
