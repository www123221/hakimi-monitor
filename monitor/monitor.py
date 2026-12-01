#!/usr/bin/env python3
"""哈基米杂货铺 · 健康探针与错误解释器（轻量常驻）"""
import grp
import json, os, re, sqlite3, subprocess, sys, time, urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

OUT = os.environ.get('MONITOR_JSON_PATH', '/tmp/hakimi_status_errors.json')
JSON_MODE = int(os.environ.get('MONITOR_JSON_MODE', '640'), 8)
JSON_GROUP = os.environ.get('MONITOR_JSON_GROUP', '')
NGINX_ERR = '/var/log/nginx/error.log'
ACCESS_LOG = os.environ.get('MONITOR_ACCESS_LOG', '/var/log/nginx/access.log')
DB_PATH = os.environ.get('MONITOR_DB', '/opt/new-api/data/one-api.db')
TZ = ZoneInfo(os.environ.get('MONITOR_TZ', 'Asia/Shanghai'))
INTERVAL = 30
HISTORY_MAX = 30
ERRORS_MAX = 12

EXPLAINS = [
    (r'insufficient|balance|余额不足', '账户余额或免费额度不足'),
    (r'\b429\b', '请求过于频繁：额度或每分钟限流'),
    (r'\b503\b', '上游节点繁忙或暂时不可用'),
    (r'\b502\b', '网关错误：上游无响应'),
    (r'\b504\b', '网关超时：上游响应过慢'),
    (r'\b401\b', '鉴权失败：令牌无效或未登录'),
    (r'\b402\b', '账户余额或免费额度不足'),
    (r'\b403\b', '无权限访问'),
    (r'Software caused connection abort', '连接被中断（客户端断开或代理重置）'),
    (r'upstream prematurely closed', '上游提前关闭连接'),
    (r'connect\(\) failed', '无法连接上游服务'),
    (r'timed out|timeout', '请求超时'),
    (r'EOF', '连接异常断开'),
    (r'connection refused', '连接被拒绝：服务未监听'),
]

def sanitize(s):
    s = re.sub(r'(sk-)[A-Za-z0-9_\-]{8,}', r'\1***', s)
    s = re.sub(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}', '***@***', s)
    s = re.sub(r'(?i)bearer\s+\S+', 'Bearer ***', s)
    s = re.sub(r'(/opt|/etc|/root|/var)/[\w./\-]+', '/***', s)
    s = re.sub(r'\b(?:\d{1,3}\.){3}\d{1,3}\b', '***.***.***.***', s)
    s = re.sub(r'[A-Za-z0-9_\-]{32,}', '***', s)
    return s.strip()[:300]

def explain(line):
    for pat, txt in EXPLAINS:
        if re.search(pat, line, re.I):
            return txt
    return '未归类异常，请查看原始日志'

def probe():
    t0 = time.time()
    try:
        with urllib.request.urlopen('http://127.0.0.1:3000/api/status', timeout=6) as r:
            code = r.status
            r.read(200)
        return {'ok': code == 200, 'status': code, 'latency_ms': int((time.time() - t0) * 1000)}
    except Exception as e:
        return {'ok': False, 'status': 0, 'latency_ms': int((time.time() - t0) * 1000),
                'error': type(e).__name__}

def tail_file(path, n=200):
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 40000))
            lines = f.read().decode('utf-8', 'replace').splitlines()
        return lines[-n:]
    except Exception:
        return []

def journal(n=150):
    try:
        out = subprocess.run(['journalctl', '-u', 'new-api', '-n', str(n), '--no-pager', '-o', 'cat'],
                             capture_output=True, timeout=8).stdout.decode('utf-8', 'replace')
        return out.splitlines()
    except Exception:
        return []

def collect_errors():
    items = []
    for line in tail_file(NGINX_ERR, 250):
        if '[error]' in line or 'upstream' in line:
            ts = line[:15] if re.match(r'^\d{4}/\d{2}/\d{2}', line) else ''
            items.append({'time': ts, 'source': 'nginx', 'raw': sanitize(line),
                          'code': (re.search(r'\b(4\d\d|5\d\d)\b', line) or [None, ''])[1],
                          'explain': explain(line)})
    for line in journal(200):
        if re.search(r'\|\s*(4\d\d|5\d\d)\s*\||error|fail|timeout', line, re.I):
            m = re.search(r'\|\s*(\d{3})\s*\|', line) or re.search(r'status[_ ]?code[:=]\s*(\d{3})', line, re.I) or re.search(r'\b(4\d\d|5\d\d)\b', line)
            items.append({'time': datetime.now().strftime('%m-%d %H:%M:%S'), 'source': 'new-api',
                          'raw': sanitize(line), 'code': m.group(1) if m else '',
                          'explain': explain(line)})
    seen, out = set(), []
    for it in reversed(items):
        key = (it['code'], it['explain'], it['raw'][:80])
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
        if len(out) >= ERRORS_MAX:
            break
    return list(reversed(out))

def _access_stats(today):
    total = ok = limited = 0
    for line in tail_file(ACCESS_LOG, 5000):
        m = re.search(r'\[([^\]]+)\] "(\w+) ([^"]+)" (\d{3})', line)
        if not m:
            continue
        try:
            dt = datetime.strptime(m.group(1), '%d/%b/%Y:%H:%M:%S %z').astimezone(TZ)
        except Exception:
            continue
        if dt.date() != today:
            continue
        if '/v1/' not in m.group(3):
            continue
        total += 1
        code = m.group(4)
        if code == '200':
            ok += 1
        elif code == '429':
            limited += 1
    return {'requests': total, 'success': ok, 'limited': limited}


def _db_stats(start_ts):
    out = {'prompt_tokens': 0, 'completion_tokens': 0, 'quota': 0, 'models': [],
           'quota_limit': 0, 'token_unlimited': True}
    try:
        con = sqlite3.connect('file:%s?mode=ro' % DB_PATH, uri=True, timeout=3)
        cur = con.cursor()
        cur.execute("SELECT COALESCE(SUM(prompt_tokens),0), COALESCE(SUM(completion_tokens),0), "
                    "COALESCE(SUM(quota),0) FROM logs WHERE type=2 AND created_at>=?",
                    (start_ts,))
        p, c, q = cur.fetchone()
        out.update(prompt_tokens=int(p or 0), completion_tokens=int(c or 0), quota=int(q or 0))
        cur.execute("SELECT model_name, COUNT(*) FROM logs "
                    "WHERE type=2 AND created_at>=? AND model_name<>'' "
                    "GROUP BY model_name ORDER BY 2 DESC LIMIT 6", (start_ts,))
        out['models'] = [{'name': r[0], 'count': r[1]} for r in cur.fetchall()]
        cur.execute('SELECT quota FROM users WHERE id=1')
        row = cur.fetchone()
        if row:
            out['quota_limit'] = int(row[0] or 0)
        cur.execute('SELECT unlimited_quota FROM tokens ORDER BY id LIMIT 1')
        row = cur.fetchone()
        if row:
            out['token_unlimited'] = bool(row[0])
        con.close()
    except Exception as e:
        print('[monitor] 读取用量失败: %s' % e, file=sys.stderr)
    return out


def collect_usage():
    now = datetime.now(TZ)
    today = now.date()
    start_ts = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    acc = _access_stats(today)
    db = _db_stats(start_ts)
    total_tokens = db['prompt_tokens'] + db['completion_tokens']
    return {
        'date': today.strftime('%Y-%m-%d'),
        'requests': acc['requests'],
        'success': acc['success'],
        'limited': acc['limited'],
        'tokens': {'prompt': db['prompt_tokens'], 'completion': db['completion_tokens'],
                   'total': total_tokens},
        'quota_used': db['quota'],
        'quota_limit': db['quota_limit'],
        'token_unlimited': db['token_unlimited'],
        'models': db['models'],
        'note': '当前为 Google 免费层，按每分钟/每日请求次数与 Token 配额限制（非固定美元余额）',
    }


def main():
    hist = []
    while True:
        p = probe()
        hist.append({'t': datetime.now().strftime('%H:%M:%S'), 'ms': p['latency_ms'], 'ok': p['ok']})
        hist = hist[-HISTORY_MAX:]
        errs = collect_errors()
        usage = collect_usage()
        counts = {}
        for e in errs:
            if e['code']:
                counts[e['code']] = counts.get(e['code'], 0) + 1
        data = {
            'updated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'probe': p,
            'history': hist,
            'errors': errs,
            'counts': counts,
            'usage': usage,
            'sanitized': True,
        }
        tmp = OUT + '.tmp'
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, JSON_MODE)
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, JSON_MODE)
            group = JSON_GROUP or 'www-data'
            try:
                os.chown(tmp, -1, grp.getgrnam(group).gr_gid)
            except (KeyError, PermissionError):
                pass
            os.replace(tmp, OUT)
        except Exception as e:
            print('[monitor] 写入 %s 失败: %s' % (OUT, e), file=sys.stderr)
        time.sleep(INTERVAL)

if __name__ == '__main__':
    main()
