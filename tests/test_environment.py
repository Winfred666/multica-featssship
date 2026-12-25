from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_workflow import MULTICA, ROOT, WorkflowFixture
from featssship import bind_direction, test as run_test

sys.path.insert(0, str(ROOT / 'delegation/common'))
from environment import prepare_environment


class EnvironmentTests(unittest.TestCase):
    def test_worktree_preparation_and_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / 'main'
            repo.mkdir()
            def git(*args):
                return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()
            git('init', '-q')
            (repo / '.gitignore').write_text('node_modules/\n.env*\n!.env.example\n*.env\n'
                                             '/data/\n/result/\n/benchmark/data/\n/benchmark/result/\n')
            package = {'name': 'fixture', 'version': '1.0.0'}
            (repo / 'package.json').write_text(json.dumps(package))
            (repo / 'package-lock.json').write_text(json.dumps({**package, 'lockfileVersion': 3, 'packages': {'': package}}))
            (repo / '.env.example').write_text('PUBLIC=example')
            git('add', '.')
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@users.noreply.github.com', 'commit', '-qm', 'fixture')
            child = Path(directory) / 'child'
            git('worktree', 'add', '-qb', 'feature', str(child))
            (repo / '.env').write_text('PRIVATE=fixture')
            (repo / 'service.env').write_text('shared')
            folders = ('benchmark/data', 'benchmark/result', 'data', 'result')
            for name in folders:
                (repo / name).mkdir(parents=True)
            binding = dict(type='dev', direction='code', docs_direction='docs')
            bind_direction(child, binding)
            (repo / 'node_modules').mkdir()
            (repo / 'node_modules/fixture').write_text('original')
            prepare_environment(repo, child)
            self.assertTrue((child / 'node_modules').is_symlink())
            self.assertTrue((child / '.env').is_symlink())
            for name in (*folders, 'service.env'):
                self.assertTrue((child / name).is_symlink())
                self.assertTrue((child / name).samefile(repo / name))
            self.assertEqual(git('-C', str(child), 'status', '--porcelain'), '')
            self.assertFalse((child / '.env.example').is_symlink())
            (repo / 'node_modules/fixture').write_text('MAIN updated')
            self.assertEqual((child / 'node_modules/fixture').read_text(), 'original')
            (child / '.env.local').write_text('branch-specific')
            (repo / '.env.local').write_text('main-specific')
            prepare_environment(repo, child)
            self.assertEqual((child / '.env.local').read_text(), 'branch-specific')
            second = Path(directory) / 'second'
            git('worktree', 'add', '-qb', 'second', str(second))
            (second / 'benchmark/data').mkdir(parents=True)
            (second / 'benchmark/data/own').write_text('retained')
            (second / 'result').symlink_to('absent')
            bind_direction(second, binding)
            prepare_environment(repo, second)
            self.assertEqual((second / 'benchmark/data/own').read_text(), 'retained')
            self.assertEqual((second / 'result').readlink(), Path('absent'))
            self.assertEqual((child / 'node_modules').resolve(), (second / 'node_modules').resolve())
            (child / 'node_modules').unlink()
            (child / 'package-lock.json').write_text((child / 'package-lock.json').read_text() + '\n')
            import environment
            real_run = environment.subprocess.run
            with patch('environment.subprocess.run', wraps=real_run) as run:
                prepare_environment(repo, child)
                self.assertTrue(any(call.args[0] == ['npm', 'ci', '--include=dev'] for call in run.call_args_list))
            self.assertFalse((child / 'node_modules').is_symlink())
            self.assertEqual((second / 'node_modules/fixture').read_text(), 'original')
            (child / 'node_modules').mkdir(exist_ok=True)
            (child / 'node_modules/own').write_text('retained')
            prepare_environment(repo, child)
            self.assertEqual((child / 'node_modules/own').read_text(), 'retained')
            self.assertEqual(git('status', '--porcelain'), '')


class UvWorktreeTests(WorkflowFixture):
    def lock_project(self):
        self.env.update(UV_PYTHON=sys.executable, UV_OFFLINE='true')
        self.env.pop('UV_PROJECT_ENVIRONMENT', None)
        package = self.repo / 'src/branch_demo'
        package.mkdir(parents=True)
        (package / '__init__.py').touch()
        (self.repo / 'pyproject.toml').write_text(
            '[project]\nname="branch-demo"\nversion="1"\nrequires-python=">=3.11"\n'
            '[build-system]\nrequires=["uv_build>=0.8,<1"]\nbuild-backend="uv_build"\n')
        self.call('uv', 'sync')
        (self.repo / '.gitignore').write_text('node_modules/\n.env\n')
        self.call('git', 'add', 'src', 'pyproject.toml', 'uv.lock', '.gitignore')
        self.commit('Editable project')

    def test_parallel_editable_environments(self):
        self.lock_project()
        trees = self.repo / '.git/featsship'
        mixed, sibling = trees / 'mixed', trees / 'sibling'
        for tree in (mixed, sibling):
            self.call('git', 'worktree', 'add', '-b', tree.name, tree)
        (self.repo / '.env').touch()
        install = 'test -L .env && test ! -e .venv && mkdir -p node_modules && touch node_modules/installed'
        (mixed / 'package.json').write_text(json.dumps({'scripts': {'postinstall': install}}))
        (mixed / 'package-lock.json').write_text('{"lockfileVersion":3,"packages":{"":{}}}')
        self.call('git', 'add', 'package*.json', cwd=mixed)
        self.call('git', 'commit', '-m', 'Add Node', cwd=mixed)
        original = (self.repo / 'uv.lock').read_bytes()
        main_env = str(self.repo / '.venv')
        with patch.dict(os.environ, UV_OFFLINE='true', UV_PYTHON=sys.executable,
                        UV_PROJECT_ENVIRONMENT=main_env, VIRTUAL_ENV=main_env):
            os.environ.pop('UV_CACHE_DIR', None)
            (sibling / '.venv').symlink_to(main_env)
            with self.assertRaisesRegex(ValueError, 'Unlink'):
                prepare_environment(self.repo, sibling)
            (sibling / '.venv').unlink()
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(lambda tree: prepare_environment(self.repo, tree), (mixed, sibling)))
            self.assertTrue((self.repo / '.git/featsship-envs/uv').is_dir())
            self.assertTrue((mixed / 'node_modules/installed').is_file())
            self.assertTrue((mixed / '.venv/bin/python').is_file())
            project = mixed / 'pyproject.toml'
            project.write_text(project.read_text().replace('version="1"', 'version="2"'))
            with self.assertRaisesRegex(ValueError, 'uv sync --locked failed'):
                prepare_environment(self.repo, mixed)
            self.assertEqual((mixed / 'uv.lock').read_bytes(), original)
            self.call('uv', 'lock', cwd=mixed)
            self.call('git', 'commit', '-am', 'Change branch lock', cwd=mixed)
            prepare_environment(self.repo, mixed)
            self.assertNotEqual((mixed / 'uv.lock').read_bytes(), original)
            for tree, version in ((mixed, '2'), (sibling, '1'), (self.repo, '1')):
                if tree != mixed:
                    self.assertEqual((tree / 'uv.lock').read_bytes(), original)
                self.assertFalse((tree / '.venv').is_symlink())
                command = f"""python -IB -c '
import branch_demo, sys
from pathlib import Path
from importlib.metadata import version
assert Path(sys.prefix) == Path.cwd()/".venv"
assert Path(branch_demo.__file__) == Path.cwd()/"src/branch_demo/__init__.py"
assert version("branch-demo") == "{version}"
'"""
                run_test(tree, dict(type='dev', tech_stack='node', test_command=command))

    def test_locked_sync_failure_retries_same_child(self):
        self.install()
        self.lock_project()
        self.call('git', 'push', 'origin', 'main')
        main, _, name, env, path = self.start_batch([dict(name='retry', request='Test Python.')])
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        command, actor = self.batch_callback(name, env)
        failed = self.call(*command, env=dict(actor, UV_PYTHON=str(self.base / 'missing-python')), ok=False)
        self.assertIn('uv sync --locked failed', failed.stdout)
        child, = [row for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']]
        self.assertEqual(child['status'], 'backlog')
        self.call(*command, env=actor)
        resumed, = [row for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']]
        self.assertEqual((resumed['id'], resumed['status']), (child['id'], 'todo'))
        python = self.repo / '.git/featsship' / child['id'] / '.venv/bin/python'
        self.assertTrue(python.is_file())
        self.assertIn(str(python), resumed['description'])
