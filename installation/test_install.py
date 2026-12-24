import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
from test_workflow import WorkflowFixture
from install import DUTIES, ROLE_DEFAULTS, agent, role_tools
from featssship import config_ref, test as run_test
from exp_layout import layout, link_benchmarks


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
    policy = dict(type='bubblewrap', role='developer', read_only_paths=['benchmark/data/'],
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

    def test_untrack_local_benchmarks_without_changing_their_files(self):
        local = ('data/dev/item', 'data/common/sample', 'data/rev/input', 'data/other', 'scripts/rev/nested/run.py', 'results/rev/output')
        shared = ('scripts/dev/caller', 'scripts/common/check', 'results/public/chart')
        for name in (*local, *shared):
            path = self.repo / 'benchmark' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture')
        markers = [self.repo / 'benchmark' / name / '.gitkeep' for name in
                   ('data', 'data/dev', 'data/common', 'data/rev', 'scripts/rev', 'results/rev')]
        for marker in markers:
            marker.touch()
        self.git('add', 'benchmark')
        self.git('commit', '-m', 'Existing benchmarks')
        sample = self.repo / 'benchmark/data/common/sample'
        sample.write_text('local edits')
        self.write_answers(dict(self.read_answers(), directions=[self.trial]))
        self.install()
        self.assertEqual(sample.read_text(), 'local edits')
        for marker in markers:
            self.assertFalse(marker.exists(), marker)
        for name in local:
            path = 'benchmark/' + name
            self.assertTrue((self.repo / path).is_file())
            self.git('check-ignore', path)
        self.assertEqual(self.git('ls-files', 'benchmark').splitlines(), sorted('benchmark/' + name for name in shared))
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_repair_ignored_placeholders(self):
        self.write_answers(dict(self.read_answers(), directions=[self.trial]))
        self.install()
        head = self.git('rev-parse', 'HEAD')
        benchmark = self.repo / 'benchmark'
        folders = [benchmark / name for name in ('data/rev', 'scripts/rev', 'results/rev')]
        for folder in folders:
            (folder / '.gitkeep').touch()
            self.git('check-ignore', folder / '.gitkeep')
        marker = benchmark / 'data/dev/.gitkeep'
        marker.write_text('keep')
        link = benchmark / 'data/common/.gitkeep'
        link.symlink_to(self.repo / 'solution/.gitkeep')
        (self.repo / 'message.txt').write_text('pending')
        self.git('add', 'message.txt')

        layout(self.repo, self.read_answers(), create=True)
        for folder in folders:
            self.assertEqual(list(folder.iterdir()), [])
        self.assertEqual(marker.read_text(), 'keep')
        self.assertTrue(link.is_symlink())
        self.git('ls-files', '--error-unmatch', 'solution/.gitkeep', 'benchmark/scripts/dev/.gitkeep',
                 'benchmark/scripts/common/.gitkeep')
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('status', '--porcelain'), 'M  message.txt')

    @unittest.skipUnless(shutil.which('bwrap'), 'Requires Bubblewrap')
    def test_developer_and_reviewer_access(self):
        python = self.python_project()
        self.write_answers(dict(self.read_answers(), directions=[self.trial]))
        self.install()
        self.assertEqual(self.read_answers()['sandbox'], self.policy)
        driver_dir = self.repo / 'benchmark/scripts/rev'
        (driver_dir / '.gitkeep').touch()
        layout(self.repo, self.read_answers(), create=True)
        self.assertEqual(list(driver_dir.iterdir()), [])
        entry = 'benchmark/scripts/rev/rank.py'
        checker = 'benchmark/scripts/common/check.py'
        sample = 'benchmark/data/common/score'
        private = 'benchmark/data/rev/input'
        result = 'benchmark/results/rev/output'
        (self.repo / sample).write_text('pass')
        (self.repo / private).write_text('pass')
        (self.repo / result).write_text('fixture')
        (self.repo / checker).write_text(f"""from pathlib import Path
import os, sys, tree_sitter
from importlib.metadata import version
venv = Path({str(python.parents[1])!r})
assert sys.prefix == os.environ['VIRTUAL_ENV'] == str(venv)
assert Path(sys.executable).parent == venv / 'bin'
assert Path(tree_sitter.__file__).is_relative_to(venv) and version('tree-sitter') == '0.25.2'
sys.exit(0 if (Path(sys.argv[1]) / 'score').read_text() == Path('benchmark/data/common/score').read_text() else 23)
""")
        (self.repo / 'solution/score').write_text('pass')
        self.git('add', 'benchmark', 'solution')
        self.git('commit', '-m', 'Shared public fixture')
        tree = self.repo / '.git/featsship/trial'
        self.git('worktree', 'add', '-b', 'trial', tree)
        link_benchmarks(tree)
        (self.repo / entry).write_text("""from pathlib import Path
import runpy, sys
assert (Path(sys.argv[1]) / 'score').read_text() == Path('benchmark/data/rev/input').read_text()
Path('benchmark/results/rev/output').write_text('measured')
runpy.run_path('benchmark/scripts/common/check.py')
""")
        layout(self.repo, self.read_answers(), create=True)
        link_benchmarks(tree)
        self.assert_benchmark_links(tree)
        self.assertEqual(self.git('status', '--porcelain', cwd=tree), '')
        score = self.repo / '.agents/skills/multica-featssship-devrev-split'
        run = [python, '-E', score / 'exp_layout.py', '--public-python']
        (self.base / 'bin/python3').write_text('#!/bin/sh\nexit 42\n')
        (self.base / 'tree_sitter.py').write_text('raise ImportError("shadow")')
        self.env['PYTHONPATH'] = str(self.base)
        with patch.dict(os.environ, self.env, clear=True):
            run_test(tree, dict(tech_stack='python', test_command=f'env -u PYTHONPATH python3 {checker} solution'))
            run_test(tree, dict(tech_stack='python', test_command=f'PYTHONWARNINGS=error "python3" {checker} solution'))
        self.call(*run, 'env', '-u', 'PYTHONPATH', 'python3', checker, tree / 'solution', cwd=tree)
        self.call(*run, 'python3', checker, tree / 'solution', cwd=tree)
        self.call(*run, 'sh', '-ec', 'echo "raise SystemExit(1)" > "$1"; echo caller > benchmark/scripts/dev/caller; '
                  'echo fail > solution/score', 'dev', checker, cwd=tree)
        for root in (self.repo, tree):
            self.assertIn('Read-only file system', self.call(*run, 'touch', root / sample, cwd=tree, ok=False).stderr)
            for name in (entry, private, result):
                self.assertIn('No such file', self.call(*run, 'cat', root / name, cwd=tree, ok=False).stderr)
        self.git('commit', '-am', 'Fail the public fixture', cwd=tree)
        code = """from score import evaluate
import sys
for commit, passed in [('HEAD^', True), ('HEAD', None)]:
    state = dict(base='HEAD^', commit=commit, worktree=sys.argv[1])
    binding = dict(scope='solution/', experiment=dict(test_entry=sys.argv[2]))
    assert evaluate(dict(state=state, binding=binding)) == passed
"""
        self.call(python, '-c', code, tree, entry, cwd=score)
        self.assertEqual((self.repo / result).read_text(), 'measured')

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
        self.assertTrue((data / 'rev').is_dir())
        self.assertEqual(self.git('show', 'HEAD:original'), 'original')
        self.assertEqual(sample.read_text(), 'pending')
        self.assertEqual(self.git('ls-files', 'benchmark/data'), '')
        self.assertEqual(self.read_answers()['sandbox'], self.policy)


if __name__ == '__main__':
    unittest.main()
