import json
from pathlib import Path
import tempfile
import unittest
from contextlib import chdir
from unittest.mock import patch

from environment import git
from forms import batch, resolve
from score import numeric_score
from ship import check_delta, clean, replay, sha


class Shipping(unittest.TestCase):
    config = dict(kind='install', repository='owner/repo', parent='main',
                  github=dict(policy='preserve', source_checks='local'), manual=True,
                  developer='default', reviewer='other', profiles=dict(minimal='Small?', simplify='Smaller?'),
                  directions=dict(ui=dict(developer='ui', questions=['Works?'], scope=['ui'], test='check')))
    request = dict(name='less', title='refactor(ui): reduce', request='reduce')

    def test_main_can_change_each_worker_before_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), patch('forms.HERE', Path(tmp)):
            git('.', 'init', '-q', '-b', 'main')
            git('.', 'remote', 'add', 'origin', 'https://github.com/owner/repo')
            Path('install.json').write_text(json.dumps(self.config))
            draft = dict(kind='batch', items=[self.request])
            default, = batch(draft)['items']
            self.assertEqual((default['developer'], default['reviewer']), ('ui', 'other'))
            draft.update(developer='pi', reviewer='codex', items=[
                self.request, self.request | dict(name='two', reviewer='claude'),
                self.request | dict(name='three', developer='claude')])
            self.assertEqual([(i['developer'], i['reviewer']) for i in batch(draft)['items']],
                             [('pi', 'codex'), ('pi', 'claude'), ('claude', 'codex')])
            with self.assertRaises(ValueError):
                batch(draft | dict(reviewer=''))
            Path('install.json').write_text(json.dumps(self.config | dict(profiles=dict(minimal='Small?'))))
            with self.assertRaisesRegex(ValueError, 'simplify'):
                batch(draft)

    def test_title_and_default_questions(self):
        for kind in ('feat', 'fix', 'simplify', 'refactor', 'chore', 'docs'):
            item = resolve(self.config, self.request | dict(title=f'{kind}(ui): action'))
            q1 = 'Smaller?' if kind in ('simplify', 'refactor') else 'Small?'
            self.assertEqual(item['questions'], [q1, 'Works?'])
        override = self.request | dict(profile='minimal', questions=['Exact acceptance?'], manual=False)
        item = resolve(self.config, override)
        self.assertEqual(item['questions'], ['Small?', 'Exact acceptance?'])
        self.assertFalse(item['manual'])
        for title in ('random(ui): action', 'feat(other): action', 'fix: action', 'docs(ui): '):
            with self.subTest(title=title), self.assertRaises(ValueError):
                resolve(self.config, self.request | dict(title=title))

    def test_private_score_shape(self):
        self.assertEqual(numeric_score('{"score": 0}'), 0)
        for invalid in (True, float('inf')):
            with self.assertRaises(ValueError):
                numeric_score(json.dumps(dict(score=invalid)))

    def test_replay_only_feature_and_reject_unreviewed_change(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            git('.', 'init', '-q', '-b', 'main')
            git('.', 'config', 'user.name', 'Test')
            git('.', 'config', 'user.email', 'test@example.org')

            def commit(name):
                Path(name).write_text(name)
                git('.', 'add', name)
                git('.', 'commit', '-qm', name)
                return sha()

            original = commit('initial')
            commit('retired')
            git('.', 'switch', '-qc', 'feature')
            approved = commit('accepted')
            git('.', 'switch', '-qc', 'rewritten', original)
            upstream = commit('published')
            git('.', 'switch', '-q', 'feature')
            result = replay('.', approved, upstream)
            self.assertFalse(Path('retired').exists())
            self.assertEqual(git('.', 'rev-parse', result + '^'), upstream)
            self.assertEqual(replay('.', approved, upstream), result)
            check_delta(dict(scope=['accepted'], title='accepted'), result)
            with self.assertRaisesRegex(ValueError, 'subject'):
                check_delta(dict(scope=['accepted'], title='different'), result)
            Path('accepted').write_text('unreviewed')
            with self.assertRaises(ValueError):
                clean('.')
            git('.', 'commit', '--amend', '-qam', 'changed')
            with self.assertRaises(ValueError):
                replay('.', approved, upstream)
