"""Exercise network retries locally without real sleeps."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import sys
from threading import Thread
import unittest
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError, URLError
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'installation'), str(ROOT / 'delegation/split/devrev_split')]
from featssship import cli, git, retry_network


class NetworkRetryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, FEATSSSHIP_NET_RETRY_SECONDS='60', FEATSSSHIP_NET_RETRY_MAX_SLEEP='10'))
        self.enterContext(patch('featssship.uniform', return_value=1))
        self.sleep = self.enterContext(patch('featssship.sleep'))

    def test_fetch_backoff_and_memory_pressure(self):
        failures = [ValueError('Could not resolve host'), ValueError("fatal: repository 'https://example.invalid/' not found"),
                    ConnectionResetError(), MemoryError(),
                    ValueError('fatal: cannot allocate memory'), ValueError('ENOMEM')]
        with patch('featssship.run', side_effect=[*failures, 'ok']):
            self.assertEqual(git('.', 'fetch', 'origin'), 'ok')
        self.assertEqual(self.sleep.call_args_list, [call(2), call(4), call(8), call(10), call(10), call(10)])

    def test_git_only_wraps_remote_commands(self):
        failure = "fatal: unable to access 'https://example.invalid/auth-service/': The requested URL returned error: 503"
        for words in [('fetch',), ('push',), ('pull',), ('clone',), ('ls-remote',), ('-c', 'core.hooksPath=hooks', 'push')]:
            with patch('featssship.run', side_effect=[ValueError(failure), 'ok']) as run:
                self.assertEqual(git('.', *words), 'ok')
                run.assert_called_with('git', '-C', '.', *words)
        with patch('featssship.retry_network') as retry, patch('featssship.run', side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                git('.', 'stash', 'push')
            retry.assert_not_called()

    def test_fetch_retries_truncated_http_responses(self):
        errors = [ValueError('fatal: unable to access remote: end of response with 403 bytes missing'),
                  ValueError('fatal: unable to access remote: transfer closed with outstanding read data remaining')]
        with patch('featssship.run', side_effect=[*errors, 'ok']):
            self.assertEqual(git('.', 'fetch', 'origin'), 'ok')
        self.assertEqual(self.sleep.call_args_list, [call(2), call(4)])

    def test_multica_recovers_from_hidden_http_statuses(self):
        statuses = iter([None, 503, 404, 408, 429, 200])

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                status = next(statuses, 409)
                if status is None:
                    return
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{"identifier":"fixture"}')

        with HTTPServer(('127.0.0.1', 0), Handler) as server, patch.dict(os.environ,
                MULTICA_SERVER_URL=f'http://127.0.0.1:{server.server_port}', MULTICA_TOKEN=str(uuid4()),
                MULTICA_WORKSPACE_ID=str(uuid4()), NO_PROXY='127.0.0.1', LC_ALL='zh_CN.UTF-8'):
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                issue = str(uuid4())
                self.assertEqual(cli('issue', 'get', issue)['identifier'], 'fixture')
                with self.assertRaisesRegex(ValueError, '409') as caught:
                    cli('issue', 'get', issue)
                self.assertNotIn('fixture', str(caught.exception))
                self.assertEqual(self.sleep.call_count, 5)
            finally:
                server.shutdown()

    def test_multica_replays_stdin(self):
        with patch('featssship.run', side_effect=[ValueError('proxy: unexpected EOF'), '{"id":1}']) as run:
            self.assertEqual(cli('issue', 'comment', 'add', '--content-stdin', input='text'), {'id': 1})
        self.assertEqual(run.call_args_list, [call('multica', 'issue', 'comment', 'add', '--content-stdin',
                                                   '--output', 'json', input='text')] * 2)

    def test_claim_retries_http_errors_with_the_same_revision(self):
        self.enterContext(patch.dict(sys.modules))
        import adoption

        response = Mock()
        url = 'https://example.invalid'
        errors = [HTTPError(url, code, 'error', {}, None) for code in (503, 404)]
        with (patch.dict(os.environ, MULTICA_SERVER_URL=url, MULTICA_TOKEN='', MULTICA_WORKSPACE_ID='id'),
              patch('adoption.urlopen', side_effect=[URLError(TimeoutError()), *errors, response]) as send,
              patch('adoption.live_reviewer', return_value={'status': 'cancelled'})):
            adoption.claim(dict(state={}, save_state=Mock()), dict(id='reviewer', revision=1), 'module')
        self.assertEqual(send.call_args_list, [send.call_args] * 4)
        response.close.assert_called_once()

    def test_permanent_failures_override_disconnect(self):
        for reason in ('400', '401', '403', '409', '422', 'permission denied', 'authentication failed',
                       'invalid credentials', 'invalid token', 'bad SSH key', 'invalid argument', 'usage:', 'non-fast-forward'):
            action = Mock(side_effect=[ValueError(reason + '\nconnection reset'), 'unexpected retry'])
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                retry_network(action)
            action.assert_called_once()
        self.sleep.assert_not_called()

    def test_zero_or_elapsed_budget_preserves_the_failure(self):
        for seconds, cap in [('0', '10'), ('60', '0'), ('1', '10')]:
            error = TimeoutError()
            action = Mock(side_effect=error)
            with (patch.dict(os.environ, FEATSSSHIP_NET_RETRY_SECONDS=seconds, FEATSSSHIP_NET_RETRY_MAX_SLEEP=cap),
                  patch('featssship.monotonic', side_effect=[0, 1]), self.assertRaises(TimeoutError) as caught):
                retry_network(action)
            self.assertIs(caught.exception, error)
            action.assert_called_once()
        self.sleep.assert_not_called()
