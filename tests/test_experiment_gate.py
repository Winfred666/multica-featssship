"""Exercise the public gate on the packaged questionnaire."""
import shlex

from test_experiment_decision import ExperimentFixture
from exp_layout import run_pair


class ExperimentGateTests(ExperimentFixture):
    direction_reviewer = True

    def test_committed_pass_scores_once_before_audit(self):
        self.prepare()
        self.assertEqual(self.candidate(6)['status'], 'report')
        self.assertEqual((self.ws.base / 'public-checks').read_text().splitlines(), ['6'])
        self.assertEqual(self.measurements, ['6'])
        self.assertEqual(self.wake_targets(), [self.developer, self.reviewer])

    def test_public_failure_retries_same_question_before_measure(self):
        self.prepare()
        ws = self.ws
        before = self.saved()
        description = ws.db()['issues'][self.child]['description']
        rerun = next(part for part in description.split('`') if self.paths['benchmark_dev'] in part)
        self.assertIn('--public-python', rerun)
        (self.tree / self.score_path).write_text('00')
        ws.call('git', 'commit', '-am', 'exp(Ranking): try alpha', cwd=self.tree)
        self.assertEqual(run_pair(self.tree, before['base'], self.paths, self.paths['args'][0], commit='HEAD'), 0)
        ws.call(*shlex.split(rerun), cwd=self.tree)
        self.assertFalse((ws.base / 'public-checks').exists())
        reviewer = ws.repo / self.paths['benchmark_rev']
        original = reviewer.read_text()
        reviewer.unlink()
        failed = self.answer('candidate_ready', 'agent', summary='Zero.', ok=False)
        self.assertIn('target missed', failed['error']['message'])
        self.assertEqual(failed['error']['code'], 'benchmark_dev')
        pending = self.saved()
        self.assertEqual(pending['status'], 'develop')
        self.assertEqual(pending['questionnaire'], before['questionnaire'])
        self.assertFalse({'commit', 'submission', 'passed', 'failure_count'} & pending.keys())
        self.assertEqual(self.measurements, [])
        self.assertEqual((ws.base / 'public-checks').read_text().splitlines(), ['00'])
        self.assertEqual(self.wake_targets(), [self.developer, self.developer])
        notice, = [row for row in ws.db()['comments'] if 'target missed' in row['content']]
        self.assertEqual((notice['issue_id'], notice['parent_id']), (self.child, before['questionnaire']['forwarded_comment_id']))
        self.assertEqual(notice['trigger_outcomes'], [dict(target_id=self.developer, status='queued')])
        self.assertEqual(self.candidate(5)['status'], 'repair')
        repair = self.saved()
        self.assertFalse({'questionnaire', 'passed', 'failure_count'} & repair.keys())
        self.assertNotIn('featssship.experiment_evaluation', ws.db()['issues'][self.issue]['metadata'])
        self.assertEqual(self.wake_targets(), [self.developer, self.developer, self.reviewer])
        self.assertIn('repair', self.step()['instruction'])
        self.assertEqual(self.step('measure')['status'], 'repair')
        ws.call(*shlex.split(rerun), cwd=self.tree)
        reviewer.write_text(original)
        reviewer.chmod(0o755)
        self.assertEqual(self.step('measure')['status'], 'report')
        self.assertEqual(self.saved()['commit'], repair['commit'])
        self.assertEqual(self.wake_targets(), [self.developer, self.developer, self.reviewer])
        self.assertEqual(self.measurements, ['5'])

    def test_missing_public_checker_wakes_reviewer_before_execution(self):
        self.prepare()
        before = self.saved()
        (self.ws.repo / self.paths['benchmark_dev']).unlink()
        failed = self.candidate(6, ok=False)
        self.assertIn('no verdict', failed['error']['message'])
        self.assertEqual(self.wake_targets(), [self.developer, self.reviewer])
        self.assertEqual(self.saved()['questionnaire'], before['questionnaire'])
        self.assertEqual(self.measurements, [])

    def test_unscored_public_check_wakes_direction_reviewer_once(self):
        self.prepare()
        self.candidate(3)
        before = self.saved()
        checker = self.ws.repo / self.paths['benchmark_dev']
        original = checker.read_text()
        error = '#!/bin/sh\necho unpublished-output\necho unpublished-output >&2\nexit 23\n'
        checker.write_text(error)
        failed = self.candidate(7, ok=False)
        self.assertIn('no verdict', failed['error']['message'])
        self.assertNotIn('unpublished-output', str(failed))
        self.assertEqual(self.wake_targets(), [self.developer, self.developer, self.reviewer])
        checker.write_text('#!/bin/sh\nexit 10\n')
        for _ in range(2):
            miss = self.answer('candidate_ready', 'agent', summary='Retry.', ok=False)
            self.assertIn('target missed', miss['error']['message'])
        checker.write_text(error)
        self.answer('candidate_ready', 'agent', summary='Retry.', ok=False)
        pending = self.saved()
        self.assertEqual(pending['status'], 'develop')
        self.assertEqual(pending['questionnaire'], before['questionnaire'])
        self.assertEqual(pending['failure_count'], 1)
        self.assertFalse({'commit', 'submission', 'passed'} & pending.keys())
        self.assertEqual(self.measurements, ['3'])
        self.assertEqual(self.wake_targets(), [self.developer, self.developer, self.reviewer, self.developer])
        db = self.ws.db()
        self.assertNotIn('unpublished-output', str(db))
        notice, = [row for row in db['comments'] if 'no verdict' in row['content']]
        self.assertEqual(notice['issue_id'], self.issue)
        self.assertEqual(notice['trigger_outcomes'], [dict(target_id=self.reviewer, status='queued')])
        checker.write_text(original)
        self.assertEqual(self.answer('candidate_ready', 'agent', summary='Retry.')['status'], 'report')
        self.assertEqual(self.measurements, ['3', '7'])
        self.assertNotIn('public_notices', self.saved())


class ExperimentAttemptTests(ExperimentFixture):
    experiment = dict(max_attempts=10)

    def test_tenth_miss_wakes_reviewer(self):
        self.prepare()
        for count in range(1, 10):
            self.assertEqual(self.candidate(1 + count % 4)['status'], 'develop')
            self.assertEqual(self.saved()['failure_count'], count)
        self.assertEqual(self.wake_targets(), [self.developer] * 10)
        self.candidate(3)
        self.assertEqual(self.saved()['status'], 'failure_report')
        self.assertEqual(self.wake_targets(), [self.developer] * 10 + [self.reviewer])
        self.assertIn('Target missed on attempt 10', self.step()['instruction'])
        self.submit_report('manual_heal')
