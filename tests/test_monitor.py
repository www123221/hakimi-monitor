import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location('monitor', os.path.join(ROOT, 'monitor', 'monitor.py'))
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


class SanitizeTest(unittest.TestCase):
    def test_keys_and_tokens(self):
        out = monitor.sanitize('Authorization: Bearer sk-abcdefghijklmnop123456')
        self.assertNotIn('abcdefghijklmnop', out)
        self.assertIn('***', out)

    def test_email_and_ip(self):
        out = monitor.sanitize('user@example.com from 8.8.4.4')
        self.assertNotIn('user@example.com', out)
        self.assertNotIn('8.8.4.4', out)

    def test_private_paths(self):
        out = monitor.sanitize('open /etc/example/secret failed')
        self.assertNotIn('/etc/example', out)

    def test_long_random(self):
        out = monitor.sanitize('token=' + 'a' * 40)
        self.assertNotIn('a' * 40, out)


class ExplainTest(unittest.TestCase):
    def test_known_codes(self):
        self.assertIn('限流', monitor.explain('HTTP 429'))
        self.assertIn('上游', monitor.explain('status code: 503'))
        self.assertIn('鉴权', monitor.explain('401 Unauthorized'))

    def test_balance_codes(self):
        self.assertIn('余额', monitor.explain('402 Payment Required'))
        self.assertIn('余额', monitor.explain('Sorry, your account balance is insufficient'))

    def test_abort_and_timeout(self):
        self.assertIn('中断', monitor.explain('Software caused connection abort'))
        self.assertIn('超时', monitor.explain('upstream timed out'))

    def test_unknown(self):
        self.assertIn('未归类', monitor.explain('something weird happened'))


if __name__ == '__main__':
    unittest.main()


class UsageTest(unittest.TestCase):
    def test_collect_usage_with_fixtures(self):
        import sqlite3, tempfile, time, os
        from datetime import datetime, timedelta, timezone
        d = tempfile.mkdtemp()
        db = os.path.join(d, 'test.db')
        con = sqlite3.connect(db)
        con.execute('CREATE TABLE logs (id INTEGER PRIMARY KEY, type INT, created_at INT, '
                    'prompt_tokens INT, completion_tokens INT, quota INT, model_name TEXT)')
        con.execute('CREATE TABLE users (id INT, quota INT)')
        con.execute('CREATE TABLE tokens (id INT, unlimited_quota INT)')
        con.execute('INSERT INTO users VALUES (1, 1000000)')
        con.execute('INSERT INTO tokens VALUES (1, 1)')
        now = int(datetime.now().timestamp())
        con.execute('INSERT INTO logs VALUES (1,2,?,10,5,100,\'m-a\')', (now,))
        con.execute('INSERT INTO logs VALUES (2,2,?,20,5,100,\'m-a\')', (now,))
        con.execute('INSERT INTO logs VALUES (3,2,?,7,3,0,\'deepseek-ai/DeepSeek-V3.2\')', (now,))
        con.commit(); con.close()

        from datetime import timezone
        # 访问日志：今天 200 / 429 各一条
        today = datetime.now()
        stamp = today.strftime('%d/%b/%Y:%H:%M:%S +0800')
        log = os.path.join(d, 'access.log')
        with open(log, 'w') as f:
            f.write('127.0.0.1 - - [%s] "POST /v1/chat/completions HTTP/1.1" 200 10 "-" "x"\n' % stamp)
            f.write('127.0.0.1 - - [%s] "POST /v1/chat/completions HTTP/1.1" 429 10 "-" "x"\n' % stamp)

        old_db, old_log = monitor.DB_PATH, monitor.ACCESS_LOG
        monitor.DB_PATH, monitor.ACCESS_LOG = db, log
        try:
            u = monitor.collect_usage()
        finally:
            monitor.DB_PATH, monitor.ACCESS_LOG = old_db, old_log
        self.assertEqual(u['requests'], 2)
        self.assertEqual(u['success'], 1)
        self.assertEqual(u['limited'], 1)
        self.assertEqual(u['tokens']['total'], 50)
        self.assertEqual(u['quota_used'], 200)
        self.assertEqual(u['models'][0], {'name': 'm-a', 'count': 2})
        self.assertIn('deepseek-ai/DeepSeek-V3.2', [m['name'] for m in u['models']])
        self.assertTrue(u['note'])
