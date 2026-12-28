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
            command, reply = ws.batch_callback(SKILL, actor, 'candidate_ready', 'agent', summary='Public checks passed.',
                                               changes=json.dumps({score_path: 'Sets the variant score.'}))
            self.step(*command[4:], actor=reply)
            if self.step('measure', actor=actor)['status'] == 'review':
                self.step('rework', '--finding', 'Improve the score.', actor=actor)
                ws.call('git', 'commit', '--allow-empty', '-m', 'rework in progress', cwd=tree)
            else:
                report = ws.review_report(actor, SKILL)
                self.step('submit', '--pdf', report, actor=actor)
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

    def test_first_approval_reserves_module_through_cleanup_retry(self):
        self.prepare()
        ws = self.ws
        alpha = self.report(6)
        pairs = self.variants(beta=('Ranking', 9), gamma=('Ranking', 7), delta=('Other', 3))
        pairs['alpha'] = self.issue, alpha
        beta, winner = pairs['beta']
        gamma, preserved = pairs['gamma']
        delta, rework = pairs['delta']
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
        move(delta, 'Ranking')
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
            check(name, 'in_progress' if name == 'delta' else 'in_review')

        edit = Path(rework['worktree']) / 'solution/ranking/delta/score'
        edit.write_text('4')
        with patch.object(self.transport, 'do_PUT', lambda request: None):
            outage = dict(self.main_env, FEATSSSHIP_NET_RETRY_SECONDS='0')
            blockers = self.step(*publish, actor=outage, ok=False)['error']['message']
        self.assertIn(self.issue, blockers)
        self.assertIn(delta, blockers)
        self.assertEqual(ws.call('git', 'rev-parse', 'main', cwd=ws.remote).stdout.strip(), winner['commit'])
        check('alpha', 'in_review')
        check('gamma', 'in_review')
        check('delta', 'in_progress')
        self.assertEqual(edit.read_text(), '4')
        ws.call('git', 'commit', '-am', 'preserve edits', cwd=edit.parent)
        move(gamma, 'ranking')

        self.assertEqual(self.step(*publish, actor=self.main_env)['status'], 'done')
        self.answer('approve', question=alpha['questionnaire']['que_comment_id'])
        check('alpha', 'cancelled')
        check('beta', 'done')
        check('gamma', 'in_review')
        check('delta', 'cancelled')
        self.assertEqual(ws.call('git', 'rev-parse', 'HEAD', cwd=preserved['worktree']).stdout.strip(), preserved['commit'])
        self.assertEqual(ws.db()['issues']['rival'], rival)
        commits = ws.call('git', 'log', '--format=%H', alpha['base'] + '..main', cwd=ws.remote)
        self.assertEqual(commits.stdout.splitlines(), [winner['commit']])
