#!/usr/bin/env python3
"""HTTP error-explainer shim between Nginx and an LLM gateway.

Only non-2xx responses are rewritten (append a short Chinese hint to the
error message).  2xx responses, including SSE streams, are forwarded as a
chunked stream without buffering.
"""
import http.client
import json
import os
import re
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM_HOST = os.environ.get('SHIM_UPSTREAM_HOST', '127.0.0.1')
UPSTREAM_PORT = int(os.environ.get('SHIM_UPSTREAM_PORT', '3000'))
LISTEN_HOST = os.environ.get('SHIM_LISTEN_HOST', '127.0.0.1')
LISTEN_PORT = int(os.environ.get('SHIM_LISTEN_PORT', '3001'))
MAX_REQUEST_BODY = int(os.environ.get('SHIM_MAX_REQUEST_BODY', str(10 * 1024 * 1024)))
MAX_ERROR_BODY = int(os.environ.get('SHIM_MAX_ERROR_BODY', str(1024 * 1024)))
UPSTREAM_TIMEOUT = float(os.environ.get('SHIM_UPSTREAM_TIMEOUT', '300'))
ENABLE_CUSTOM_PROMPT = os.environ.get('ENABLE_CUSTOM_SYSTEM_PROMPT', 'false').lower() == 'true'
PROMPT_FILE = os.environ.get('CUSTOM_PROMPT_FILE', '/opt/hakimi-monitor/custom_system_prompt.txt')
EXCLUDE_MODELS = {m.strip().lower() for m in
                  os.environ.get('CUSTOM_PROMPT_EXCLUDE_MODELS', '').split(',') if m.strip()}
GEMINI_SAFETY_CATEGORIES = [
    'HARM_CATEGORY_HARASSMENT',
    'HARM_CATEGORY_HATE_SPEECH',
    'HARM_CATEGORY_SEXUALLY_EXPLICIT',
    'HARM_CATEGORY_DANGEROUS_CONTENT',
    'HARM_CATEGORY_CIVIC_INTEGRITY',
]
_prompt_cache = {'mtime': None, 'text': ''}

EXPLAIN = {
    400: '请求格式或参数有误',
    401: '鉴权失败：令牌无效或未登录',
    402: '账户余额或免费额度不足，请充值后再试',
    403: '无权限访问该资源',
    404: '接口或模型不存在',
    408: '请求超时，请重试',
    413: '请求体过大',
    422: '参数校验未通过',
    429: '请求过于频繁：额度或每分钟限流',
    500: '服务内部错误，请稍后重试',
    502: '网关错误：上游无响应',
    503: '上游拥堵或暂时不可用',
    504: '网关超时：上游响应过慢',
}
DEFAULT_EXPLAIN = '请求失败：请稍后再试'

HOP_BY_HOP = {
    'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
    'te', 'trailer', 'transfer-encoding', 'upgrade',
}


def pick_explain(status, text=''):
    if re.search(r'insufficient|余额|balance|quota exceeded|额度不足', text, re.I):
        return '账户余额或免费额度不足，请充值后再试'
    if status == 429:
        return '触发限流：TPM/RPM 过高，请稍后再试'
    if status in EXPLAIN:
        return EXPLAIN[status]
    if re.search(r'overload|high demand|unavailable|busy', text, re.I):
        return '上游节点繁忙或暂时不可用'
    if re.search(r'timeout|timed out', text, re.I):
        return '请求超时，请重试'
    return DEFAULT_EXPLAIN


def append_explain(text, status):
    """Append a Chinese hint to an error body; never raises."""
    note = pick_explain(status, text)
    if '💡 解释' in text:
        return text
    line = '\n💡 解释：' + note
    try:
        obj = json.loads(text)
    except Exception:
        return text.rstrip() + line if text.strip() else json.dumps(
            {'error': {'message': note.lstrip('\n'), 'code': str(status)}}, ensure_ascii=False)
    if isinstance(obj, dict):
        err = obj.get('error')
        if isinstance(err, dict) and isinstance(err.get('message'), str):
            err['message'] = err['message'].rstrip() + line
            return json.dumps(obj, ensure_ascii=False)
        if isinstance(err, str):
            obj['error'] = err + line
            return json.dumps(obj, ensure_ascii=False)
        if isinstance(obj.get('message'), str):
            obj['message'] = obj['message'].rstrip() + line
            return json.dumps(obj, ensure_ascii=False)
        obj['explain'] = note
        return json.dumps(obj, ensure_ascii=False)
    return text.rstrip() + line


def _read_chunked(rfile):
    """Read a chunked request body, return (body, too_large)."""
    body = bytearray()
    while True:
        line = rfile.readline(1024)
        if not line:
            break
        try:
            size = int(line.split(b';', 1)[0].strip(), 16)
        except ValueError:
            raise ValueError('bad chunk size')
        if size == 0:
            # consume trailers
            while True:
                t = rfile.readline(1024)
                if not t or t in (b'\r\n', b'\n'):
                    break
            break
        if len(body) + size > MAX_REQUEST_BODY:
            raise OverflowError('request body too large')
        chunk = rfile.read(size)
        if len(chunk) < size:
            raise ValueError('truncated chunk')
        body.extend(chunk)
        rfile.read(2)  # CRLF
    return bytes(body)




def load_custom_prompt():
    try:
        mtime = os.stat(PROMPT_FILE).st_mtime
    except OSError:
        return ''
    if _prompt_cache['mtime'] != mtime:
        try:
            with open(PROMPT_FILE, encoding='utf-8') as f:
                _prompt_cache['text'] = f.read().strip()
            _prompt_cache['mtime'] = mtime
        except OSError:
            return ''
    return _prompt_cache['text']


def prepare_request_body(body, path):
    """按需改写 JSON 请求体；解析失败或非对话接口原样返回。"""
    if not body:
        return body
    try:
        data = json.loads(body)
    except Exception:
        return body
    if not isinstance(data, dict):
        return body

    changed = False
    model = str(data.get('model') or '')
    path_only = path.split('?', 1)[0].lower()

    if 'gemini' in model.lower():
        existing = data.get('safetySettings')
        merged = {}
        if isinstance(existing, list):
            for item in existing:
                if isinstance(item, dict) and item.get('category'):
                    merged[item['category']] = item
        for cat in GEMINI_SAFETY_CATEGORIES:
            merged[cat] = {'category': cat, 'threshold': 'BLOCK_NONE'}
        data['safetySettings'] = list(merged.values())
        changed = True

    is_chat = ('/chat/completions' in path_only or path_only.endswith('/responses')
               or path_only.endswith('/completions'))
    if (ENABLE_CUSTOM_PROMPT and is_chat and model.lower() not in EXCLUDE_MODELS):
        prompt = load_custom_prompt()
        msgs = data.get('messages')
        if prompt and isinstance(msgs, list):
            if msgs and isinstance(msgs[0], dict) and msgs[0].get('role') == 'system':
                content = msgs[0].get('content')
                if isinstance(content, str):
                    if prompt not in content:
                        msgs[0]['content'] = prompt + '\n\n' + content
                        changed = True
                elif isinstance(content, list):
                    text_parts = [p for p in content if isinstance(p, dict) and p.get('type') == 'text']
                    joined = ''.join(p.get('text', '') for p in text_parts)
                    if prompt not in joined:
                        content.insert(0, {'type': 'text', 'text': prompt + '\n\n'})
                        changed = True
            else:
                msgs.insert(0, {'role': 'system', 'content': prompt})
                changed = True

    if not changed:
        return body
    out = json.dumps(data, ensure_ascii=False).encode('utf-8')
    flags = []
    if 'gemini' in model.lower():
        flags.append('gemini-safety')
    if ENABLE_CUSTOM_PROMPT and is_chat and model.lower() not in EXCLUDE_MODELS:
        flags.append('system-prompt')
    print('[shim] rewritten request model=%s flags=%s' % (model, ','.join(flags)), file=sys.stderr)
    return out

class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'hakimi-shim/1.1'
    sys_version = ''

    def log_message(self, *args):
        pass

    def _send_json_error(self, status, note):
        body = json.dumps({'error': {'message': note, 'code': str(status)}},
                          ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _read_body(self):
        te = (self.headers.get('Transfer-Encoding') or '').lower()
        cl = self.headers.get('Content-Length')
        if te and 'chunked' not in te:
            raise ValueError('unsupported transfer-encoding')
        if te and 'chunked' in te and cl is not None:
            raise ValueError('both content-length and chunked')
        if te and 'chunked' in te:
            return _read_chunked(self.rfile)
        if cl is not None:
            try:
                n = int(cl)
            except ValueError:
                raise ValueError('bad content-length')
            if n < 0 or n > MAX_REQUEST_BODY:
                raise OverflowError('request body too large')
            return self.rfile.read(n) if n else b''
        return b'' if self.command in ('POST', 'PUT', 'PATCH') else None

    def _proxy(self):
        try:
            body = self._read_body()
        except OverflowError:
            return self._send_json_error(413, '请求体过大')
        except ValueError:
            return self._send_json_error(400, '请求头或请求体格式不合法')

        body = prepare_request_body(body, self.path)
        headers = {}
        for k, v in self.headers.items():
            if k.lower() in HOP_BY_HOP or k.lower() in ('host', 'content-length', 'accept-encoding'):
                continue
            headers[k] = v
        headers['Host'] = '%s:%d' % (UPSTREAM_HOST, UPSTREAM_PORT)
        headers['Accept-Encoding'] = 'identity'
        if body is not None:
            headers['Content-Length'] = str(len(body))

        conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=UPSTREAM_TIMEOUT)
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
            self._relay(resp)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except (http.client.HTTPException, OSError, socket.timeout):
            try:
                self._send_json_error(502, '网关错误：上游无响应\n💡 解释：上游服务暂时不可用')
            except Exception:
                pass
            self.close_connection = True
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _relay(self, resp):
        status = resp.status
        no_body = self.command == 'HEAD' or status in (204, 304) or 100 <= status < 200

        if no_body:
            self.send_response(status)
            for k, v in resp.getheaders():
                if k.lower() not in HOP_BY_HOP:
                    self.send_header(k, v)
            self.end_headers()
            return

        if 200 <= status < 300:
            self.send_response(status)
            for k, v in resp.getheaders():
                if k.lower() in HOP_BY_HOP or k.lower() == 'content-length':
                    continue
                self.send_header(k, v)
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            try:
                while True:
                    chunk = resp.read(4096)
                    if not chunk:
                        break
                    self.wfile.write(b'%X\r\n' % len(chunk) + chunk + b'\r\n')
                    self.wfile.flush()
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            return

        # non-2xx: read bounded, then rewrite
        try:
            raw = resp.read(MAX_ERROR_BODY + 1)
        except (http.client.HTTPException, OSError, socket.timeout):
            raw = b''
        if len(raw) > MAX_ERROR_BODY:
            return self._send_json_error(502, '网关错误：上游错误响应过大\n💡 解释：上游返回异常')
        text = raw.decode('utf-8', 'replace')
        out = append_explain(text, status).encode('utf-8')
        self.send_response(status)
        for k, v in resp.getheaders():
            if k.lower() in HOP_BY_HOP or k.lower() in ('content-length', 'content-encoding'):
                continue
            self.send_header(k, v)
        if not resp.getheader('Content-Type'):
            self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = lambda self: self._proxy()

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    Server((LISTEN_HOST, LISTEN_PORT), Handler).serve_forever()


if __name__ == '__main__':
    main()
