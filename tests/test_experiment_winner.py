"""Publication, cancellation and cleanup across competing Reviewer issues."""
import json
from pathlib import Path
from unittest.mock import patch

from test_workflow import MULTICA, config_ref
from test_experiment_decision import ExperimentFixture, SKILL


class ExperimentWinnerTests(ExperimentFixture):
    def variants(self, **cases):
        ws = self.ws
        batch = [dict(name=name, module=module, direction='alternate' if name == 'beta' else 'trial',
                      experiment=self.paths, action='try ' + name, request='Test ' + name)
                 for name, (module, _) in cases.items()]
        _, _, name, env, path = ws.start_batch(batch)
        ws.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        ws.confirm(name, env)
        pairs = {}
        for variant, (module, score) in cases.items():
            subject = f'exp({module}): try {variant}'
            db = ws.db()
            review = next(row['id'] for row in db['issues'].values() if row['title'] == 'rev-' + subject)
            actor = dict(self.env, MULTICA_ISSUE_ID=review)
            thread = next(row['id'] for row in db['comments'] if row['issue_id'] == review)
            self.step('--thread', thread, actor=actor)
            self.step('prepare', actor=actor)
            tree = Path(config_ref(ws.db()['issues'][review], 'sop.' + SKILL)['worktree'])
            score_path = f'solution/ranking/{variant}/score'
            (tree / score_path).write_text(str(score))
            ws.call('git', 'add', score_path, cwd=tree)
            ws.call('git', 'commit', '-m', subject, cwd=tree)
            command, reply = ws.batch_callback(SKILL, actor, 'candidate_ready', 'agent', summary='Public checks passed.')
            self.step(*command[4:], actor=reply)
            self.step('measure', actor=actor)
            if score < 5:
                self.step('rework', '--finding', 'Improve the score.', actor=actor)
                ws.call('git', 'commit', '--allow-empty', '-m', 'rework in progress', cwd=tree)
            else:
                self.step('submit', '--review', f'{variant} scored {score}.', actor=actor)
            pairs[variant] = review, config_ref(ws.db()['issues'][review], 'sop.' + SKILL)
        return pairs

    def approve(self, issue):
        actor = dict(self.env, MULTICA_ISSUE_ID=issue)
        command, reply = self.ws.batch_callback(SKILL, actor, 'approve')
        self.assertEqual(self.step(*command[4:], actor=reply)['status'], 'integration')

    def test_cancelled_unpublished_winner_releases_original_module(self):
        self.prepare()
        self.report(6)
        self.answer('approve')
        pairs = self.variants(beta=('Other', 9), gamma=('Ranking', 7))
        self.ws.call('multica', 'issue', 'update', self.issue, '--title', 'rev-exp(Other): moved alpha', env=self.env)
        beta = pairs['beta'][0]
        self.approve(beta)
        self.step('integrate', '--issue', beta, actor=self.main_env)
        issues = self.ws.db()['issues']
        self.assertEqual([issues[key]['status'] for key in (self.issue, self.child)], ['cancelled'] * 2)
        self.assertFalse(self.tree.exists())
        self.approve(pairs['gamma'][0])

    def test_resume_interrupted_loser_cancellation(self):
        self.prepare()
        self.report(6)
        pairs = self.variants(beta=('Ranking', 9), other=('Ranking', 7))
        beta, winner = pairs['beta']
        other, preserved = pairs['other']
        self.approve(beta)
        publish = ('integrate', '--issue', beta)
        key = 'sop.' + SKILL
        writes = sum(call[:3] == ['issue', 'metadata', 'set'] and call[4:6] == ['--key', key]
                     for call in self.ws.db()['calls'])
        fail_save = dict(self.main_env, FEATSSSHIP_FAIL_KEY=key, FEATSSSHIP_FAIL_AT=str(writes + 2))

        def assert_pending():
            issues = self.ws.db()['issues']
            self.assertEqual([issues[i]['status'] for i in (self.issue, self.child, beta)], ['in_review'] * 3)
            self.assertTrue(self.tree.exists())
            self.assertTrue(self.ws.call('git', 'branch', '--list', 'feat/trial/alpha').stdout)
            self.assertEqual(self.ws.call('git', 'rev-parse', 'main', cwd=self.ws.remote).stdout.strip(), winner['commit'])

        self.assertEqual(self.step(*publish, actor=fail_save, ok=False)['error']['code'], 'state_write_failed')
        assert_pending()
        put = self.transport.do_PUT
        unavailable = True

        def interrupt_claim(request):
            nonlocal unavailable
            if request.path == '/api/issues/' + other:
                db = self.ws.db()
                row = db['issues'][other]
                row.update(status='cancelled', revision=row['revision'] + 1)
                db.setdefault('timeline', {})[other] = [dict(actor_id='another-agent', details=dict(to='cancelled'))]
                self.ws.db_path.write_text(json.dumps(db))
                return put(request)
            if unavailable:
                unavailable = False
                return request.send_error(503)
            write = request.wfile.write
            request.wfile.write = lambda data: write(b'{}' if data.startswith(b'{') else data)
            put(request)

        with patch.object(self.transport, 'do_PUT', interrupt_claim):
            message = self.step(*publish, actor=self.main_env, ok=False)['error']['message']
            self.assertIn('503', message)
            self.assertNotIn(other, message)
            assert_pending()
            self.step(*publish, actor=dict(self.main_env, FEATSSSHIP_FAIL_STATUS='cancelled'), ok=False)
        issues = self.ws.db()['issues']
        self.assertEqual((issues[self.issue]['status'], issues[self.child]['status']), ('cancelled', 'in_review'))
        self.assertFalse(self.tree.exists())
        self.assertFalse(self.ws.call('git', 'branch', '--list', 'feat/trial/alpha').stdout)
        self.assertEqual(self.step(*publish, actor=self.main_env)['status'], 'FINISHED')
        self.assertEqual(self.ws.db()['issues'][self.child]['status'], 'cancelled')
        self.assertIsNone(self.saved())
        issues = self.ws.db()['issues']
        self.assertEqual((issues[other]['status'], issues[preserved['developer_issue_id']]['status']), ('cancelled', 'in_review'))
        self.assertTrue(Path(preserved['worktree']).exists())
        self.assertTrue(self.ws.call('git', 'branch', '--list', 'feat/trial/other').stdout)
        self.assertEqual(self.ws.call('git', 'rev-parse', 'main', cwd=self.ws.remote).stdout.strip(), winner['commit'])

    def test_first_approval_reserves_module_until_verified_integration(self):
        self.prepare()
        ws = self.ws
        alpha = self.report(6)
        pairs = self.variants(beta=('Ranking', 9), gamma=('Other', 3), delta=('Ranking', 7),
                              moved=('Ranking', 8), edited=('Ranking', 8))
        pairs['alpha'] = self.issue, alpha
        beta, winner = pairs['beta']
        gamma, rework = pairs['gamma']
        self.assertNotIn('commit', rework)

        def check(name, status):
            review, state = pairs[name]
            issues = ws.db()['issues']
            self.assertEqual([issues[i]['status'] for i in (review, state['developer_issue_id'])], [status] * 2)
            active = status in ('in_progress', 'in_review')
            self.assertEqual(Path(state['worktree']).exists(), active)
            self.assertEqual(bool(ws.call('git', 'branch', '--list', 'feat/*/' + name).stdout), active)

        def move(issue, module):
            ws.call('multica', 'issue', 'update', issue, '--title', f'rev-exp({module}): moved')

        db = ws.db()
        rival = dict(db['issues'][self.issue], id='rival', parent_issue_id='another-main',
                     metadata={'featssship.experiment_evaluation': json.dumps(dict(approved_module='Ranking'))})
        db['issues']['rival'] = rival
        ws.db_path.write_text(json.dumps(db))
        move(gamma, 'Ranking')
        command, reply = ws.batch_callback(SKILL, dict(self.env, MULTICA_ISSUE_ID=beta), 'approve')
        with ws.paused(command, reply, f'issue metadata set {beta} --key sop.{SKILL}') as approval:
            self.assertIn('already has an approved variant', self.answer('approve', ok=False)['error']['message'])
        self.assertEqual(json.loads(approval.result().stdout)['status'], 'integration')
        publish = ('integrate', '--issue', beta)
        hook = ws.remote / 'hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        self.assertIn('rejected', self.step(*publish, actor=self.main_env, ok=False)['error']['message'])
        hook.unlink()
        self.assertIn('already has an approved variant', self.answer('approve', ok=False)['error']['message'])
        self.assertEqual(ws.call('git', 'rev-parse', 'main', cwd=ws.remote).stdout.strip(), alpha['base'])
        for name in pairs:
            check(name, 'in_progress' if name == 'gamma' else 'in_review')

        move(pairs['moved'][0], 'ranking')
        edit = Path(rework['worktree']) / 'solution/ranking/gamma/score'
        edit.write_text('4')
        put = self.transport.do_PUT

        def concurrent_edit(request):
            if request.path == '/api/issues/' + pairs['edited'][0]:
                move(pairs['edited'][0], 'Other')
            put(request)

        with patch.object(self.transport, 'do_PUT', concurrent_edit):
            self.assertIn(gamma, self.step(*publish, actor=self.main_env, ok=False)['error']['message'])
        check('alpha', 'cancelled')
        check('delta', 'cancelled')
        check('gamma', 'in_progress')
        self.assertEqual(edit.read_text(), '4')
        ws.call('git', 'commit', '-am', 'preserve edits', cwd=edit.parent)
        self.assertEqual(self.step(*publish, actor=self.main_env)['status'], 'FINISHED')
        self.answer('approve', question=alpha['questionnaire']['que_comment_id'])
        check('gamma', 'cancelled')
        check('beta', 'done')
        check('moved', 'in_review')
        check('edited', 'in_review')
        self.assertEqual(ws.db()['issues'][pairs['edited'][0]]['title'], 'rev-exp(Other): moved')
        self.assertEqual(ws.db()['issues']['rival'], rival)
        commits = ws.call('git', 'log', '--format=%H', alpha['base'] + '..main', cwd=ws.remote)
        self.assertEqual(commits.stdout.splitlines(), [winner['commit']])
