import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
from test_workflow import ROOT, WorkflowFixture
from install import DUTIES, ROLE_DEFAULTS, agent, role_tools
from featssship import config_ref
from exp_layout import prepare_public


class RoleToolsTests(unittest.TestCase):
    def test_remote_defaults_do_not_install_on_wrong_host(self):
        issue = {'assignee_id': 'installer'}
        with patch('install.cli', return_value={'runtime_id': 'local'}), patch('install.provision') as provision:
            with self.assertRaisesRegex(ValueError, 'remote runtime other'):
                role_tools('developer', {'runtime_id': 'other'}, issue)
            self.assertEqual(role_tools('developer', {'runtime_id': 'other', 'mcp_config': {}}, issue), {})
            provision.assert_not_called()

    def test_assigned_codegraph_and_saved_context7_need_only_instructions(self):
        context7 = ROLE_DEFAULTS['developer']['mcp_config']['mcpServers']['context7']
        worker = dict(id='dev', runtime_id='remote', instructions='', description='Keep',
                      mcp_config={'mcpServers': {'context7': context7}})
        with patch('install.cli', side_effect=[[{'name': 'codegraph'}], {}]) as cli, patch('install.provision') as provision:
            agent('developer', {'instructions': 'Read the guide'}, {}, worker)
            provision.assert_not_called()
            cli.assert_called_with('agent', 'update', 'dev', '--instructions', 'Read the guide', input=None)

    def test_partial_setup_merges_only_missing_tools_and_empty_fields(self):
        saved = {'other': True, 'mcpServers': {'codegraph': {'command': 'mine'}, 'custom': {}}}
        worker = dict(id='dev', runtime_id='local', instructions='Keep', description='', mcp_config=saved,
                      model='existing', thinking_level='')
        resolved = {'context7': {'command': 'local-context7'}}
        with patch('install.cli', side_effect=[[], {'runtime_id': 'local'}, {}]) as cli, \
                patch('install.provision', return_value=resolved) as provision:
            agent('developer', {'model': 'new', 'thinking_level': 'high'}, {'assignee_id': 'installer'}, worker)
            self.assertEqual(list(provision.call_args.args[1]), ['context7'])
            self.assertEqual(cli.call_args.args, ('agent', 'update', 'dev', '--description', DUTIES['developer'],
                                                  '--thinking-level', 'high', '--mcp-config-stdin'))
            self.assertEqual(json.loads(cli.call_args.kwargs['input']),
                             {'other': True, 'mcpServers': saved['mcpServers'] | resolved})


class ReusedInstallationTests(WorkflowFixture):
    def test_all_roles_configured_without_local_tool_runtime(self):
        db, config = self.db(), self.read_answers()
        for role in ('delegator', 'developer', 'reviewer'):
            config[role]['id'] = role
            db['agents'][role] = dict(db['agents'][self.ids['main']], id=role, runtime_id='remote',
                                      instructions='Keep', description='Keep',
                                      mcp_config=ROLE_DEFAULTS.get(role, {}).get('mcp_config'))
        self.db_path.write_text(json.dumps(db))
        self.write_answers(config)
        self.install()
        result = self.db()
        state = config_ref(result['issues'][self.ids['installer']], 'sop.multica-featssship-installation')
        self.assertIsNone(state['runtime_path'])
        self.assertFalse([c for c in result['calls'] if c[0] == 'agent' and c[1] in ('create', 'update')])


class ExperimentInstallationTests(WorkflowFixture):
    trial = dict(name='trial', type='exp', questions=['Better?'])
    template = 'featssship.exp.json'
    policy = dict(read_only_paths=['benchmark/data/dev/', 'benchmark/scripts/dev/',
                                   'benchmark/data/common/', 'benchmark/scripts/common/'],
                  deny_paths=['benchmark/data/rev/', 'benchmark/scripts/rev/', 'benchmark/results/rev/'])

    def git(self, *args, cwd=None):
        return self.call('git', *args, cwd=cwd).stdout.strip()

    def test_first_commit_and_main_template(self):
        self.repo.rename(self.base / 'seed')
        self.remote.rename(self.base / 'seed.git')
        self.git('init', '--bare', '-b', 'main', self.remote, cwd=self.base)
        self.git('clone', self.remote, self.repo, cwd=self.base)
        self.write_answers(dict(self.read_answers(), directions=[self.trial]))
        self.install()
        self.assertEqual(self.git('rev-list', '--count', 'main'), '1')
        item, = json.loads(self.git('show', 'HEAD:' + self.template))['issues']
        self.assertEqual(item['sandbox'], self.policy)
        self.assertEqual(item['experiment']['solution'], 'solution/')
        for key in ('test_entry', 'solution_template'):
            self.assertEqual(item['experiment'][key], '')
        self.git('check-ignore', item['experiment']['results']['rev'] + 'nested/diagram.svg')
        *_, draft = self.start_batch([item])
        self.assertEqual(json.loads(draft.read_text())['resolved'][0]['type'], 'exp')

    def released_installer(self, revision):
        upstream, source = self.base / 'upstream', self.base / 'source'
        self.git('clone', '--no-checkout', ROOT, upstream)
        self.git('checkout', '-B', 'main', revision, cwd=upstream)
        self.git('clone', upstream, source)
        self.installer_package = self.repo / '.agents/skills/multica-featssship-installation'
        self.call(sys.executable, '-c', "from packages import build; import sys; build('installation', sys.argv[1])",
                  self.installer_package, cwd=source / 'installation')
        self.install()
        for folder in ('installation', 'delegation'):
            shutil.copytree(ROOT / folder, upstream / folder, dirs_exist_ok=True)
        self.git('add', 'installation', 'delegation', cwd=upstream)
        self.git('commit', '-m', 'Release EXP installer', cwd=upstream)
        return upstream

    def test_first_exp_update_from_released_installer(self):
        upstream = self.released_installer('af1aad9')
        self.assertNotIn('sandbox', self.read_answers())
        self.assertFalse((self.repo / self.template).exists())

        trial = dict(self.trial, scope='solution/', test_command='judge')
        changes = json.dumps(dict(directions=[*self.read_answers()['directions'], trial]))
        patch = subprocess.check_output([sys.executable, upstream / 'installation/exp_layout.py'],
                                        input=changes, text=True, env=self.env)
        self.assertNotIn('Update stopped', self.installer('update', '--patch', patch)['instruction'])
        self.assertEqual(self.read_answers()['sandbox'], self.policy)
        self.assertEqual(json.loads(self.git('show', 'HEAD:' + self.template))['issues'][0]['sandbox'], self.policy)
        main, *_, draft = self.start_batch([{'direction': 'trial'}])
        batch = json.loads(draft.read_text())
        self.assertEqual(batch['resolved'][0]['sandbox'], self.policy)
        self.assertEqual(batch['issues'][0]['experiment'], dict(test_entry='', solution_template=''))
        head = self.git('rev-parse', 'HEAD')
        self.assertNotIn('Update stopped', self.installer('update')['instruction'])
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(set(self.db()['issues']), {main['id'], self.ids['installer']})
        self.assertIn('Bubblewrap', self.installer('update', '--patch', '{"sandbox":{"deny_paths":[]}}')['instruction'])

    @unittest.skipUnless(shutil.which('bwrap'), 'Requires Bubblewrap')
    def test_fresh_checker_access(self):
        self.write_answers(dict(self.read_answers(), directions=[self.trial]))
        self.install()
        self.check_access(json.loads((self.repo / self.template).read_text())['issues'][0])

    @unittest.skipUnless(shutil.which('bwrap'), 'Requires Bubblewrap')
    def test_upgrade_checker_access(self):
        self.write_answers(dict(self.read_answers(), directions=[self.trial]))
        self.released_installer('b7a18ae')
        template = self.repo / self.template
        old = json.loads(template.read_text())
        item, = old['issues']
        self.assertIn('benchmark/scripts/rev/', item['sandbox']['deny_paths'])
        item['experiment']['test_entry'] = 'benchmark/scripts/rev/ranking/score.py'
        template.write_text(json.dumps(old))
        self.git('commit', '-am', 'Choose a checker')
        self.assertNotIn('Update stopped', self.installer('update')['instruction'])
        head = self.git('rev-parse', 'HEAD')
        self.assertNotIn('Update stopped', self.installer('update')['instruction'])
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        migrated, = json.loads(self.git('show', 'HEAD:' + self.template))['issues']
        self.assertEqual(migrated['experiment']['test_entry'], item['experiment']['test_entry'])
        self.assertEqual(migrated['sandbox'], self.policy)
        self.assertEqual(self.read_answers()['sandbox'], self.policy)
        self.check_access(item)

    def check_access(self, item):
        entry = 'benchmark/scripts/rev/rank.py'
        checker = 'benchmark/scripts/common/ranking/check.py'
        helper = 'benchmark/scripts/common/ranking/helper.py'
        sample = 'benchmark/data/common/score'
        (self.repo / checker).parent.mkdir()
        (self.repo / sample).write_text('pass')
        (self.repo / helper).symlink_to('shared.py')
        (self.repo / helper).write_text("from pathlib import Path\nexpected = Path(__file__).parents[3] / 'data/common/score'\n")
        (self.repo / checker).write_text("""from helper import expected
from pathlib import Path
import sys
sys.exit(0 if (Path(sys.argv[1]) / 'score').read_text() == expected.read_text() else 23)
""")
        (self.repo / entry).write_text("""from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parents[1] / 'common/ranking'))
import check
""")
        (self.repo / 'solution/score').write_text('pass')
        self.git('add', 'benchmark', 'solution')
        self.git('commit', '-m', 'Shared public fixture')
        tree = self.repo / '.git/featsship/trial'
        self.git('worktree', 'add', '-b', 'trial', tree)
        prepare_public(tree)
        self.assertFalse((tree / entry).exists())
        self.assertNotEqual(self.call('sh', '-c', 'echo edit >> "$1"', 'dev', checker, cwd=tree, ok=False).returncode, 0)
        item['experiment']['test_entry'] = entry
        *_, draft = self.start_batch([item])
        config = json.loads(draft.read_text())
        for row in (config['issues'][0], config['resolved'][0]):
            self.assertEqual(row['sandbox'], self.policy)
            for key in ('data', 'scripts'):
                self.assertEqual(row['experiment'][key]['common'], 'benchmark/' + key + '/common/')
        skills = self.repo / '.agents/skills'
        launcher = skills / ('multica-featssship-' + self.ids['project'][:8]) / 'exp_layout.py'
        run = [sys.executable, launcher, '--public']
        for name in ('benchmark/data/rev/input', 'benchmark/results/rev/output'):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture')
        for root in (self.repo, tree):
            self.call(*run, sys.executable, checker, root / 'solution', cwd=root)
            for name in (checker, helper, sample):
                self.assertIn('Read-only file system', self.call(*run, 'touch', name, cwd=root, ok=False).stderr)
            for name in (entry, 'benchmark/data/rev/input', 'benchmark/results/rev/output'):
                self.assertIn('No such file', self.call(*run, 'cat', self.repo / name, cwd=root, ok=False).stderr)
        (tree / 'solution/score').write_text('fail')
        self.assertEqual(self.call(*run, sys.executable, checker, tree / 'solution', cwd=tree, ok=False).returncode, 23)
        (tree / helper).unlink()
        (tree / helper).write_text('raise SystemExit(0)')
        self.git('commit', '-am', 'Fail the public fixture and try to replace its helper', cwd=tree)
        score = skills / 'multica-featssship-devrev-split'
        code = """from score import evaluate
import sys
for commit, passed in [('HEAD^', True), ('HEAD', False)]:
    state = dict(base='HEAD^', commit=commit, worktree=sys.argv[1])
    binding = dict(scope='solution/', experiment=dict(test_entry=sys.argv[2]))
    assert evaluate(dict(state=state, binding=binding)) == passed
"""
        self.call(sys.executable, '-c', code, tree, entry, cwd=score)

    def test_refuse_hidden_conflicts_and_retry_after_repair(self):
        data = self.repo / 'benchmark/data'
        data.parent.mkdir()
        data.write_text('original')
        self.git('add', 'benchmark/data')
        self.git('commit', '-m', 'Existing file')
        data.rename(self.repo / 'original')
        sample = data / 'dev/sample'
        sample.parent.mkdir(parents=True)
        sample.write_text('pending')
        self.installer()
        self.installer('publish', '--patch', json.dumps(dict(directions=[self.trial])))
        self.assertIn('HEAD:benchmark/data', self.installer('confirm', ok=False)['error']['message'])
        self.assertFalse((self.repo / 'solution').exists())
        self.assertEqual(sample.read_text(), 'pending')
        self.git('add', 'benchmark/data', 'original')
        self.git('commit', '-m', 'Preserve existing file and install sample')
        self.installer('confirm')
        self.assertEqual(self.git('cat-file', '-t', 'HEAD:benchmark/data/rev'), 'tree')
        self.assertEqual(self.git('show', 'HEAD:original'), 'original')
        self.assertEqual(self.git('show', 'HEAD:benchmark/data/dev/sample'), 'pending')
        self.assertEqual(self.read_answers()['sandbox'], self.policy)


if __name__ == '__main__':
    unittest.main()
