"""Exercise manual publication with real Git hooks and dropped push replies."""
from contextlib import chdir
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
FEATURE = ROOT / 'delegation/normal/dev-rev'
sys.path[:0] = [str(ROOT / 'installation'), str(FEATURE)]
from featssship import git


class ManualRecoveryTests(unittest.TestCase):
    def setUp(self):
        with patch.dict(sys.modules, sop=Mock()):
            self.actions = runpy.run_path(str(FEATURE / 'controller.py'))['observed'].__globals__
            self.shipping = sys.modules['shipping']
            integration = sys.modules['integration']
        issue = {'status': 'in_review', 'metadata': {'git_remote_branch': 'feature'}}
        self.actions.update(cli=Mock(return_value=issue), feature_config=lambda issue: dict(reviewer_id='reviewer'))
        self.shipping.comment = Mock()
        self.enterContext(patch.dict(os.environ, FEATSSSHIP_NET_RETRY_SECONDS='7', FEATSSSHIP_NET_RETRY_MAX_SLEEP='10'))
        self.enterContext(patch('featssship.uniform', return_value=1))
        clock = self.enterContext(patch('featssship.monotonic', return_value=0))
        def advance(seconds):
            clock.return_value += seconds
        self.sleep = self.enterContext(patch('featssship.sleep', side_effect=advance))
        self.state = dict(status='manual_approve', reply_parent='child-thread', workdir='worktree')
        self.args = SimpleNamespace(event='final_approve')
        self.context = dict(issue_id='child', native_issue_id='child', native_comment_id='temporary-answer', agent_id='reviewer',
                            phase='manual_approve', skill='shipping', args=self.args, state=self.state, save_state=Mock())
        self.actions['observed'](self.context)
        self.cli = self.actions['cli'] = integration.cli = self.shipping.cli = Mock(return_value={'id': 'wake', 'enabled': True})
        self.enterContext(patch('thread.cli', self.cli))

    def approved_worktree(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, FIXTURE=str(root),
            GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@users.noreply.github.com',
            GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@users.noreply.github.com'))
        main, remote = root / 'main', root / 'origin.git'
        tree = main / '.git/featsship/child'
        git(root, 'init', '--bare', '--initial-branch=main', str(remote))
        git(root, 'clone', str(remote), str(main))
        git(main, 'commit', '--allow-empty', '-m', 'base')
        git(main, 'worktree', 'add', '-b', 'feature', str(tree))
        (tree / 'message').write_text('approved\n')
        git(tree, 'add', 'message')
        git(tree, 'commit', '-m', 'feature')
        git(tree, 'push', 'origin', 'main', 'feature')
        approved = git(tree, 'rev-parse', 'HEAD')
        hook = main / '.git/hooks/pre-push'
        hook.write_text('''#!/bin/sh
read src commit dst rest
[ "$dst" = refs/heads/main ] || exit 0
echo "$commit" >> "$FIXTURE/attempts"
test -e "$FIXTURE/repaired" && exit 0
echo 'Traceback: build failed after connection timed out' >&2
exit 1
''')
        hook.chmod(0o755)
        self.context['binding'].update(repository=str(remote), branch='feature',
            parent_branch='main', dispatch_thread='main-thread', test_command='git rev-parse HEAD >> "$FIXTURE/checks"')
        self.state.update(workdir=str(tree), commit=approved, remote_lease=approved, changes={'message': 'New text'})
        self.enterContext(chdir(tree))
        return root, tree, remote, approved

    def test_human_approval_leaves_an_unreserved_remote_untouched(self):
        root, tree, remote, approved = self.approved_worktree()
        (root / 'repaired').touch()
        self.state.pop('remote_lease')
        self.context['issue']['metadata'].clear()
        base = git(remote, 'rev-parse', 'main')
        git(remote, 'update-ref', 'refs/heads/feature', base)
        self.assertEqual(self.actions['merge_approved'](self.args, self.context)['phase'], 'done')
        self.assertEqual(git(remote, 'rev-parse', 'feature'), base)
        self.assertEqual(git(remote, 'rev-parse', 'main'), approved)

    def test_label_change_cannot_skip_label_or_remote_verification(self):
        root, tree, remote, approved = self.approved_worktree()
        self.args.on_label_change = approved
        self.state['label_wakeup'] = 'subscription'
        self.cli.side_effect = [ValueError('lookup failed'), None, [], {}]
        for reason in ('lookup failed', 'Cannot verify'):
            with self.assertRaisesRegex(ValueError, reason):
                self.actions['merge_approved'](self.args, self.context)
            self.assertIn('label_wakeup', self.state)
        git(remote, 'update-ref', 'refs/heads/feature', 'main')
        result = self.actions['merge_approved'](self.args, self.context)
        self.assertEqual(result['phase'], 'integration_error')
        self.assertIn('remote feature branch changed', self.state['integration_error'])
        self.assertNotIn('label_wakeup', self.state)
        self.assertFalse((root / 'checks').exists())
        self.assertEqual(git(remote, 'rev-parse', 'main'), git(tree, 'rev-parse', 'HEAD^'))

    def check_disconnect(self, receive, expected):
        root, tree, remote, approved = self.approved_worktree()
        (root / 'repaired').touch()
        server = root / 'receive'
        server.write_text(f'''#!/bin/sh
if test -e "$FIXTURE/dropped"; then exec git receive-pack "$@"; fi
touch "$FIXTURE/dropped"
git receive-pack --advertise-refs "$1"
{receive} >/dev/null
exit 1
''')
        server.chmod(0o755)
        git(tree, 'config', 'remote.origin.receivepack', str(server))
        traced = self.shipping.git = Mock(wraps=git)
        self.assertEqual(self.actions['merge_approved'](self.args, self.context)['phase'], 'done')
        self.assertEqual([call.args[1] for call in traced.call_args_list
                          if call.args[1] in ('push', 'ls-remote') and call.args[-1].endswith('refs/heads/main')], expected)
        self.assertEqual((root / 'checks').read_text().splitlines(), [approved] * 2)
        self.assertEqual(git(remote, 'rev-parse', 'main'), approved)
        self.assertFalse(tree.exists())

    def test_transient_disconnect_retries_automatically(self):
        self.check_disconnect('cat', ['push', 'ls-remote', 'push'])

    def test_accepted_push_with_lost_reply_is_never_repeated(self):
        self.check_disconnect('git receive-pack --stateless-rpc "$1"', ['push', 'ls-remote'])

    def test_persistent_outage_stops_for_reviewer(self):
        root, tree, remote, approved = self.approved_worktree()
        git(tree, 'config', 'remote.origin.receivepack', 'echo "Connection timed out" >&2; exit 1;')
        self.assertEqual(self.actions['merge_approved'](self.args, self.context)['phase'], 'integration_error')
        self.assertEqual([c.args for c in self.sleep.call_args_list], [(2,), (4,), (1,)])
        self.assertEqual(git(remote, 'rev-parse', 'feature'), approved)
        self.assertIn('Push to main failed', self.state['integration_error'])
        self.assertFalse((root / 'attempts').exists())

    def test_rejections_do_not_retry(self):
        for reason in ('Authentication failed', 'RPC failed; HTTP 403', '[remote rejected] (protected branch)',
                       'pre-receive hook declined', 'non-fast-forward', 'policy violation'):
            with self.subTest(reason=reason):
                self.shipping.git = Mock(side_effect=ValueError(reason + '\nfatal: the remote end hung up unexpectedly'))
                with self.assertRaises(ValueError):
                    self.shipping.push_parent('repo', 'main', 'approved')
                self.shipping.git.assert_called_once_with('repo', 'push', 'origin', 'approved:refs/heads/main', retry=False)

    def test_retry_requires_an_unchanged_remote_parent(self):
        for probe in ('other\trefs/heads/main', ''):
            with self.subTest(probe=probe):
                self.shipping.git = Mock(side_effect=[ValueError('Connection reset by peer'), probe, 'base'])
                with self.assertRaises(ValueError):
                    self.shipping.push_parent('repo', 'main', 'approved')
                commands = [c.args[1] for c in self.shipping.git.call_args_list]
                self.assertEqual(commands[:2], ['push', 'ls-remote'])
                self.assertEqual(commands.count('push'), 1)

    def test_lost_probe_rechecks_tip_before_pushing(self):
        self.shipping.git = Mock(side_effect=[ValueError('Connection reset'), ValueError('Could not resolve host'),
                                              'approved\trefs/heads/main'])
        self.shipping.push_parent('repo', 'main', 'approved', hooks='hooks')
        self.assertEqual([c.args[1] for c in self.shipping.git.call_args_list], ['-c', 'ls-remote', 'ls-remote'])

    def test_rejected_push_then_repair(self):
        root, tree, remote, approved = self.approved_worktree()
        result = self.actions['merge_approved'](self.args, self.context)
        self.assertEqual(result['phase'], 'integration_error')
        self.assertIn('build failed', self.state['integration_error'])
        self.sleep.assert_not_called()
        self.assertEqual((root / 'attempts').read_text().splitlines(), [approved])
        self.assertEqual(git(remote, 'rev-parse', 'feature'), approved)
        self.assertEqual(git(remote, 'rev-parse', 'main'), git(tree, 'rev-parse', 'HEAD^'))
        self.cli.assert_not_called()
        self.state['status'] = result['phase']
        self.actions['artifacts'](self.context)
        self.cli.assert_called_once()
        wake = self.cli.call_args.args
        self.assertEqual(wake[:4], ('issue', 'wakeup', 'create', 'child'))
        options = dict(zip(wake[4::2], wake[5::2]))
        self.assertEqual((options['--agent-id'], options['--parent']), ('reviewer', 'child-thread'))
        self.assertEqual((options['--mode'], options['--kind']), ('once', 'at'))
        self.assertIn('Push to main failed', options['--instruction'])
        self.assertIn(str(tree), options['--instruction'])
        self.assertIn('multica sop run shipping', options['--instruction'])
        self.assertNotIn('Traceback', options['--instruction'])
        self.shipping.comment.assert_not_called()

        (root / 'repaired').touch()
        self.context['phase'] = 'integration_error'
        self.assertEqual(self.actions['recover'](None, self.context)['phase'], 'done')
        self.assertEqual((root / 'checks').read_text().splitlines(), [approved] * 4)
        self.assertEqual((root / 'attempts').read_text().splitlines(), [approved] * 2)
        self.assertEqual(git(remote, 'rev-parse', 'main'), approved)
        self.assertFalse(tree.exists())
        self.assertEqual(sum(call.args[:2] == ('issue', 'wakeup') for call in self.cli.call_args_list), 1)

    def test_long_check_failure_and_wakeup_refusal(self):
        self.approved_worktree()
        self.context['binding']['test_command'] = 'printf "%05000d" 0; echo "Traceback: broken check"; exit 1'
        self.state['status'] = self.actions['merge_approved'](self.args, self.context)['phase']
        self.assertIn('broken check', self.state['integration_error'])
        self.assertLess(len(self.state['integration_error']), 1500)

        self.cli.side_effect = ValueError('wakeup permission denied')
        with self.assertRaisesRegex(SystemExit, 'wakeup permission denied') as error:
            self.actions['artifacts'](self.context)
        self.assertIn('Required checks before rebase failed', str(error.exception))
        self.assertNotIn('Traceback', str(error.exception))
        self.cli.assert_called_once()
