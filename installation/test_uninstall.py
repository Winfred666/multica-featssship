"""Exercise the installer against disposable Git checkouts and issue records."""
from contextlib import contextmanager
import json
from pathlib import Path
import sys
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
from test_workflow import MULTICA, ROOT, WorkflowFixture
from featssship import CONFIG_KEY, active_pair, config_ref
from install import bind
from packages import build, skill_name
import uninstall

INSTALL = skill_name('installation')
KEY = 'sop.' + INSTALL


class UninstallTests(WorkflowFixture):
    def setUp(self):
        super().setUp()
        build('installation', self.repo / '.agents/skills' / INSTALL)
        self.source = self.base / 'source'
        self.main = str(uuid4())
        self.state = dict(status='finished', workdir=str(self.repo), main_issue_id=self.main)
        self.data = self.db()
        self.issue = self.data['issues'][self.ids['installer']]
        self.issue['metadata'] = {}
        self.data['issues'][self.main] = dict(self.issue, id=self.main, metadata={})

    def start(self):
        if self.state:
            self.issue['metadata'][KEY] = json.dumps(self.state)
        self.db_path.write_text(json.dumps(self.data))
        self.assertIn('uninstall', [step['command'].split()[4] for step in self.installer()['next_step']])
        self.assertEqual(self.installer('uninstall')['status'], 'uninstall')

    def outside(self, *args, ok=True):
        env = dict(self.env, MULTICA_AGENT_ID=self.ids['main'], MULTICA_WORKSPACE_ID=self.ids['workspace'],
                   MULTICA_ISSUE_ID=self.main, MULTICA_SOP_SKILL_ROOTS=str(ROOT))
        result = self.call(MULTICA, 'sop', 'run', INSTALL, *args, '--issue', self.issue['id'], env=env, cwd=self.base, ok=ok)
        return json.loads(result.stdout)

    def test_missing_target_without_verified_removal_does_not_close_issues(self):
        self.state['workdir'] = str(self.base / 'missing')
        self.start()
        result = self.outside('remove', ok=False)
        self.assertEqual(result['status'], 'uninstall')
        self.assertIn('original installer host', result['error']['message'])
        self.assertEqual({row['status'] for row in self.db()['issues'].values()}, {'in_progress'})

    def test_skill_alone_cannot_identify_a_replacement_checkout(self):
        self.data['issues'][self.main]['metadata'][CONFIG_KEY] = json.dumps(dict(issue_id=self.issue['id']))
        self.start()
        result = self.installer('remove', ok=False)
        self.assertTrue((self.repo / 'message.txt').is_file())
        self.assertIn('ownership', result['error']['message'])
        self.assertEqual({row['status'] for row in self.db()['issues'].values()}, {'in_progress'})

    def test_unbound_okf_removes_hooks_worktrees_and_source_link(self):
        self.call('git', 'clone', str(self.remote), str(self.source))
        bind(dict(repo=self.repo, source=self.source), self.issue, self.main)
        link = active_pair(self.source, self.ids['project'])
        scratch = active_pair(self.repo, self.ids['project']).with_suffix('.merge')
        self.call('git', 'worktree', 'add', '--detach', str(scratch), cwd=self.source)
        self.data['issues'][self.main]['project_id'] = self.issue['project_id'] = None
        tree = self.repo / '.git/featsship' / str(uuid4())
        self.call('git', 'worktree', 'add', '--detach', str(tree))
        hooks = self.repo / '.git/featssship-hooks'
        hooks.mkdir()
        self.call('git', 'config', 'core.hooksPath', str(hooks))
        external = self.source / 'pre-commit'
        external.write_text('project hook')
        (hooks / 'pre-commit').symlink_to(external)
        (tree / '.env').symlink_to(external)
        self.start()
        self.assertEqual(self.installer('remove')['status'], 'uninstalled')
        self.assertFalse(self.repo.exists() or tree.exists() or hooks.exists() or link.is_symlink())
        self.assertNotIn(str(scratch), self.call('git', 'worktree', 'list', cwd=self.source).stdout)
        self.assertEqual(external.read_text(), 'project hook')
        self.assertEqual({row['status'] for row in self.db()['issues'].values()}, {'done'})

    def test_pop_legacy_requires_backlink_and_preserves_unrelated_worktree(self):
        self.issue['status'] = 'cancelled'
        legacy, self.state = self.state, None
        other = self.base / 'other'
        self.call('git', 'worktree', 'add', '--detach', str(other))
        self.start()
        args = ('remove', '--state', json.dumps(legacy))
        self.assertIn('MAIN', self.installer(*args, ok=False)['error']['message'])
        db = self.db()
        db['issues'][self.main]['metadata'][CONFIG_KEY] = json.dumps(dict(issue_id=self.issue['id']))
        self.db_path.write_text(json.dumps(db))
        record = self.repo / '.agents/skills' / ('multica-featssship-' + self.ids['project'][:8]) / 'installation.json'
        record.parent.mkdir()
        record.write_text(json.dumps(dict(installation_issue_id=self.issue['id'], root_issue_id=str(uuid4()))))
        self.assertIn('ownership', self.installer(*args, ok=False)['error']['message'])
        record.write_text(json.dumps(dict(installation_issue_id=self.issue['id'], root_issue_id=self.main)))
        self.assertIn('unrelated', self.installer(*args, ok=False)['error']['message'])
        self.assertTrue((other / 'message.txt').exists())
        self.assertEqual(self.db()['issues'][self.main]['status'], 'in_progress')
        self.call('git', 'worktree', 'remove', str(other))
        self.assertEqual(self.outside('remove')['status'], 'uninstalled')
        self.assertFalse(self.repo.exists())

    def test_ding_cancelled_main_resumes_interrupted_removal_outside_checkout(self):
        self.data['issues'][self.main]['status'] = 'cancelled'
        bind(dict(repo=self.repo, source=self.source), self.issue, self.main)
        self.start()
        db = self.db()
        issue = db['issues'][self.issue['id']]
        state = config_ref(issue, KEY)

        def checkpoint():
            issue['metadata'][KEY] = json.dumps(state)
            self.db_path.write_text(json.dumps(db))

        with patch('uninstall.shutil.rmtree'), self.assertRaisesRegex(ValueError, 'incomplete'):
            uninstall.cleanup(dict(issue=issue, state=state, save_state=checkpoint))
        self.assertEqual(self.db()['issues'][self.main]['status'], 'cancelled')
        self.assertFalse(self.repo.exists())
        self.assertEqual(self.outside('remove')['status'], 'uninstalled')
        self.assertFalse(list(self.base.glob('*.uninstall-*')))
        self.assertEqual({row['status'] for row in self.db()['issues'].values()}, {'done'})

    def test_cancelled_draft_does_not_remove_replacement_or_close_its_main(self):
        self.issue['status'] = 'cancelled'
        self.state = dict(status='outer_decide', workdir=str(self.repo))
        successor = dict(self.issue, id=str(uuid4()))
        bind(dict(repo=self.repo, source=self.source), successor, self.main)
        link = active_pair(self.source, self.ids['project'])
        before = link.read_bytes()
        self.start()
        self.assertIn('replacement', self.installer('remove')['instruction'])
        self.assertEqual(link.read_bytes(), before)
        self.assertEqual(self.db()['issues'][self.main]['status'], 'in_progress')
        self.assertEqual(self.db()['issues'][self.issue['id']]['status'], 'done')

    @contextmanager
    def interrupt(self, condition):
        shim = self.base / 'bin/multica'
        shim.rename(shim.with_suffix('.py'))
        shim.write_text(f'''#!/bin/sh
if {condition}; then echo interrupted >&2; exit 1; fi
exec "$0.py" "$@"
''')
        shim.chmod(0o755)
        try:
            yield
        finally:
            shim.with_suffix('.py').replace(shim)

    def test_retry_after_metadata_failure_between_deletion_and_issue_closure(self):
        parent = self.base / 'installer'
        parent.mkdir()
        self.repo = self.repo.rename(parent / 'target')
        self.state['workdir'] = str(self.repo)
        bind(dict(repo=self.repo, source=self.source), self.issue, self.main)
        self.start()
        staged = parent / ('.target.uninstall-' + self.issue['id'])
        with self.interrupt(f'[ "$1 $2 $3" = "issue metadata set" ] && [ ! -e "{self.repo}" ] && [ ! -e "{staged}" ]'):
            self.assertIn('interrupted', self.installer('remove', ok=False)['error']['message'])
        self.assertEqual(list(parent.iterdir()), [])
        self.assertEqual({row['status'] for row in self.db()['issues'].values()}, {'in_progress'})
        original = parent.rename(self.base / 'original')
        parent.mkdir()
        self.assertIn('original installer host', self.outside('remove', ok=False)['error']['message'])
        self.assertEqual({row['status'] for row in self.db()['issues'].values()}, {'in_progress'})
        original.replace(parent)
        self.assertEqual(self.outside('remove')['status'], 'uninstalled')
        self.assertEqual({row['status'] for row in self.db()['issues'].values()}, {'done'})

    def test_status_retry_keeps_new_installation_at_same_path(self):
        bind(dict(repo=self.repo, source=None), self.issue, self.main)
        self.start()
        with self.interrupt(f'[ "$1 $2 $3" = "issue status {self.ids["installer"]}" ]'):
            self.assertIn('interrupted', self.installer('remove', ok=False)['error']['message'])
            self.assertFalse(self.repo.exists())
            issues = self.db()['issues']
            self.assertEqual(issues[self.main]['status'], 'done')
            self.assertEqual(config_ref(issues[self.issue['id']], KEY)['status'], 'uninstall')
            self.assertIn('interrupted', self.outside('remove', ok=False)['error']['message'])
        self.call('git', 'clone', str(self.remote), str(self.repo), cwd=self.base)
        successor = dict(self.issue, id=str(uuid4()))
        bind(dict(repo=self.repo, source=self.source), successor, str(uuid4()))
        self.assertEqual(self.outside('remove')['status'], 'uninstalled')
        self.assertTrue((self.repo / 'message.txt').exists())
        self.assertEqual(self.db()['issues'][self.issue['id']]['status'], 'done')
