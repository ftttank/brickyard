"""R19360: a page loaded just while the console restarts gets its html but not all its files; it must come back by
itself (the script in index.html's head). A real browser against a small server that cuts one request off."""
import json
import os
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
WAIT_S = 40


def load(cut, times=1, half=False):
    """Open the page while the first `times` requests for `cut` are cut off (`half`: after half of the body).
    -> the paths asked for, in order, until the page's app has read the state and `cut` was served whole."""
    seen, served = [], []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            p = self.path.split('?')[0]
            seen.append(p)
            name = server.STATIC_FILES.get(p)
            data = b'{}'
            if name:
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
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        p = subprocess.Popen([BROWSER, '--headless=new', '--disable-gpu', '--no-first-run', '--remote-debugging-port=0',
                              f'--user-data-dir={d}', f'http://127.0.0.1:{srv.server_address[1]}/'],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            end = time.time() + WAIT_S
            while time.time() < end and not ('/api/state' in served and cut in served):
                time.sleep(0.1)
        finally:
            p.kill()
            p.wait(10)
            srv.shutdown()
            srv.server_close()
    return seen, '/api/state' in served and cut in served


@unittest.skipUnless(BROWSER, 'no Chromium browser installed')
class PageRetryTest(unittest.TestCase):
    def check(self, cut, **kw):
        seen, ok = load(cut, **kw)
        self.assertTrue(ok, f'the page never started: {json.dumps(seen)}')
        return seen

    def test_app_js_cut_off_twice(self):
        self.check('/app.js', times=2)

    def test_app_js_cut_off_half_way(self):
        self.check('/app.js', half=True)

    def test_app_does_not_start_without_an_earlier_script(self):
        # else it would use up the drafts the page saved before it reloaded itself, and lose them at the next load
        seen = self.check('/idiomorph.js')
        self.assertEqual(seen.count('/'), 2, seen)
        self.assertGreater(seen.index('/api/state'), len(seen) - 1 - seen[::-1].index('/'), seen)

    def test_html_cut_off_half_way(self):
        self.check('/', half=True)

    def test_style_sheet_comes_without_a_reload(self):
        self.assertEqual(self.check('/app.css').count('/'), 1)

    def test_nothing_is_retried_when_all_arrives(self):
        seen = self.check('/app.js', times=0)
        self.assertEqual((seen.count('/'), seen.count('/app.js')), (1, 1), seen)


if __name__ == '__main__':
    unittest.main()
