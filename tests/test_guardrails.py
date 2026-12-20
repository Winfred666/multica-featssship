from pathlib import Path
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'installation'))
from featssship import bind_direction, check_feature_diff, request_config, with_docs
from guardrails import MAKE_CHECK, POLICY, SOURCE, SUBJECT, equip
from packages import build


class GuardrailTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.remote = root / 'origin.git'
        self.repo = root / 'target'
        self.repo.mkdir()
        self.config = {'repository': 'git@github.com:fixture/target.git', 'parent_branch': 'stable'}
        identity = {'GIT_' + role + '_' + key: value for role in ('AUTHOR', 'COMMITTER')
                    for key, value in [('NAME', 'Fixture'), ('EMAIL', 'fixture' + '@example.test')]}
        env = patch.dict(os.environ, HOME=str(root), **identity)
        env.start()
        self.addCleanup(env.stop)
        self.git('init', '--bare', '-b', 'stable', str(self.remote))
        self.git('init', '-b', 'stable')
        self.git('remote', 'add', 'origin', self.config['repository'])
        transport = root / 'ssh'
        transport.write_text(f'''#!/bin/sh
case "$*" in
    *git-upload-pack*) exec git-upload-pack {shlex.quote(str(self.remote))} ;;
    *git-receive-pack*) exec git-receive-pack {shlex.quote(str(self.remote))} ;;
    *) exit 1 ;;
esac
''')
        transport.chmod(0o755)
        self.git('config', 'core.sshCommand', str(transport))
        (self.repo / '.gitignore').write_text('/build/\n')
        self.git('add', '.gitignore')
        self.git('commit', '-m', 'base')
        self.git('push', 'origin', 'stable')

    def git(self, *args, cwd=None, rejects=False):
        p = subprocess.run(['git', *args], cwd=cwd or self.repo, text=True, capture_output=True)
        if rejects:
            self.assertNotEqual(p.returncode, 0)
            return p.stderr
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def test_install_worktree_and_reinstall(self):
        hooks = self.repo / '.git/hooks'
        project = hooks / 'pre-commit'
        project.write_text('#!/bin/sh\ntest ! -e .deny\n')
        project.chmod(0o755)
        original = project.read_bytes()
        linked = self.repo.parent / 'development'
        self.git('worktree', 'add', '--detach', str(linked))
        tip = equip(self.repo, self.config)
        self.assertEqual(self.git('rev-parse', 'stable', cwd=self.remote), tip)
        self.assertEqual((self.repo / POLICY).read_bytes(), SOURCE.read_bytes())
        hook = Path(self.git('rev-parse', '--git-path', 'hooks/pre-commit'))
        hook.unlink()
        self.assertEqual(equip(self.repo, self.config), tip)
        self.assertTrue(os.access(hook, os.X_OK))
        self.assertEqual(self.git('rev-list', '--count', 'HEAD'), '2')
        self.assertEqual(project.read_bytes(), original)
        self.assertFalse(self.git('status', '--porcelain'))
        marker = 'sensitive' + '@example.test'
        for name, bad, reason in (
            ('stage.py', 'x = 1\n' * 351, '350'),
            ('stage.hpp', 'int i;\n' * 201, '200'),
            ('stage.cpp', 'int i;\n' * 301, '300'),
            ('stage.py', 'x = 1  # nope', 'comments'),
            ('stage.cpp', 'int a; /* nope */', 'comments'),
            ('stage.cpp', "int n = 1'000 /* nope */ + 2'000;", 'comments'),
            ('stage.cpp', "auto n = 0xFF'00 /* nope */ | 0x00'FF;", 'comments'),
            ('stage.ts', 'let a = 0; // nope', 'comments'),
            ('stage.js', 'const s = `value ${42 / 2 /* nope */}`;', 'comments'),
            ('stage.js', 'const s = `${/[}]/.test("}") /* nope */}`;', 'comments'),
            ('stage.ts', 'const s = `outer ${`inner ${{n: 1}.n // nope\n}`}`;', 'comments'),
            ('stage.txt', marker, 'private'),
            (marker, 'clean', 'private path'),
            ('stage.txt', 'api_key' + ' = "synthetic"', 'credential'),
            ('stage.py', 'x = 0 \n', 'whitespace'),
        ):
            with self.subTest(name=name, reason=reason):
                file = linked / name
                file.write_text(bad)
                self.git('add', name, cwd=linked)
                file.write_text('clean\n')
                error = self.git('commit', '-m', 'reject', rejects=True, cwd=linked)
                self.assertIn(reason, error)
                self.assertIn('git hook run pre-commit', error)
                self.assertNotIn(marker, error)
                if reason == 'private':
                    self.assertIn('line 1', error)
                    self.assertNotIn(name, error)
                self.git('restore', '--staged', name, cwd=linked)
        (linked / 'stage.cpp').write_text('const char* a = R"tag(// /* " */)tag";\n' "int n = 1'000 + 2'000;\n")
        (linked / 'stage.py').write_text('value = "# text"\n')
        (linked / 'stage.ts').write_text(r'const url = /https?:\/\//;' '\n'
                                         r'const s = `// \${/* text */} ${`inner ${{n: "/*"}.n}`} ${/[/*]/.test("a")}`;')
        self.git('add', 'stage.py', 'stage.cpp', 'stage.ts', cwd=linked)
        (linked / 'stage.py').write_text('# unstaged')
        (linked / '.deny').touch()
        self.git('commit', '-m', 'stronger', cwd=linked, rejects=True)
        (linked / '.deny').unlink()
        self.git('commit', '-m', 'clean', cwd=linked)
        self.assertEqual(self.git('show', 'HEAD:stage.py', cwd=linked), 'value = "# text"')

    def test_markdown_requires_the_docs_worktree(self):
        equip(self.repo, self.config)
        installed = dict(directions=with_docs([dict(name='docs'), dict(name='docs-dev', type='exp')]))
        target = installed['directions'][-1]['name']
        batch = dict(issues=[dict(direction=name) for name in (target, 'docs', 'docs-dev')])
        guide, project, experiment = [request_config(batch, installed, index=i) for i in range(3)]
        docs, code = self.repo.parent / 'docs', self.repo.parent / 'code'
        self.git('worktree', 'add', '-b', 'feat/ui/guide', str(docs))
        bind_direction(docs, guide)
        (docs / 'bench').mkdir()
        (docs / 'bench/README.md').write_text('[Guide](guide.markdown)\n')
        (docs / 'bench/guide.markdown').write_text('# Usage\n\nCode example with // and /* markers.\n')
        self.git('add', 'bench', cwd=docs)
        self.git('commit', '-m', 'guide', cwd=docs)
        self.assertTrue(check_feature_diff(docs, guide, 'HEAD^', 'HEAD'))
        for binding in (experiment, project):
            with self.assertRaisesRegex(ValueError, f'bench/README.md.*{target} direction'):
                check_feature_diff(docs, binding, 'HEAD^', 'HEAD')
        self.git('worktree', 'add', '-b', 'feat/docs/code', str(code), 'feat/ui/guide')
        bind_direction(code, project)
        for path in ('bench/README.md', 'README.MD', 'bench/copy.MarkDown'):
            (code / path).write_text((docs / 'bench/guide.markdown').read_text())
            self.git('add', path, cwd=code)
            message = self.git('commit', '-m', 'feat(docs): guide', cwd=code, rejects=True)
            self.assertIn(path, message)
            self.assertIn(target + ' direction', message)
            self.git('restore', '--staged', '--worktree', path, cwd=code)
        self.git('mv', 'bench/guide.markdown', 'bench/new.Md', cwd=code)
        self.assertIn('bench/new.Md', self.git('hook', 'run', 'pre-commit', cwd=code, rejects=True))
        self.git('restore', '--staged', '--worktree', 'bench/new.Md', cwd=code)
        self.git('commit', '-m', 'remove guide', cwd=code)

    def test_parser_setup_fails_before_activation_then_reuses_the_runtime_offline(self):
        hook = self.git('rev-parse', '--git-path', 'hooks/pre-commit')
        with patch('guardrails.RUNTIME', self.repo.parent / 'unavailable'), patch('guardrails.find_spec', return_value=None), \
             patch('guardrails.urlopen', side_effect=OSError('private diagnostic')):
            with self.assertRaisesRegex(ValueError, 'private guardrail environment') as failure:
                equip(self.repo, self.config)
        self.assertNotIn('private diagnostic', str(failure.exception))
        self.assertEqual(self.git('rev-parse', '--git-path', 'hooks/pre-commit'), hook)
        self.assertFalse(self.git('status', '--porcelain'))
        self.assertFalse((self.repo / POLICY).exists())
        tip = equip(self.repo, self.config)
        managed = self.repo / '.git/featssship-hooks/policy.py'
        managed.unlink()
        self.assertIn('installer update', self.git('hook', 'run', 'pre-commit', rejects=True))
        with patch('guardrails.venv.create', side_effect=AssertionError), patch('guardrails.urlopen', side_effect=AssertionError):
            self.assertEqual(equip(self.repo, self.config), tip)
        self.assertEqual(managed.read_bytes(), SOURCE.read_bytes())

    def test_staged_limits_accept_the_boundary_and_reject_one_extra_line(self):
        equip(self.repo, self.config)
        bind_direction(self.repo, dict(type='dev', direction='docs', docs_direction='docs'))
        limits = {
            'src/contracts/types.ts': 60, 'engine.h': 200, 'tests/helper.hpp': 200,
            'view.tsx': 400, 'view.jsx': 400, 'view.tss': 300, 'app.ts': 300, 'app.js': 300,
            'app.mjs': 500, 'theme.css': 300, 'main.go': 300, 'lib.rs': 300, 'app.py': 350,
            'test_app.py': 500, 'main_test.go': 500, 'tests/lib.rs': 500, 'app.test.tsx': 500,
            'app.spec.js': 500, 'EngineTest.java': 500, 'docs/guide.md': 500, 'guide.rst': 500, 'data.txt': 500,
        }
        for name, cap in limits.items():
            with self.subTest(name=name):
                path = self.repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('x\n' * (cap + 1))
                self.git('add', name)
                path.write_text('x\n' * cap)
                message = self.git('commit', '-m', 'over limit', rejects=True)
                self.assertIn(f'limit is {cap}', message)
                self.git('restore', '--staged', name)
        self.git('add', *limits)
        self.git('commit', '-m', 'exact caps')

    def test_language_grammars_in_worktree_with_linked_modules(self):
        linked = self.repo.parent / 'development'
        self.git('worktree', 'add', '--detach', str(linked))
        modules = self.repo.parent / 'snapshot'
        modules.mkdir()
        (linked / 'node_modules').symlink_to(modules)
        equip(self.repo, self.config)
        cases = {
            'engine.h': ('int x; /\\\n/ hidden', 'const char* s = "/*";'),
            'engine.cpp': ('#define X 1 // hidden', '#define S "/* text */"'),
            'view.tsx': ('const el = <p>{/* hidden */}</p>;', 'const el = <p>/* text */</p>;'),
            'view.jsx': ('const el = <p>{n // hidden\n}</p>;', 'const el = <p>// text</p>;'),
            'style.tss': ('"Label": { /* hidden */ }', '"Label": {text: "//"}'),
            'app.go': ('package app // hidden', 'package app // TODO: finish\nvar s = `" // text`'),
            'lib.rs': ("fn f<'a>(s: &'a str) { /* a /* b */ c */ }", 'let s = r#"" // text"#;'),
            'theme.css': ('a { /* hidden */ }', 'a { content: "/*"; }'),
            'app.vue': ('<script lang="ts">let i: number; // hidden\n</script>', '<template>// text</template>'),
            'index.html': ('<style>/* hidden */</style>', '<script type="text/plain">// text</script>'),
            'Main.java': ('/** hidden */ class Main {}', 'class Main { String s = "//"; }'),
            'db.sql': ('select 1; -- hidden', "select '--';"),
            'run.sh': ('echo "${#x}" # hidden', '#!/bin/sh\ncat <<EOF\n# literal\nEOF'),
            'pre-commit': ('#!/bin/sh\nexit 0 # hidden', '#!/bin/sh\necho "#"'),
            'tests/app.spec.ts': ('let x; // hidden', 'const x = `// ${"/*"}`;'),
            'sample.py': ('pass  # hidden TODO', '#!/usr/bin/env python3\n# TODO: finish\ns = "#"'),
        }
        for name, (bad, good) in cases.items():
            with self.subTest(name=name):
                path = linked / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(bad + '\n')
                self.git('add', name, cwd=linked)
                path.write_text(good + '\n')
                error = self.git('commit', '-m', 'source comment', cwd=linked, rejects=True)
                self.assertIn('comments', error)
                self.assertNotIn('hidden', error)
                self.git('restore', '--staged', name, cwd=linked)
        self.git('add', *cases, cwd=linked)
        self.git('commit', '-m', 'quoted markers', cwd=linked)
        self.assertEqual((linked / 'node_modules').resolve(), modules)
        self.assertFalse(list(modules.iterdir()))

    def test_published_upgrades_in_fresh_clone_and_with_stale_hook(self):
        source = self.repo.parent / 'source'
        bundle = self.repo.parent / 'installer'
        self.git('init', '-b', 'main', str(source))
        self.git('remote', 'add', 'origin', str(self.remote), cwd=source)
        checker = source / POLICY
        checker.parent.mkdir()

        def upgrade(repo, version, remote='origin'):
            checker.write_bytes(SOURCE.read_bytes() + f'\nversion = {version}\n'.encode())
            self.git('add', str(POLICY), cwd=source)
            self.git('commit', '-m', f'preset {version}', cwd=source)
            self.git('push', remote, 'main', cwd=source)
            with patch('guardrails.ROOT', source / 'installation'), patch('guardrails.SOURCE', checker), patch('packages.run'):
                build('installation', bundle)
            before = self.git('rev-parse', 'HEAD', cwd=repo)
            with patch('guardrails.ROOT', bundle), patch('guardrails.SOURCE', bundle / POLICY):
                tip = equip(repo, self.config)
                self.assertEqual(equip(repo, self.config), tip)
            self.assertEqual(self.git('rev-parse', 'HEAD^', cwd=repo), before)
            self.assertEqual(self.git('rev-parse', 'stable', cwd=self.remote), tip)
            self.assertEqual((repo / POLICY).read_bytes(), checker.read_bytes())
            self.assertEqual((repo / '.git/featssship-hooks/policy.py').read_bytes(), checker.read_bytes())
            if version > 1:
                self.assertEqual(self.git('diff', '--name-only', before, tip, cwd=repo), str(POLICY))

        upgrade(self.repo, 1)
        fresh = self.repo.parent / 'fresh'
        self.git('clone', '--depth=1', self.remote.as_uri(), str(fresh))
        self.git('remote', 'set-url', 'origin', self.config['repository'], cwd=fresh)
        self.git('config', 'core.sshCommand', self.git('config', 'core.sshCommand'), cwd=fresh)
        self.assertFalse((fresh / '.git/featssship-hooks').exists())
        upgrade(fresh, 2)
        self.git('pull', '--ff-only', 'origin', 'stable')
        self.assertNotEqual((self.repo / '.git/featssship-hooks/policy.py').read_bytes(), (self.repo / POLICY).read_bytes())
        self.git('remote', 'rename', 'origin', 'upstream', cwd=source)
        upgrade(self.repo, 3, 'upstream')

    def test_matching_local_cache_cannot_authorize_a_project_edit(self):
        equip(self.repo, self.config)
        custom = SOURCE.read_bytes() + b'\nraise SystemExit("Project rule")\n'
        (self.repo / POLICY).write_bytes(custom)
        self.git('add', str(POLICY))
        self.git('commit', '-m', SUBJECT)
        self.git('push', 'origin', 'stable')
        tip = self.git('rev-parse', 'HEAD')
        cache = self.repo / '.git/featssship-hooks/policy.py'
        cache.write_bytes(custom)
        with self.assertRaisesRegex(ValueError, 'existing project policy'):
            equip(self.repo, self.config)
        self.assertEqual(self.git('rev-parse', 'stable', cwd=self.remote), tip)
        self.assertFalse(self.git('status', '--porcelain'))
        self.assertEqual(cache.read_bytes(), custom)

    def test_worktree_hook_override_stops_before_changes(self):
        self.git('config', 'extensions.worktreeConfig', 'true')
        linked = self.repo.parent / 'custom hooks'
        self.git('worktree', 'add', '--detach', str(linked))
        self.git('config', '--worktree', 'core.hooksPath', 'rules', cwd=linked)
        hook = linked / 'rules/pre-commit'
        hook.parent.mkdir()
        hook.write_text('#!/bin/sh\necho "local veto" >&2\nexit 1\n')
        hook.chmod(0o755)
        original = self.git('rev-parse', '--git-path', 'hooks/pre-commit')
        with self.assertRaisesRegex(ValueError, 'core.hooksPath'):
            equip(self.repo, self.config)
        self.assertEqual(self.git('rev-parse', '--git-path', 'hooks/pre-commit'), original)
        self.assertEqual(self.git('rev-parse', 'stable', cwd=self.remote), self.git('rev-parse', 'HEAD', cwd=linked))
        self.assertFalse(self.git('status', '--porcelain'))
        self.assertIn('local veto', self.git('hook', 'run', 'pre-commit', cwd=linked, rejects=True))

    def test_make_project_keeps_relative_hooks_and_push_input(self):
        hooks = self.repo / 'local-hooks'
        hooks.mkdir()
        for name, command in [('pre-commit', 'test ! -e .deny'), ('pre-push', 'read local ref remote base')]:
            path = hooks / name
            path.write_text('#!/bin/sh\n' + command + '\n')
            path.chmod(0o755)
        (self.repo / 'Makefile').write_text('all:\n\ttrue\n')
        self.git('add', 'Makefile', 'local-hooks')
        self.git('commit', '-m', 'project rules')
        self.git('push', 'origin', 'stable')
        self.git('config', 'core.hooksPath', 'local-hooks')
        tip = equip(self.repo, self.config)
        self.assertEqual(self.git('show', f'stable:{POLICY}', cwd=self.remote), SOURCE.read_text().strip())
        self.assertEqual((self.repo / 'Makefile').read_text(), 'all:\n\ttrue\n')
        self.assertEqual(equip(self.repo, self.config), tip)
        linked = self.repo.parent / 'child'
        self.git('worktree', 'add', '--detach', str(linked))
        (linked / '.deny').touch()
        self.assertIn('Project pre-commit', self.git('hook', 'run', 'pre-commit', cwd=linked, rejects=True))

    def test_make_only_project_tracks_the_checker_revision(self):
        make = self.repo / 'Makefile'
        make.write_bytes(b'all:\n\ttrue\n' + MAKE_CHECK + b'\n')
        self.git('add', 'Makefile')
        self.git('commit', '-m', 'existing check-staged target')
        self.git('push', 'origin', 'stable')
        for revision in ('a' * 40, 'b' * 40):
            with patch('guardrails.policy_revision', return_value=revision):
                tip = equip(self.repo, self.config)
                pinned = self.git('show', 'stable:Makefile', cwd=self.remote)
                self.assertIn(f'/blob/{revision}/{POLICY}', pinned)
                self.assertEqual(pinned.count('git hook run pre-commit'), 1)
                self.assertEqual(equip(self.repo, self.config), tip)
        self.assertFalse((self.repo / POLICY).exists())

    def test_blockers_and_push_retry(self):
        (self.repo / 'unrelated').write_text('keep')
        self.git('add', 'unrelated')
        with self.assertRaisesRegex(ValueError, 'clean'):
            equip(self.repo, self.config)
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated')
        self.git('restore', '--staged', 'unrelated')
        (self.repo / 'unrelated').unlink()
        with self.assertRaisesRegex(ValueError, 'parent branch'):
            equip(self.repo, dict(self.config, parent_branch='main'))
        self.git('remote', 'set-url', '--push', 'origin', 'git@github.com:fixture/other.git')
        with self.assertRaisesRegex(ValueError, 'push'):
            equip(self.repo, self.config)
        self.git('remote', 'set-url', '--push', 'origin', self.config['repository'])
        reject = self.remote / 'hooks/pre-receive'
        reject.write_text('#!/bin/sh\nexit 1\n')
        reject.chmod(0o755)
        with self.assertRaisesRegex(ValueError, 'push rejected'):
            equip(self.repo, self.config)
        tip = self.git('rev-parse', 'HEAD')
        reject.unlink()
        self.assertEqual(equip(self.repo, self.config), tip)
        self.assertEqual(self.git('rev-parse', 'stable', cwd=self.remote), tip)
