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
from featssship import git


def controller():
    source = (ROOT / 'delegation/normal/dev-rev/controller.py').read_text()
    names = {'merge_approved', 'retained_rebase', 'approved_rebase_tree', 'verify_approved_revision'}
    functions = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name in names]
    namespace = dict(Path=Path, git=git, check_repo=lambda *a: None, test=lambda *a: None,
                     shared_repo=lambda c: Path.cwd(), feature_repo=lambda c: Path.cwd(),
                     advance_parent=lambda *a, **kw: '', finish=lambda c: {'phase': 'done'},
                     feature_link=lambda *a: '', diff_report=lambda *a, **kw: '')
    exec(compile(ast.Module(body=functions, type_ignores=[]), 'controller.py', 'exec'), namespace)
    return namespace


class IntegrationBoundaryTests(unittest.TestCase):
    def test_rewritten_main_replays_only_approved_delta_and_preserves_owned_conflicts(self):
        for owned_conflict in (False, True):
            with self.subTest(owned_conflict=owned_conflict), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                    'GIT_AUTHOR_NAME': 'Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.test',
                    'GIT_COMMITTER_NAME': 'Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.test'}):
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
                binding = dict(parent_branch='main', branch='feature', manual=True, test_command='true')
                state = dict(commit=approved, submitted=approved, changes={}, preview_url='owned-preview')
                context = dict(binding=binding, state=state, phase='integration_error')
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
                self.assertEqual(state['submitted'], approved)
                self.assertEqual(state['preview_url'], 'owned-preview')
                self.assertFalse((feature / 'cancelled-lint').exists())
                self.assertEqual((feature / 'host').read_text(), 'current main\n')
                self.assertEqual(call('rev-parse', 'main', cwd=main), upstream)
                if owned_conflict:
                    self.assertEqual(result['phase'], 'integration_error')
                    self.assertEqual(call('diff', '--name-only', '--diff-filter=U', cwd=feature), 'owned')
                    self.assertEqual((retained / 'orig-head').read_text().strip(), approved)
                    self.assertEqual((retained / 'onto').read_text().strip(), upstream)
                    self.assertEqual(len((retained / 'done').read_text().splitlines()), 1)
                    self.assertIn(approved[:7], (retained / 'done').read_text())
                else:
                    self.assertEqual(result['phase'], 'done')
                    self.assertEqual((feature / 'owned').read_text(), 'approved delta\n')
                    self.assertEqual(call('rev-list', '--count', 'origin/main..HEAD', cwd=feature), '1')
                    self.assertEqual(call('rev-parse', 'HEAD^', cwd=feature), upstream)


if __name__ == '__main__':
    unittest.main()
