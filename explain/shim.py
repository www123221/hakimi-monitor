#!/usr/bin/env python3
"""哈基米中转站错误解释垫片：只改写非 2xx 响应，2xx/SSE 原样流式转发。"""
import http.client, json, re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = ('127.0.0.1', 3000)
LISTEN = ('127.0.0.1', 3001)

EXPLAIN = {
    400: '请求格式或参数有误',
    401: '鉴权失败：令牌无效或未登录',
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
DEFAULT = '请求失败：请稍后再试'

def pick(status, text=''):
    if status in EXPLAIN:
        return EXPLAIN[status]
    if re.search(r'overload|high demand|unavailable', text, re.I):
        return '上游拥堵或暂时不可用'
    if re.search(r'timeout|timed out', text, re.I):
        return '请求超时，请重试'
    return DEFAULT

def append_explain(text, status):
    note = pick(status, text)
    if '💡 解释' in text:
        return text
    line = '\n💡 解释：' + note
    try:
        obj = json.loads(text)
    except Exception:
        return text.rstrip() + line
    target = None
    if isinstance(obj, dict):
        err = obj.get('error')
        if isinstance(err, dict) and isinstance(err.get('message'), str):
            target = err
        elif isinstance(err, str):
            obj['error'] = err + line
            return json.dumps(obj, ensure_ascii=False)
        elif isinstance(obj.get('message'), str):
            target = obj
    if isinstance(target, dict):
        target['message'] = target['message'].rstrip() + line
        return json.dumps(obj, ensure_ascii=False)
    if isinstance(obj, dict):
        obj['explain'] = note
        return json.dumps(obj, ensure_ascii=False)
    return text.rstrip() + line

class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *a):
        pass

    def handle_one_request(self):
        try:
            self.raw_requestline = self.rfile.readline(65537)
            if len(self.raw_requestline) > 65536:
                self.requestline = ''; self.request_version = ''; self.command = ''
                self.send_error(414); return
            if not self.raw_requestline:
                self.close_connection = True; return
            if not self.parse_request():
                return
            self.proxy()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            try:
                body = b'{"error":{"message":"\\u8bf7\\u6c42\\u5931\\u8d25\\n\\ud83d\\udca1 \\u89e3\\u91ca\\uff1a\\u7f51\\u5173\\u9519\\u8bef\\uff0c\\u8bf7\\u7a0d\\u540e\\u91cd\\u8bd5"}}'
                self.send_response(502)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers(); self.wfile.write(body)
            except Exception:
                pass
            self.close_connection = True

    def proxy(self):
        n = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(n) if n else None
        conn = http.client.HTTPConnection(*UPSTREAM, timeout=300)
        headers = {}
        for k, v in self.headers.items():
            if k.lower() in ('host', 'connection', 'content-length', 'transfer-encoding', 'accept-encoding'):
                continue
            headers[k] = v
        headers['Host'] = '127.0.0.1:3000'
        headers['Accept-Encoding'] = 'identity'
        if body is not None:
            headers['Content-Length'] = str(len(body))
        conn.request(self.command, self.path, body=body, headers=headers)
        r = conn.getresponse()
        status = r.status
        ctype = r.getheader('Content-Type', 'application/json; charset=utf-8')

        if 200 <= status < 300:
            self.send_response(status)
            for k, v in r.getheaders():
                if k.lower() in ('transfer-encoding', 'content-length', 'connection'):
                    continue
                self.send_header(k, v)
            if not r.getheader('Content-Type'):
                self.send_header('Content-Type', ctype)
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            try:
                while True:
                    chunk = r.read(4096)
                    if not chunk:
                        break
                    self.wfile.write(b'%X\r\n' % len(chunk) + chunk + b'\r\n')
                    self.wfile.flush()
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
            finally:
                conn.close()
        else:
            raw = r.read()
            text = raw.decode('utf-8', 'replace')
            out = append_explain(text, status).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            conn.close()

if __name__ == '__main__':
    ThreadingHTTPServer(LISTEN, Handler).serve_forever()
