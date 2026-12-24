"""R19360: a page loaded just while the console restarts gets its html but not all its files; it must come back by
itself (the script in index.html's head). A real browser against a small server that cuts one request off."""
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from brickyard.ui import server, window

BROWSER = window.find_app_browser()
HTML_CHECK = b'}, 10000);'      # index.html looks this many ms after its start whether all of the html came


def remove_profile(d):
    """Delete the closed browser's profile. A browser that still runs on it holds `lockfile` open (Windows): that
    fails at once. The closed browser's child processes hold other files a moment longer: tried again until they exit."""
    while os.path.exists(d):
        try:
            os.unlink(os.path.join(d, 'lockfile'))
        except FileNotFoundError:
            pass
        except OSError as e:
            if getattr(e, 'winerror', None) == 32:      # ERROR_SHARING_VIOLATION
                raise AssertionError(f'the browser the test started still runs, on {d}') from e
        shutil.rmtree(d, ignore_errors=True)
        if os.path.exists(d):
            time.sleep(0.1)


def load(cut, times=1, half=False):
    """Open the page while the first `times` requests for `cut` are cut off (`half`: after half of the body).
    -> the paths asked for, in order, until the page's app has read the state and `cut` was served whole."""
    seen, served = [], []
    with open(os.path.join(server.STATIC, server.STATIC_FILES['/']), 'rb') as f:
        html = f.read()
    if html.count(HTML_CHECK) != 1:
        raise AssertionError('index.html: HTML_CHECK is not there once')
    if cut != '/':      # else, on a slow machine, that look loads the page again in the tests that count the loads
        html = html.replace(HTML_CHECK, b'}, 3600000);')

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            p = self.path.split('?')[0]
            seen.append(p)
            name = server.STATIC_FILES.get(p)
            data = b'{}'
            if p == '/':
                data = html
            elif name:
                with open(os.path.join(server.STATIC, name), 'rb') as fh:
                    data = fh.read()
            drop = p == cut and seen.count(p) <= times
            if not drop or half:
                self.send_response(200 if name else 503)
                self.send_header('Content-Type', server.CTYPES.get(os.path.splitext(name or '')[1], 'application/json'))
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data[:len(data) // 2] if drop else data)
            if drop:
                self.wfile.flush()
                if half:
                    time.sleep(0.3)      # let the first half arrive before the reset
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('hh' if os.name == 'nt' else 'ii', 1, 0))
                self.close_connection = True
                self.connection.close()
            else:
                served.append(p)

        do_POST = do_GET

        def finish(self):
            try:
                super().finish()
            except (OSError, ValueError):
                pass

    srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
    srv.daemon_threads = True
    srv.handle_error = lambda *a: None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    d = tempfile.mkdtemp()
    # with __COMPAT_LAYER set Edge starts itself again and exits, so `p` would not be the browser (R19434)
    env = {k: v for k, v in os.environ.items() if k.upper() != '__COMPAT_LAYER'}
    p = subprocess.Popen([BROWSER, '--headless=new', '--disable-gpu', '--no-first-run', '--remote-debugging-port=0',
                          f'--user-data-dir={d}', f'http://127.0.0.1:{srv.server_address[1]}/'], env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # no deadline: a loaded machine makes any too short; a page that never comes back is stopped by the train's
        # limit per test
        while not ('/api/state' in served and cut in served):
            if p.poll() is not None:
                raise AssertionError(f'the browser ended (exit code {p.returncode}) before the page started: '
                                     + json.dumps(seen))
            time.sleep(0.1)
    finally:
        p.kill()
        p.wait()
        srv.shutdown()
        srv.server_close()
        remove_profile(d)
    return seen


@unittest.skipUnless(BROWSER, 'no Chromium browser installed')
class PageRetryTest(unittest.TestCase):
    # load() returns only once the page has started
    def test_app_js_cut_off_twice(self):
        load('/app.js', times=2)

    def test_app_js_cut_off_half_way(self):
        load('/app.js', half=True)

    def test_app_does_not_start_without_an_earlier_script(self):
        # else it would use up the drafts the page saved before it reloaded itself, and lose them at the next load
        seen = load('/idiomorph.js')
        self.assertEqual(seen.count('/'), 2, seen)
        self.assertGreater(seen.index('/api/state'), len(seen) - 1 - seen[::-1].index('/'), seen)

    def test_html_cut_off_half_way(self):
        load('/', half=True)

    def test_style_sheet_comes_without_a_reload(self):
        self.assertEqual(load('/app.css').count('/'), 1)

    def test_nothing_is_retried_when_all_arrives(self):
        seen = load('/app.js', times=0)
        self.assertEqual((seen.count('/'), seen.count('/app.js')), (1, 1), seen)


class RemoveProfileTest(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'the lock is a held file only on Windows')
    def test_a_browser_still_running_fails(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, 'lockfile'), 'w'):
            with self.assertRaisesRegex(AssertionError, 'still runs'):
                remove_profile(d)
        remove_profile(d)
        self.assertFalse(os.path.exists(d))


if __name__ == '__main__':
    unittest.main()
