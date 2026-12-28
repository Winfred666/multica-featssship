"""Exercise the public gate on the packaged questionnaire."""
import shlex

from test_experiment_decision import ExperimentFixture
from exp_layout import run_pair


class ExperimentGateTests(ExperimentFixture):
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
        self.assertNotEqual(ws.call(*shlex.split(rerun), cwd=self.tree, ok=False).returncode, 0)
        reviewer = ws.repo / self.paths['benchmark_rev']
        original = reviewer.read_text()
        reviewer.unlink()
        failed = self.answer('candidate_ready', 'agent', summary='Zero.', ok=False)
        self.assertIn(self.paths['benchmark_dev'] + ' on solution/ranking/alpha/ exited 1', failed['error']['message'])
        self.assertEqual(failed['error']['code'], 'benchmark_dev')
        pending = self.saved()
        self.assertEqual(pending['status'], 'develop')
        self.assertEqual(pending['questionnaire'], before['questionnaire'])
        self.assertFalse({'commit', 'submission', 'passed', 'failure_count'} & pending.keys())
        self.assertEqual(self.measurements, [])
        failed = self.candidate(5, ok=False)
        self.assertEqual(failed['error']['code'], 'benchmark_setup')
        self.assertEqual(self.saved()['questionnaire'], before['questionnaire'])
        self.assertNotIn('failure_count', self.saved())
        self.assertEqual(self.reviewer_wakes(), 0)
        ws.call(*shlex.split(rerun), cwd=self.tree)
        reviewer.write_text(original)
        reviewer.chmod(0o755)
        self.answer('candidate_ready', 'agent', summary='Public checks passed.')
        self.assertEqual(self.saved()['status'], 'report')
        self.assertEqual(self.reviewer_wakes(), 1)
        self.assertEqual(self.measurements, ['5'])


class ExperimentAttemptTests(ExperimentFixture):
    experiment = dict(max_attempts=10)

    def test_tenth_miss_wakes_reviewer(self):
        self.prepare()
        for count in range(1, 10):
            self.assertEqual(self.candidate(1 + count % 4)['status'], 'develop')
            self.assertEqual(self.saved()['failure_count'], count)
        self.assertEqual(self.reviewer_wakes(), 0)
        self.candidate(3)
        self.assertEqual(self.saved()['status'], 'failure_report')
        self.assertEqual(self.reviewer_wakes(), 1)
        self.assertIn('Target missed on attempt 10', self.step()['instruction'])
        self.submit_report('manual_heal')
