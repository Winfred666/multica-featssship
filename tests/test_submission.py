import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'installation'))
from featssship import git, run


def controller():
    source = (ROOT / 'delegation/normal/dev-rev/controller.py').read_text()
    names = {'submit', 'prepare_review', 'publish_main', 'parent_worktrees',
             'diff_report', 'feature_link', 'retained_rebase'}
    functions = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name in names]
    namespace = dict(Path=Path, json=json, re=__import__('re'), git=git,
                     check_repo=lambda *a: None, shared_repo=lambda c: Path.cwd(),
                     test=lambda *a: None, handoff=lambda *a: {}, wake_recovery=lambda c: {'phase': 'integration_error'})
    exec(compile(ast.Module(body=functions, type_ignores=[]), 'controller.py', 'exec'), namespace)
    return namespace


class SubmissionTests(unittest.TestCase):
    def test_large_command_error_keeps_full_private_log(self):
        output = 'failure\n' * 3000
        with patch('featssship.subprocess.run', return_value=SimpleNamespace(returncode=1, stdout='', stderr=output)):
            with self.assertRaises(ValueError) as caught:
                run('fixture')
        message = str(caught.exception)
        log = Path(message.splitlines()[0].removeprefix('Full command output: '))
        try:
            self.assertLess(len(message.encode()), 1500)
            self.assertEqual(log.read_text(), output)
            self.assertEqual(log.stat().st_mode & 0o077, 0)
        finally:
            log.unlink(missing_ok=True)

    def test_published_lease_recovery_saves_before_push_and_retains_review(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'GIT_AUTHOR_NAME': 'Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.test',
                'GIT_COMMITTER_NAME': 'Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.test'}):
            root = Path(directory)
            def call(*args, cwd=root):
                return subprocess.check_output(['git', '-C', str(cwd), *args], text=True, stderr=subprocess.PIPE).strip()
            call('init', '--bare', '--initial-branch=main', 'origin.git')
            call('clone', str(root / 'origin.git'), 'main')
            main, feature = root / 'main', root / 'feature'
            (main / 'file').write_text('base\n')
            call('add', 'file', cwd=main); call('commit', '-m', 'base', cwd=main)
            call('push', 'origin', 'main', cwd=main)
            base = call('rev-parse', 'HEAD', cwd=main)
            call('worktree', 'add', '-b', 'feature', str(feature), cwd=main)
            (feature / 'file').write_text('published\n')
            call('commit', '-am', 'feature', cwd=feature)
            call('push', 'origin', 'feature', cwd=feature)
            published = call('rev-parse', 'HEAD', cwd=feature)
            (feature / 'file').write_text('corrected\n')
            call('commit', '-am', 'feature', '--amend', cwd=feature)
            latest = call('rev-parse', 'HEAD', cwd=feature)
            binding = dict(parent_branch='main', branch='feature', repository=str(root / 'origin.git'), test_command='true')
            state = {'status': 'develop'}
            snapshots, pushes = [], []
            def tracked_git(repo, *words):
                if words[0] == 'push': pushes.append(words)
                return git(repo, *words)
            def save():
                payload = json.dumps(state)
                if len(payload.encode()) > 8192: raise ValueError('metadata exceeds 8192 bytes')
                snapshots.append(json.loads(payload))
            module = controller()
            module.update(git=tracked_git, cli=lambda *a: None)
            context = dict(binding=binding, state=state, issue_id='fixture',
                           issue={'metadata': {'git_base_commit': base}}, save_state=save)
            args = SimpleNamespace(changes=json.dumps({'file': 'Corrects the feature.'}),
                                   summary='Feature correction', thread='retained', main_subject=None,
                                   published_revision=published)
            previous = Path.cwd()
            try:
                os.chdir(feature)
                # A matching live and tracked ref alone does not prove ownership.
                with self.assertRaisesRegex(ValueError, 'reserved by MAIN'):
                    module['submit'](args, context)
                context['issue']['metadata']['git_remote_branch'] = 'feature'
                args.published_revision = base
                with self.assertRaisesRegex(ValueError, 'exactly match'):
                    module['submit'](args, context)
                self.assertFalse(pushes)
                args.published_revision = published
                args.changes = json.dumps({'file': 'x' * 9000})
                with self.assertRaisesRegex(ValueError, '8192'):
                    module['submit'](args, context)
                self.assertFalse(pushes)
                state.clear(); state['status'] = 'develop'
                args.changes = json.dumps({'file': 'Corrects the feature.'})
                result = module['submit'](args, context)
            finally:
                os.chdir(previous)
            self.assertEqual(result['phase'], 'review')
            self.assertEqual(state['remote_lease'], latest)
            self.assertEqual(snapshots[0]['remote_lease'], published)
            self.assertEqual(snapshots[-1]['remote_lease'], latest)
            self.assertEqual(len(pushes), 1)
            self.assertIn('--force-with-lease=refs/heads/feature:' + published, pushes[0])
            self.assertEqual(call('rev-parse', 'main', cwd=main), base)
            self.assertEqual(call('ls-remote', 'origin', 'refs/heads/feature', cwd=main).split()[0], latest)


if __name__ == '__main__':
    unittest.main()
