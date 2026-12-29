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
from exp_layout import MAP, link_benchmarks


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

    def git(self, *args, cwd=None):
        return self.call('git', *args, cwd=cwd).stdout.strip()

    def test_first_commit_and_main_map(self):
        self.repo.rename(self.base / 'seed')
        self.remote.rename(self.base / 'seed.git')
        self.git('init', '--bare', '-b', 'main', self.remote, cwd=self.base)
        self.git('clone', self.remote, self.repo, cwd=self.base)
        self.write_answers(dict(self.read_answers(), directions=[self.trial]))
        self.install()
        self.assertEqual(self.git('rev-list', '--count', 'main'), '1')
        self.assertEqual(json.loads(self.git('show', 'HEAD:bench_solution_maps.json')), [])
        self.git('check-ignore', 'benchmark/results/rev/nested/diagram.svg')
        *_, draft = self.start_batch([{}])
        self.assertEqual(json.loads(draft.read_text())['issues'][0]['experiment'], {'benchmark_rev': '', 'benchmark_dev': '', 'solution': ''})

    def test_untrack_local_benchmarks_without_changing_their_files(self):
        local = ('data/dev/item', 'data/common/sample', 'data/rev/input', 'data/other', 'scripts/rev/nested/run.py',
                 'scripts/dev/caller', 'scripts/common/check', 'scripts/helper.py', 'results/rev/output')
        shared = ('results/public/chart',)
        for name in (*local, *shared):
            path = self.repo / 'benchmark' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture')
        old = self.repo / 'featssship.exp.json'
        old.write_text('{"issues": []}\n')
        self.git('add', 'benchmark', old)
        self.git('commit', '-m', 'Existing benchmarks')
        sample = self.repo / 'benchmark/data/common/sample'
        sample.write_text('local edits')
        self.write_answers(dict(self.read_answers(), directions=[self.trial]))
        self.install()
        self.assertFalse(old.exists())
        self.assertEqual(sample.read_text(), 'local edits')
        for name in local:
            path = 'benchmark/' + name
            self.assertTrue((self.repo / path).is_file())
            self.git('check-ignore', path)
        self.assertEqual(self.git('ls-files', 'benchmark').splitlines(), sorted('benchmark/' + name for name in shared))
        self.assertEqual(self.git('status', '--porcelain'), '')

    @unittest.skipUnless(shutil.which('bwrap'), 'Requires Bubblewrap')
    def test_developer_and_reviewer_access(self):
        python = self.python_project()
        self.write_answers(dict(self.read_answers(), directions=[self.trial]))
        self.install()
        self.assertNotIn('sandbox', self.read_answers())
        entry = 'benchmark/scripts/rev/rank.py'
        checker = 'benchmark/check.py'
        scope = 'solution/ranking/chosen'
        base = self.repo / 'benchmark/CADBench/Inference/_base.py'
        base.parent.mkdir(parents=True)
        base.write_text("from CADBench.Processing import read_score\n")
        (base.parents[1] / 'Processing.py').write_text("def read_score(path): return (path / 'score').read_text()\n")
        self.assertFalse((self.repo / 'benchmark/scripts/common').exists())
        sample = 'benchmark/data/common/score'
        private = 'benchmark/data/rev/rank/input'
        result = 'benchmark/results/rev/output'
        (self.repo / sample).write_text('pass')
        (self.repo / private).parent.mkdir()
        (self.repo / private).write_text('pass')
        (self.repo / result).write_text('fixture')
        (self.repo / checker).write_text(f"""from pathlib import Path
import os, sys, tree_sitter
from importlib.metadata import version
from CADBench.Inference._base import read_score
venv = Path({str(python.parents[1])!r})
assert sys.prefix == os.environ['VIRTUAL_ENV'] == str(venv)
assert Path(sys.executable).parent == venv / 'bin'
assert Path(tree_sitter.__file__).is_relative_to(venv) and version('tree-sitter') == '0.25.2'
sys.exit(0 if read_score(Path(sys.argv[1])) == Path('benchmark/data/common/score').read_text() else 23)
""")
        others = ('solution/ranking/baseline', 'solution/ranking/sibling', 'solution/other')
        for folder in (scope, *others):
            (self.repo / folder).mkdir(parents=True)
            (self.repo / folder / 'score').write_text('pass')
        public = 'benchmark/scripts/dev/rank.py'
        (self.repo / public).write_text('#!/bin/sh\nexec python3 benchmark/check.py "$@"\n')
        (self.repo / public).chmod(0o755)
        (self.repo / MAP).write_text(json.dumps([dict(benchmark_rev=entry, benchmark_dev=public, solution=scope)]))
        self.git('add', 'benchmark', 'solution', MAP)
        self.git('commit', '-m', 'Shared public fixture')
        tree = self.repo / '.git/featsship/trial'
        self.git('worktree', 'add', '-b', 'trial', tree)
        link_benchmarks(tree)
        other = self.base / 'other'
        self.git('worktree', 'add', '-b', 'other', other)
        for name in ('dev', 'common', 'preview', 'rev'):
            directory = other / 'nested' / name
            directory.mkdir(parents=True)
            (directory / 'input').write_text(name)
        (other / 'alias').symlink_to(other / 'nested/rev')
        provider = self.base / 'provider'
        provider.mkdir()
        (provider / 'input').write_text('fixture')
        (other / 'rev').symlink_to(provider)
        (self.base / 'rev').mkdir()
        (self.base / 'rev/input').write_text('fixture')
        (other / 'linked').symlink_to(self.base / 'rev')
        shared = self.base / 'shared'
        for name in ('deep/rev', 'dev'):
            (shared / name).mkdir(parents=True)
            (shared / name / 'input').write_text(name)
        (other / 'shared').symlink_to(shared)
        (shared / 'back').symlink_to(other)
        (other / sample).parent.mkdir(parents=True)
        (other / sample).write_text('pass')
        (self.repo / entry).write_text("""#!/usr/bin/env python3
from pathlib import Path
import os, sys
assert 'BENCH_DEBUG' not in os.environ
from CADBench.Inference._base import read_score
solution = Path(sys.argv[1])
assert list((Path.cwd() / 'solution').rglob('score')) == [solution / 'score']
assert not Path('benchmark/untracked.py').exists()
assert sys.argv[2:] == ['--mode', 'a b', '', '--mode', 'c']
if read_score(solution) != (Path(os.environ['BENCH_DATA']) / 'input').read_text():
    sys.exit(10)
Path('benchmark/results/rev/output').write_text('measured')
""")
        (self.repo / entry).chmod(0o755)
        self.env['BENCH_DEBUG'] = '1'
        self.assertEqual(self.git('status', '--porcelain', cwd=tree), '')
        score = self.repo / '.agents/skills/multica-featssship-devrev-split'
        run = [python, '-E', score / 'exp_layout.py', '--public-python', scope]
        (self.base / 'bin/python3').write_text('#!/bin/sh\nexit 42\n')
        (self.base / 'tree_sitter.py').write_text('raise ImportError("shadow")')
        self.env['PYTHONPATH'] = str(self.base)
        with patch.dict(os.environ, self.env, clear=True):
            run_test(tree, dict(tech_stack='python', test_command=f'env -u PYTHONPATH python3 -B {checker} {scope}'))
            run_test(tree, dict(tech_stack='python', test_command=f'PYTHONWARNINGS=error "python3" -B {checker} {scope}'))
        self.call(*run, 'python3', '-B', checker, tree / scope, cwd=tree)
        self.call(*run, 'python3', '-B', '-c', 'from CADBench.Inference._base import read_score', cwd=tree)
        self.call(*run, 'sh', '-ec', 'echo "raise SystemExit(1)" > "$1"; echo fail > "$2/score"',
                  'dev', base.relative_to(self.repo), scope, cwd=tree)
        for name in ('dev', 'common', 'preview'):
            self.assertEqual(self.call(*run, 'cat', other / 'nested' / name / 'input', cwd=tree).stdout, name)
        self.assertEqual(self.call(*run, 'cat', other / 'shared/dev/input', cwd=tree).stdout, 'dev')
        for file in (other / 'nested/rev/input', other / 'alias/input', other / 'rev/input',
                     provider / 'input', other / 'linked/input', other / 'shared/deep/rev/input', other / scope / 'score'):
            self.assertTrue(file.is_file())
            self.assertIn('No such file', self.call(*run, 'cat', file, cwd=tree, ok=False).stderr)
        for root in (self.repo, tree, other):
            self.assertIn('Read-only file system', self.call(*run, 'touch', root / sample, cwd=tree, ok=False).stderr)
        for root in (self.repo, tree):
            for name in (entry, private, result, *(path + '/score' for path in others)):
                self.assertIn('No such file', self.call(*run, 'cat', root / name, cwd=tree, ok=False).stderr)
        self.git('commit', '-am', 'Fail the public fixture', cwd=tree)
        (tree / 'benchmark/untracked.py').touch()
        (tree / scope / 'score').write_text('pass')
        code = """import sys
from pathlib import Path
from unittest.mock import Mock, patch
from exp_layout import run_pair
with patch.dict(sys.modules, sop=Mock()):
    from score import evaluate
for commit, passed in [('HEAD^', True), ('HEAD', False)]:
    state = dict(base='HEAD^', commit=commit, worktree=sys.argv[1])
    pair = dict(benchmark_rev=sys.argv[2], benchmark_dev=sys.argv[4], args=[sys.argv[3], '--mode', 'a b', '', '--mode', 'c'])
    try:
        run_pair(Path(sys.argv[1]), state['base'], pair, sys.argv[3], commit=commit, mode='dev')
    except ValueError as error:
        assert not passed and 'exited 23' in str(error), error
    else:
        assert passed
    assert evaluate(dict(state=state, binding=dict(scope=sys.argv[3], experiment=pair))) is passed
"""
        self.call(python, '-c', code, tree, entry, scope, public, cwd=score)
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
        self.assertNotIn('sandbox', self.read_answers())


if __name__ == '__main__':
    unittest.main()
