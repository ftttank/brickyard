"""R10564-2: a member's own console shows the shared board it joined by forwarding to the host.

The page picks the shared board like any family, with `?family=<shared key>` (SHARED_PREFIX + the local family
whose `_runtime/coordinator.json` holds the join: members.join_check stored the host url and member token
there). Such a request never touches a local board: this console sends it to the host with the member token and
hands the host's reply back unchanged (status, body, ETag). So:
- the browser talks only to its own console (no cross-origin call to the host, no CORS);
- the token stays in this process (the page never sees it);
- only the host's member routes are forwarded (server.MEMBER_GET / MEMBER_POST); any other route with a shared
  key is refused here (403), before anything goes out;
- nothing of the board is stored here: every request is a live call to the host.
The key holds a ':' which no family name may (famadmin._NAME), so it never names a local family.
"""
import json
import socket
import urllib.error
import urllib.request
from urllib.parse import parse_qsl, urlencode

from .. import members

SHARED_PREFIX = 'shared:'
TIMEOUT = 30.0   # the host's member /api/state is served from its cache (2-26 ms); a submit may carry images
SUMMARY_MAX_BYTES = 4096  # a legacy host or proxy may answer even /api/summary with a page or a whole state


class _SummaryOnly(urllib.request.HTTPRedirectHandler):
    """Do not follow a redirect to a full board or let urllib drain a large redirect body."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def unsupported_summary():
    return 502, b'{"reason":"summary_unsupported","error":"Invalid or oversized shared board summary"}', None


def _read_reply(response, path):
    """Read only a small prefix plus an overflow byte for summary requests, including error bodies."""
    if path != '/api/summary':
        return response.read()
    raw = response.read(SUMMARY_MAX_BYTES + 1)
    return raw if len(raw) <= SUMMARY_MAX_BYTES else None


def shared_key(local_family):
    """-> the family key the page uses for the board `local_family` joined."""
    return SHARED_PREFIX + local_family


def local_of(key):
    """-> the local family name a shared key names, else None (an ordinary family name)."""
    if isinstance(key, str) and key.startswith(SHARED_PREFIX) and len(key) > len(SHARED_PREFIX):
        return key[len(SHARED_PREFIX):]
    return None


def target(fdir):
    """-> (host url, member token, host family) of the board this local family joined.
    Raises MemberError 409 when it has not joined one (or left it)."""
    j = members._joining(fdir) or {}
    c = members.coordinator(fdir)
    if j.get('state') != 'joined' or not c['url'] or not c['token']:
        raise members.MemberError('this console has not joined a shared board (or has left it)', 409)
    return c['url'], c['token'], j.get('family') or None


def host_query(query, host_family):
    """The request's query with `family` replaced by the host's family name (dropped when unknown)."""
    pairs = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k != 'family']
    if host_family:
        pairs.append(('family', host_family))
    return urlencode(pairs)


def forward(fdir, method, path, query, body=None, etag=None, opener=None):
    """Send one member call to the host -> (status, reply bytes, etag or None).
    body: the parsed JSON body of a POST (its `family`, if any, is replaced too). Network trouble -> 502."""
    url, token, host_family = target(fdir)
    qs = host_query(query, host_family)
    headers = {'Authorization': 'Bearer ' + token,
               'X-AB-Member': '1'}   # remote even when the host is at a loopback URL (tests, an ssh tunnel)
    data = None
    if method == 'POST':
        b = dict(body or {})
        if 'family' in b:
            if host_family:
                b['family'] = host_family
            else:
                b.pop('family')
        data = json.dumps(b, ensure_ascii=False).encode('utf-8')
        headers.update({'Content-Type': 'application/json', 'X-AB-UI': '1'})
    if etag:
        headers['If-None-Match'] = etag
    req = urllib.request.Request(url + path + ('?' + qs if qs else ''), data=data, method=method, headers=headers)
    try:
        if path == '/api/summary' and opener is None:
            opener = urllib.request.build_opener(_SummaryOnly).open
        with (opener or urllib.request.urlopen)(req, timeout=TIMEOUT) as r:
            raw = _read_reply(r, path)
            return unsupported_summary() if raw is None else (r.status, raw, r.headers.get('ETag'))
    except urllib.error.HTTPError as e:
        with e:
            if path == '/api/summary' and 300 <= e.code < 400:
                return unsupported_summary()
            if e.code == 304:
                return 304, b'', e.headers.get('ETag') if e.headers else etag
            raw = _read_reply(e, path)
        if raw is None:
            return unsupported_summary()
        if e.code in (502, 503, 504) and not _json_error(raw):
            # not the host console's own answer (it always sends {"error": ...}): Funnel took the call and
            # found nothing listening behind it
            return _unreachable(url, 'console_off', f'HTTP {e.code} from Funnel')
        return e.code, raw, None
    except (OSError, ValueError) as e:   # URLError, timeout, refused, DNS (errno 11001: Funnel off)
        why = getattr(e, 'reason', None) or e
        return _unreachable(url, cause(why), str(why))


def open_stream(fdir, path, query, connect=None):
    """R14211: hold the host's event stream (GET `path`, /api/events) open with the member token and yield each
    `data:` line as a dict until the host ends it. The connect has TIMEOUT; reading then waits without one (the
    stream is quiet while the board is). `connect(url, headers)` -> a response with readline() (tests)."""
    import http.client
    from urllib.parse import urlsplit
    url, token, host_family = target(fdir)
    qs = host_query(query, host_family)
    headers = {'Authorization': 'Bearer ' + token, 'X-AB-Member': '1', 'Accept': 'text/event-stream'}
    full = url + path + ('?' + qs if qs else '')
    if connect is None:
        def connect(full, headers):
            u = urlsplit(full)
            cls = http.client.HTTPSConnection if u.scheme == 'https' else http.client.HTTPConnection
            conn = cls(u.netloc, timeout=TIMEOUT)
            conn.request('GET', u.path + ('?' + u.query if u.query else ''), headers=headers)
            r = conn.getresponse()
            if r.status != 200:
                conn.close()
                raise OSError(f'HTTP {r.status} from the host')
            conn.sock.settimeout(None)
            return r
    r = connect(full, headers)
    try:
        while True:
            line = r.readline()
            if not line:
                return
            if line.startswith(b'data:'):
                try:
                    msg = json.loads(line[5:].strip() or b'{}')
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    yield msg
    finally:
        try:
            r.close()
        except Exception:
            pass


# R10564-4: what the member's page shows (header status / toast) when the host cannot be reached: one plain
# sentence naming the likely cause and who fixes it; the raw error stays in `detail`.
MESSAGES = {
    'funnel_off': "The shared board's address does not resolve: the host has turned sharing (Tailscale Funnel) "
                  "off, or the host's machine is off Tailscale. Ask the host to turn sharing back on.",
    'console_off': "The host's machine answers, but its brickyard console is not running. "
                   "Ask the host to start the console.",
    'timeout': "The host did not answer in time: its machine may be asleep, offline or very busy. "
               "Try again later or ask the host.",
    'refused': "Nothing is listening at the shared board's address: the host's console is not running "
               "(or the tunnel to it is closed). Ask the host to start the console.",
    'other': "Cannot reach the shared board's host right now (network trouble). Try again later or ask the host.",
}


def cause(why):
    """-> the MESSAGES key for a network error (an exception or URLError.reason)."""
    if isinstance(why, socket.gaierror):
        return 'funnel_off'   # *.ts.net names resolve only while Funnel is on (Windows errno 11001)
    if isinstance(why, (socket.timeout, TimeoutError)):
        return 'timeout'
    if isinstance(why, ConnectionRefusedError):
        return 'refused'
    if isinstance(why, (ConnectionResetError, ConnectionAbortedError)):
        return 'timeout'   # the relay dropped it: the machine behind Funnel is not there
    text = str(why).lower()
    if 'getaddrinfo' in text or 'name or service not known' in text or 'nodename nor servname' in text:
        return 'funnel_off'
    if 'timed out' in text:
        return 'timeout'
    if 'refused' in text:
        return 'refused'
    return 'other'


def _json_error(raw):
    try:
        return isinstance(json.loads(raw), dict)
    except (ValueError, TypeError):
        return False


def _unreachable(url, key, detail):
    body = {'error': MESSAGES[key], 'reason': key, 'host': url, 'detail': detail}
    return 502, json.dumps(body, ensure_ascii=False).encode('utf-8'), None
