# This file is part of morss
#
# Copyright (C) 2013-2020 pictuga <contact@pictuga.com>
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

import base64
import hmac
import mimetypes
import os.path
import re
import sys
import time
import traceback
import wsgiref.handlers
import wsgiref.simple_server
import wsgiref.util
from html import escape as html_escape

import lxml.etree

try:
    # python 2
    from urllib import unquote, urlencode
except ImportError:
    # python 3
    from urllib.parse import unquote, urlencode

from . import caching, crawler, readabilite, requestlog
from .morss import (DELAY, TIMEOUT, FeedFetch, FeedFormat, FeedGather,
                    MorssException, Options, log, sanitize_html)
from .util import data_path

PORT = int(os.getenv('PORT', 8000))

_start_time = time.time()


def parse_options(options):
    """ Turns ['md=True'] into {'md':True} """
    out = {}

    for option in options:
        split = option.split('=', 1)

        if len(split) > 1:
            out[split[0]] = unquote(split[1]).replace('|', '/') # | -> / for backward compatibility (and Apache)

        else:
            out[split[0]] = True

    return out


def request_uri(environ):
    if 'REQUEST_URI' in environ:
        # when running on Apache/uwsgi
        url = environ['REQUEST_URI']

    elif 'RAW_URI' in environ:
        # gunicorn
        url = environ['RAW_URI']

    else:
        # when using other servers
        url = environ['PATH_INFO']

        if environ['QUERY_STRING']:
            url += '?' + environ['QUERY_STRING']

    return url


def cgi_parse_environ(environ):
    # get options

    url = request_uri(environ)[1:]
    url = re.sub(r'^(cgi/)?(morss.py|main.py)/', '', url)

    if url.startswith(':'):
        parts = url.split('/', 1)
        raw_options = parts[0].split(':')[1:]
        url = parts[1] if len(parts) > 1 else ''

    else:
        raw_options = []

    # init
    options = Options(parse_options(raw_options))

    url = expand_shortcut(url, options)

    return (url, options)


INSTAGRAM_SHORTCUT = re.compile(r'^instagram/([^/?#]*)/?$')
INSTAGRAM_USERNAME = re.compile(r'^[A-Za-z0-9._]{1,30}$')


def expand_shortcut(url, options):
    """ instagram/<user> -> RSS-Bridge feed of that public profile (morss
    can't read Instagram itself). Other urls are returned as is. """
    match = INSTAGRAM_SHORTCUT.match(url)

    if not match:
        return url

    username = match.group(1)

    if not INSTAGRAM_USERNAME.match(username):
        raise MorssException('Invalid Instagram username')

    # post pages are behind Instagram's login wall: fetching them only slows
    # the feed down, RSS-Bridge already provides the full caption and images
    options['proxy'] = True

    bridge = os.getenv('RSSBRIDGE_URL', 'https://rss-bridge.org/bridge01/')
    query = urlencode([('action', 'display'), ('bridge', 'Instagram'), ('context', 'Username'),
                       ('u', username), ('format', 'Atom')])

    return bridge + ('&' if '?' in bridge else '?') + query


def cgi_app(environ, start_response):
    url, options = cgi_parse_environ(environ)

    headers = {}

    # headers
    headers['status'] = '200 OK'
    headers['cache-control'] = 'max-age=%s' % DELAY
    headers['x-content-type-options'] = 'nosniff' # safari work around

    if options.cors:
        headers['access-control-allow-origin'] = '*'

    if options.format == 'html':
        headers['content-type'] = 'text/html'
    elif options.txt or options.silent:
        headers['content-type'] = 'text/plain'
    elif options.format == 'json':
        headers['content-type'] = 'application/json'
    elif options.callback:
        headers['content-type'] = 'application/javascript'
    elif options.format == 'csv':
        headers['content-type'] = 'text/csv'
        headers['content-disposition'] = 'attachment; filename="feed.csv"'
    else:
        headers['content-type'] = 'text/xml'

    headers['content-type'] += '; charset=utf-8'

    # get the work done
    url, rss = FeedFetch(url, options)

    start_response(headers['status'], list(headers.items()))

    rss = FeedGather(rss, url, options)
    # for the request log (cgi_request_logger)
    environ['morss.items'] = len(rss.items)
    out = FeedFormat(rss, options)

    if options.silent:
        return ['']

    else:
        return [out]


ERROR_PAGE = """<!DOCTYPE html>
<html lang="pt">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>morss – erro</title>
  <link rel="shortcut icon" type="image/x-icon" href="/favicon.ico"/>
  <style>
    *{{box-sizing:border-box;margin:0;padding:0}}
    body{{background:#0d1117;color:#c9d1d9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;padding:2rem}}
    .card{{background:#161b22;border:1px solid #30363d;border-radius:12px;padding:2.5rem;max-width:600px;width:100%;text-align:center}}
    .icon{{font-size:3rem;margin-bottom:1rem}}
    h1{{font-size:1.5rem;font-weight:600;margin-bottom:.5rem;color:#f0f6fc}}
    .url{{font-size:.85rem;color:#8b949e;margin-bottom:1.5rem;word-break:break-all}}
    .error{{background:#0d1117;border:1px solid #30363d;border-radius:8px;padding:1rem;font-family:monospace;font-size:.8rem;color:#f85149;text-align:left;word-break:break-all;margin-bottom:1.5rem}}
    a{{color:#58a6ff;text-decoration:none}}
    a:hover{{text-decoration:underline}}
  </style>
</head>
<body>
  <div class="card">
    <div class="icon">⚠️</div>
    <h1>Não foi possível processar o feed</h1>
    <div class="url">{url}</div>
    <div class="error">{error}</div>
    <a href="/">← voltar</a>
  </div>
</body>
</html>"""


def middleware(func):
    " Decorator to turn a function into a wsgi middleware "
    # This is called when parsing the "@middleware" code

    def app_builder(app):
        # This is called when doing app = cgi_wrapper(app)

        def app_wrap(environ, start_response):
            # This is called when a http request is being processed

            return func(environ, start_response, app)

        return app_wrap

    return app_builder


@middleware
def cgi_file_handler(environ, start_response, app):
    " Simple HTTP server to serve static files (.html, .css, etc.) "

    url = request_uri(environ)[1:]

    if url == '':
        url = 'index.html'

    if re.match(r'^/?([a-zA-Z0-9_-][a-zA-Z0-9\._-]+/?)*$', url):
        # if it is a legitimate url (no funny relative paths)
        try:
            path = data_path('www', url)
            f = open(path, 'rb')

        except IOError:
            # problem with file (cannot open or not found)
            pass

        else:
            # file successfully open
            headers = {}
            headers['status'] = '200 OK'
            headers['content-type'] = mimetypes.guess_type(path)[0] or 'application/octet-stream'
            start_response(headers['status'], list(headers.items()))
            return wsgiref.util.FileWrapper(f)

    # regex didn't validate or no file found
    return app(environ, start_response)


def cgi_get(environ, start_response):
    url, options = cgi_parse_environ(environ)

    # get page
    if options['get'] in ('page', 'article'):
        req = crawler.adv_get(url=url, timeout=TIMEOUT)

        if req['contenttype'] in crawler.MIMETYPE['html']:
            if options['get'] == 'page':
                html = readabilite.parse(req['data'], encoding=req['encoding'])
                html.make_links_absolute(req['url'])

                kill_tags = ['script', 'iframe', 'noscript']

                for tag in kill_tags:
                    for elem in html.xpath('//'+tag):
                        elem.getparent().remove(elem)

                output = lxml.etree.tostring(html.getroottree(), encoding='utf-8', method='html')

            else: # i.e. options['get'] == 'article'
                output = readabilite.get_article(req['data'], url=req['url'], encoding_in=req['encoding'], encoding_out='unicode', debug=options.debug)
                output = (sanitize_html(output) or '') if output else ''
                output = output.encode('utf-8')

        elif req['contenttype'] in crawler.MIMETYPE['xml'] + crawler.MIMETYPE['rss'] + crawler.MIMETYPE['json']:
            output = req['data']

        else:
            raise MorssException('unsupported mimetype')

    else:
        raise MorssException('no :get option passed')

    # return html page
    headers = {
        'status': '200 OK',
        'content-type': req['contenttype'],
        'X-Frame-Options': 'SAMEORIGIN', # SAMEORIGIN to avoid potential abuse
        # remote content (a page, or xml that can embed xhtml scripts) shown
        # on the morss origin, where /status credentials live: sandbox makes
        # it a script-less, unique-origin document, whatever slipped through
        'Content-Security-Policy': "sandbox; script-src 'none'; object-src 'none'",
        'X-Content-Type-Options': 'nosniff',
        }
    start_response(headers['status'], list(headers.items()))
    return [output]


STATUS_TZ = os.getenv('STATUS_TZ', 'America/Sao_Paulo')


def format_ts(ts):
    """ dd/mm hh:mm:ss in STATUS_TZ (falls back to the machine's local time) """
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(ts, ZoneInfo(STATUS_TZ)).strftime('%d/%m %H:%M:%S')
    except Exception:
        return time.strftime('%d/%m %H:%M:%S', time.localtime(ts))


SUBSCRIBERS = re.compile(r'(\d+) (?:subscribers?|readers?)', re.I)


def reader_label(user_agent):
    """ Short name of the client from its User-Agent: 'Feedly (3)' for
    'Feedly/1.0 (+https://feedly.com/poller.html; 3 subscribers; )' """
    ua = (user_agent or '').strip()
    if not ua:
        return ''

    if ua.startswith('Mozilla/'):
        name = 'navegador'
    else:
        name = re.split(r'[/\s;(]', ua, maxsplit=1)[0][:20] or ua[:20]

    match = SUBSCRIBERS.search(ua)
    if match:
        name += ' (%s)' % match.group(1)

    return name


def format_duration(ms):
    if ms is None:
        return ''
    ms = int(ms)
    return '%d ms' % ms if ms < 1000 else '%.1f s' % (ms / 1000.0)


def cgi_status(environ, start_response):
    from . import caching as _caching

    uptime_s = int(time.time() - _start_time)
    h, m, s = uptime_s // 3600, (uptime_s % 3600) // 60, uptime_s % 60
    uptime_str = '%dh %02dm %02ds' % (h, m, s)

    cache = _caching.default_cache
    cache_type = type(cache).__name__
    try:
        cache_items = len(cache)
        cache_max = _caching.CACHE_SIZE
        cache_info = '%d / %d items' % (cache_items, cache_max)
    except Exception:
        cache_info = 'n/a'

    entries, total, source = requestlog.recent()
    shown = len(entries) if total is None else total

    rows = ''
    for entry in entries:
        status_color = '#2ecc71' if entry['ok'] else '#e74c3c'
        status_label = 'ok' if entry['ok'] else 'erro'
        ts = format_ts(entry['ts'])
        # url, ip, user agent and error come straight from the request (or
        # from a remote server): escape them, the page is viewed by the
        # (authenticated) admin
        full_url = str(entry['url'])
        url = html_escape(full_url[:70] + ('...' if len(full_url) > 70 else ''))
        reader = reader_label(entry.get('user_agent'))
        rows += (
            '<tr>'
            '<td style="white-space:nowrap">%s</td>'
            '<td style="color:#aaa;white-space:nowrap" title="%s">%s</td>'
            '<td style="max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="%s">%s</td>'
            '<td style="color:#aaa;white-space:nowrap" title="%s">%s</td>'
            '<td style="color:#aaa;text-align:right;white-space:nowrap">%s</td>'
            '<td style="color:#aaa;text-align:right">%s</td>'
            '<td><span style="color:%s" title="%s">%s</span></td>'
            '</tr>'
        ) % (ts,
             html_escape(str(entry.get('user_agent') or '')), html_escape(str(entry['ip'])),
             html_escape(full_url), url,
             html_escape(str(entry.get('user_agent') or '')), html_escape(reader),
             format_duration(entry.get('duration_ms')),
             '' if entry.get('items') is None else int(entry['items']),
             status_color, html_escape(str(entry.get('error') or '')), status_label)

    if not rows:
        rows = '<tr><td colspan="7" style="color:#888">Nenhum feed processado ainda.</td></tr>'

    html = '''<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>morss – status</title>
  <style>
    body { font-family: monospace; max-width: 1000px; margin: 40px auto; padding: 0 20px; background: #111; color: #eee; }
    h1 { color: #aaa; font-size: 1.2em; margin-bottom: 30px; }
    .cards { display: flex; gap: 16px; flex-wrap: wrap; margin-bottom: 30px; }
    .card { background: #1e1e1e; border: 1px solid #333; border-radius: 6px; padding: 16px 24px; min-width: 160px; }
    .card .label { font-size: .75em; color: #888; text-transform: uppercase; margin-bottom: 4px; }
    .card .value { font-size: 1.4em; color: #fff; }
    table { width: 100%%; border-collapse: collapse; font-size: .85em; }
    th { text-align: left; color: #888; border-bottom: 1px solid #333; padding: 6px 8px; }
    td { padding: 6px 8px; border-bottom: 1px solid #222; }
    tr:last-child td { border-bottom: none; }
    a { color: #888; text-decoration: none; }
  </style>
</head>
<body>
  <h1>morss / status</h1>
  <div class="cards">
    <div class="card"><div class="label">Uptime</div><div class="value">%s</div></div>
    <div class="card"><div class="label">Cache</div><div class="value" style="font-size:1em">%s</div></div>
    <div class="card"><div class="label">Tipo de cache</div><div class="value" style="font-size:.9em">%s</div></div>
    <div class="card"><div class="label">Requests</div><div class="value">%d</div><div class="label" style="margin:4px 0 0">%s</div></div>
  </div>
  <table>
    <thead><tr><th>Hora</th><th>IP</th><th>Feed</th><th>Leitor</th><th style="text-align:right">Tempo</th><th style="text-align:right">Itens</th><th>Status</th></tr></thead>
    <tbody>%s</tbody>
  </table>
  <p style="margin-top:24px"><a href="/">← voltar</a></p>
</body>
</html>''' % (uptime_str, cache_info, cache_type, shown, html_escape(source), rows)

    start_response('200 OK', [('content-type', 'text/html; charset=utf-8')])
    return [html.encode('utf-8')]


dispatch_table = {
    'get': cgi_get,
    }


def status_authorized(environ):
    """ HTTP Basic auth check for /status. Credentials come from the
    STATUS_USER (default: admin) and STATUS_PASSWORD env vars. """
    password = os.getenv('STATUS_PASSWORD')
    user = os.getenv('STATUS_USER', 'admin')

    scheme, _, value = environ.get('HTTP_AUTHORIZATION', '').partition(' ')
    if scheme.lower() != 'basic':
        return False

    try:
        given_user, _, given_password = base64.b64decode(value.strip()).decode('utf-8').partition(':')
    except Exception:
        return False

    user_ok = hmac.compare_digest(given_user.encode('utf-8'), user.encode('utf-8'))
    password_ok = hmac.compare_digest(given_password.encode('utf-8'), password.encode('utf-8'))
    return user_ok and password_ok


def cgi_protected_status(environ, start_response):
    if not os.getenv('STATUS_PASSWORD'):
        # no password configured: keep the page disabled rather than public
        start_response('404 Not Found', [('content-type', 'text/plain; charset=utf-8')])
        return [b'Not Found']

    if not status_authorized(environ):
        start_response('401 Unauthorized', [
            ('content-type', 'text/plain; charset=utf-8'),
            ('www-authenticate', 'Basic realm="morss status", charset="UTF-8"'),
        ])
        return [b'Unauthorized']

    return cgi_status(environ, start_response)


@middleware
def cgi_dispatcher(environ, start_response, app):
    if request_uri(environ).split('?', 1)[0].rstrip('/') == '/status':
        return cgi_protected_status(environ, start_response)

    url, options = cgi_parse_environ(environ)

    for key in dispatch_table.keys():
        if key in options:
            return dispatch_table[key](environ, start_response)

    return app(environ, start_response)


def client_ip(environ):
    """ Client IP for the /status log. Proxy headers can be forged by any
    client, so only trust the one set by the proxy actually in front of the
    app: CLIENT_IP_HEADER (e.g. CF-Connecting-IP, X-Forwarded-For), defaulting
    to Fly-Client-IP on Fly.io (FLY_APP_NAME is set there) and to the socket
    address otherwise. """
    header = os.getenv('CLIENT_IP_HEADER') or ('Fly-Client-IP' if os.getenv('FLY_APP_NAME') else '')

    if header:
        value = environ.get('HTTP_' + header.strip().upper().replace('-', '_'), '')

        if header.strip().lower() == 'x-forwarded-for':
            # the rightmost entry is the one appended by our own proxy; the
            # ones before it come from the client
            value = value.split(',')[-1]

        value = value.strip()
        if value:
            return value

    return environ.get('REMOTE_ADDR', '?')


@middleware
def cgi_request_logger(environ, start_response, app):
    url, options = cgi_parse_environ(environ)
    if not url or request_uri(environ) in ('/', '/status', '/logo.svg', '/index.html'):
        return app(environ, start_response)

    ip = client_ip(environ)
    start = time.time()

    error = None
    try:
        result = app(environ, start_response)
    except Exception as e:
        error = repr(e)
        raise
    finally:
        requestlog.add(url, error is None, ip,
                       duration_ms=int((time.time() - start) * 1000),
                       items=environ.get('morss.items'),
                       user_agent=environ.get('HTTP_USER_AGENT'),
                       error=error)

    return result


@middleware
def cgi_error_handler(environ, start_response, app):
    try:
        return app(environ, start_response)

    except (KeyboardInterrupt, SystemExit):
        raise

    except Exception as e:
        url = request_uri(environ)
        error_msg = repr(e)
        headers = {'status': '404 Not Found', 'content-type': 'text/html', 'x-morss-error': error_msg}
        start_response(headers['status'], list(headers.items()), sys.exc_info())
        log('ERROR: %s' % error_msg)
        # both can carry attacker-controlled text (request path, remote
        # server's reason phrase in an HTTPError...)
        html = ERROR_PAGE.format(url=html_escape(url), error=html_escape(error_msg)).encode('utf-8')
        return [html]


@middleware
def cgi_encode(environ, start_response, app):
    out = app(environ, start_response)
    return [x if isinstance(x, bytes) else str(x).encode('utf-8') for x in out]


application = cgi_app
application = cgi_request_logger(application)
application = cgi_file_handler(application)
application = cgi_dispatcher(application)
application = cgi_error_handler(application)
application = cgi_encode(application)


def cgi_handle_request():
    app = cgi_app
    app = cgi_dispatcher(app)
    app = cgi_error_handler(app)
    app = cgi_encode(app)

    wsgiref.handlers.CGIHandler().run(app)


class WSGIRequestHandlerRequestUri(wsgiref.simple_server.WSGIRequestHandler):
    def get_environ(self):
        env = wsgiref.simple_server.WSGIRequestHandler.get_environ(self)
        env['REQUEST_URI'] = self.path
        return env


def cgi_start_server():
    caching.default_cache.autotrim()

    print('Serving http://localhost:%s/' % PORT)
    httpd = wsgiref.simple_server.make_server('', PORT, application, handler_class=WSGIRequestHandlerRequestUri)
    httpd.serve_forever()


# no autotrim under gunicorn: with --preload this runs in the master, whose
# timer thread doesn't reach the workers (which hold the cache) anyway, and
# could hold the cache lock at fork time. CappedDict trims on every write and
# diskcache culls on writes, so nothing needs the timer.
