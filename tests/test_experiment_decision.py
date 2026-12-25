"""Exercise the packaged split workflow with disposable issues and a bare origin."""
from io import BytesIO
import json
from pathlib import Path
import shlex
import unittest
from unittest.mock import patch
import uuid

import test_workflow
from test_hotpatch import PausableWorkflow
from featssship import config_ref, lock_installation
from packages import build

SKILL = 'multica-featssship-devrev-split'


class ExperimentDispatchTests(test_workflow.WorkflowFixture):
    def test_confirm_retry_keeps_saved_experiment_bases(self):
        base, pending = self.retry_after_template_rename(FEATSSSHIP_FAIL_STATUS='todo')
        self.assertEqual(pending, [('backlog', base)] * 2)

    def test_confirm_retry_restores_second_experiment_base(self):
        base, pending = self.retry_after_template_rename(FEATSSSHIP_FAIL_KEY='git_base_commit', FEATSSSHIP_FAIL_AT='2')
        self.assertEqual(pending, [('todo', base), ('backlog', None)])

    def retry_after_template_rename(self, **failure):
        trial = dict(name='trial', type='exp', questions=['Pass?'])
        self.write_answers(dict(self.read_answers(), directions=[trial]))
        self.install()
        paths = self.experiment_paths()
        base = self.call('git', 'rev-parse', 'HEAD').stdout.strip()
        main, _, name, env, path = self.start_batch([
            dict(name=variant, module='score', action=variant, request='Score at least 5.', experiment=paths) for variant in ('one', 'two')])
        self.call(test_workflow.MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        command, actor = self.batch_callback(name, env)
        failed = self.call(*command, env=dict(actor, **failure), ok=False)
        self.assertIn('Interrupted before', failed.stdout)

        def children():
            return {row['id']: (row['status'], row['metadata'].get('git_base_commit'))
                    for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']}

        pending = children()
        self.call('git', 'mv', paths['solution_template'], 'solution/renamed')
        self.call('git', 'commit', '-m', 'Rename the template before retry')
        self.call('git', 'push', 'origin', 'main')
        self.call(*command, env=actor)
        self.assertEqual(children(), {child: ('todo', base) for child in pending})
        return base, list(pending.values())

    def test_experiment_paths_before_confirmation_and_variant_preparation(self):
        trial = dict(name='trial', type='exp', scope='.', test_command='true', questions=['Pass?'])
        self.write_answers(dict(self.read_answers(), directions=[trial]))
        self.install()
        generic = self.experiment_paths(name='review.py', template='solution/unrelated/')
        paths = self.experiment_paths(template='solution/ranking/baseline/')
        item = dict(name='sample', module='score', action='sample', request='Write an integer of at least 5 in score.', experiment=paths)
        main, _, name, env, path = self.start_batch([item])
        run = (test_workflow.MULTICA, 'sop', 'run', name)
        missing = 'benchmark/scripts/rev/missing.py'
        for key, value in [('test_entry', ''), ('solution_template', ''), ('test_entry', missing),
                           ('public_entry', ''), ('public_entry', paths['test_entry']), ('public_entry', 'benchmark/missing.py'),
                           ('test_entry', 'benchmark/scripts/rev'), ('solution_template', paths['solution_template'] + 'score')]:
            with self.subTest(key=key, value=value):
                path.write_text(json.dumps({'issues': [dict(item, experiment=dict(paths, **{key: value}))]}))
                result = self.call(*run, 'hotpatch', env=env, ok=False)
                self.assertIn(key, json.loads(result.stdout)['error']['message'])
        second = dict(item, name='next', action='next')
        before = self.db()
        for key, invalid in [('experiment', dict(generic, solution_template='solution/')),
                             ('solution_template', dict(paths, solution_template='solution')),
                             ('test_entry', dict(paths, test_entry=generic['test_entry'])),
                             ('test_entry', dict(paths, test_entry=missing)),
                             ('solution_template', dict(paths, solution_template='solution/missing/'))]:
            with self.subTest(invalid=invalid):
                path.write_text(json.dumps({'issues': [item, dict(second, experiment=invalid)]}))
                result = self.call(*run, 'refresh', '--config-file', path, env=env, ok=False)
                self.assertIn(key, json.loads(result.stdout)['error']['message'])
        db = self.db()
        self.assertEqual(db['attachments'], before['attachments'])
        self.assertEqual(db['comments'], before['comments'])
        self.assertEqual(config_ref(db['issues'][main['id']], 'sop.' + name)['status'], 'edit')

        caller = self.repo / paths['public_entry']
        caller.write_text(caller.read_text() + "assert solution.name in ('sample', 'next')\n")
        self.call('git', 'commit', '-am', 'Check explicit variant')
        self.call('git', 'push', 'origin', 'main')
        path.write_text(json.dumps({'issues': [dict(item, name='other')]}))
        failed = self.call(*run, 'hotpatch', env=env, ok=False)
        self.assertIn('public_entry', json.loads(failed.stdout)['error']['message'])
        self.assertEqual(self.db()['issues'].keys(), db['issues'].keys())
        path.write_text(json.dumps({'issues': [item, second]}))
        self.call(*run, 'refresh', '--config-file', path, env=env)
        self.confirm(name, env)
        db = self.db()
        for variant in ('sample', 'next'):
            review = next(row for row in db['issues'].values() if row['title'] == 'rev-exp(score): ' + variant)
            thread = next(row['id'] for row in db['comments'] if row['issue_id'] == review['id'])
            actor = dict(env, MULTICA_ISSUE_ID=review['id'], MULTICA_AGENT_ID=review['assignee_id'], MULTICA_COMMENT_ID='')
            self.call(test_workflow.MULTICA, 'sop', 'run', SKILL, '--thread', thread, env=actor)
            self.call(test_workflow.MULTICA, 'sop', 'run', SKILL, 'prepare', env=actor)
            state = config_ref(self.db()['issues'][review['id']], 'sop.' + SKILL)
            self.assert_benchmark_links(Path(state['worktree']))
            description = self.db()['issues'][state['developer_issue_id']]['description']
            launcher = next(part for part in description.split('`') if '--public' in part)
            folder = Path(state['worktree']) / 'solution/ranking' / variant
            self.assertEqual(list(folder.iterdir()), [folder / 'score'])
            self.assertEqual((folder / 'score').read_text(), '0')
        (self.repo / '.venv/pyvenv.cfg').unlink()
        (self.base / 'bin/python3').write_text('#!/bin/sh\nexit 42\n')
        result = self.call(*shlex.split(launcher.removesuffix(' COMMAND ...')), 'python3', '-V', cwd=state['worktree'], ok=False)
        self.assertIn('uv sync --locked', result.stderr)


class ExperimentFixture(unittest.TestCase):
    def setUp(self):
        ws = self.ws = PausableWorkflow()
        self.addCleanup(ws.doCleanups)
        with patch.object(test_workflow, 'HTTPServer', wraps=test_workflow.HTTPServer) as server:
            ws.setUp()
        self.transport = server.call_args.args[1]
        config = ws.read_answers()
        config['directions'] = [dict(name=d, type='exp', questions=['Worth adopting?']) for d in ('trial', 'alternate')]
        ws.write_answers(config)
        ws.installer_package = build('installation', ws.base / 'installer')
        ws.install()
        self.paths = ws.experiment_paths(template='solution/ranking/alpha/')
        self.score_path = self.paths['solution_template'] + 'score'
        request = dict(name='alpha', direction='trial', module='Ranking', action='try alpha',
                       request='Write an integer of at least 5 in score.', manual=False, experiment=self.paths)
        main, self.thread, name, self.main_env, path = ws.start_batch([request])
        self.main = main['id']
        ws.call(test_workflow.MULTICA, 'sop', 'run', name, 'refresh', '--config-file', str(path), env=self.main_env)
        ws.confirm(name, self.main_env)
        db = ws.db()
        review, = [row for row in db['issues'].values() if row.get('parent_issue_id') == self.main]
        self.issue = review['id']
        self.source = next(row['id'] for row in db['comments'] if row['issue_id'] == self.issue)
        self.env = dict(self.main_env, MULTICA_ISSUE_ID=self.issue, MULTICA_AGENT_ID=review['assignee_id'],
                        MULTICA_COMMENT_ID='')
        self.step('--thread', self.source)

    def prepare(self):
        ws = self.ws
        self.step('prepare')
        self.tree = Path(self.saved()['worktree'])
        self.child = self.saved()['developer_issue_id']
        db = ws.db()
        image = str(uuid.uuid4())
        db['issues'][self.child]['attachments'] = [
            dict(id=image, content_type='image/png', markdown_url='/plot', issue_id=self.child)]
        db['issues'][self.child]['metadata']['visual_attachment'] = image
        ws.db_path.write_text(json.dumps(db))

        self.measurements = []
        self.setup_fault = False
        self.env['FIXTURE_TICKET'] = str(uuid.uuid4())
        client = ws.base / 'bin/judge'
        client.write_text("""#!/usr/bin/env python3
import os, sys
from pathlib import Path
from urllib.request import Request, urlopen
data = b''
if len(sys.argv) == 3:
    solution = Path(sys.argv[2])
    assert solution.is_absolute() and list(solution.iterdir()) == [solution / 'score']
    data = (solution / 'score').read_bytes()
request = Request(os.environ['MULTICA_SERVER_URL'] + '/judge/' + sys.argv[1], data,
                  {'Authorization': os.environ['FIXTURE_TICKET']})
print('unpublished client output')
sys.exit(int(urlopen(request).read()))
""")
        client.chmod(0o755)
        post = self.transport.do_POST

        def benchmark(request):
            if not request.path.startswith('/judge/'):
                return post(request)
            if request.headers.get('Authorization') != self.env['FIXTURE_TICKET']:
                return request.send_error(403)
            if request.path != '/judge/submit':
                return request.send_error(404)
            value = request.rfile.read(int(request.headers['Content-Length'])).decode()
            self.measurements.append(value)
            if self.setup_fault or not value.isdecimal():
                return request.send_error(422)
            request.send_response(200)
            request.end_headers()
            request.wfile.write(b'0' if int(value) >= 5 else b'10')

        self.transport.do_POST = benchmark

    def step(self, *args, actor=None, ok=True):
        result = self.ws.call(test_workflow.MULTICA, 'sop', 'run', SKILL, *args, env=actor or self.env, ok=ok)
        if not ok:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        return json.loads(result.stdout)

    def saved(self):
        return config_ref(self.ws.db()['issues'][self.issue], 'sop.' + SKILL)

    def assert_pair(self, status):
        issues = self.ws.db()['issues']
        self.assertEqual(len(issues), 4)
        self.assertEqual([issues[key]['status'] for key in (self.issue, self.child)], [status] * 2)
        released = status in ('done', 'cancelled')
        self.assertEqual(self.saved() is None, status == 'cancelled')
        self.assertEqual(self.tree.exists(), not released)
        self.assertEqual(bool(self.ws.call('git', 'branch', '--list', 'feat/trial/alpha').stdout), not released)

    def answer(self, event, author='member', ok=True, **inputs):
        command, actor = self.ws.batch_callback(SKILL, self.env, event, author, **inputs)
        post = self.transport.do_POST

        def task_post(request):
            if request.path == f'/api/issues/{self.issue}/comments':
                body = request.rfile.read(int(request.headers['Content-Length']))
                if json.loads(body).get('parent_id') != actor['MULTICA_COMMENT_ID']:
                    return request.send_error(409, 'Reply under the current task trigger')
                request.rfile = BytesIO(body)
            post(request)

        with patch.object(self.transport, 'do_POST', task_post):
            return self.step(*command[4:], actor=actor, ok=ok)

    def candidate(self, score):
        (self.tree / self.score_path).write_text(str(score))
        self.ws.call('git', 'add', self.score_path, cwd=self.tree)
        self.ws.call('git', 'commit', '-m', 'exp(Ranking): try alpha', cwd=self.tree)
        self.answer('candidate_ready', 'agent', summary='Public checks passed.')

    def report(self, score, previous=None):
        self.candidate(score)
        self.step('measure')
        review = f'Variant improved from 4 to {score} at higher cost.'
        if previous:
            before = self.ws.db()['comments']
            pin = self.saved()['submission'].split('/issues/')[1]
            for prefix in ('./', 'https://elsewhere.invalid/fixture/issues/', 'https://app.fixture.invalid/other/issues/'):
                link = self.ws.review_report(self.env, SKILL, prefix + pin)
                self.assertEqual(self.step('submit', '--review', review + ' ' + link, ok=False)['status'], 'report')
            self.assertEqual(self.step('submit', '--review', review + ' ' + previous, ok=False)['status'], 'report')
            self.assertEqual(self.ws.db()['comments'], before)
        self.report_link = self.ws.review_report(self.env, SKILL)
        review += ' ' + self.report_link
        self.assertEqual(self.step('submit', '--review', review)['status'], 'manual_approve')
        state, db = self.saved(), self.ws.db()
        self.assert_pair('in_review')
        question = state['questionnaire']
        rows = {row['id']: row for row in db['comments']}
        card, forward = rows[question['que_comment_id']], rows[question['forwarded_comment_id']]
        note = rows[state['delivered']]
        self.assertEqual(card['parent_id'], self.source)
        for row in (note, forward):
            self.assertEqual((row['issue_id'], row['parent_id']), (self.main, self.thread))
        self.assertLess(db['comments'].index(note), db['comments'].index(card))
        self.assertIn(review, note['content'])
        self.assertIn('[visual](/plot)', note['content'])
        self.assertIn(state['commit'][:12], note['content'])
        self.assertIn('#comment-' + card['id'], forward['content'])
        header, body = card['content'].split('\n', 1)
        owner = json.loads(header.removeprefix(f'!sop-render {SKILL} '))
        self.assertEqual(owner, dict(issue_id=self.main, thread=self.thread, id=None))
        self.ws.assert_approval_options(body, 'approve')
        self.assertNotIn(review, body)
        self.assertNotIn('/plot', body)
        self.step()
        self.assertEqual(self.ws.db()['comments'], db['comments'])
        self.assertEqual(self.ws.call('git', 'rev-parse', 'main', cwd=self.ws.remote).stdout.strip(), state['base'])
        return state


class ExperimentDecisionTests(ExperimentFixture):
    def test_setup_fault_before_development(self):
        reason = 'The mate-cad gitlink needs a read-only dependency.'
        self.step('setup_fault', '--reason', reason)
        db = self.ws.db()
        self.assertEqual(self.saved()['status'], 'ready')
        self.assertFalse(any(row.get('parent_issue_id') == self.issue for row in db['issues'].values()))
        handoff, = [row for row in db['comments'] if reason in row['content']]
        self.assertEqual((handoff['issue_id'], handoff['parent_id']), (self.main, self.thread))
        self.assertIn('mention://agent/' + self.main_env['MULTICA_AGENT_ID'], handoff['content'])
        self.assertIn(f'./{self.issue}#comment-{self.source}', handoff['content'])
        self.prepare()
        self.assertEqual(self.saved()['status'], 'develop')

    def test_shared_runtime_review(self):
        self.prepare()
        db = self.ws.db()
        self.assertIn('Scope: solution/ranking/alpha/', db['issues'][self.child]['description'])
        self.assertEqual((self.tree / self.score_path).read_text(), '0')
        self.assertEqual(self.ws.call('git', 'status', '--porcelain', cwd=self.tree).stdout, '')
        self.ws.call('git', 'commit', '--allow-empty', '-m', 'exp(Ranking): try alpha', cwd=self.tree)
        empty = self.answer('candidate_ready', 'agent', summary='No changes.', ok=False)
        self.assertIn('actual changes', empty['error']['message'])
        (self.tree / 'message.txt').write_text('Unrelated change')
        self.ws.call('git', 'commit', '-am', 'exp(Ranking): try alpha', cwd=self.tree)
        unrelated = self.answer('candidate_ready', 'agent', summary='Unrelated change.', ok=False)
        self.assertIn('actual changes', unrelated['error']['message'])
        agents = [db['issues'][key]['assignee_id'] for key in (self.issue, self.child)]
        self.assertNotEqual(*agents)
        self.assertEqual({db['agents'][agent]['runtime_id'] for agent in agents}, {self.ws.ids['runtime']})
        worker = dict(self.env, MULTICA_AGENT_ID=agents[1], MULTICA_ISSUE_ID=self.child, FIXTURE_TICKET='worker')
        for operation in ('submit', 'script', 'data', 'diagnostics', 'update'):
            denied = self.ws.call('judge', operation, env=worker, ok=False)
            self.assertIn('403', denied.stderr)

        for count in range(1, 5):
            self.candidate(count)
            self.assertEqual(self.step('measure')['status'], 'review')
            if count == 4:
                self.assertEqual(self.step('measure')['status'], 'review')
            self.assertEqual(self.saved()['failure_count'], count)
            self.step('rework', '--finding', 'Improve the score.')
        self.candidate(3)
        self.setup_fault = True
        self.assertEqual(self.step('measure')['status'], 'review')
        self.assertEqual(self.saved()['failure_count'], 4)
        self.setup_fault = False
        self.assertEqual(self.step('measure')['status'], 'manual_heal')
        state = self.saved()
        self.assertEqual(state['failure_count'], 5)
        self.assertNotIn('featssship.experiment_evaluation', self.ws.db()['issues'][self.issue]['metadata'])
        rows = {row['id']: row for row in self.ws.db()['comments']}
        card = rows[state['questionnaire']['que_comment_id']]
        forward = rows[state['questionnaire']['forwarded_comment_id']]
        self.assertEqual((forward['issue_id'], forward['parent_id']), (self.main, self.thread))
        choices = json.loads(card['content'].split('\n', 1)[1])['next_step']
        self.assertEqual([choice['instruction'] for choice in choices], ['Rework', 'Cancel'])
        self.answer('rework', finding='Improve the score.')
        self.assert_pair('in_progress')

        self.candidate(8)
        commit = self.saved()['commit']
        (self.tree / self.score_path).write_text('0')
        self.ws.call('git', 'commit', '-am', 'later work', cwd=self.tree)
        (self.tree / self.score_path).write_text('1')
        (self.tree / self.score_path).with_name('untracked').touch()
        self.assertEqual(self.step('measure')['status'], 'report')
        self.assertEqual(self.saved()['commit'], commit)
        self.assertEqual(self.saved()['failure_count'], 0)
        self.assertEqual(self.measurements, ['1', '2', '3', '4', '3', '3', '8'])
        self.assertEqual(self.step('submit', '--review', 'Passed.', ok=False)['status'], 'report')
        self.assertNotIn('unpublished client output', json.dumps(self.ws.db()))

    def test_cancel(self):
        self.prepare()
        state = self.report(6)
        self.assertIn('--reason', self.step('cancel', ok=False)['error']['message'])
        reason = 'The runtime exceeds our budget.'
        self.answer('cancel', reason=reason)
        self.assert_pair('cancelled')
        self.assertIn('/note sub-issue CANCELLED: ' + reason, [row['content'] for row in self.ws.db()['comments']
                      if row['issue_id'] == self.main and row.get('parent_id') == self.thread])
        self.assertEqual(self.ws.call('git', 'rev-parse', 'main', cwd=self.ws.remote).stdout.strip(), state['base'])

    def test_rework_approve_and_retry(self):
        self.prepare()
        ws = self.ws
        first = self.report(6)
        self.assertIn('--finding', self.step('rework', ok=False)['error']['message'])
        self.answer('approve', 'agent', ok=False)
        self.assertEqual(self.saved()['questionnaire'], first['questionnaire'])
        before = len(ws.db()['comments'])
        finding = 'Reduce memory use for larger inputs.'
        self.assertEqual(self.answer('rework', finding=finding)['status'], 'develop')
        self.assert_pair('in_progress')
        db = ws.db()
        added = db['comments'][before:]
        reply, card = [row for row in added if row['issue_id'] == self.issue]
        self.assertEqual(card['parent_id'], reply['id'])
        forward, = [row for row in added if row['issue_id'] == self.child]
        self.assertEqual(forward['parent_id'], first['developer_thread'])
        self.assertIn('mention://agent/' + db['issues'][self.child]['assignee_id'], forward['content'])
        self.assertIn(finding, forward['content'])
        self.assertIn('#comment-' + card['id'], forward['content'])
        self.step()
        self.assertEqual(ws.db()['comments'], db['comments'])
        unchanged = self.answer('candidate_ready', 'agent', summary='Public checks passed.', ok=False)
        self.assertIn('Revise', unchanged['error']['message'])
        second = self.report(7, previous=self.report_link)
        self.answer('approve', question=first['questionnaire']['que_comment_id'], ok=False)
        self.answer('approve')
        self.assert_pair('in_review')
        handoff, = [row for row in ws.db()['comments'] if row['issue_id'] == self.main
                    and 'mention://agent/' + self.main_env['MULTICA_AGENT_ID'] in row['content']]
        self.assertEqual(handoff['parent_id'], self.thread)
        publish = shlex.split(handoff['content'].split('`')[-2])[4:]
        self.assertEqual(publish, ['integrate', '--issue', self.issue])
        self.assertIn(second['commit'], handoff['content'])
        self.assertIn('MAIN', self.step('integrate', ok=False)['error']['message'])
        hook = ws.repo / '.git/hooks/pre-push'
        hook.write_text(f'#!/bin/sh\nmultica issue update {self.issue} --title "rev-exp(Other): moved" --no-start\n')
        hook.chmod(0o755)
        self.assertIn('EXP approval changed', self.step(*publish, actor=self.main_env, ok=False)['error']['message'])
        hook.unlink()
        self.assertEqual(self.step(*publish, actor=self.main_env)['status'], 'manual_approve')
        self.assert_pair('in_review')
        self.assertEqual(ws.db()['issues'][self.child]['title'], 'dev-exp(Ranking): try alpha')
        self.assertEqual(ws.call('git', 'rev-parse', 'main', cwd=ws.remote).stdout.strip(), second['base'])
        self.answer('approve', question=second['questionnaire']['que_comment_id'], ok=False)
        self.answer('approve')
        with lock_installation(ws.repo, ws.ids['project'], switching=True):
            blocked = self.step(*publish, actor=self.main_env, ok=False)
            self.assertIn('Stage activation in progress', blocked['error']['message'])
            self.assertEqual(self.saved()['commit'], second['commit'])
            self.assert_pair('in_review')
        ws.call('git', 'commit', '--allow-empty', '-m', 'unreviewed HEAD', cwd=self.tree)
        self.assertIn('measured candidate', self.step(*publish, actor=self.main_env, ok=False)['error']['message'])
        ws.call('git', 'update-ref', 'HEAD', second['commit'], cwd=self.tree)
        (ws.repo / 'message.txt').write_text('concurrent main\n')
        ws.commit('advance main')
        ws.call('git', 'push', 'origin', 'main')
        ws.call('git', 'config', 'push.recurseSubmodules', 'only')

        hook = ws.repo / '.git/hooks/pre-push'
        hook.write_text('#!/bin/sh\necho attempt >> "$HOME/pushes"\ntest -f "$HOME/repaired" && touch "$HOME/pushed"\n')
        hook.chmod(0o755)
        upload = ws.base / 'upload'
        upload.write_text('#!/bin/sh\ntest -f "$HOME/pushed" && exit 1\nexec git upload-pack "$@"\n')
        upload.chmod(0o755)
        ws.call('git', 'config', 'remote.origin.uploadpack', str(upload))
        upstream = ws.call('git', 'rev-parse', 'main', cwd=ws.remote).stdout
        failure = self.step(*publish, actor=dict(self.main_env, FEATSSSHIP_FAIL_KEY='sop.' + SKILL), ok=False)
        self.assertEqual(failure['error']['code'], 'state_write_failed')
        self.assertFalse((ws.base / 'pushes').exists())
        self.assertEqual(ws.call('git', 'rev-parse', 'main').stdout, upstream)
        self.assertNotIn('integrated', self.saved())
        self.step(*publish, actor=self.main_env, ok=False)
        self.assert_pair('in_review')
        self.assertEqual(self.saved()['commit'], second['commit'])
        (ws.base / 'repaired').touch()
        self.step(*publish, actor=self.main_env, ok=False)
        self.assert_pair('in_review')
        self.assertEqual(ws.call('git', 'show', 'main:' + self.score_path, cwd=ws.remote).stdout, '7')
        ws.call('git', 'config', '--unset', 'remote.origin.uploadpack')
        published = self.saved()['integrated']
        ws.call('multica', 'issue', 'update', self.issue, '--title', 'rev-exp(Ranking): moved again')
        self.assertIn('Restore', self.step(*publish, actor=self.main_env, ok=False)['error']['message'])
        evidence = config_ref(ws.db()['issues'][self.issue], 'featssship.experiment_evaluation')
        self.assertEqual((evidence['approved_module'], evidence['integrated']), ('Other', published))
        ws.call('multica', 'issue', 'update', self.issue, '--title', 'rev-exp(Other): moved')
        other = ws.base / 'other'
        ws.call('git', 'clone', str(ws.remote), str(other))
        ws.call('git', 'revert', '--no-edit', 'HEAD', cwd=other)
        ws.call('git', 'push', 'origin', 'main', cwd=other)
        self.assertIn('no longer contains', self.step(*publish, actor=self.main_env, ok=False)['error']['message'])
        self.assert_pair('in_review')
        ws.call('git', 'revert', '--no-edit', 'HEAD', cwd=other)
        ws.call('git', 'push', 'origin', 'main', cwd=other)
        self.assertEqual(self.step(*publish, actor=self.main_env)['status'], 'done')
        self.assert_pair('done')
        evidence = config_ref(ws.db()['issues'][self.issue], 'featssship.experiment_evaluation')
        self.assertEqual(evidence['integrated'], published)
        self.assertEqual(evidence['approved_module'], 'Other')
        ws.call('git', 'merge-base', '--is-ancestor', published, 'main', cwd=ws.remote)
        self.assertEqual(ws.call('git', 'show', 'main:' + self.score_path, cwd=ws.remote).stdout, '7')
        self.assertEqual(ws.call('git', 'show', 'main:message.txt', cwd=ws.remote).stdout, 'concurrent main\n')
        self.assertEqual(self.step()['status'], 'done')
        self.assertEqual((ws.base / 'pushes').read_text().splitlines(), ['attempt'] * 2)
        self.assertEqual(self.measurements, ['6', '7'])

    def test_reviewer_amends_after_resumed_cleanup(self):
        self.prepare()
        ws = self.ws
        self.report(6)
        self.answer('approve')
        publish = ('integrate', '--issue', self.issue)
        self.step(*publish, actor=dict(self.main_env, FEATSSSHIP_FAIL_STATUS='done'), ok=False)
        self.assertFalse(self.tree.exists())
        self.assertEqual(self.step(*publish, actor=self.main_env)['status'], 'done')
        self.assert_pair('done')
        original = self.saved()['integrated']
        self.assertEqual(ws.call('git', 'rev-parse', 'main', cwd=ws.remote).stdout.strip(), original)
        finding = 'Improve the delivered score.'
        self.answer('amend', 'agent', finding=finding, ok=False)
        self.assertEqual(self.answer('amend', finding=finding)['status'], 'amending')
        self.assert_pair('in_progress')
        forwarded, = [row for row in ws.db()['comments'] if row['issue_id'] == self.main and finding in row['content']]
        self.assertEqual(forwarded['parent_id'], self.thread)
        self.assertIn('--finding', forwarded['content'])
        self.assertEqual(ws.call('git', 'rev-parse', 'HEAD', cwd=self.tree).stdout.strip(), original)
        developer = ws.db()['issues'][self.child]['assignee_id']
        denied = self.step('push', actor=dict(self.env, MULTICA_AGENT_ID=developer), ok=False)
        self.assertIn('Reviewer', denied['error']['message'])
        for score in ('2', '8'):
            (self.tree / self.score_path).write_text(score)
            ws.call('git', 'commit', '--amend', '-a', '--no-edit', cwd=self.tree)
            self.step('push', ok=score == '8')
            self.assertEqual(self.saved()['status'], 'amending' if score == '2' else 'integration')
        self.assertEqual(self.measurements, ['6', '2', '8'])
        self.assertEqual(ws.call('git', 'rev-parse', 'main', cwd=ws.remote).stdout.strip(), original)
        self.assertIn('MAIN', self.step('integrate', ok=False)['error']['message'])
        ws.call('git', 'commit', '--allow-empty', '-m', 'newer main')
        ws.call('git', 'push', 'origin', 'main')
        self.assertEqual(self.step(*publish, actor=self.main_env)['status'], 'done')
        self.assert_pair('done')
        self.assertEqual(ws.call('git', 'log', '-1', '--format=%s', 'main^', cwd=ws.remote).stdout.strip(), 'newer main')
        self.assertEqual(ws.call('git', 'show', 'main:' + self.score_path, cwd=ws.remote).stdout, '8')
