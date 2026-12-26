"""Exercise both approval entry points against the same disposable Git history."""
from contextlib import chdir
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'installation'), str(ROOT / 'delegation/normal/dev-rev'),
                str(ROOT / 'delegation/split/devrev_split')]
from featssship import config_ref, git
from test_workflow import MULTICA, WorkflowFixture


class PackagedApprovalTests(WorkflowFixture):
    def test_dev_retry_after_checkpoint_write_failure(self):
        self.install()
        main, thread, name, env, path = self.start_batch([dict(name='repair', request='Repair message.', manual=False)])
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        self.confirm(name, env)
        child, = [row for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']]
        tree = self.repo / '.git/featsship' / child['id']
        env.update(MULTICA_ISSUE_ID=child['id'], MULTICA_AGENT_ID=child['assignee_id'], MULTICA_COMMENT_ID='')
        skill = 'multica-featssship-develop-review'

        def step(*args, ok=True):
            return json.loads(self.call(MULTICA, 'sop', 'run', skill, *args, cwd=tree, env=env, ok=ok).stdout)

        step()
        (tree / 'message.txt').write_text('shipped\n')
        self.call('git', 'commit', '-am', child['title'], cwd=tree)
        step('submit', '--summary', 'Ship', '--changes', '{"message.txt":"Ship"}')
        approved = git(tree, 'rev-parse', 'HEAD')
        self.call('git', 'commit', '--allow-empty', '-m', 'advance main')
        self.call('git', 'push', 'origin', 'main')
        upstream = git(self.remote, 'rev-parse', 'main')
        env['MULTICA_AGENT_ID'] = config_ref(main)['installed_reviewer_id']
        finding = 'Verified.'
        report = self.review_file(self.base, '<!doctype html><html><body>Approved review.</body></html>')
        failed = step('approve', '--finding', finding, '--report', str(self.base / 'missing.html'), ok=False)
        self.assertEqual(failed['status'], 'review')
        self.assertIn('local HTML file', failed['error']['message'])
        failed = self.call(MULTICA, 'sop', 'run', skill, 'approve', '--finding', finding, '--report', report,
                           cwd=tree, env=dict(env, FEATSSSHIP_FAIL_UPLOAD='1'), ok=False)
        self.assertEqual(json.loads(failed.stdout)['status'], 'review')
        self.assertIn('attachment publication', json.loads(failed.stdout)['error']['message'])
        self.assertFalse(any(row.get('issue_id') == child['id'] and row.get('filename') == 'review.html'
                             for row in self.db().get('attachments', {}).values()))
        with patch.dict(env, FEATSSSHIP_FAIL_KEY='sop.' + skill):
            failure = step('approve', '--finding', finding, '--report', report, ok=False)
        self.assertEqual(failure['error']['code'], 'state_write_failed')
        first_report, = [row for row in self.db()['attachments'].values()
                         if row.get('issue_id') == child['id'] and row.get('filename') == 'review.html']
        self.assertEqual(first_report['artifact_revision'], 1)
        self.assertEqual(git(tree, 'rev-parse', 'HEAD'), approved)
        self.assertEqual(git(self.repo, 'rev-parse', 'main'), upstream)
        self.assertEqual(git(self.remote, 'rev-parse', 'main'), upstream)
        Path(report).write_text('<!doctype html><html><body>Retried review.</body></html>')
        self.assertEqual(step('approve', '--finding', finding, '--report', report)['status'], 'done')
        final_report, = [row for row in self.db()['attachments'].values()
                         if row.get('issue_id') == child['id'] and row.get('filename') == 'review.html']
        self.assertEqual((final_report['id'], final_report['markdown_url']), (first_report['id'], first_report['markdown_url']))
        self.assertEqual(final_report['artifact_revision'], 2)
        self.assertEqual(final_report['data'], '<!doctype html><html><body>Retried review.</body></html>')
        self.assertEqual(git(self.repo, 'rev-parse', 'main'), git(self.remote, 'rev-parse', 'main'))
        self.assertEqual(git(self.remote, 'rev-parse', 'main^'), upstream)
        self.assertEqual(git(self.remote, 'show', 'main:message.txt'), 'shipped')

        done = config_ref(self.db()['issues'][child['id']], 'sop.' + skill)
        finding = 'Correct the shipped message.'
        command, actor = self.batch_callback(skill, env, 'amend', finding=finding)
        self.call(*command, cwd=done['workdir'], env=actor)
        db = self.db()
        self.assertEqual(db['issues'][child['id']]['assignee_id'], child['assignee_id'])
        self.assertTrue(any(row['issue_id'] == main['id'] and row['parent_id'] == thread and finding in row['content']
                            for row in db['comments']))
        self.assertIn('Developer', step('push', '--changes', '{}', ok=False)['error']['message'])
        env['MULTICA_AGENT_ID'] = child['assignee_id']
        (tree / 'message.txt').write_text('corrected\n')
        self.call('git', 'commit', '--amend', '-a', '--no-edit', cwd=tree)
        self.assertEqual(step('push', '--changes', '{"message.txt":"Correct the message."}')['status'], 'done')
        self.assertEqual(git(self.remote, 'show', 'main:message.txt'), 'corrected')


class ApprovedIntegrationTests(unittest.TestCase):
    def test_approved_publication(self):
        for workflow in ('dev', 'exp'):
            for scenario in ('local_only', 'advanced', 'rejected_then_advanced'):
                with self.subTest(workflow=workflow, scenario=scenario), tempfile.TemporaryDirectory() as directory:
                    self.exercise(Path(directory), workflow, scenario)

    def exercise(self, root, workflow, scenario):
        main, remote = root / 'main', root / 'origin.git'
        tree = main / '.git/featsship/child'
        git(root, 'init', '--bare', '-b', 'main', str(remote))
        git(root, 'clone', str(remote), str(main))
        git(main, 'config', 'user.name', 'Fixture')
        git(main, 'config', 'user.email', 'fixture@users.noreply.github.com')
        git(main, 'commit', '--allow-empty', '-m', 'base')
        git(main, 'push', 'origin', 'main')
        base = git(main, 'rev-parse', 'HEAD')
        git(main, 'worktree', 'add', '-b', 'candidate', str(tree), 'origin/main')
        (tree / 'result').write_text('approved')
        git(tree, 'add', 'result')
        git(tree, 'commit', '-m', 'approved change')
        approved = git(tree, 'rev-parse', 'HEAD')
        (main / 'layout').write_text('independent')
        git(main, 'add', 'layout')
        git(main, 'commit', '-m', 'layout')
        layout = git(main, 'rev-parse', 'HEAD')
        if scenario == 'advanced':
            git(main, 'push', 'origin', 'main')
        if scenario != 'local_only':
            git(main, 'reset', '--keep', base)

        hook = main / '.git/hooks/pre-push'
        hook.write_text('#!/bin/sh\ngit rev-parse main >> "$PUSH_LOG"\n')
        hook.chmod(0o755)
        attempts = root / 'pushes'
        state = dict(commit=approved)
        saved = []

        def save_state():
            saved.append(state.copy())

        binding = dict(repository=str(remote), parent_branch='main', branch='candidate',
                       dispatch_thread='thread', test_command='false')
        context = dict(binding=binding, state=state, issue_id='child', issue={'metadata': {}},
                       phase='final_approve', save_state=save_state)
        with patch.dict(sys.modules, sop=Mock()), patch.dict(os.environ, PUSH_LOG=str(attempts)), chdir(main):
            import adoption
            import integration
            import shipping
            shipping.cli = adoption.cli = Mock(return_value=dict(id='child', metadata={}))
            adoption.link_config = Mock()
            if workflow == 'dev':
                state.update(changes={'result': 'Adds the approved result.'})
                binding['test_command'] = 'git rev-parse HEAD >> "$PUSH_LOG.checks"'
            else:
                context.update(issue_id='review', phase='integration', skill='split')
                binding['main_issue_id'] = 'main'
                context['issue'].update(id='review', parent_issue_id='main', title='rev-exp(test): try')
                state.update(base=base, worktree=str(tree), developer_issue_id='child')
                context['issue']['metadata'][adoption.EVALUATION_KEY] = dict(commit=approved, base=base, approved_module='test')

            def integrate():
                if workflow == 'exp':
                    with patch('adoption.prepare_hook', return_value=None), patch('adoption.variants', return_value=(context['issue'], [])):
                        adoption.finish(SimpleNamespace(event='integrate'), context)
                else:
                    result = integration.merge_approved(SimpleNamespace(), context)
                    if result['phase'] == 'integration_error':
                        context['phase'] = 'integration_error'
                        raise ValueError(state['integration_error'])

            rejected = scenario == 'rejected_then_advanced'
            if rejected:
                reject = remote / 'hooks/pre-receive'
                reject.write_text('#!/bin/sh\nexit 1\n')
                reject.chmod(0o755)
                with self.assertRaisesRegex(ValueError, 'pre-receive hook declined'):
                    integrate()
                self.assertEqual(saved[-1]['integrated'], approved)
                reject.unlink()
            elif scenario == 'local_only':
                with self.assertRaisesRegex(ValueError, 'unpublished work'):
                    integrate()
                self.assertFalse(attempts.exists())

            if scenario != 'advanced':
                self.assertEqual(git(remote, 'rev-parse', 'main'), base)
                self.assertEqual(git(main, 'rev-parse', 'main'), approved if rejected else layout)
                self.assertEqual(git(tree, 'rev-parse', 'HEAD'), approved)
                self.assertFalse(git(tree, 'status', '--porcelain'))
                adoption.link_config.assert_not_called()
                self.assertFalse(any(call.args[1] in ('status', 'update') for call in shipping.cli.call_args_list))
                git(remote, 'fetch', str(main), layout + ':refs/heads/main')

            if rejected:
                interrupted = main / '.git/MERGE_HEAD'
                interrupted.write_text(layout + '\n')
                with self.assertRaisesRegex(ValueError, 'interrupted Git operation'):
                    integrate()
                interrupted.unlink()
                self.assertEqual(git(main, 'rev-parse', 'main'), approved)
                self.assertEqual(git(remote, 'rev-parse', 'main'), layout)
                state.clear()
                state.update(saved[-1])

            integrate()
            published = git(remote, 'rev-parse', 'main')
            self.assertEqual(saved[-1]['integrated'], published)
            self.assertEqual(attempts.read_text().splitlines(), [approved, published] if rejected else [published])
            self.assertEqual(git(main, 'rev-parse', 'main'), published)
            self.assertEqual(git(remote, 'rev-parse', 'main^'), layout)
            self.assertEqual(git(remote, 'log', '--format=%s', base + '..main'), 'approved change\nlayout')
            self.assertEqual(git(remote, 'show', 'main:result'), 'approved')
            self.assertEqual(git(remote, 'show', 'main:layout'), 'independent')
            self.assertFalse(tree.exists())
            if workflow == 'dev':
                checks = [approved] * 3 + [published] * 3 if rejected else [approved, published]
                self.assertEqual((root / 'pushes.checks').read_text().splitlines(), checks)
            else:
                self.assertEqual(adoption.link_config.call_args.args[1]['integrated'], published)
