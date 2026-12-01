import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest

from morss import articlestore, caching, morss, supabase_api


def parse_in(value):
    """ PostgREST in.("a","b") -> ['a', 'b'] (quoted items, \\-escapes) """
    assert value.startswith('in.(') and value.endswith(')')
    return [re.sub(r'\\(.)', r'\1', m) for m in re.findall(r'"((?:[^"\\]|\\.)*)"', value[4:-1])]


class FakeTable(dict):
    """ url -> row; .requests: (method, path, headers, body) of each request """
    requests = None


@pytest.fixture
def fake_table(monkeypatch):
    table = FakeTable()
    table.requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            table.requests.append(('POST', self.path, {k.lower(): v for k, v in self.headers.items()}, body))
            for row in body:
                table[row['url']] = row
            self.send_response(201)
            self.end_headers()

        def do_GET(self):
            table.requests.append(('GET', self.path, {k.lower(): v for k, v in self.headers.items()}, None))
            urls = parse_in(parse_qs(urlparse(self.path).query)['url'][0])
            out = [{'url': u, 'content': table[u]['content']} for u in urls if u in table]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(out).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(supabase_api, 'URL', 'http://127.0.0.1:%d' % server.server_port)
    monkeypatch.setattr(supabase_api, 'KEY', 'sb_secret_test')
    yield table
    server.shutdown()


@pytest.fixture(autouse=True)
def clean_store(monkeypatch):
    monkeypatch.setattr(caching, 'default_cache', caching.CappedDict())
    monkeypatch.setitem(articlestore._state, 'retry_at', 0)
    articlestore._writer.clear()


def wait_for(table, n):
    for _ in range(50):
        if len(table) >= n:
            return
        time.sleep(0.05)
    raise AssertionError('expected %d article(s) in Supabase, got %d' % (n, len(table)))


def new_machine():
    """ what a stop/start does to the store: memory is gone """
    caching.default_cache = caching.CappedDict()


def test_save_upserts_in_the_background(fake_table):
    articlestore.save('https://a.example/1', '<p>um</p>')
    wait_for(fake_table, 1)

    method, path, headers, body = fake_table.requests[0]
    assert method == 'POST'
    assert 'on_conflict=url' in path
    assert 'resolution=merge-duplicates' in headers['prefer']
    assert body[0]['content'] == '<p>um</p>' and body[0]['updated_at']
    assert articlestore.get('https://a.example/1') == '<p>um</p>'


def test_batch_keeps_last_row_per_url(fake_table):
    rows = []
    writer = articlestore.supabase_api.BackgroundWriter('t', key='url', send=rows.extend)
    for content in ('v1', 'v2'):
        writer.put({'url': 'https://a.example/1', 'content': content})
    for _ in range(50):
        if rows:
            break
        time.sleep(0.05)
    # either one batch with the last version, or two batches in order
    assert rows[-1]['content'] == 'v2'
    assert len([r for r in rows if r['content'] == 'v2']) == 1


# reserved PostgREST chars (, . : ( )) and quotes must survive the in.() filter
URLS = ['https://a.example/1', 'https://a.example/x?a=1,2&b=(3)', 'https://a.example/"q"\\z']


def test_prefetch_loads_articles_saved_by_another_machine(fake_table):
    for i, url in enumerate(URLS):
        articlestore.save(url, '<p>%d</p>' % i)
    wait_for(fake_table, len(URLS))

    new_machine()
    assert articlestore.get(URLS[0]) is None

    assert articlestore.prefetch(URLS + ['https://a.example/never-saved']) == len(URLS)
    for i, url in enumerate(URLS):
        assert articlestore.get(url) == '<p>%d</p>' % i

    # already in memory: no new request
    gets = [r for r in fake_table.requests if r[0] == 'GET']
    assert articlestore.prefetch(URLS) == 0
    assert [r for r in fake_table.requests if r[0] == 'GET'] == gets


def test_prefetch_splits_long_lists(fake_table, monkeypatch):
    monkeypatch.setattr(articlestore, 'PREFETCH_CHUNK', 2)
    articlestore.prefetch(['https://a.example/%d' % i for i in range(5)])
    assert len([r for r in fake_table.requests if r[0] == 'GET']) == 3


def test_prefetch_backs_off_when_supabase_is_down(monkeypatch):
    monkeypatch.setattr(supabase_api, 'URL', 'http://127.0.0.1:9')
    monkeypatch.setattr(supabase_api, 'KEY', 'key')

    with patch.object(supabase_api, 'get', side_effect=IOError) as get:
        assert articlestore.prefetch(['https://a.example/1']) == 0
        assert articlestore.prefetch(['https://a.example/2']) == 0

    get.assert_called_once()  # second feed didn't wait on it


def test_memory_only_without_config(monkeypatch):
    monkeypatch.setattr(supabase_api, 'URL', '')
    articlestore.save('https://a.example/1', '<p>um</p>')
    assert articlestore.get('https://a.example/1') == '<p>um</p>'
    assert articlestore.prefetch(['https://a.example/2']) == 0
    assert articlestore._writer.queue.empty()


def test_too_big_articles_stay_in_memory(fake_table, monkeypatch):
    monkeypatch.setattr(articlestore, 'MAX_CONTENT', 10)
    articlestore.save('https://a.example/1', 'x' * 11)
    assert articlestore.get('https://a.example/1') == 'x' * 11
    assert articlestore._writer.queue.empty()


def test_itemfill_uses_stored_article_without_fetching():
    articlestore.save('https://a.example/1', '<p>guardado</p>')
    item = MagicMock(link='https://a.example/1', content='resumo')

    with patch('morss.morss.crawler.adv_get', side_effect=AssertionError('fetched')):
        assert morss.ItemFill(item, morss.Options({})) is True
        assert item.content == '<p>guardado</p>'

        # also in fast (cache-only) mode
        item.content = 'resumo'
        assert morss.ItemFill(item, morss.Options({}), fast=True) is True
        assert item.content == '<p>guardado</p>'


@pytest.mark.parametrize('option', ['force', 'xpath', 'firstlink', 'resolve'])
def test_itemfill_skips_store_when_content_could_differ(option):
    articlestore.save('https://a.example/1', '<p>guardado</p>')
    item = MagicMock(link='https://a.example/1', content='resumo')

    with patch('morss.morss.crawler.adv_get', side_effect=IOError) as adv_get:
        morss.ItemFill(item, morss.Options({option: '//div' if option == 'xpath' else True}))

    adv_get.assert_called_once()


def page(html):
    return {'contenttype': 'text/html', 'data': html.encode('utf-8'), 'encoding': 'utf-8',
            'url': 'https://a.example/1'}


ARTICLE = '<html><body><article>%s</article></body></html>' % ('<p>%s</p>' % ('Texto do artigo. ' * 40) * 5)


def test_itemfill_saves_extracted_article():
    item = MagicMock(link='https://a.example/1', content='resumo')

    with patch('morss.morss.crawler.adv_get', return_value=page(ARTICLE)):
        morss.ItemFill(item, morss.Options({}), key='https://a.example/raw-1')

    assert 'Texto do artigo' in articlestore.get('https://a.example/raw-1')


def test_itemfill_does_not_save_xpath_extractions():
    item = MagicMock(link='https://a.example/1', content='resumo')

    with patch('morss.morss.crawler.adv_get', return_value=page(ARTICLE)):
        morss.ItemFill(item, morss.Options({'xpath': '//article'}))

    assert articlestore.get('https://a.example/1') is None


def test_store_key_is_the_absolute_feed_link():
    assert morss.store_key('/post/1', 'https://a.example/feed.xml') == 'https://a.example/post/1'
    assert morss.store_key('https://b.example/2', 'https://a.example/feed.xml') == 'https://b.example/2'
    assert morss.store_key('', 'https://a.example/feed.xml') is None


def test_feedgather_prefetches_kept_items_once(monkeypatch):
    monkeypatch.setattr(morss, 'LIM_ITEM', 2)
    asked = []
    monkeypatch.setattr(articlestore, 'prefetch', lambda urls: asked.append(list(urls)) or 0)
    keys = []
    monkeypatch.setattr(morss, 'ItemFill', lambda item, options, url='/', fast=False, deadline=None, key=None: keys.append(key))
    for step in ('ItemBefore', 'ItemAfter'):
        monkeypatch.setattr(morss, step, lambda item, options: item)

    def fix(item, options, url):
        # like feedburner origLink: the final link differs from the feed's
        item.link = 'https://final.example/' + item.link.rsplit('/', 1)[1]
        return item
    monkeypatch.setattr(morss, 'ItemFix', fix)

    rss = MagicMock()
    rss.items = [MagicMock(link='/p/%d' % i, desc=None, content=None) for i in range(3)]
    morss.FeedGather(rss, 'https://a.example/feed', morss.Options({}))

    # one request, for the items that will be kept, keyed by the feed's links
    assert asked == [['https://a.example/p/0', 'https://a.example/p/1']]
    assert keys == ['https://a.example/p/0', 'https://a.example/p/1']


def test_feedgather_skips_prefetch_with_force(monkeypatch):
    asked = []
    monkeypatch.setattr(articlestore, 'prefetch', lambda urls: asked.append(urls) or 0)
    monkeypatch.setattr(morss, 'ItemFill', lambda *a, **kw: True)
    for step in ('ItemBefore', 'ItemAfter'):
        monkeypatch.setattr(morss, step, lambda item, options: item)
    monkeypatch.setattr(morss, 'ItemFix', lambda item, options, url: item)
    rss = MagicMock()
    rss.items = [MagicMock(link='https://a.example/1', desc=None, content=None)]
    morss.FeedGather(rss, 'https://a.example/feed', morss.Options({'force': True}))
    assert asked == []
