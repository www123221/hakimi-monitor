import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHIM = os.path.join(ROOT, 'explain', 'shim.py')


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def read_chunked(rfile):
    body = b''
    while True:
        line = rfile.readline()
        size = int(line.split(b';')[0].strip(), 16)
        if size == 0:
            rfile.readline()
            break
        body += rfile.read(size)
        rfile.read(2)
    return body


class Upstream(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a):
        pass

    def _json(self, code, obj, extra=None):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def do_POST(self):
        if (self.headers.get('Transfer-Encoding') or '').lower() == 'chunked':
            body = read_chunked(self.rfile)
        else:
            n = int(self.headers.get('Content-Length') or 0)
            body = self.rfile.read(n)
        self._json(200, {'len': len(body), 'body': body.decode('utf-8', 'replace')})

    def do_GET(self):
        if self.path == '/sse':
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            for i in range(3):
                chunk = ('data: {"i":%d}\n\n' % i).encode()
                self.wfile.write(b'%X\r\n' % len(chunk) + chunk + b'\r\n')
            self.wfile.write(b'0\r\n\r\n')
        elif self.path == '/nocontent':
            self.send_response(204)
            self.end_headers()
        elif self.path == '/notmodified':
            self.send_response(304)
            self.end_headers()
        elif self.path == '/err':
            self._json(429, {'error': {'message': 'rate limited'}},
                       {'Retry-After': '7', 'WWW-Authenticate': 'Bearer', 'Request-Id': 'abc123'})
        elif self.path == '/bigerr':
            body = b'x' * 5000
            self.send_response(500)
            self.send_header('Content-Type', 'text/plain')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self._json(200, {'ok': True})

    def do_HEAD(self):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', '15')
        self.end_headers()


def start_upstream():
    port = free_port()
    srv = ThreadingHTTPServer(('127.0.0.1', port), Upstream)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


def start_shim(upstream_port, max_req=1024, max_err=1024):
    port = free_port()
    env = dict(os.environ, SHIM_UPSTREAM_PORT=str(upstream_port),
               SHIM_LISTEN_PORT=str(port), SHIM_MAX_REQUEST_BODY=str(max_req),
               SHIM_MAX_ERROR_BODY=str(max_err))
    proc = subprocess.Popen([sys.executable, SHIM], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 8
    while time.time() < deadline:
        try:
            socket.create_connection(('127.0.0.1', port), timeout=0.2).close()
            return proc, port
        except OSError:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError('shim did not start')


class ShimTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up, cls.up_port = start_upstream()
        cls.proc, cls.port = start_shim(cls.up_port)

    @classmethod
    def tearDownClass(cls):
        cls.proc.kill()
        cls.proc.wait(timeout=5)
        cls.up.shutdown()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def test_post_json_forwarded(self):
        payload = json.dumps({'a': 1}).encode()
        r, data = self.req('POST', '/echo', payload, {'Content-Type': 'application/json'})
        self.assertEqual(r.status, 200)
        self.assertEqual(json.loads(data)['len'], len(payload))

    def test_chunked_request_forwarded(self):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        body = (b'{"x":"' + b'y' * 20 + b'"}')
        c.request('POST', '/echo', body=body, encode_chunked=True,
                  headers={'Content-Type': 'application/json'})
        r = c.getresponse()
        data = json.loads(r.read())
        c.close()
        self.assertEqual(r.status, 200)
        self.assertEqual(data['len'], len(body))

    def test_conflicting_length_and_chunked(self):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.putrequest('POST', '/echo')
        c.putheader('Transfer-Encoding', 'chunked')
        c.putheader('Content-Length', '5')
        c.endheaders()
        r = c.getresponse()
        self.assertEqual(r.status, 400)
        r.read()
        c.close()

    def test_body_too_large(self):
        r, _ = self.req('POST', '/echo', b'x' * 2000)
        self.assertEqual(r.status, 413)

    def test_normal_200_unchanged(self):
        r, data = self.req('GET', '/ok')
        self.assertEqual(r.status, 200)
        self.assertEqual(json.loads(data), {'ok': True})
        self.assertNotIn('💡', data.decode())

    def test_sse_stream(self):
        r, data = self.req('GET', '/sse')
        self.assertEqual(r.status, 200)
        self.assertEqual(data.count(b'data:'), 3)

    def test_204_no_body(self):
        r, data = self.req('GET', '/nocontent')
        self.assertEqual(r.status, 204)
        self.assertEqual(data, b'')
        self.assertNotIn('Transfer-Encoding', r.headers)

    def test_304_no_body(self):
        r, data = self.req('GET', '/notmodified')
        self.assertEqual(r.status, 304)
        self.assertEqual(data, b'')

    def test_head_no_body(self):
        r, data = self.req('HEAD', '/ok')
        self.assertEqual(r.status, 200)
        self.assertEqual(data, b'')

    def test_error_gets_explain_and_headers(self):
        r, data = self.req('GET', '/err')
        self.assertEqual(r.status, 429)
        self.assertIn('💡 解释', data.decode())
        self.assertEqual(r.getheader('Retry-After'), '7')
        self.assertEqual(r.getheader('WWW-Authenticate'), 'Bearer')
        self.assertEqual(r.getheader('Request-Id'), 'abc123')
        self.assertEqual(int(r.getheader('Content-Length')), len(data))

    def test_big_error_downgraded(self):
        r, data = self.req('GET', '/bigerr')
        self.assertEqual(r.status, 502)
        self.assertIn('💡 解释', data.decode())

    def test_append_explain_unit(self):
        sys.path.insert(0, os.path.join(ROOT, 'explain'))
        import shim

        def msg_of(out):
            try:
                obj = json.loads(out)
            except Exception:
                return out
            if isinstance(obj.get('error'), dict):
                return obj['error'].get('message', '')
            if isinstance(obj.get('error'), str):
                return obj['error']
            return obj.get('message', '')

        cases = [
            ('{"error":{"message":"x"}}', 429, '限流'),
            ('{"error":"boom"}', 500, '内部错误'),
            ('{"message":"hi"}', 403, '无权限'),
            ('plain text', 503, '上游'),
        ]
        for raw, code, keyword in cases:
            out = msg_of(shim.append_explain(raw, code))
            self.assertIn('💡 解释', out)
            self.assertIn(keyword, out)
        self.assertIn('余额', shim.pick_explain(402))
        self.assertIn('余额', shim.pick_explain(500, 'insufficient balance'))
        self.assertIn('限流', shim.pick_explain(429, 'TPM exceeded'))
        already = '{"error":{"message":"x\\n💡 解释：已存在"}}'
        self.assertEqual(shim.append_explain(already, 500).count('💡'), 1)


class UpstreamDownTest(unittest.TestCase):
    def test_upstream_down_returns_502(self):
        dead = free_port()
        proc, port = start_shim(dead)
        try:
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            c.request('GET', '/ok')
            r = c.getresponse()
            data = r.read().decode()
            c.close()
            self.assertEqual(r.status, 502)
            self.assertIn('💡 解释', data)
        finally:
            proc.kill()
            proc.wait(timeout=5)


if __name__ == '__main__':
    unittest.main()
