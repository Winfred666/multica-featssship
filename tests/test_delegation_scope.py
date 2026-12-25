from contextlib import chdir
import json
import os
from unittest.mock import patch

from test_workflow import MULTICA, WorkflowFixture
from exp_layout import POLICY
from featssship import DELEGATION_KEY, config_ref, feature_config, request_config


class DelegationScopeTests(WorkflowFixture):
    def test_dev_only(self):
        self.install()
        self.check_handoff([])

    def test_mixed_installation(self):
        config = self.read_answers()
        config['directions'].append(dict(name='trial', type='exp'))
        self.write_answers(config)
        self.install()
        trial = dict(direction='trial', module='Ranking', request='Measure the variant.', experiment=self.experiment_paths())
        self.check_handoff([dict(trial, name='first', action='score'), dict(trial, name='second', action='rank', sandbox=POLICY)])

    def check_handoff(self, experiments):
        scope = 'Edit the greeting in message.txt. Keep the sign-off unchanged.'
        main, _, name, env, path = self.start_batch([
            dict(direction='message', name='default', request='Fix spelling.'),
            dict(direction='message', name='greeting', request='Update greeting.', scope=scope),
            *experiments])
        draft = json.loads(path.read_text())
        draft['issues'][0]['experiment'] = {'sandbox': POLICY}
        draft['issues'][1]['sandbox'] = draft['resolved'][1]['sandbox'] = {'deny_paths': ['message.txt']}
        path.write_text(json.dumps(draft))
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        self.confirm(name, env)
        children = {config_ref(row, DELEGATION_KEY)['index']: row for row in self.db()['issues'].values()
                    if row.get('parent_issue_id') == main['id']}
        published = self.document(children[0], DELEGATION_KEY)
        with chdir(self.repo), patch.dict(os.environ, self.env, clear=True):
            for index, expected in enumerate(('message.txt', scope)):
                resolved = published['resolved'][index]
                for settings in (published['issues'][index], resolved):
                    self.assertNotIn('sandbox', settings)
                    self.assertNotIn('sandbox', settings.get('experiment', {}))
                self.assertEqual(resolved['scope'], expected)
                self.assertIn('Scope: ' + expected, children[index]['description'])
                self.assertEqual(feature_config(children[index]), resolved)
                self.assertEqual(request_config(draft, index=index), resolved)
                if experiments:
                    self.assert_benchmark_links(self.repo / '.git/featsship' / children[index]['id'])
            for index, item in enumerate(experiments, start=2):
                resolved = published['resolved'][index]
                self.assertEqual(resolved['scope'], f"solution/{item['name']}/")
                policy = dict(POLICY, solution_only=resolved['scope'])
                for document in (draft, published):
                    self.assertEqual(document['issues'][index]['sandbox'], policy)
                    self.assertEqual(document['resolved'][index]['sandbox'], policy)
                self.assertIn('Scope: ' + resolved['scope'], children[index]['description'])
                self.assertNotIn('--public', children[index]['description'])
                self.assertEqual(feature_config(children[index]), resolved)
