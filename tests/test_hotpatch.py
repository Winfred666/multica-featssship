from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import json
import socket
from threading import Barrier

from test_workflow import MULTICA, WorkflowFixture
from featssship import DELEGATION_KEY, config_ref


class PausableWorkflow(WorkflowFixture):
    @contextmanager
    def paused(self, command, env, pause, ok=True):
        with ThreadPoolExecutor(1) as pool, socket.socket() as gate:
            gate.bind(('127.0.0.1', 0))
            gate.listen()
            gate.settimeout(15)
            port = str(gate.getsockname()[1])
            signal = self.db_path.with_name(port)
            signal.write_text(pause)
            actor = dict(env, MULTICA_TASK_CONFIG_ROOT=str(self.base / ('worker-' + port)), FEATSSSHIP_PORT=port)
            result = pool.submit(self.call, *command, env=actor, ok=ok)
            with gate.accept()[0]:
                signal.unlink()
                yield result


class HotpatchTests(PausableWorkflow):
    def assert_thread_locked(self, thread):
        lock = self.repo / '.git/featsship/locks' / ('thread-' + thread)
        with lock.open() as probe, self.assertRaises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_hotpatch_limits_before_publication_and_direct_review_routing(self):
        request = 'fix\n' * 80
        question = 'works\t' * 30
        installed = self.read_answers()
        installed.update(manual=True, review_question_profiles={'minimal': 'Default?', 'simplify': 'Other?'})
        installed['directions'][0]['questions'] = [question]
        installed['directions'].append(dict(installed['directions'][0], name='long', questions=[question + 'more']))
        self.write_answers(installed)
        self.install()
        item = {'name': 'urgent', 'direction': 'message', 'request': request, 'manual': True,
                'questions': ['Special?'], 'review_question_profile': 'simplify'}
        main, thread, name, env, path = self.start_batch([item])
        command = (MULTICA, 'sop', 'run', name, 'hotpatch')
        before = self.db()
        edit = json.loads(before['issues'][main['id']]['metadata']['sop.' + name])
        self.assertEqual(edit['status'], 'edit')
        self.assertIn(f'multica sop run {name} hotpatch', [step['command'] for step in edit['output']['next_step']])
        reviewer = config_ref(main)['installed_reviewer_id']
        for items, message in (([dict(item, request=request + 'more')], 'request to 80 words'),
                               ([dict(item, questions=['OK?', question + 'more'])], 'question to 30 words'),
                               ([dict(item, direction='long')], 'question to 30 words'),
                               ([item, item], 'exactly one issue'),
                               ([dict(item, developer_id=reviewer)], 'distinct from the Reviewer')):
            with self.subTest(message=message):
                path.write_text(json.dumps({'issues': items}))
                result = self.call(*command, env=env, ok=False)
                self.assertIn(message, json.loads(result.stdout)['error']['message'])
                db = self.db()
                self.assertEqual(db['issues'], before['issues'])
                self.assertEqual(db['comments'], before['comments'])
                self.assertEqual(db['attachments'], before['attachments'])
        path.write_text(json.dumps({'issues': [item]}))
        self.assertEqual(json.loads(self.call(*command, env=env).stdout)['status'], 'FINISHED')
        db = self.db()
        child, = [row for row in db['issues'].values() if row.get('parent_issue_id') == main['id']]
        self.assertEqual(child['status'], 'todo')
        self.assertEqual([label['name'] for label in child['labels']], ['dev'])
        self.assertNotIn('git_remote_branch', child['metadata'])
        self.assertNotEqual(child['assignee_id'], reviewer)
        config = self.document(child, DELEGATION_KEY)
        self.assertEqual(config['dispatch_thread'], thread)
        self.assertEqual(config['issues'], [{'name': 'urgent', 'direction': 'message', 'request': request,
                                             'branch': 'feat/messages/urgent', 'manual': False, 'title': 'feat(message): urgent'}])
        self.assertEqual(config['resolved'][0]['questions'], ['Default?', question])
        self.assertEqual(config['resolved'][0]['reviewer_id'], reviewer)
        self.assertFalse(any('!sop-render' in row['content'] for row in db['comments'] if row['issue_id'] == main['id']))

    def test_hotpatch_finishes_published_batch_after_request_changes(self):
        self.install()
        main, thread, name, env, path = self.start_batch([{'name': 'urgent', 'request': 'Fix now.'}])
        run = (MULTICA, 'sop', 'run', name)
        with self.paused((*run, 'refresh', '--config-file', str(path)), env, '"que_comment_id":') as refresh:
            self.assert_thread_locked(thread)
        self.assertEqual(json.loads(refresh.result().stdout)['status'], 'outer_decide')
        result = self.call(*run, 'request_changes', '--change-request', 'Use a quick patch.', env=env)
        self.assertEqual(json.loads(result.stdout)['status'], 'edit')
        result = self.call(*run, 'hotpatch', env=env)
        self.assertEqual(json.loads(result.stdout)['status'], 'FINISHED')
        metadata = self.db()['issues'][main['id']]['metadata']
        self.assertEqual(metadata, main['metadata'])
        for action in (('refresh', '--config-file', str(path)), ('confirm',)):
            self.assertNotEqual(self.call(*run, *action, env=env, ok=False).returncode, 0)
        child, = [row for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']]
        self.assertEqual(self.document(child, DELEGATION_KEY)['dispatch_thread'], thread)
        self.assertEqual([label['name'] for label in child['labels']], ['dev'])

    def test_overlapping_hotpatches_share_one_child(self):
        self.install()
        main, thread, name, env, _ = self.start_batch([{'name': 'urgent', 'request': 'Fix now.'}])
        fetch_head = self.repo / '.git/FETCH_HEAD'
        fetch_head.write_text('unrelated fetch\n')
        start = Barrier(2)

        def dispatch(worker):
            actor = dict(env, MULTICA_TASK_CONFIG_ROOT=str(self.base / str(worker)))
            start.wait()
            return self.call(MULTICA, 'sop', 'run', name, 'hotpatch', env=actor)

        with ThreadPoolExecutor(2) as pool:
            for result in pool.map(dispatch, range(2)):
                self.assertEqual(json.loads(result.stdout)['status'], 'FINISHED')
        db = self.db()
        children = [row for row in db['issues'].values() if row.get('parent_issue_id') == main['id']]
        self.assertEqual([child['status'] for child in children], ['todo'])
        self.assertEqual(fetch_head.read_text(), 'unrelated fetch\n')
        self.assertEqual(children[0]['metadata']['git_base_commit'], self.call('git', 'rev-parse', 'main').stdout.strip())
        self.assertEqual(sum(call[:2] == ['issue', 'create'] and main['id'] in call for call in db['calls']), 1)
        self.assertEqual(self.document(children[0], DELEGATION_KEY)['dispatch_thread'], thread)
        self.assertEqual(db['issues'][main['id']]['metadata'], main['metadata'])

    def test_late_refresh_and_resume_cannot_republish_a_dispatched_draft(self):
        self.install()
        main, thread, name, env, path = self.start_batch([{'name': 'urgent', 'request': 'Fix now.'}])
        run = (MULTICA, 'sop', 'run', name)
        refresh = (*run, 'refresh', '--config-file', str(path))
        pause = 'issue get ' + config_ref(main)['issue_id']
        with self.paused(refresh, env, pause, ok=False) as slow, self.paused(run, env, pause, ok=False) as resume:
            self.assertEqual(json.loads(self.call(*run, 'hotpatch', env=env).stdout)['status'], 'FINISHED')
            before = self.db()
        for result in (slow.result(), resume.result()):
            self.assertNotEqual(result.returncode, 0, result.stdout)
            output = json.loads(result.stdout)
            self.assertEqual(output['error']['code'], 'stale_batch')
            self.assertIn('Reload MAIN', output['instruction'])
        after = self.db()
        for key in ('issues', 'comments', 'attachments'):
            self.assertEqual(after[key], before[key])
        self.assertEqual(after['issues'][main['id']]['metadata'], main['metadata'])

    def test_late_hotpatch_cannot_finish_the_next_draft(self):
        self.install()
        main, thread, name, env, _ = self.start_batch([{'name': 'urgent', 'request': 'Fix now.'}])
        run = (MULTICA, 'sop', 'run', name)
        patch = (*run, 'hotpatch')
        with self.paused(patch, env, 'issue get ' + config_ref(main)['issue_id']) as slow:
            with self.paused(patch, env, f'issue metadata delete {main["id"]} --key sop.{name}') as fast:
                current = config_ref(self.db()['issues'][main['id']], 'sop.' + name)
                self.assertEqual(current['status'], 'edit')
                self.assert_thread_locked(thread)
            self.assertEqual(json.loads(fast.result().stdout)['status'], 'FINISHED')
            _, next_thread, _, next_env, path = self.start_batch([{'name': 'next', 'request': 'Next.'}])
            draft = config_ref(self.db()['issues'][main['id']], 'sop.' + name)
        self.assertEqual(json.loads(slow.result().stdout)['status'], 'FINISHED')
        db = self.db()
        self.assertEqual(config_ref(db['issues'][main['id']], 'sop.' + name), draft)
        self.assertEqual(draft['draft']['thread'], next_thread)
        self.call(*run, 'refresh', '--config-file', str(path), env=next_env)
        self.confirm(name, next_env)
        children = [row['title'] for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']]
        self.assertCountEqual(children, ['feat(message): urgent', 'feat(message): next'])

    def test_outer_decide_rejects_main_and_accepts_an_external_agent_reply(self):
        self.install()
        main, _, name, env, path = self.start_batch([{'name': 'normal', 'request': 'Fix now.'}])
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        command, actor = self.batch_callback(name, env, author='agent')
        db = self.db()
        reply = next(row for row in db['comments'] if row['id'] == actor['MULTICA_COMMENT_ID'])
        reply['author_id'] = next(agent for agent in db['agents'] if agent != main['assignee_id'])
        reply['content'] = f'!sop-remote {name} ' + json.dumps({'args': command[4:], 'que_comment_id': 'stale'})
        self.db_path.write_text(json.dumps(db))
        failed = self.call(*command, env=actor, ok=False)
        self.assertIn('current delegation questionnaire', json.loads(failed.stdout)['error']['message'])
        reply['content'] = f'!sop-remote {name} ' + json.dumps({'args': command[4:]})
        self.db_path.write_text(json.dumps(db))
        own = self.call('multica', 'issue', 'comment', 'add', main['id'], '--parent', reply['parent_id'],
                        '--content', reply['content'], env=env)
        internal = dict(env, MULTICA_COMMENT_ID=json.loads(own.stdout)['id'])
        failed = self.call(*command, env=internal, ok=False)
        self.assertIn('MAIN cannot confirm', json.loads(failed.stdout)['error']['message'])
        self.assertEqual(self.db()['issues'], db['issues'])
        self.assertEqual(json.loads(self.call(*command, env=actor).stdout)['status'], 'FINISHED')
        child, = [row for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']]
        self.assertEqual(child['status'], 'todo')

    def test_outer_decide_rejects_invalid_replies_before_member_confirmation(self):
        self.install()
        main, thread, name, env, path = self.start_batch([{'name': 'normal', 'request': 'Fix now.'}])
        run = (MULTICA, 'sop', 'run', name)
        self.call(*run, 'refresh', '--config-file', str(path), env=env)
        command, stale = self.batch_callback(name, env)
        self.call(*run, 'request_changes', '--change-request', 'Revise the batch.', env=env)
        self.call(*run, 'refresh', '--config-file', path, env=env)
        _, requester = self.batch_callback(name, env, 'request_changes')
        before = self.db()
        question = config_ref(before['issues'][main['id']], 'sop.' + name)['questionnaire']['que_comment_id']
        card = next(row for row in before['comments'] if row['id'] == question)
        choices = json.loads(card['content'].split('\n', 1)[1])['next_step']
        self.assertEqual([step['command'].split()[4] for step in choices], ['confirm', 'request_changes'])
        self.assertNotIn('hotpatch', card['content'])
        failed = self.call(*run, 'hotpatch', env=env, ok=False)
        self.assertEqual(json.loads(failed.stdout)['error']['code'], 'invalid_transition')
        for cmd, caller in [((*run, 'confirm'), env), (command, stale), (command, requester)]:
            failed = self.call(*cmd, env=caller, ok=False)
            self.assertIn('current delegation questionnaire', json.loads(failed.stdout)['error']['message'])
        after = self.db()
        for key in ('issues', 'comments', 'attachments'):
            self.assertEqual(after[key], before[key])
        self.assertEqual(json.loads(self.confirm(name, env).stdout)['status'], 'FINISHED')
        child, = [row for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']]
        self.assertEqual(self.document(child, DELEGATION_KEY)['dispatch_thread'], thread)
        self.assertEqual({label['name'] for label in child['labels']}, {'dev', 'manual'})

    def test_hotpatch_retry_preserves_normal_draft_and_confirmation(self):
        self.install()
        normal = {'name': 'normal', 'request': 'normal ' * 81, 'questions': ['custom ' * 31]}
        main, thread, name, env, path = self.start_batch([normal])
        run = (MULTICA, 'sop', 'run', name)
        draft = path.read_text()
        trigger = self.call('multica', 'issue', 'comment', 'add', main['id'], '--content', 'Quick patch', env=env)
        patch_thread = json.loads(trigger.stdout)['id']
        patch = self.base / 'hotpatch.json'
        patch.write_text(json.dumps({'issues': [{'name': 'urgent', 'request': 'Fix now.'}]}))
        command = (*run, 'hotpatch', '--config-file', str(patch), '--thread', patch_thread)
        patch_env = {**env, 'MULTICA_COMMENT_ID': patch_thread}
        self.call('git', 'branch', 'feat/messages/urgent')
        failed = self.call(*command, env=patch_env, ok=False)
        self.assertIn('already claimed', failed.stdout)
        saved = config_ref(self.db()['issues'][main['id']], 'sop.' + name)['draft']
        self.assertEqual((saved['thread'], saved['path'], path.read_text()), (thread, str(path), draft))
        before = self.db()
        child_id, = [row['id'] for row in before['issues'].values() if row.get('parent_issue_id') == main['id']]
        before['issues'][child_id]['title'] = 'urgent'
        attachment = before['issues'][main['id']]['attachments'][-1]
        original = json.loads(attachment['data'])
        self.db_path.write_text(json.dumps(before))
        self.call('git', 'branch', '-m', 'feat/messages/urgent', 'fixture-claimed')
        unchanged = patch.read_text()
        patch.write_text(json.dumps({'issues': [{'name': 'urgent', 'request': 'Different request.'}]}))
        self.assertIn('Retry this hotpatch unchanged', self.call(*command, env=patch_env, ok=False).stdout)
        patch.write_text(unchanged)
        for _ in range(2):
            result = self.call(*command, env=patch_env)
            self.assertEqual(json.loads(result.stdout)['status'], 'FINISHED')
        db = self.db()
        self.assertEqual(db['issues'][main['id']]['metadata'], before['issues'][main['id']]['metadata'])
        self.assertEqual(db['comments'], before['comments'])
        child, = [row for row in db['issues'].values() if row.get('parent_issue_id') == main['id']]
        self.assertEqual((child['id'], child['status'], child['title']), (child_id, 'todo', 'feat(message): urgent'))
        self.assertEqual(config_ref(child, DELEGATION_KEY)['attachment_id'], attachment['id'])
        self.assertEqual(self.document(child, DELEGATION_KEY), original)
        self.assertEqual([label['name'] for label in child['labels']], ['dev'])
        result = self.call(*run, 'refresh', '--config-file', str(path), env=env)
        self.assertEqual(json.loads(result.stdout)['status'], 'outer_decide')
        failed = self.call(*command, env=patch_env, ok=False)
        self.assertEqual(json.loads(failed.stdout)['error']['code'], 'invalid_transition')
        self.assertEqual(json.loads(self.confirm(name, env).stdout)['status'], 'FINISHED')
        normal_child = next(row for row in self.db()['issues'].values() if row['title'] == 'feat(message): normal')
        config = self.document(normal_child, DELEGATION_KEY)
        self.assertEqual(config['dispatch_thread'], thread)
        self.assertEqual(config['resolved'][0]['questions'], normal['questions'])
        self.assertEqual({label['name'] for label in normal_child['labels']}, {'dev', 'manual'})
