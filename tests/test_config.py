import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(p):
    with open(os.path.join(ROOT, p), encoding='utf-8') as f:
        return f.read()


class NginxContextTest(unittest.TestCase):
    def test_http_level_only_zone(self):
        http = read('explain/nginx-http-limits.conf')
        self.assertIn('limit_req_zone', http)
        self.assertIn('map $remote_addr', http)
        self.assertNotIn('location ', http)
        for p in ('explain/nginx-v1-server.conf', 'explain/nginx-monitor-server.conf'):
            s = read(p)
            self.assertNotIn('limit_req_zone', s, p)
            self.assertNotIn('map $remote_addr', s, p)

    def test_v1_snippet(self):
        s = read('explain/nginx-v1-server.conf')
        self.assertIn('location ^~ /v1/', s)
        self.assertIn('proxy_pass http://127.0.0.1:3001', s)
        self.assertIn('error_page 429', s)
        self.assertIn('proxy_buffering off', s)

    def test_monitor_auth(self):
        s = read('explain/nginx-monitor-server.conf')
        self.assertGreaterEqual(s.count('auth_basic'), 2)
        self.assertIn('auth_basic_user_file /etc/nginx/.htpasswd_hakimi', s)
        self.assertIn('alias /tmp/hakimi_status_errors.json', s)
        self.assertIn('alias /var/www/hakimi-monitor/', s)


class InstallAndUnitsTest(unittest.TestCase):
    def test_install_references_snippets(self):
        s = read('deploy/install.sh')
        self.assertIn('/etc/nginx/snippets/hakimi-v1.conf', s)
        self.assertIn('/etc/nginx/snippets/hakimi-monitor.conf', s)
        self.assertIn('MONITOR_JSON_GROUP', s)
        self.assertIn('NGINX_USER', s)

    def test_units_have_env(self):
        for p in ('monitor/hakimi-monitor.service', 'explain/hakimi-explain.service'):
            s = read(p)
            self.assertIn('EnvironmentFile=', s)
            self.assertIn('MemoryMax=', s)
            self.assertIn('Restart=always', s)

    def test_no_loopback_bind_regression(self):
        shim = read('explain/shim.py')
        self.assertIn("SHIM_LISTEN_HOST', '127.0.0.1'", shim)


class SecretScanTest(unittest.TestCase):
    def test_no_real_credentials(self):
        pats = [r'8\.229\.\d+\.\d+', r'sslip\.io', r'sk-[A-Za-z0-9]{12,}',
                r'ghp_[A-Za-z0-9]{20,}', r'@gmail\.com', r'kcv1iivEq0U8']
        for r, _, files in os.walk(ROOT):
            if '.git' in r or '__pycache__' in r or os.sep + 'tests' in r:
                continue
            for f in files:
                if not f.endswith(('.py', '.sh', '.conf', '.md', '.service', '.html')):
                    continue
                text = open(os.path.join(r, f), encoding='utf-8', errors='ignore').read()
                for pat in pats:
                    self.assertIsNone(re.search(pat, text), f'{f} 命中 {pat}')


if __name__ == '__main__':
    unittest.main()
