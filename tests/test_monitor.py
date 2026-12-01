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
        out = monitor.sanitize('open /etc/zishuo/pass failed')
        self.assertNotIn('/etc/zishuo', out)

    def test_long_random(self):
        out = monitor.sanitize('token=' + 'a' * 40)
        self.assertNotIn('a' * 40, out)


class ExplainTest(unittest.TestCase):
    def test_known_codes(self):
        self.assertIn('限流', monitor.explain('HTTP 429'))
        self.assertIn('上游', monitor.explain('status code: 503'))
        self.assertIn('鉴权', monitor.explain('401 Unauthorized'))

    def test_abort_and_timeout(self):
        self.assertIn('中断', monitor.explain('Software caused connection abort'))
        self.assertIn('超时', monitor.explain('upstream timed out'))

    def test_unknown(self):
        self.assertIn('未归类', monitor.explain('something weird happened'))


if __name__ == '__main__':
    unittest.main()
