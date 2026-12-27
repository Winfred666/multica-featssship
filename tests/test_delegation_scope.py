from contextlib import chdir
import json
import os
from unittest.mock import patch

from test_workflow import MULTICA, WorkflowFixture
from exp_layout import MAP, check_pairs
from featssship import DELEGATION_KEY, config_ref, feature_config, link_config, request_config


class DelegationScopeTests(WorkflowFixture):
    def test_dev_only(self):
        self.install()
        self.assertNotIn('exp_enabled', self.read_answers())
        self.check_handoff([])

    def test_mixed_installation(self):
        config = self.read_answers()
        inherited = dict(solution='solution/stale', data={'rev': 'old/'}, scripts={}, results={},
                         sandbox={}, pipeline='model.py', require_pipeline=True)
        config['directions'].append(dict(name='trial', type='exp', experiment=inherited))
        self.write_answers(config)
        self.install()
        self.assertTrue(self.read_answers()['exp_enabled'])
        (self.repo / 'benchmark/scripts/rev/ranking').mkdir()
        paths = self.experiment_paths("""#!/usr/bin/env python3
import os, sys
from pathlib import Path
assert Path(os.environ['BENCH_DATA']) == Path.cwd() / 'benchmark/data/rev/ranking'
variant = Path(sys.argv[1])
assert variant.is_absolute() and variant.name in ('first', 'second') and (variant / 'score').read_text() == '0'
assert sys.argv[2:] == ['--mode', 'a b', '', '--mode', 'c']
""", 'ranking/score.py')
        paths['args'].extend(['--mode', 'a b', '', '--mode', 'c'])
        trial = dict(direction='trial', module='Ranking', request='Measure the variant.', experiment=paths)
        self.check_handoff([dict(trial, name='first', action='score'), dict(trial, name='second', action='rank', sandbox={})])

    def check_handoff(self, experiments):
        scope = 'Edit the greeting in message.txt. Keep the sign-off unchanged.'
        main, _, name, env, path = self.start_batch([
            dict(direction='message', name='default', request='Fix spelling.'),
            dict(direction='message', name='greeting', request='Update greeting.', scope=scope),
            *experiments])
        draft = json.loads(path.read_text())
        draft['issues'][0]['experiment'] = {'sandbox': {}}
        draft['issues'][1]['sandbox'] = draft['resolved'][1]['sandbox'] = {'deny_paths': ['message.txt']}
        path.write_text(json.dumps(draft))
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        self.confirm(name, env)
        children = {config_ref(row, DELEGATION_KEY)['index']: row for row in self.db()['issues'].values()
                    if row.get('parent_issue_id') == main['id']}
        published = self.document(children[0], DELEGATION_KEY)
        for item in published['issues'] + published['resolved']:
            self.assertNotIn('exp_enabled', item)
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
                for document in (draft, published):
                    for entry in (document['issues'][index], document['resolved'][index]):
                        self.assertEqual(entry['experiment'], item['experiment'])
                        self.assertFalse({'sandbox', 'scope'} & entry.keys())
                binding = feature_config(children[index])
                self.assertEqual(binding['scope'], f"solution/{item['name']}/")
                self.assertEqual(binding['experiment'], dict(item['experiment'], pipeline='model.py', require_pipeline=True))
                self.assertIn('Scope: ' + binding['scope'], children[index]['description'])
                self.assertNotIn('--public', children[index]['description'])

    def test_existing_child_follows_main_installer_attachment(self):
        main, _, _, env, child = self.manual_child(exp=True)
        tree = self.repo / '.git/featsship' / child['id']
        commit = child['metadata']['git_base_commit']
        settings = self.read_answers()
        del settings['exp_enabled']
        self.write_answers(settings)
        latest = self.db()['issues'][self.ids['installer']]['attachments'][-1]['id']
        with chdir(tree), patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, 'nonempty list'):
                check_pairs(tree, commit, child)
            link_config(main['id'], dict(config_ref(main), attachment_id=latest))
            check_pairs(tree, commit, child)

    def test_dev_only_publishes_with_unrelated_invalid_map(self):
        main, _, _, env, child = self.manual_child()
        tree = self.repo / '.git/featsship' / child['id']
        skill = 'multica-featssship-develop-review'
        run = (MULTICA, 'sop', 'run', skill)
        self.call(*run, cwd=tree, env=env)
        (tree / MAP).write_text('unrelated')
        self.call('git', 'add', MAP, cwd=tree)
        self.call('git', 'commit', '-m', child['title'], cwd=tree)
        self.call(*run, 'submit', '--summary', 'Add file', '--changes', json.dumps({MAP: 'Unrelated file.'}), cwd=tree, env=env)
        env['MULTICA_AGENT_ID'] = config_ref(main)['installed_reviewer_id']
        result = self.call(*run, 'approve', '--report', self.review_report(env, skill), cwd=tree, env=env)
        self.assertEqual(json.loads(result.stdout)['status'], 'manual_approve')
        command, actor = self.batch_callback(skill, env, 'final_approve')
        self.assertEqual(json.loads(self.call(*command, cwd=tree, env=actor).stdout)['status'], 'done')
        self.assertEqual(self.call('git', 'show', 'main:' + MAP, cwd=self.remote).stdout, 'unrelated')

    def test_reviewer_checks_declared_pairs_before_approval_and_publication(self):
        main, _, _, env, child = self.manual_child(exp=True)
        tree = self.repo / '.git/featsship' / child['id']
        skill = 'multica-featssship-develop-review'
        run = (MULTICA, 'sop', 'run', skill)
        self.call(*run, cwd=tree, env=env)
        rows = [dict(benchmark='benchmark/scripts/rev/check', solution='solution/' + name) for name in ('one', 'two')]
        entry = self.repo / rows[0]['benchmark']
        script = """#!/bin/sh
echo "$BENCH_DEBUG ${1##*/}" >> "$HOME/runs"
echo private-output
echo private-error >&2
test "$BENCH_DEBUG" = 1 && grep -qx ready "$1/input" || exit 10
"""
        entry.write_text(script)
        entry.chmod(0o755)
        manifest = tree / MAP
        for row in rows:
            folder = tree / row['solution']
            folder.mkdir()
            (folder / 'input').write_text('ready')
        broken = tree / 'solution/two/input'
        broken.write_text('broken')
        changes = {path: 'Connect the pair.' for path in (manifest.name, 'solution/one/input', 'solution/two/input')}
        runs = self.base / 'runs'

        def submit(*flags):
            env['MULTICA_AGENT_ID'] = child['assignee_id']
            self.call('git', 'add', *changes, cwd=tree)
            self.call('git', 'commit', *flags, '-m', child['title'], cwd=tree)
            self.call(*run, 'submit', '--summary', 'Connect', '--changes', json.dumps(changes), cwd=tree, env=env)
            env['MULTICA_AGENT_ID'] = config_ref(main)['installed_reviewer_id']
            return (*run, 'approve', '--report', self.review_report(env, skill))

        manifest.unlink()
        for data, message in ((None, manifest.name), ([], 'nonempty list'),
                              ([rows[0], dict(rows[1], extra=True)], 'row 2 needs exactly benchmark and solution')):
            if data is not None:
                manifest.write_text(json.dumps(data))
            approve = submit() if data is None else submit('--amend')
            failure = json.loads(self.call(*approve, cwd=tree, env=env, ok=False).stdout)
            self.assertEqual(failure['status'], 'review')
            self.assertIn(message, failure['error']['message'])
            self.call(*run, 'rework', '--finding', 'Fix the map.', cwd=tree, env=env)
        manifest.write_text(json.dumps(rows))
        approve = submit('--amend')
        self.assertFalse(runs.exists())
        result = self.call(*approve, cwd=tree, env=env, ok=False)
        self.assertNotIn('private-', result.stdout + result.stderr)
        failure = json.loads(result.stdout)
        self.assertEqual(failure['status'], 'review')
        self.assertIn('solution/two exited 10', failure['error']['message'])
        self.assertIn('absolute solution path', failure['error']['message'])
        self.call(*run, 'rework', '--finding', 'Fix the input.', cwd=tree, env=env)
        broken.write_text('ready')
        approve = submit('--amend')
        entry.write_text('#!/bin/sh\nexec sleep 3\n')
        timeout = self.call(*approve, cwd=tree, env=dict(env, BENCH_DEBUG_TIMEOUT='0.1'), ok=False)
        self.assertEqual(json.loads(timeout.stdout)['error']['message'].count('timed out after 0.1s'), 2)
        self.assertIn('absolute solution path', timeout.stdout)
        entry.chmod(0o644)
        denied = self.call(*approve, cwd=tree, env=env, ok=False)
        self.assertIn('execute permission', denied.stdout)
        entry.unlink()
        missing = json.loads(self.call(*approve, cwd=tree, env=env, ok=False).stdout)
        self.assertEqual(missing['status'], 'review')
        message = missing['error']['message']
        self.assertIn('offline BENCH_DEBUG=1 connectivity check (not scoring)', message)
        self.assertIn(rows[0]['benchmark'] + ' on solution/one', message)
        self.assertIn('Restore the mapped ignored Reviewer executable in the project checkout', message)
        self.assertIn('retry approval', message)
        self.assertNotIn('Errno', message)
        entry.write_text(script)
        entry.chmod(0o755)
        self.assertEqual(json.loads(self.call(*approve, cwd=tree, env=env).stdout)['status'], 'manual_approve')
        base = self.call('git', 'rev-parse', 'main', cwd=self.remote).stdout
        entry.write_text('#!/usr/bin/env python3\nimport deleted_comparison\n')
        command, actor = self.batch_callback(skill, env, 'final_approve')
        result = self.call(*command, cwd=tree, env=actor)
        self.assertEqual(json.loads(result.stdout)['status'], 'integration_error')
        self.assertEqual(self.call('git', 'rev-parse', 'main', cwd=self.remote).stdout, base)
        self.assertEqual(self.call('git', 'rev-parse', 'main').stdout, base)
        entry.write_text(script)
        result = self.call(*run, 'environment_repaired', cwd=tree, env=env)
        self.assertEqual(json.loads(result.stdout)['status'], 'done')
        self.assertEqual(runs.read_text().splitlines(), ['1 one', '1 two'] * 3)
