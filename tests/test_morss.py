from unittest.mock import MagicMock, patch

import pytest

from morss.morss import (CUSTOM_EXTRACTORS, IMPERSONATE, cffi_get,
                         extract_investing_com)


class FakeResponse:
    def __init__(self, html, status_code=200):
        self.content = html.encode('utf-8')
        self.status_code = status_code


SAMPLE_AMP_HTML = """<!DOCTYPE html>
<html lang="pt"><head><title>Test</title></head><body>
<div class="WYSIWYG articlePage">
<p>Parágrafo principal do artigo de teste.</p>
<p>Segundo parágrafo com mais conteúdo relevante.</p>
<amp-img src="https://example.com/foto.jpg" width="800" height="450" layout="responsive" alt="Foto do artigo"></amp-img>
<amp-youtube data-videoid="dQw4w9WgXcQ" width="560" height="315" layout="responsive"></amp-youtube>
<div class="inlineBanner" id="inlineBannerForApp"><div>Baixe o App</div></div>
</div>
</body></html>"""


@patch('morss.morss.cffi_requests')
def test_extract_investing_com_returns_content(mock_cffi):
    mock_cffi.get.return_value = FakeResponse(SAMPLE_AMP_HTML)
    result = extract_investing_com('https://br.investing.com/news/test-article-123')
    assert result is not None
    assert 'Parágrafo principal' in result


@patch('morss.morss.cffi_requests')
def test_extract_investing_com_converts_amp_img(mock_cffi):
    mock_cffi.get.return_value = FakeResponse(SAMPLE_AMP_HTML)
    result = extract_investing_com('https://br.investing.com/news/test-article-123')
    assert '<img' in result
    assert 'amp-img' not in result


@patch('morss.morss.cffi_requests')
def test_extract_investing_com_converts_amp_youtube(mock_cffi):
    mock_cffi.get.return_value = FakeResponse(SAMPLE_AMP_HTML)
    result = extract_investing_com('https://br.investing.com/news/test-article-123')
    assert 'youtube.com/embed/dQw4w9WgXcQ' in result
    assert 'amp-youtube' not in result


@patch('morss.morss.cffi_requests')
def test_extract_investing_com_removes_banner(mock_cffi):
    mock_cffi.get.return_value = FakeResponse(SAMPLE_AMP_HTML)
    result = extract_investing_com('https://br.investing.com/news/test-article-123')
    assert 'inlineBanner' not in result


@patch('morss.morss.cffi_requests')
def test_extract_investing_com_tries_regular_url_first(mock_cffi):
    mock_cffi.get.return_value = FakeResponse(SAMPLE_AMP_HTML)
    extract_investing_com('https://br.investing.com/news/test-article-123')
    assert mock_cffi.get.call_count == 1
    assert mock_cffi.get.call_args[0][0] == 'https://br.investing.com/news/test-article-123'


@patch('morss.morss.cffi_requests')
def test_extract_investing_com_falls_back_to_amp_url(mock_cffi):
    mock_cffi.get.side_effect = [
        FakeResponse('<html><body>no article here</body></html>'),
        FakeResponse(SAMPLE_AMP_HTML),
    ]
    result = extract_investing_com('https://br.investing.com/news/test-article-123')
    assert 'Parágrafo principal' in result
    called_url = mock_cffi.get.call_args[0][0]
    assert 'm.br.investing.com' in called_url
    assert 'ampMode=1' in called_url


@patch('morss.morss.cffi_requests')
def test_cffi_get_tries_next_fingerprint_when_blocked(mock_cffi):
    mock_cffi.get.side_effect = [FakeResponse('', 403), FakeResponse(SAMPLE_AMP_HTML)]
    resp = cffi_get('https://br.investing.com/news/test-article-123')
    assert resp is not None and resp.status_code == 200
    used = [call.kwargs['impersonate'] for call in mock_cffi.get.call_args_list]
    assert used == IMPERSONATE[:2]


@patch('morss.morss.cffi_requests')
def test_cffi_get_returns_none_when_all_blocked(mock_cffi):
    mock_cffi.get.return_value = FakeResponse('', 403)
    assert cffi_get('https://br.investing.com/news/test-article-123') is None
    assert extract_investing_com('https://br.investing.com/news/test-article-123') is None


def test_custom_extractor_registered():
    assert 'investing.com' in CUSTOM_EXTRACTORS


@patch('morss.morss.cffi_requests')
def test_cffi_get_does_not_retry_non_block_status(mock_cffi):
    mock_cffi.get.return_value = FakeResponse('', 404)
    assert cffi_get('https://br.investing.com/news/x') is None
    assert mock_cffi.get.call_count == 1


@patch('morss.morss.cffi_requests')
def test_cffi_get_respects_deadline(mock_cffi):
    import time
    assert cffi_get('https://br.investing.com/news/x', deadline=time.time() - 1) is None
    mock_cffi.get.assert_not_called()


@patch('morss.morss.cffi_requests')
def test_cffi_get_timeout_bounded_by_deadline(mock_cffi):
    import time
    mock_cffi.get.return_value = FakeResponse(SAMPLE_AMP_HTML)
    cffi_get('https://br.investing.com/news/x', deadline=time.time() + 3)
    assert 0 < mock_cffi.get.call_args.kwargs['timeout'] <= 3


@patch('morss.morss.cffi_requests')
def test_itemfill_remembers_failed_extraction(mock_cffi, monkeypatch):
    from morss import caching, morss
    monkeypatch.setattr(caching, 'default_cache', caching.CappedDict())
    mock_cffi.get.return_value = FakeResponse('', 403)

    item = MagicMock(link='https://br.investing.com/news/fail-1')
    options = morss.Options({})
    with patch('morss.morss.crawler.adv_get', side_effect=IOError):
        morss.ItemFill(item, options)
        calls = mock_cffi.get.call_count
        assert calls > 0
        morss.ItemFill(item, options)
    assert mock_cffi.get.call_count == calls  # second refresh skips the extractor


def test_sanitize_html_strips_active_content():
    from morss.morss import sanitize_html
    out = sanitize_html(
        '<div class="WYSIWYG"><p onclick="x()">texto</p>'
        '<img src="https://e.com/a.jpg" onerror="alert(1)" style="max-width:100%">'
        '<script>alert(2)</script><a href=" java\tscript:alert(3)">link</a>'
        '<iframe src="javascript:alert(5)"></iframe><iframe srcdoc="<script>alert(6)</script>"></iframe>'
        '<iframe src="https://www.youtube.com/embed/abc" allowfullscreen=""></iframe>'
        '<svg><script>alert(4)</script></svg><!-- c --></div>')
    assert 'texto' in out and 'link' in out
    assert 'https://e.com/a.jpg' in out and 'max-width:100%' in out
    assert 'https://www.youtube.com/embed/abc' in out
    for bad in ('onclick', 'onerror', '<script', 'javascript', 'srcdoc', 'alert(6)', '<svg', '<!--'):
        assert bad not in out


@patch('morss.morss.cffi_requests')
def test_itemfill_sanitizes_extracted_and_cached_content(mock_cffi, monkeypatch):
    from morss import caching, morss
    monkeypatch.setattr(caching, 'default_cache', caching.CappedDict())
    options = morss.Options({})

    mock_cffi.get.return_value = FakeResponse(
        '<div class="WYSIWYG"><p>ok</p><img src=x onerror="alert(1)"></div>')
    item = MagicMock(link='https://br.investing.com/news/xss-1')
    assert morss.ItemFill(item, options) is True
    assert 'onerror' not in item.content and 'ok' in item.content
    assert 'onerror' not in morss.custom_cache_get(item.link)

    # entry poisoned before sanitization existed
    morss.custom_cache_set('https://br.investing.com/news/xss-2', '<p onclick="x()">old</p>')
    item = MagicMock(link='https://br.investing.com/news/xss-2')
    assert morss.ItemFill(item, options, fast=True) is True
    assert 'onclick' not in item.content and 'old' in item.content


@pytest.mark.parametrize('host, expected', [
    ('investing.com', True),
    ('br.investing.com', True),
    ('m.br.investing.com', True),
    ('BR.Investing.COM', True),
    ('br.investing.com.', True),
    ('notinvesting.com', False),
    ('investing.com.evil.tld', False),
    ('evil.tld', False),
    (None, False),
])
def test_domain_matches(host, expected):
    from morss.morss import domain_matches
    assert domain_matches(host, 'investing.com') is expected


@patch('morss.morss.cffi_requests')
def test_itemfill_skips_extractor_for_lookalike_domain(mock_cffi, monkeypatch):
    from morss import caching, morss
    monkeypatch.setattr(caching, 'default_cache', caching.CappedDict())
    item = MagicMock(link='https://investing.com.evil.tld:8443/news/x')
    with patch('morss.morss.crawler.adv_get', side_effect=IOError):
        morss.ItemFill(item, morss.Options({}))
    mock_cffi.get.assert_not_called()


@pytest.mark.parametrize('value, expected', [
    ('chrome,safari', ['chrome', 'safari']),
    (' chrome , safari ,', ['chrome', 'safari']),
    ('firefox', ['firefox']),
    ('', ['chrome', 'safari']),
    (',, ', ['chrome', 'safari']),
    (None, ['chrome', 'safari']),
])
def test_parse_impersonate(value, expected):
    from morss.morss import parse_impersonate
    assert parse_impersonate(value) == expected


@pytest.mark.parametrize('content', [
    '<div class="WYSIWYG"><script>x()</script></div>',
    '<div><svg><text>icon</text></svg>  </div>',
    '<div><p> </p><!-- nothing --></div>',
])
def test_sanitize_html_returns_none_when_nothing_left(content):
    from morss.morss import sanitize_html
    assert sanitize_html(content) is None


def test_sanitize_html_keeps_image_only_content():
    from morss.morss import sanitize_html
    assert '<img' in sanitize_html('<div><img src="https://e.com/a.jpg"></div>')


@pytest.mark.parametrize('content', [
    '<video src="https://e.com/v.mp4"></video>',
    '<audio src="https://e.com/a.mp3"></audio>',
    '<picture><img src="https://e.com/a.jpg"></picture>',
])
def test_sanitize_html_keeps_media_only_content(content):
    from morss.morss import sanitize_html
    assert sanitize_html(content) is not None


def test_sanitize_html_keeps_media_attributes():
    from morss.morss import sanitize_html
    out = sanitize_html(
        '<video controls poster="https://e.com/p.jpg" preload="none">'
        '<source src="https://e.com/v.mp4" type="video/mp4"></video>'
        '<audio controls src="https://e.com/a.mp3"></audio>'
        '<picture><source srcset="https://e.com/a.webp 1x, https://e.com/b.webp 2x" type="image/webp">'
        '<img src="https://e.com/a.jpg"></picture>')
    for expected in ('controls', 'poster="https://e.com/p.jpg"', 'type="video/mp4"',
                     'src="https://e.com/a.mp3"', 'srcset="https://e.com/a.webp 1x'):
        assert expected in out


def test_sanitize_html_checks_media_urls():
    from morss.morss import sanitize_html
    out = sanitize_html(
        '<p>t</p><video poster="javascript:alert(1)" src="https://e.com/v.mp4"></video>'
        '<picture><source srcset="https://e.com/a.webp 1x, javascript:alert(1) 2x"></picture>')
    assert 'javascript' not in out
    assert 'src="https://e.com/v.mp4"' in out


@patch('morss.morss.cffi_requests')
def test_itemfill_falls_back_when_extraction_is_empty(mock_cffi, monkeypatch):
    from morss import caching, morss
    monkeypatch.setattr(caching, 'default_cache', caching.CappedDict())
    mock_cffi.get.return_value = FakeResponse('<div class="WYSIWYG"><script>x()</script></div>')
    item = MagicMock(link='https://br.investing.com/news/empty-1', content='original')

    with patch('morss.morss.crawler.adv_get', side_effect=IOError) as adv_get:
        morss.ItemFill(item, morss.Options({}))

    adv_get.assert_called_once()  # fell through to the default fetch
    assert item.content == 'original'
    assert morss.custom_cache_get(item.link) is None
    assert morss.custom_failed_recently(item.link)


def test_itemfill_falls_back_when_cached_extraction_is_empty(monkeypatch):
    from morss import caching, morss
    monkeypatch.setattr(caching, 'default_cache', caching.CappedDict())
    morss.custom_cache_set('https://br.investing.com/news/empty-2', '<div></div>')
    item = MagicMock(link='https://br.investing.com/news/empty-2', content='original')

    with patch('morss.morss.crawler.adv_get', side_effect=IOError) as adv_get:
        morss.ItemFill(item, morss.Options({}), fast=True)

    adv_get.assert_called_once()
    assert item.content == 'original'


def test_sanitize_html_is_idempotent_and_unwrapped():
    from morss.morss import sanitize_html
    once = sanitize_html('texto <b>negrito</b> &amp; <p>par</p>')
    assert once == 'texto <b>negrito</b> &amp; <p>par</p>'
    assert sanitize_html(once) == once


def test_sanitize_html_keeps_data_images():
    from morss.morss import sanitize_html
    out = sanitize_html(
        '<p>t</p><img src="data:image/png;base64,AAAA">'
        '<a href="data:text/html,<script>x()</script>">l</a>'
        '<video src="data:video/mp4;base64,AAAA"></video>')
    assert 'src="data:image/png;base64,AAAA"' in out
    assert 'href' not in out
    assert 'data:video' not in out


def test_sanitize_html_keeps_cross_origin_iframes():
    from morss.morss import sanitize_html
    out = sanitize_html('<p>x</p><iframe src="https://player.vimeo.com/video/1"></iframe>')
    assert 'player.vimeo.com' in out


@pytest.mark.parametrize('url, unsafe', [
    ('javascript:alert(1)', True),
    (' JaVa	ScRiPt:alert(1)', True),
    ('data:text/html,<script>', True),
    ('vbscript:x', True),
    ('https://br.investing.com/news/x', False),
    ('/relative/path', False),
    ('', False),
])
def test_is_unsafe_url(url, unsafe):
    from morss.morss import is_unsafe_url
    assert is_unsafe_url(url) is unsafe


def test_itemafter_sanitizes_every_item():
    from morss import morss
    item = MagicMock(desc='<img src=x onerror="alert(1)"><b>resumo</b>',
                     content='<p onclick="x()">corpo</p><script>alert(2)</script>',
                     link='javascript:alert(3)')
    morss.ItemAfter(item, morss.Options({}))
    assert 'onerror' not in item.desc and '<b>resumo</b>' in item.desc
    assert 'onclick' not in item.content and '<script' not in item.content and 'corpo' in item.content
    assert item.link == ''


def test_itemafter_keeps_safe_items():
    from morss import morss
    item = MagicMock(desc='Texto simples', content='<p>corpo</p>', link='https://e.com/a')
    morss.ItemAfter(item, morss.Options({}))
    assert item.desc == 'Texto simples'
    assert item.content == '<p>corpo</p>'
    assert item.link == 'https://e.com/a'


def test_itemfill_extraction_bounded_by_feed_deadline(monkeypatch):
    import time

    from morss import caching, morss
    monkeypatch.setattr(caching, 'default_cache', caching.CappedDict())
    seen = {}

    def extractor(url, deadline=None):
        seen['deadline'] = deadline
        return None

    monkeypatch.setitem(morss.CUSTOM_EXTRACTORS, 'investing.com', extractor)
    item = MagicMock(link='https://br.investing.com/news/deadline-1', content='original')
    deadline = time.time() + 1

    with patch('morss.morss.crawler.adv_get', side_effect=IOError):
        morss.ItemFill(item, morss.Options({}), deadline=deadline)

    assert seen['deadline'] == deadline  # not EXTRACTOR_TIMEOUT from now


def test_itemfill_skips_fetches_after_feed_deadline(monkeypatch):
    import time

    from morss import caching, morss
    monkeypatch.setattr(caching, 'default_cache', caching.CappedDict())
    calls = []
    monkeypatch.setitem(morss.CUSTOM_EXTRACTORS, 'investing.com',
                        lambda url, deadline=None: calls.append(url))
    item = MagicMock(link='https://br.investing.com/news/deadline-2', content='original')

    with patch('morss.morss.crawler.adv_get') as adv_get:
        assert morss.ItemFill(item, morss.Options({}), deadline=time.time() - 1) is True

    adv_get.assert_not_called()  # no readability fetch once time is up
    assert item.content == 'original'
    # cut short by the feed's limit: the article isn't marked as failing
    assert not morss.custom_failed_recently(item.link)


def test_itemfill_readability_timeout_bounded_by_deadline(monkeypatch):
    import time

    from morss import morss
    item = MagicMock(link='https://example.com/a', content='original')

    with patch('morss.morss.crawler.adv_get', side_effect=IOError) as adv_get:
        morss.ItemFill(item, morss.Options({}), deadline=time.time() + 1)

    assert 0 < adv_get.call_args.kwargs['timeout'] <= 1


def test_feedgather_passes_lim_time_deadline(monkeypatch):
    import time

    from morss import morss
    monkeypatch.setattr(morss, 'LIM_TIME', 5)
    seen = []
    monkeypatch.setattr(morss, 'ItemFill',
                        lambda item, options, url='/', fast=False, deadline=None, key=None: seen.append(deadline))
    for step in ('ItemBefore', 'ItemAfter'):
        monkeypatch.setattr(morss, step, lambda item, options: item)
    monkeypatch.setattr(morss, 'ItemFix', lambda item, options, url: item)
    rss = MagicMock()
    rss.items = [MagicMock(link='https://example.com/1', desc=None, content=None)]
    before = time.time()
    morss.FeedGather(rss, 'https://example.com/feed', morss.Options({}))
    assert seen and before + 5 <= seen[0] <= time.time() + 5


@pytest.mark.parametrize('opts', [{'format': 'json'}, {'format': 'csv'}, {'txt': True}, {'callback': 'cb'}])
def test_itemafter_leaves_non_html_outputs_alone(opts):
    from morss import morss
    item = MagicMock(link='https://e.com/a', desc='a < b & c', content='<b>x</b> & y')
    morss.ItemAfter(item, morss.Options(opts))
    assert item.desc == 'a < b & c'
    assert item.content == '<b>x</b> & y'


@pytest.mark.parametrize('opts', [{}, {'format': 'html'}])
def test_itemafter_sanitizes_html_outputs(opts):
    from morss import morss
    item = MagicMock(link='https://e.com/a', desc='<img src=x onerror=alert(1)>t', content=None)
    morss.ItemAfter(item, morss.Options(opts))
    assert 'onerror' not in item.desc


@patch('morss.morss.cffi_requests')
def test_itemfill_force_keeps_cached_extraction_on_failure(mock_cffi, monkeypatch):
    from morss import caching, morss
    monkeypatch.setattr(caching, 'default_cache', caching.CappedDict())
    mock_cffi.get.return_value = FakeResponse('', 403)
    morss.custom_cache_set('https://br.investing.com/news/force-1', '<p>artigo salvo</p>')
    item = MagicMock(link='https://br.investing.com/news/force-1', content='original')

    with patch('morss.morss.crawler.adv_get') as adv_get:
        assert morss.ItemFill(item, morss.Options({'force': True})) is True

    assert mock_cffi.get.called  # did try to re-extract
    adv_get.assert_not_called()
    assert item.content == '<p>artigo salvo</p>'
