"""Exercise the packaged split workflow with disposable issues and a bare origin."""
from io import BytesIO
import json
from pathlib import Path
import shlex
import tarfile
import unittest
from unittest.mock import patch
import uuid

import test_workflow
from featssship import config_ref, lock_installation
from packages import build

SKILL = 'multica-featssship-devrev-split'


class ExperimentDecisionTests(unittest.TestCase):
    def setUp(self):
        ws = self.ws = test_workflow.WorkflowFixture()
        self.addCleanup(ws.doCleanups)
        with patch.object(test_workflow, 'HTTPServer', wraps=test_workflow.HTTPServer) as server:
            ws.setUp()
        self.transport = server.call_args.args[1]
        config = ws.read_answers()
        config['directions'] = [dict(name='trial', type='exp', scope='.', questions=['Worth adopting?'],
                                     test_command='judge submit')]
        ws.write_answers(config)
        ws.installer_package = build('installation', ws.base / 'installer')
        ws.install()
        request = dict(name='variant', request='Try a variant.', manual=False)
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
from urllib.request import Request, urlopen
request = Request(os.environ['MULTICA_SERVER_URL'] + '/judge/' + sys.argv[1], sys.stdin.buffer.read(),
                  {'Authorization': os.environ['FIXTURE_TICKET']})
print(urlopen(request).read().decode())
""")
        client.chmod(0o755)
        post = self.transport.do_POST

        def benchmark(request):
            if not request.path.startswith('/judge/'):
                return post(request)
            if request.headers.get('Authorization') != self.env['FIXTURE_TICKET']:
                return request.send_error(403)
            if request.path == '/judge/diagnostics':
                request.send_response(200)
                request.end_headers()
                return request.wfile.write(self.diagnostic.encode())
            if request.path != '/judge/submit':
                return request.send_error(404)
            body = request.rfile.read(int(request.headers['Content-Length']))
            with tarfile.open(fileobj=BytesIO(body)) as archive:
                self.members = archive.getnames()
                self.files = {item.name: archive.extractfile(item).read() for item in archive if item.isfile()}
            value = self.files['score'].decode()
            self.measurements.append(value)
            self.diagnostic = ('broken setup' if self.setup_fault else 'invalid format' if not value.isdecimal()
                               else 'target missed' if int(value) < 5 else 'pass')
            request.send_response(200 if self.diagnostic == 'pass' else 422)
            request.end_headers()
            request.wfile.write(b'unpublished client output')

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
        self.assertEqual(self.saved() is None, released)
        self.assertEqual(self.tree.exists(), not released)
        self.assertEqual(bool(self.ws.call('git', 'branch', '--list', 'feat/trial/variant').stdout), not released)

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
        (self.tree / 'score').write_text(str(score))
        self.ws.call('git', 'add', 'score', cwd=self.tree)
        self.ws.call('git', 'commit', '-m', 'feat(trial): variant', cwd=self.tree)
        self.answer('candidate_ready', 'agent', summary='Public checks passed.')

    def report(self, score):
        self.candidate(score)
        self.step('measure')
        review = f'Variant improved from 4 to {score} at higher cost.'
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
        self.ws.call('git', 'update-index', '--add', '--cacheinfo', '160000,' + '1' * 40 + ',mate-cad')
        self.ws.call('git', 'commit', '-m', 'Project dependency')
        self.ws.call('git', 'push', 'origin', 'main')
        self.prepare()
        db = self.ws.db()
        agents = [db['issues'][key]['assignee_id'] for key in (self.issue, self.child)]
        self.assertNotEqual(*agents)
        self.assertEqual({db['agents'][agent]['runtime_id'] for agent in agents}, {self.ws.ids['runtime']})
        worker = dict(self.env, MULTICA_AGENT_ID=agents[1], MULTICA_ISSUE_ID=self.child, FIXTURE_TICKET='worker')
        for operation in ('submit', 'script', 'data', 'diagnostics', 'update'):
            denied = self.ws.call('judge', operation, env=worker, ok=False)
            self.assertIn('403', denied.stderr)
        edits = b'{"edit": "$Format:%H$"}\r\n'
        (self.tree / '.gitattributes').write_text('score export-ignore\nedits.json export-subst\n')
        (self.tree / 'edits.json').write_bytes(edits)
        self.ws.call('git', 'add', '.gitattributes', 'edits.json', cwd=self.tree)

        def failed(reason):
            failure = self.step('measure')
            self.assertEqual(self.ws.call('judge', 'diagnostics', env=self.env).stdout.strip(), reason)
            self.assertIn('benchmark fault', failure['instruction'])
            self.assertEqual(self.saved()['status'], 'review')
            self.assertNotIn('featssship.experiment_evaluation', self.ws.db()['issues'][self.issue]['metadata'])
            self.assertNotIn('unpublished client output', json.dumps([failure, self.ws.db()]))

        for value, reason in [('bad', 'invalid format'), (2, 'target missed')]:
            self.candidate(value)
            failed(reason)
            self.assertEqual(self.step('rework', '--finding', reason)['status'], 'develop')
            self.assert_pair('in_progress')
            self.assertTrue(any(reason in row['content'] and row['issue_id'] == self.child
                                for row in self.ws.db()['comments']))

        self.candidate(8)
        commit = self.saved()['commit']
        self.setup_fault = True
        failed('broken setup')
        self.setup_fault = False
        (self.tree / 'score').write_text('0')
        (self.tree / 'edits.json').write_text('{}')
        self.ws.call('git', 'commit', '-am', 'later work', cwd=self.tree)
        self.assertEqual(self.step('measure')['status'], 'report')
        self.assertEqual(self.saved()['commit'], commit)
        self.assertEqual(self.measurements, ['bad', '2', '8', '8'])
        self.assertNotIn('mate-cad', self.members)
        self.assertEqual(self.files['edits.json'], edits)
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
        second = self.report(7)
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
        self.step(*publish, actor=self.main_env, ok=False)
        self.assert_pair('in_review')
        self.assertEqual(self.saved()['commit'], second['commit'])
        (ws.base / 'repaired').touch()
        self.step(*publish, actor=self.main_env, ok=False)
        self.assert_pair('in_review')
        self.assertEqual(ws.call('git', 'show', 'main:score', cwd=ws.remote).stdout, '7')
        ws.call('git', 'config', '--unset', 'remote.origin.uploadpack')
        published = self.saved()['integrated']
        other = ws.base / 'other'
        ws.call('git', 'clone', str(ws.remote), str(other))
        ws.call('git', 'revert', '--no-edit', 'HEAD', cwd=other)
        ws.call('git', 'push', 'origin', 'main', cwd=other)
        self.assertIn('no longer contains', self.step(*publish, actor=self.main_env, ok=False)['error']['message'])
        self.assert_pair('in_review')
        ws.call('git', 'revert', '--no-edit', 'HEAD', cwd=other)
        ws.call('git', 'push', 'origin', 'main', cwd=other)
        self.assertEqual(self.step(*publish, actor=self.main_env)['status'], 'FINISHED')
        self.assert_pair('done')
        evidence = config_ref(ws.db()['issues'][self.issue], 'featssship.experiment_evaluation')
        self.assertEqual(evidence['integrated'], published)
        ws.call('git', 'merge-base', '--is-ancestor', published, 'main', cwd=ws.remote)
        self.assertEqual(ws.call('git', 'show', 'main:score', cwd=ws.remote).stdout, '7')
        self.assertEqual(ws.call('git', 'show', 'main:message.txt', cwd=ws.remote).stdout, 'concurrent main\n')
        self.step(*publish, actor=self.main_env)
        self.assertEqual((ws.base / 'pushes').read_text().splitlines(), ['attempt'] * 2)
        self.assertEqual(self.measurements, ['6', '7'])
