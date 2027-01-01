import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
FEATURE = ROOT / 'delegation/normal/dev-rev'
sys.path[:0] = [str(ROOT / 'installation'), str(FEATURE)]
from featssship import git


def controller():
    with patch.dict(sys.modules, sop=Mock()):
        namespace = runpy.run_path(str(FEATURE / 'integration.py'))['merge_approved'].__globals__
    namespace.update(check_repo=lambda *a: None, test=lambda *a: None,
                     shared_repo=lambda c: Path.cwd(), feature_repo=lambda c: Path.cwd(),
                     finish=lambda c, commit: {'phase': 'done'},
                     feature_link=lambda *a: '', diff_report=lambda *a, **kw: '')
    return namespace


class IntegrationBoundaryTests(unittest.TestCase):
    def test_published_recovery_keeps_approval_when_main_has_advanced(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'GIT_AUTHOR_NAME': 'Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@users.noreply.github.com',
                'GIT_COMMITTER_NAME': 'Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@users.noreply.github.com'}):
            root = Path(directory)
            def call(*args, cwd=root):
                return git(cwd, *args)
            call('init', '--bare', '--initial-branch=main', 'origin.git')
            call('clone', str(root / 'origin.git'), 'main')
            main, feature = root / 'main', root / 'feature'
            (main / 'owned').write_text('base\n')
            call('add', '.', cwd=main); call('commit', '-m', 'base', cwd=main)
            call('worktree', 'add', '-b', 'feature', str(feature), cwd=main)
            (feature / 'owned').write_text('approved\n')
            call('commit', '-am', 'reviewed feature', cwd=feature)
            approved = call('rev-parse', 'HEAD', cwd=feature)
            call('merge', '--ff-only', approved, cwd=main)
            (main / 'later').write_text('later approved feature\n')
            call('add', '.', cwd=main); call('commit', '-m', 'later main', cwd=main)
            later = call('rev-parse', 'HEAD', cwd=main)
            call('push', 'origin', 'main', 'feature', cwd=main)
            binding = dict(parent_branch='main', branch='feature', test_command='required')
            for head in (approved, later):
                with self.subTest(head=head):
                    call('reset', '--hard', head, cwd=feature)
                    state = dict(commit=approved, remote_lease=approved, integrated=approved,
                                 feature='original feature', diff='original diff', integration_error='deployment failed')
                    module = controller(); operations = []; completed = []; checks = []
                    def traced(repo, *args):
                        operations.append(args)
                        return git(repo, *args)
                    module['integrate_approved'].__globals__['git'] = traced
                    module.update(git=traced, test=lambda *a: checks.append(a),
                                  finish=lambda context, commit: completed.append(commit) or {'phase': 'done'})
                    previous = Path.cwd()
                    try:
                        os.chdir(feature)
                        result = module['merge_approved'](SimpleNamespace(previous_main=None),
                                                         dict(binding=binding, state=state, phase='integration_error'))
                    finally:
                        os.chdir(previous)
                    self.assertEqual(result['phase'], 'done')
                    self.assertEqual(completed, [approved])
                    self.assertFalse(checks)
                    self.assertEqual((state['commit'], state['remote_lease'], state['integrated']), (approved,) * 3)
                    self.assertEqual((state['feature'], state['diff']), ('original feature', 'original diff'))
                    self.assertNotIn('integration_error', state)
                    self.assertEqual(call('rev-parse', 'HEAD', cwd=feature), head)
                    self.assertEqual(call('rev-parse', 'main', cwd=main), later)
                    self.assertFalse(any(args[0] in ('push', 'rebase', 'reset', 'update-ref') for args in operations))
            (feature / 'owned').write_text('unreviewed local change\n')
            call('commit', '-am', 'unreviewed', cwd=feature)
            unpublished = call('rev-parse', 'HEAD', cwd=feature)
            state = dict(commit=approved, remote_lease=approved, integrated=approved, changes={})
            module = controller()
            module['finish'] = lambda *a, **kw: self.fail('Unpublished changes cannot be discarded')
            previous = Path.cwd()
            try:
                os.chdir(feature)
                result = module['merge_approved'](SimpleNamespace(previous_main=None),
                                                 dict(binding=binding, state=state, phase='integration_error'))
            finally:
                os.chdir(previous)
            self.assertEqual(result['phase'], 'integration_error')
            self.assertEqual(call('rev-parse', 'HEAD', cwd=feature), unpublished)
            self.assertEqual((state['commit'], state['remote_lease'], state['integrated']), (approved,) * 3)

    def test_rewritten_main_replays_only_approved_delta_and_preserves_owned_conflicts(self):
        for owned_conflict in (False, True):
            with self.subTest(owned_conflict=owned_conflict), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                    'GIT_AUTHOR_NAME': 'Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@users.noreply.github.com',
                    'GIT_COMMITTER_NAME': 'Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@users.noreply.github.com'}):
                root = Path(directory)
                def call(*args, cwd=root, ok=True):
                    result = subprocess.run(['git', '-C', str(cwd), *args], text=True, capture_output=True)
                    if ok: self.assertEqual(result.returncode, 0, result.stderr)
                    return result.stdout.strip()
                call('init', '--bare', '--initial-branch=main', 'origin.git')
                call('clone', str(root / 'origin.git'), 'main')
                main, feature = root / 'main', root / 'feature'
                for file in ('host', 'owned'): (main / file).write_text('base\n')
                call('add', '.', cwd=main); call('commit', '-m', 'base', cwd=main)
                call('branch', 'old-main', cwd=main)
                call('worktree', 'add', '-b', 'feature', str(feature), 'old-main', cwd=main)
                (feature / 'host').write_text('cancelled\n'); (feature / 'cancelled-lint').write_text('must not return\n')
                call('add', '.', cwd=feature); call('commit', '-m', 'cancelled lint', cwd=feature)
                boundary = call('rev-parse', 'HEAD', cwd=feature)
                (feature / 'owned').write_text('approved delta\n')
                call('commit', '-am', 'approved feature', cwd=feature)
                approved = call('rev-parse', 'HEAD', cwd=feature)
                (main / 'host').write_text('current main\n')
                if owned_conflict: (main / 'owned').write_text('newer main\n')
                call('commit', '-am', 'rewritten main', cwd=main)
                call('push', 'origin', 'main', 'feature', cwd=main)
                upstream = call('rev-parse', 'HEAD', cwd=main)
                call('rebase', 'origin/main', cwd=feature, ok=False)
                module = controller(); retained = module['retained_rebase'](feature)
                self.assertIsNotNone(retained)
                before = {p.name: p.read_bytes() for p in retained.iterdir() if p.is_file()}
                self.assertIn(boundary[:7], (retained / 'done').read_text())
                binding = dict(parent_branch='main', branch='feature', test_command='true')
                state = dict(commit=approved, remote_lease=approved, changes={}, preview_url='owned-preview')
                context = dict(binding=binding, state=state, issue={}, phase='integration_error', save_state=Mock())
                previous = Path.cwd()
                try:
                    os.chdir(feature)
                    result = module['merge_approved'](SimpleNamespace(previous_main=None), context)
                    self.assertEqual(result['phase'], 'integration_error')
                    self.assertEqual(before, {p.name: p.read_bytes() for p in retained.iterdir() if p.is_file()})
                    result = module['merge_approved'](SimpleNamespace(previous_main=boundary), context)
                finally:
                    os.chdir(previous)
                self.assertEqual(state['commit'], approved)
                self.assertEqual(state['remote_lease'], approved)
                self.assertEqual(state['preview_url'], 'owned-preview')
                self.assertFalse((feature / 'cancelled-lint').exists())
                self.assertEqual((feature / 'host').read_text(), 'current main\n')
                if owned_conflict:
                    self.assertEqual(call('rev-parse', 'main', cwd=main), upstream)
                    self.assertEqual(result['phase'], 'integration_error')
                    self.assertEqual(call('diff', '--name-only', '--diff-filter=U', cwd=feature), 'owned')
                    self.assertEqual((retained / 'orig-head').read_text().strip(), approved)
                    self.assertEqual((retained / 'onto').read_text().strip(), upstream)
                    self.assertEqual(len((retained / 'done').read_text().splitlines()), 1)
                    self.assertIn(approved[:7], (retained / 'done').read_text())
                else:
                    self.assertEqual(result['phase'], 'done')
                    self.assertEqual((feature / 'owned').read_text(), 'approved delta\n')
                    for ref in ('main', 'origin/main'):
                        self.assertEqual(call('rev-parse', ref, cwd=main), call('rev-parse', 'HEAD', cwd=feature))
                    self.assertEqual(call('rev-parse', 'HEAD^', cwd=feature), upstream)


if __name__ == '__main__':
    unittest.main()
