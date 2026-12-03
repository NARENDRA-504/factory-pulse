import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
import api
from src import config, knowledge, rag_pipeline


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api.app)
        self.headers = {'Authorization': 'Bearer test-session-only'}

    def test_no_session_never_calls_backend(self):
        with patch('api.ask') as ask:
            response = self.client.post('/chat', json={'question': 'current RPM'})
        self.assertEqual(response.status_code, 401)
        ask.assert_not_called()

    def test_forwards_session_machine_and_ai_choice_without_changing_sources(self):
        result = {'answer': 'Last known RPM', 'facts': [{'reading_id': 'TEST-1'}],
                  'sources': [{'id': 'T1', 'freshness': 'stale'}], 'generated_analysis': None}
        with patch('api.ask', return_value=result) as ask:
            response = self.client.post('/chat', headers=self.headers,
                json={'question': 'current RPM', 'machine_id': 'MCH-001', 'use_ai': False})
        self.assertEqual(response.json(), result)
        ask.assert_called_once_with('current RPM', 'test-session-only', 'MCH-001', False, [])

    def test_permission_denied_is_not_guidance_fallback(self):
        error = httpx.HTTPStatusError('secret backend detail',
            request=httpx.Request('POST', 'http://localhost/chat'),
            response=httpx.Response(403))
        with patch('api.ask', side_effect=error):
            response = self.client.post('/chat', headers=self.headers,
                json={'question': 'RPM MCH-002', 'machine_id': 'MCH-002'})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn('secret', response.text)

    def test_backend_offline_does_not_claim_current_values(self):
        with patch('api.ask', side_effect=rag_pipeline.BackendUnavailable()):
            response = self.client.post('/chat', headers=self.headers, json={'question': 'current RPM'})
        self.assertEqual(response.status_code, 503)

    def test_bounded_and_nonempty_questions(self):
        for payload in ({'question': '  '}, {'question': 'x' * 1001},
                        {'question': 'RPM', 'prior_questions': ['x'] * 5},
                        {'question': 'RPM', 'prior_questions': ['x' * 1001]}):
            self.assertEqual(self.client.post('/chat', headers=self.headers, json=payload).status_code, 422)

    def test_backend_cannot_be_plain_http_external_or_include_credentials(self):
        for url in ('http://example.com', 'https://user:password@example.com',
                    'http://localhost:8001/another-api', 'https://example.com?key=private'):
            with patch.dict('os.environ', {'FACTORYPULSE_API_URL': url}):
                with self.assertRaises(ValueError):
                    config.backend_url()

    def test_json_ingestion_retrieval_and_stale_document(self):
        with tempfile.TemporaryDirectory() as folder:
            document = Path(folder) / 'knowledge.md'
            index = Path(folder) / 'chunks.json'
            document.write_text('# FactoryPulse\n\n## Shift production\nA 12-hour shift has a 120-part planning target.\n', encoding='utf-8')
            with patch.object(knowledge, 'KNOWLEDGE', document), patch.object(knowledge, 'INDEX', index), \
                 patch.object(knowledge, 'chunks', side_effect=lambda: original_chunks(document)):
                self.assertEqual(knowledge.ingest(), 1)
                self.assertEqual(knowledge.retrieve('shift target')[0]['id'], 'K1')
                self.assertEqual(knowledge.retrieve('xyzzyquuxnothing'), [])
                document.write_text('changed', encoding='utf-8')
                with self.assertRaises(ValueError):
                    knowledge.retrieve('shift')

    def test_static_guidance_requires_valid_server_session(self):
        with patch('api.call_backend', side_effect=rag_pipeline.BackendUnavailable()), patch('api.retrieve') as retrieve:
            response = self.client.post('/knowledge', headers=self.headers, json={'question': 'shift target'})
        self.assertEqual(response.status_code, 503)
        retrieve.assert_not_called()


original_chunks = knowledge.chunks

if __name__ == '__main__':
    unittest.main()
