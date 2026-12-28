import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from guardrails import activate, hooks
from install import deploy
from packages import build, skill_name
from release import release, validate

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
import test_guardrails
import test_next_stage
from test_workflow import MULTICA, config_ref


class ReleaseTests(unittest.TestCase):
    def fixture(self, case):
        workspace = case()
        self.addCleanup(workspace.doCleanups)
        workspace.setUp()
        return workspace

    def test_release(self):
        release()

    def test_rejects_bypass_missing_rework_and_dead_ends(self):
        with tempfile.TemporaryDirectory() as directory:
            for role, before, after in (
                ('split-feature', "('submit', 'manual_approve')", "('submit', Workflow.FINISHED)"),
                ('split-feature', '        require_member_answer(context, state)', '        pass'),
                ('split-feature', "('rework', 'develop')", "('rework', 'integration')"),
                ('split-feature', "('cancel', Workflow.FINISHED)", "('cancel', 'develop')"),
                ('split-feature', "('integrate', 'merge_result')", "('integrate', Workflow.FINISHED)"),
                ('split-feature', "upstream = fetch()\n        git(repo, 'merge-base'", "upstream = commit\n        git(repo, 'merge-base'"),
                ('feature', "('approve', 'approval')", "('approve', 'final_approve')"),
                ('feature', 'if manual else', 'if False else'),
                ('feature', 'if manual_required(context):', 'if False:'),
                ('feature', "return {'phase': 'review'}", "return {'phase': 'done'}"),
                ('delegation', "('refresh', 'outer_decide')", "('refresh', FINISHED)"),
                ('installation', "('publish', 'outer_decide')", "('publish', 'finished')"),
            ):
                with self.subTest(role=role, change=after):
                    bundle = build(role, Path(directory) / role)
                    path = next(file for file in bundle.glob('*.py') if before in file.read_text())
                    source = path.read_text()
                    path.write_text(source.replace(before, after))
                    with self.assertRaisesRegex(ValueError, 'unreachable|transitions|terminal path|must route|bypassed'):
                        validate(role, bundle)

    def test_pre_push_checks_the_outgoing_commit_and_forwards_project_input(self):
        ws = self.fixture(test_next_stage.NextStageTests)
        repo = ws.source
        path = repo / 'delegation/split/devrev_split/controller.py'
        source = path.read_text()
        path.write_text(source.replace("('submit', 'manual_approve')", "('submit', 'manual_approve'), ('submit', Workflow.FINISHED)"))
        ws.git(repo, 'commit', '-am', 'Invalid extra shortcut')
        path.write_text(source)
        managed, active, project = hooks(repo)
        project_hook = project / 'pre-push'
        project_hook.write_text('#!/bin/sh\ncat > "$HOME/refs"\n')
        project_hook.chmod(0o755)
        activate(repo, managed, active, project, {})
        branch = 'HEAD:refs/heads/release'
        ws.git(repo, 'push', str(ws.remote), 'HEAD^:refs/heads/release')
        prior = ws.git(repo, 'rev-parse', 'HEAD^')
        self.assertIn(prior, (ws.base / 'refs').read_text())
        result = ws.call('git', 'push', str(ws.remote), branch, cwd=repo, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('unexpected transitions', result.stderr)
        self.assertEqual(ws.git(ws.remote, 'rev-parse', 'release'), prior)

    def test_incomplete_python_stops_before_install_and_update(self):
        ws = self.fixture(test_next_stage.NextStageTests)
        (ws.repo / 'pyproject.toml').write_text('[project]\nname="fixture"')
        self.assertIn('uv sync --locked', ws.installer(ok=False)['error']['message'])
        self.assertFalse(ws.binding.exists())
        python = ws.python_project()
        ws.install()
        package = next(python.parents[1].glob('lib/python*/site-packages/tree_sitter-*.dist-info'))
        package.rename(ws.base / 'missing')
        self.assertIn('uv sync --locked', ws.installer('update')['instruction'])
        self.assertFalse(package.exists())
        self.assertFalse((ws.source / '.git/FETCH_HEAD').exists())

    def test_downstream_hooks_use_shared_checker_and_keep_public_templates(self):
        ws = self.fixture(test_guardrails.GuardrailTests)
        (ws.repo / '.gitignore').write_text('!/.env.example\n!**/.env.template\n')
        ws.git('commit', '-am', 'Public examples')
        ws.git('push', 'origin', 'stable')
        skills = ws.repo / '.agents/skills'
        installer = build('installation', skills / skill_name('installation'))
        issue = dict(workspace_id='workspace', project_id='project')
        with patch('install.repo_root', return_value=ws.repo), patch('install.cli', return_value=issue):
            for _ in range(2):
                deploy(ws.config, issue, dict(issue, id='main', assignee_type='agent'), installer=installer)
        controller = skills / skill_name('split-feature') / 'controller.py'
        source = controller.read_text()
        controller.write_text('from itertools import missing_symbol\n' + source)
        self.assertIn('missing_symbol', ws.git('push', 'origin', 'HEAD:refs/heads/trial', rejects=True))
        controller.write_text(source.replace("on current main.', finish)", "on current main.', lambda args, context: {})"))
        self.assertIn('bypassed publication', ws.git('push', 'origin', 'HEAD:refs/heads/trial', rejects=True))
        self.assertFalse(ws.git('ls-remote', 'origin', 'refs/heads/trial'))
        (ws.repo / 'docs').mkdir()
        for name in ('.env.example', 'docs/.env.template', '.env.local', 'docs/.env.example'):
            (ws.repo / name).write_text('MODE=demo\n')
        ws.git('add', '.')
        self.assertEqual(ws.git('diff', '--cached', '--name-only').splitlines(), ['.env.example', 'docs/.env.template'])
        ws.git('hook', 'run', 'pre-commit')
        ws.git('add', '-f', '.env.local')
        self.assertIn('private path', ws.git('hook', 'run', 'pre-commit', rejects=True))
        ws.git('restore', '--staged', '.env.local')
        (ws.repo / '.env.example').write_text('api_key' + '=synthetic\n')
        ws.git('add', '.env.example')
        self.assertIn('credentials', ws.git('hook', 'run', 'pre-commit', rejects=True))

    def test_update_keeps_verification_and_reviewer_command(self):
        ws = self.fixture(test_next_stage.NextStageTests)
        python = ws.python_project()
        (ws.installer_package / 'project.py').write_text(
            f'import sys, tree_sitter\nassert sys.executable == {str(python)!r}\ndef install(repo, config): pass\n')
        verify = ws.base / 'verify.py'
        verify.write_text(f"import json, sys\nassert sys.prefix == {str(python.parents[1])!r}\nsettings = json.load(sys.stdin)\n"
                          "with open('../verified', 'a') as log: print(settings['main_issue_id'], file=log)\n")
        config = dict(ws.read_answers(), verify_command='PYTHONWARNINGS=error "python3" ../verify.py')
        config['directions'].append(dict(name='grid', type='exp', branch_prefix='feat/grid', scope='.', questions=['Improved?'],
                                         test_command='check-grid'))
        ws.write_answers(config)
        ws.install()
        self.assertEqual(ws.read_answers()['directions'][:-1], config['directions'])
        config = ws.read_answers()
        pair = json.loads(ws.binding.read_text())
        paths = ws.experiment_paths(name='check-grid')
        manifest = ws.repo / 'bench_solution_maps.json'
        edited = json.dumps(json.loads(manifest.read_text()), indent=2) + '\n'
        manifest.write_text(edited)
        self.assertEqual(ws.installer('update', '--patch', '{"manual":false}')['status'], 'finished')
        self.assertEqual(manifest.read_text(), edited)
        self.assertEqual((ws.base / 'verified').read_text().splitlines(), [pair['main']] * 2)
        failure = ws.installer('update', '--patch', '{"verify_command":"false"}')
        self.assertIn('Project verification failed', failure['instruction'])
        self.assertEqual(json.loads(ws.binding.read_text()), pair)
        for key in ('directions', 'verify_command'):
            self.assertEqual(ws.read_answers()[key], config[key])
        main, _, name, env, draft = ws.start_batch([dict(name='score', direction='grid', module='search', action='try grid',
                                                        request='Try a grid.', experiment=paths)])
        ws.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', draft, env=env)
        ws.confirm(name, env)
        db = ws.db()
        exp, = [issue for issue in db['issues'].values() if issue.get('parent_issue_id') == main['id']]
        skill = skill_name('split-feature')
        thread = next(row['id'] for row in db['comments'] if row['issue_id'] == exp['id'])
        actor = dict(env, MULTICA_AGENT_ID=exp['assignee_id'], MULTICA_ISSUE_ID=exp['id'], MULTICA_COMMENT_ID='')
        exp_run = [MULTICA, 'sop', 'run', skill]
        ws.call(*exp_run, '--thread', thread, env=actor)
        indexer = ws.base / 'bin/codegraph'
        original = indexer.read_text()
        indexer.write_text('#!/bin/sh\nexit 1\n')
        failed = ws.call(*exp_run, 'prepare', env=actor, ok=False)
        self.assertIn('CodeGraph', failed.stdout)
        pending = config_ref(ws.db()['issues'][exp['id']], 'sop.' + skill)
        tree = ws.repo / '.git/featsship' / pending['developer_issue_id']
        score = tree / 'solution/score/score'
        self.assertEqual(score.read_text(), '0')
        score.write_text('8')
        indexer.write_text(original)
        ws.call(*exp_run, 'prepare', env=actor)
        db = ws.db()
        state = config_ref(db['issues'][exp['id']], 'sop.' + skill)
        self.assertEqual(Path(state['worktree']), tree)
        self.assertEqual(score.read_text(), '8')
        ws.git(tree, 'add', score)
        ws.git(tree, 'commit', '-m', db['issues'][state['developer_issue_id']]['title'].removeprefix('dev-'))
        command, reply = ws.batch_callback(skill, actor, 'candidate_ready', 'agent', summary='Updated score.',
                                           changes=json.dumps({'solution/score/score': 'Sets the score.'}))
        ws.call(*command, env=reply)
        (ws.repo / paths['benchmark_rev']).unlink()
        missing = ws.call(*exp_run, 'measure', env=actor, ok=False)
        self.assertEqual(json.loads(missing.stdout)['error']['code'], 'benchmark_setup')
        client = ws.repo / paths['benchmark_rev']
        client.write_text('#!/bin/sh\ngrep -qx 8 "$1/score"\n')
        client.chmod(0o755)
        ws.call(*exp_run, 'measure', env=actor)
        state = config_ref(ws.db()['issues'][exp['id']], 'sop.' + skill)
        self.assertEqual(state['status'], 'report')


if __name__ == '__main__':
    unittest.main()
