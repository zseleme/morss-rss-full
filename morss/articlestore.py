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

""" Full text of the articles already extracted, keyed by item link.

Kept in the regular cache (memory by default) and, when SUPABASE_URL and
SUPABASE_KEY are set, also in a Supabase table: the in-memory cache is lost
every time the machine stops when idle, and re-extracting every article on
the next request is slow (items beyond MAX_TIME/LIM_TIME end up cache-only or
dropped). Before a feed is processed, `prefetch` loads in one request the
articles of its items that were stored by an earlier machine; reads after
that are memory-only. Writes happen in the background. """

import os
import time
from datetime import datetime, timezone

from . import caching, supabase_api

TABLE = os.getenv('SUPABASE_ARTICLE_TABLE', 'morss_articles')
MEMORY_PREFIX = 'article:'

MAX_URL = 2000  # longer keys don't fit a btree index entry comfortably
MAX_CONTENT = int(os.getenv('ARTICLE_MAX_SIZE', 200 * 1024))  # chars; bigger ones stay memory-only
PREFETCH_CHUNK = 20  # links per request (keeps the query string short)
PREFETCH_TIMEOUT = min(supabase_api.TIMEOUT, 3)  # counts against the feed's LIM_TIME
RETRY_AFTER = 60  # after a failed prefetch, don't make every feed wait on a down Supabase

_state = {'retry_at': 0}


def get(url):
    """ Stored article for `url` (memory only, see prefetch), or None """
    try:
        data = caching.default_cache[MEMORY_PREFIX + url]
    except KeyError:
        return None

    if isinstance(data, bytes):
        data = data.decode('utf-8')

    return data or None


def _remember(url, content):
    try:
        caching.default_cache[MEMORY_PREFIX + url] = content.encode('utf-8')
    except Exception as e:
        supabase_api.log('article cache error: %r' % e)


def _storable(url):
    return bool(url) and len(url) <= MAX_URL


def save(url, content):
    if not url or not content:
        return

    _remember(url, content)

    if supabase_api.enabled() and _storable(url) and len(content) <= MAX_CONTENT:
        _writer.put({
            'url': url,
            'content': content,
            # set explicitly: an upsert doesn't apply column defaults on update
            'updated_at': datetime.now(timezone.utc).isoformat(),
        })


def prefetch(urls):
    """ Loads into memory the stored articles of `urls` not already there.
    Returns how many were found. """
    if not supabase_api.enabled() or time.time() < _state['retry_at']:
        return 0

    missing = []
    for url in urls:
        if _storable(url) and url not in missing and get(url) is None:
            missing.append(url)

    found = 0

    for i in range(0, len(missing), PREFETCH_CHUNK):
        chunk = missing[i:i + PREFETCH_CHUNK]

        try:
            rows, _ = supabase_api.get(TABLE, '?select=url,content&url=' + supabase_api.in_filter(chunk),
                                       timeout=PREFETCH_TIMEOUT)
        except Exception as e:
            supabase_api.log('could not read articles: %r' % e)
            _state['retry_at'] = time.time() + RETRY_AFTER
            break

        for row in rows:
            if row.get('url') and row.get('content'):
                _remember(row['url'], row['content'])
                found += 1

    return found


_writer = supabase_api.BackgroundWriter(TABLE, key='url')
