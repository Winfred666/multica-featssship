"""Exercise the public gate on the packaged questionnaire."""
from io import BytesIO
import json
import shlex
from unittest.mock import patch

from test_experiment_decision import ExperimentFixture, SKILL
from exp_layout import run_pair
from featssship import DELEGATION_KEY


class ExperimentRecipeTests(ExperimentFixture):
    issue_fields = dict(mutation_recipe=[
        dict(required=False, hint='Ask Community Researcher about alternatives.'),
        dict(required=True, hint='Test one change on the same cases.'),
    ])

    def test_approved_recipe_reaches_each_developer_question_once(self):
        self.prepare()
        db = self.ws.db()
        batch = self.ws.document(db['issues'][self.child], DELEGATION_KEY)
        for item in (batch['issues'][0], batch['resolved'][0]):
            self.assertEqual(item['mutation_recipe'], self.issue_fields['mutation_recipe'])
        self.assertNotIn('Community Researcher', db['issues'][self.child]['description'])
        self.assertEqual(self.candidate('00')['status'], 'develop')
        self.assertEqual(self.candidate(3)['status'], 'develop')
        self.assertEqual(self.candidate(6)['status'], 'report')
        self.assertEqual(self.step('rework', '--finding', 'Check ties.')['status'], 'develop')
        self.assertEqual(self.wake_targets(), [self.developer] * 3 + [self.reviewer, self.developer])
        first, public, scored, rework = [r['content'] for r in self.ws.db()['comments']
                                         if r['issue_id'] == self.child and '[Question]' in r['content']]
        self.assertIn('Public DEV target missed', public)
        self.assertIn('Attempt 1 of 5', scored)
        self.assertIn('Check ties.', rework)
        for prompt in (first, public, scored, rework):
            self.assertIn('parent, change, DEV evidence and comparison', prompt)
            self.assertIn('only public information', prompt)
            self.assertEqual([line for line in prompt.splitlines() if line.startswith('- ')], [
                '- Optional: Ask Community Researcher about alternatives.',
                '- Required: Test one change on the same cases.'])


class ExperimentGateTests(ExperimentFixture):
    direction_reviewer = True

    def test_committed_pass_scores_once_before_audit(self):
        self.prepare()
        self.assertEqual(self.candidate(6)['status'], 'report')
        self.assertEqual((self.ws.base / 'public-checks').read_text().splitlines(), ['6'])
        self.assertEqual(self.measurements, ['6'])
        self.assertEqual(self.wake_targets(), [self.developer, self.reviewer])

    def miss_callback(self, score):
        self.prepare()
        ws = self.ws
        (self.tree / self.score_path).write_text(score)
        ws.call('git', 'commit', '-am', 'exp(Ranking): try alpha', cwd=self.tree)
        assignee = ws.db()['issues'][self.issue]['assignee_id']
        command, actor = ws.batch_callback(SKILL, dict(self.env, MULTICA_AGENT_ID=assignee),
                                           'candidate_ready', 'agent', summary='Try a score.',
                                           changes=json.dumps({self.score_path: 'Sets the score.'}))
        return command[4:], actor

    def test_interrupted_miss_resumes_only_the_developer_question(self):
        command, actor = self.miss_callback('3')
        question = self.saved()['questionnaire']['que_comment_id']
        get = self.transport.do_GET

        def timeout(request):
            if request.path.startswith(f'/api/issues/{self.issue}/comments?thread={question}'):
                return request.send_error(504, 'TLS handshake timed out')
            get(request)

        with patch.object(self.transport, 'do_GET', timeout):
            failure = self.step(*command, actor=actor, ok=False)
        self.assertIn('TLS handshake timed out', failure['error']['message'])
        self.assertEqual(self.saved()['failure_count'], 1)
        self.assertEqual(self.wake_targets(), [self.developer])
        self.assertEqual(self.step(actor=dict(self.env, MULTICA_AGENT_ID=actor['MULTICA_AGENT_ID']))['status'], 'develop')
        pending = self.saved()
        self.assertEqual(pending['failure_count'], 1)
        self.assertNotEqual(pending['questionnaire']['que_comment_id'], question)
        comments = self.ws.db()['comments']
        self.assertEqual(self.step(*command, actor=actor, ok=False)['error']['code'], 'unauthorized')
        self.assertEqual(self.ws.db()['comments'], comments)
        self.assertEqual(self.saved(), pending)
        self.ws.call('git', 'commit', '--allow-empty', '-m', 'exp(Ranking): try alpha', cwd=self.tree)
        unchanged = self.answer('candidate_ready', 'agent', summary='Try a score.')
        self.assertEqual(unchanged, dict(status='develop', instruction='End this turn silently.'))
        self.assertEqual(self.saved()['questionnaire'], pending['questionnaire'])
        self.assertEqual(self.wake_targets(), [self.developer] * 3)
        self.assertEqual(self.saved()['failure_count'], 1)
        self.assertEqual((self.ws.base / 'public-checks').read_text().splitlines(), ['3'])
        self.assertEqual(self.measurements, ['3'])
        self.assertEqual(self.candidate(6)['status'], 'report')

    def test_miss_retries_developer_lookup_before_question_closes(self):
        command, actor = self.miss_callback('3')
        question = self.saved()['questionnaire']
        db = self.ws.db()
        agent = db['agents'].pop(self.developer)
        self.ws.db_path.write_text(json.dumps(db))
        failed = self.step(*command, actor=actor, ok=False)
        self.assertIn(self.developer, failed['error']['message'])
        self.assertEqual(self.saved()['questionnaire'], question)
        db = self.ws.db()
        db['agents'][self.developer] = agent
        self.ws.db_path.write_text(json.dumps(db))
        self.assertEqual(self.step(*command, actor=actor)['status'], 'develop')
        self.assertNotEqual(self.saved()['questionnaire']['que_comment_id'], question['que_comment_id'])
        self.assertEqual(self.wake_targets(), [self.developer, self.developer])
        self.assertEqual(self.saved()['failure_count'], 1)
        self.assertEqual(self.measurements, ['3'])

    def test_public_miss_lost_forward_receipt_does_not_wake_twice(self):
        command, actor = self.miss_callback('00')
        post = self.transport.do_POST

        def lost_receipt(request):
            if request.path == f'/api/issues/{self.child}/comments' and 'args' not in self.saved()['questionnaire']:
                with patch.object(request, 'wfile', BytesIO()):
                    post(request)
                return request.send_error(504, 'Forward response lost')
            post(request)

        with patch.object(self.transport, 'do_POST', lost_receipt):
            failed = self.step(*command, actor=actor, ok=False)
        self.assertIn('Forward response lost', failed['error']['message'])
        self.assertNotIn('forwarded_comment_id', self.saved()['questionnaire'])
        comments = self.ws.db()['comments']
        self.assertEqual(self.step(actor=dict(self.env, MULTICA_AGENT_ID=actor['MULTICA_AGENT_ID']))['status'], 'develop')
        self.assertEqual(self.wake_targets(), [self.developer, self.developer])
        self.assertEqual(self.ws.db()['comments'], comments)
        forward, = [row for row in comments if row['issue_id'] == self.child and 'target missed' in row['content']]
        self.assertEqual(self.saved()['questionnaire']['forwarded_comment_id'], forward['id'])
        self.assertEqual((self.ws.base / 'public-checks').read_text().splitlines(), ['00'])
        self.assertEqual(self.measurements, [])

    def test_public_miss_forwards_a_new_question_before_measure(self):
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
        miss = self.answer('candidate_ready', 'agent', summary='Zero.')
        self.assertEqual(miss, dict(status='develop', instruction='End this turn silently.'))
        pending = self.saved()
        card = pending['questionnaire']
        self.assertNotEqual(card['que_comment_id'], before['questionnaire']['que_comment_id'])
        self.assertFalse({'commit', 'submission', 'passed', 'failure_count'} & pending.keys())
        notice, = [row for row in ws.db()['comments'] if row['issue_id'] == self.child and 'target missed' in row['content']]
        self.assertEqual((notice['issue_id'], notice['parent_id']), (self.child, before['developer_thread']))
        self.assertEqual(notice['id'], card['forwarded_comment_id'])
        self.assertIn('Revise', notice['content'])
        self.assertIn('#comment-' + card['que_comment_id'], notice['content'])
        for _ in range(2):
            self.assertEqual(self.answer('candidate_ready', 'agent', summary='Zero.'), miss)
        correction, = [row for row in ws.db()['comments'] if 'Variant unchanged' in row['content']]
        self.assertEqual(correction['parent_id'], notice['id'])
        self.assertIn('Revise', correction['content'])
        self.assertEqual(self.saved()['questionnaire'], card)
        self.assertEqual(self.measurements, [])
        self.assertEqual((ws.base / 'public-checks').read_text().splitlines(), ['00'])
        self.assertEqual(self.wake_targets(), [self.developer] * 3)
        self.assertEqual(self.candidate(5)['status'], 'repair')
        repair = self.saved()
        self.assertFalse({'questionnaire', 'passed', 'failure_count'} & repair.keys())
        self.assertNotIn('featssship.experiment_evaluation', ws.db()['issues'][self.issue]['metadata'])
        self.assertEqual(self.wake_targets(), [self.developer] * 3 + [self.reviewer])
        self.assertIn('repair', self.step()['instruction'])
        reviewer.write_text('#!/bin/sh\necho unpublished-output >&2\nexit 27\n')
        reviewer.chmod(0o755)
        self.assertEqual(self.step('measure')['status'], 'repair')
        self.assertNotIn('unpublished-output', str(ws.db()))
        self.assertNotIn('failure_count', self.saved())
        ws.call(*shlex.split(rerun), cwd=self.tree)
        reviewer.write_text(original)
        self.assertEqual(self.step('measure')['status'], 'report')
        self.assertEqual(self.saved()['commit'], repair['commit'])
        self.assertEqual(self.wake_targets(), [self.developer] * 3 + [self.reviewer])
        self.assertEqual(self.measurements, ['5'])

    def test_missing_public_checker_wakes_reviewer_before_execution(self):
        self.prepare()
        before = self.saved()
        (self.ws.repo / self.paths['benchmark_dev']).unlink()
        self.assertEqual(self.candidate(6)['status'], 'develop')
        self.assertEqual(self.answer('candidate_ready', 'agent', summary='Retry.')['status'], 'develop')
        self.assertEqual(self.wake_targets(), [self.developer, self.reviewer])
        self.assertEqual(self.saved()['questionnaire'], before['questionnaire'])
        self.assertEqual(self.measurements, [])

    def test_public_script_error_guides_developer_once_without_counting(self):
        self.prepare()
        self.candidate(3)
        before = self.saved()
        checker = self.ws.repo / self.paths['benchmark_dev']
        original = checker.read_text()
        error = '#!/bin/sh\necho unpublished-output\necho unpublished-output >&2\nexit 23\n'
        checker.write_text(error)
        retry = self.candidate(7)
        self.assertEqual(retry, dict(status='develop', instruction='End this turn silently.'))
        self.assertEqual(self.answer('candidate_ready', 'agent', summary='Retry.'), retry)
        self.assertEqual(self.wake_targets(), [self.developer] * 3)
        self.assertEqual(self.saved()['questionnaire'], before['questionnaire'])
        checker.write_text('#!/bin/sh\nexit 10\n')
        self.assertEqual(self.answer('candidate_ready', 'agent', summary='Retry.')['status'], 'develop')
        pending = self.saved()
        self.assertNotEqual(pending['questionnaire'], before['questionnaire'])
        self.assertEqual(pending['failure_count'], 1)
        self.assertFalse({'commit', 'submission', 'passed'} & pending.keys())
        self.assertEqual(self.measurements, ['3'])
        self.assertEqual(self.wake_targets(), [self.developer] * 4)
        db = self.ws.db()
        self.assertNotIn('unpublished-output', str(db))
        notice, = [row for row in db['comments'] if 'DEV returned no score' in row['content']]
        self.assertEqual(notice['issue_id'], self.child)
        self.assertIn('public check', notice['content'])
        self.assertEqual(notice['trigger_outcomes'], [dict(target_id=self.developer, status='queued')])
        checker.write_text(original)
        self.assertEqual(self.candidate(8)['status'], 'report')
        self.assertEqual(self.measurements, ['3', '8'])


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
