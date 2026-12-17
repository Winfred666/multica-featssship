"""Exercise the packaged split workflow with disposable issues and a bare origin."""
from io import BytesIO
import json
import os
from pathlib import Path
import shlex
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
                                     test_command='evaluate.py', experiment={'baseline_score': 4})]
        ws.write_answers(config)
        ws.installer_package = build('installation', ws.base / 'installer')
        ws.install()
        request = dict(name='variant', request='Try a variant.', manual=False)
        main, self.thread, name, self.main_env, path = ws.start_batch([request])
        self.main = main['id']
        ws.call(test_workflow.MULTICA, 'sop', 'run', name, 'refresh', '--config-file', str(path), env=self.main_env)
        ws.call(test_workflow.MULTICA, 'sop', 'run', name, 'confirm', env=self.main_env)
        db = ws.db()
        review, = [row for row in db['issues'].values() if row.get('parent_issue_id') == self.main]
        self.issue = review['id']
        self.source = next(row['id'] for row in db['comments'] if row['issue_id'] == self.issue)
        self.env = dict(self.main_env, MULTICA_ISSUE_ID=self.issue, MULTICA_AGENT_ID=review['assignee_id'],
                        MULTICA_COMMENT_ID='')
        self.step('--thread', self.source)
        self.step('prepare')
        self.tree = Path(self.saved()['worktree'])
        self.child = self.saved()['developer_issue_id']
        db = ws.db()
        image = str(uuid.uuid4())
        db['attachments'][image] = dict(id=image, content_type='image/png', markdown_url='/plot', issue_id=self.child)
        db['issues'][self.child]['metadata']['visual_attachment'] = image
        ws.db_path.write_text(json.dumps(db))

        (ws.base / 'evaluate.py').write_text(
            "import json, sys, tarfile\nwith tarfile.open(sys.argv[2]) as archive:\n"
            "    score = int(archive.extractfile('score').read())\n"
            "    with open('measurements', 'a') as f: print(score, file=f)\n"
            "    print(json.dumps(dict(score=score)))\n")
        (ws.base / 'sitecustomize.py').write_text(
            "import score\nfrom pathlib import Path\n"
            "score.private_evaluator = lambda binding: Path(__file__).with_name('evaluate.py')\n")
        self.measure_env = dict(self.env, PYTHONPATH=os.pathsep.join(map(str, (ws.base, ws.repo / '.agents/skills' / SKILL))))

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

    def answer(self, choice, author='member', ok=True, question=None):
        db = self.ws.db()
        question = question or self.saved()['questionnaire']['que_comment_id']
        card = next(row for row in db['comments'] if row['id'] == question)
        options = json.loads(card['content'].split('\n', 1)[1])['next_step']
        command, = [row['command'] for row in options if not choice or row['instruction'] == choice]
        argv = shlex.split(command.replace('<summary>', 'Public checks passed.'))[4:]
        reply = str(uuid.uuid4())
        payload = json.dumps(dict(args=argv, que_comment_id=question))
        db['comments'].append(dict(id=reply, issue_id=self.issue, parent_id=question, revision=1,
                                   author_type=author, content=f'!sop-remote {SKILL} ' + payload))
        self.ws.db_path.write_text(json.dumps(db))
        post = self.transport.do_POST

        def task_post(request):
            if request.path == f'/api/issues/{self.issue}/comments':
                body = request.rfile.read(int(request.headers['Content-Length']))
                if json.loads(body).get('parent_id') != reply:
                    return request.send_error(409, 'Reply under the current task trigger')
                request.rfile = BytesIO(body)
            post(request)

        with patch.object(self.transport, 'do_POST', task_post):
            return self.step(*argv, actor=dict(self.env, MULTICA_COMMENT_ID=reply), ok=ok)

    def report(self, score):
        (self.tree / 'score').write_text(str(score))
        self.ws.call('git', 'add', 'score', cwd=self.tree)
        self.ws.call('git', 'commit', '-m', 'variant', cwd=self.tree)
        self.answer(None, 'agent')
        self.step('measure', actor=self.measure_env)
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
        choices = json.loads(body)['next_step']
        self.assertEqual([row['instruction'] for row in choices], ['Approve', 'Rework', 'Cancel'])
        self.assertNotIn(review, body)
        self.assertNotIn('/plot', body)
        self.step()
        self.assertEqual(self.ws.db()['comments'], db['comments'])
        self.assertEqual(self.ws.call('git', 'rev-parse', 'main', cwd=self.ws.remote).stdout.strip(), state['base'])
        return state

    def test_cancel(self):
        state = self.report(6)
        self.answer('Cancel')
        self.assert_pair('cancelled')
        self.assertEqual(self.ws.call('git', 'rev-parse', 'main', cwd=self.ws.remote).stdout.strip(), state['base'])

    def test_rework_approve_and_retry(self):
        ws = self.ws
        first = self.report(6)
        self.answer('Approve', 'agent', ok=False)
        self.assertEqual(self.saved()['questionnaire'], first['questionnaire'])
        before = len(ws.db()['comments'])
        self.assertEqual(self.answer('Rework')['status'], 'develop')
        self.assert_pair('in_progress')
        db = ws.db()
        added = db['comments'][before:]
        reply, card = [row for row in added if row['issue_id'] == self.issue]
        self.assertEqual(card['parent_id'], reply['id'])
        forward, = [row for row in added if row['issue_id'] == self.child]
        self.assertEqual(forward['parent_id'], first['developer_thread'])
        self.assertIn('mention://agent/' + db['issues'][self.child]['assignee_id'], forward['content'])
        self.assertIn('#comment-' + card['id'], forward['content'])
        self.step()
        self.assertEqual(ws.db()['comments'], db['comments'])
        self.assertIn('Revise', self.answer(None, 'agent', ok=False)['error']['message'])
        second = self.report(7)
        self.answer('Approve', question=first['questionnaire']['que_comment_id'], ok=False)
        self.answer('Approve')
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
        self.assertEqual((ws.base / 'measurements').read_text().splitlines(), ['6', '7'])
