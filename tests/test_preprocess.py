import importlib.util
import json
import os
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location('shim', os.path.join(ROOT, 'explain', 'shim.py'))
shim = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shim)


class PrepareBodyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False, encoding='utf-8')
        self.tmp.write('CUSTOM PROMPT')
        self.tmp.close()
        self.old = (shim.ENABLE_CUSTOM_PROMPT, shim.PROMPT_FILE, shim._prompt_cache)
        shim.ENABLE_CUSTOM_PROMPT = True
        shim.PROMPT_FILE = self.tmp.name
        shim._prompt_cache = {'mtime': None, 'text': ''}

    def tearDown(self):
        shim.ENABLE_CUSTOM_PROMPT, shim.PROMPT_FILE, shim._prompt_cache = self.old
        os.unlink(self.tmp.name)

    def parse(self, body):
        return json.loads(body.decode())

    def test_gemini_safety_injected(self):
        body = json.dumps({'model': 'gemini-3.6-flash', 'messages': []}).encode()
        out = self.parse(shim.prepare_request_body(body, '/v1/chat/completions'))
        cats = {x['category']: x['threshold'] for x in out['safetySettings']}
        self.assertEqual(len(cats), 5)
        self.assertTrue(all(v == 'BLOCK_NONE' for v in cats.values()))

    def test_non_gemini_no_safety(self):
        body = json.dumps({'model': 'deepseek-v3.2', 'messages': []}).encode()
        out = self.parse(shim.prepare_request_body(body, '/v1/chat/completions'))
        self.assertNotIn('safetySettings', out)

    def test_system_prompt_prepended(self):
        body = json.dumps({'model': 'deepseek-v3.2', 'messages': [{'role': 'user', 'content': 'hi'}]}).encode()
        out = self.parse(shim.prepare_request_body(body, '/v1/chat/completions'))
        self.assertEqual(out['messages'][0], {'role': 'system', 'content': 'CUSTOM PROMPT'})
        self.assertEqual(out['messages'][1]['content'], 'hi')

    def test_existing_system_merged_once(self):
        body = json.dumps({'model': 'deepseek-v3.2', 'messages': [
            {'role': 'system', 'content': 'base'}, {'role': 'user', 'content': 'hi'}]}).encode()
        out = self.parse(shim.prepare_request_body(body, '/v1/chat/completions'))
        self.assertIn('CUSTOM PROMPT', out['messages'][0]['content'])
        self.assertIn('base', out['messages'][0]['content'])
        again = self.parse(shim.prepare_request_body(json.dumps(out).encode(), '/v1/chat/completions'))
        self.assertEqual(again['messages'][0]['content'].count('CUSTOM PROMPT'), 1)

    def test_exclude_model_skips(self):
        shim.EXCLUDE_MODELS = {'deepseek-v3.2'}
        try:
            body = json.dumps({'model': 'deepseek-v3.2', 'messages': [{'role': 'user', 'content': 'hi'}]}).encode()
            out = self.parse(shim.prepare_request_body(body, '/v1/chat/completions'))
            self.assertEqual(out['messages'][0]['role'], 'user')
        finally:
            shim.EXCLUDE_MODELS = set()

    def test_models_endpoint_passthrough(self):
        body = json.dumps({'model': 'deepseek-v3.2', 'messages': [{'role': 'user', 'content': 'hi'}]}).encode()
        self.assertEqual(shim.prepare_request_body(body, '/v1/models'), body)

    def test_invalid_json_passthrough(self):
        body = b'not-json'
        self.assertEqual(shim.prepare_request_body(body, '/v1/chat/completions'), body)


if __name__ == '__main__':
    unittest.main()
