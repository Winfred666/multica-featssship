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
        self.assertEqual(self.wake_targets(), [self.developer])
        self.assertEqual(self.candidate(5)['status'], 'repair')
        repair = self.saved()
        self.assertFalse({'questionnaire', 'passed', 'failure_count'} & repair.keys())
        self.assertNotIn('featssship.experiment_evaluation', ws.db()['issues'][self.issue]['metadata'])
        self.assertEqual(self.wake_targets(), [self.developer, self.reviewer])
        self.assertIn('repair', self.step()['instruction'])
        self.assertEqual(self.step('measure')['status'], 'repair')
        ws.call(*shlex.split(rerun), cwd=self.tree)
        reviewer.write_text(original)
        reviewer.chmod(0o755)
        self.assertEqual(self.step('measure')['status'], 'report')
        self.assertEqual(self.saved()['commit'], repair['commit'])
        self.assertEqual(self.wake_targets(), [self.developer, self.reviewer])
        self.assertEqual(self.measurements, ['5'])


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
