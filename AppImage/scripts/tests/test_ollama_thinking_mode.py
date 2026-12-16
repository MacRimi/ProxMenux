import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from ai_providers.base import AIProviderError
from ai_providers.ollama_provider import OllamaProvider, OllamaThinkingLimitError


class OllamaThinkingModeTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.info = {'thinking': {'values': [False, True], 'default': True}}
        self.responses = [{'message': {'content': 'CONNECTION_OK'}}]

    def request(self, url, payload, headers, **kwargs):
        self.requests.append((url, payload, headers))
        if url.endswith('/api/show'):
            if isinstance(self.info, Exception):
                raise self.info
            return self.info
        return self.responses.pop(0)

    def provider(self, mode='auto'):
        provider = OllamaProvider(model='reasoning-model:latest', thinking_mode=mode, api_key='test-key')
        provider._make_request = self.request
        return provider

    def chat_payload(self):
        return self.requests[-1][1]

    def test_auto_preserves_model_default(self):
        self.assertEqual(self.provider().generate('system', 'user'), 'CONNECTION_OK')
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn('think', self.chat_payload())

    def test_disabled_boolean(self):
        self.provider('disabled').generate('system', 'user')
        self.assertIs(self.chat_payload()['think'], False)
        self.assertEqual(self.requests[0][2]['Authorization'], 'Bearer test-key')

    def test_enabled_boolean(self):
        self.provider('enabled').generate('system', 'user')
        self.assertIs(self.chat_payload()['think'], True)

    def test_named_levels(self):
        self.info = {'thinking': {'values': ['low', 'medium', 'high'], 'default': 'medium'}}
        self.provider('enabled').generate('system', 'user')
        self.assertEqual(self.chat_payload()['think'], 'medium')
        self.responses.append({'message': {'content': 'ok'}})
        self.provider('disabled').generate('system', 'user')
        self.assertEqual(self.chat_payload()['think'], 'low')

    def test_non_thinking_model(self):
        self.info = {'thinking': {'values': [False], 'default': False}}
        self.provider('disabled').generate('system', 'user')
        self.assertNotIn('think', self.chat_payload())
        self.responses.append({'message': {'content': 'ok'}})
        self.provider('enabled').generate('system', 'user')
        self.assertNotIn('think', self.chat_payload())

    def test_non_thinking_capabilities(self):
        self.info = {'capabilities': ['completion']}
        self.provider('disabled').generate('system', 'user')
        self.assertNotIn('think', self.chat_payload())

    def test_legacy_server_without_model_metadata(self):
        self.info = AIProviderError('HTTP 404: Not Found')
        self.provider('disabled').generate('system', 'user')
        self.assertIs(self.chat_payload()['think'], False)

    def test_invalid_mode(self):
        with self.assertRaises(AIProviderError):
            self.provider('invalid')

    def test_thinking_is_never_returned(self):
        self.responses = [{'message': {'thinking': 'private reasoning', 'content': 'final'}}]
        self.assertEqual(self.provider().generate('system', 'user'), 'final')

    def test_thinking_only_response(self):
        self.responses = [{'message': {'thinking': 'private reasoning', 'content': ''}}]
        with self.assertRaisesRegex(AIProviderError, 'no final response'):
            self.provider().generate('system', 'user')

    def test_reasoning_limit(self):
        self.responses = [{'message': {'thinking': 'private reasoning', 'content': ''}, 'done_reason': 'length'}]
        with self.assertRaises(OllamaThinkingLimitError):
            self.provider().generate('system', 'user')

    def test_connection_test_ignores_notification_preference(self):
        provider = self.provider('enabled')
        result = self.run_connection_test(provider)
        self.assertTrue(result['success'], result)
        self.assertIs(self.chat_payload()['think'], False)
        self.assertEqual(self.chat_payload()['options']['num_predict'], 50)
        self.assertEqual(provider.thinking_mode, 'enabled')

    def test_connection_test_retries_reasoning_limit_once(self):
        self.responses = [
            {'message': {'thinking': 'reasoning', 'content': ''}, 'done_reason': 'length'},
            {'message': {'content': 'CONNECTION_OK'}},
        ]
        result = self.run_connection_test(self.provider())
        self.assertTrue(result['success'], result)
        chat = [payload for url, payload, _ in self.requests if url.endswith('/api/chat')]
        self.assertEqual([payload['options']['num_predict'] for payload in chat], [50, 1024])

    def test_connection_test_does_not_retry_other_empty_response(self):
        self.responses = [{'message': {'content': ''}}]
        result = self.run_connection_test(self.provider())
        self.assertFalse(result['success'])
        self.assertEqual(len([url for url, _, _ in self.requests if url.endswith('/api/chat')]), 1)

    def run_connection_test(self, provider):
        with mock.patch('urllib.request.urlopen') as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = (
                b'{"models": [{"name": "reasoning-model:latest"}]}'
            )
            return provider.test_connection()


class OllamaThinkingSettingsTests(unittest.TestCase):
    def test_save_reload_and_dispatch_config(self):
        import notification_manager

        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / 'health_monitor.db'
            with closing(sqlite3.connect(db)) as connection, connection:
                connection.execute('CREATE TABLE user_settings (setting_key TEXT PRIMARY KEY, setting_value TEXT, updated_at TEXT)')
            with mock.patch.object(notification_manager, 'DB_PATH', db):
                manager = notification_manager.NotificationManager()
                manager._config = {}
                manager._rebuild_channels = mock.Mock()
                self.assertEqual(manager._build_ai_config()['ai_ollama_thinking_mode'], 'auto')
                result = manager.save_settings({'ai_ollama_thinking_mode': 'disabled'})
                self.assertTrue(result['success'], result)
                reloaded = notification_manager.NotificationManager()
                reloaded._load_config()
                self.assertEqual(reloaded._build_ai_config()['ai_ollama_thinking_mode'], 'disabled')
                self.assertEqual(reloaded.get_settings()['config']['ai_ollama_thinking_mode'], 'disabled')
                self.assertFalse(reloaded.save_settings({'ai_ollama_thinking_mode': 'invalid'})['success'])
                self.assertEqual(reloaded._build_ai_config()['ai_ollama_thinking_mode'], 'disabled')

    def test_saved_preference_reaches_notification_provider(self):
        import notification_manager
        from notification_templates import AIEnhancer

        manager = notification_manager.NotificationManager()
        manager._config = {
            'ai_provider': 'ollama', 'ai_enabled': 'true',
            'ai_model_ollama': 'reasoning-model:latest',
            'ai_ollama_url': 'http://localhost:11434',
            'ai_ollama_thinking_mode': 'disabled',
        }
        enhancer = AIEnhancer(manager._build_ai_config())
        self.assertIsInstance(enhancer._provider, OllamaProvider)
        self.assertEqual(enhancer._provider.thinking_mode, 'disabled')


if __name__ == '__main__':
    unittest.main()
