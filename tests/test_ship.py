import json
from pathlib import Path
import tempfile
import unittest
from contextlib import chdir

from environment import git
from forms import resolve
from score import numeric_score
from ship import check_delta, clean, replay, sha


class Shipping(unittest.TestCase):
    def test_profile_and_override(self):
        config = dict(developer='default', reviewer='other', manual=True,
                      profiles=dict(minimal='Small?', simplify='Smaller?'),
                      directions=dict(ui=dict(developer='ui', questions=['Works?'], scope=['ui'], test='check')))
        request = dict(name='less', title='refactor(ui): reduce', request='reduce', manual=False,
                       questions=['Exact acceptance?'])
        item = resolve(config, request)
        self.assertEqual(item['questions'], ['Smaller?', 'Exact acceptance?'])
        self.assertEqual(item['developer'], 'ui')
        self.assertFalse(item['manual'])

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
            check_delta(dict(scope=['accepted']), result)
            Path('accepted').write_text('unreviewed')
            with self.assertRaises(ValueError):
                clean('.')
            git('.', 'commit', '--amend', '-qam', 'changed')
            with self.assertRaises(ValueError):
                replay('.', approved, upstream)
