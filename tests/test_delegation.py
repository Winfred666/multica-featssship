import json
from pathlib import Path
import shlex
import shutil
from urllib.parse import urlsplit
import uuid

from test_workflow import MULTICA, ROOT, WorkflowFixture
from featssship import DELEGATION_KEY, config_ref
from guardrails import activate, hooks


class DelegationTests(WorkflowFixture):
    def test_separate_docs_and_code_submissions(self):
        path = 'bench/README.md'
        (self.repo / 'bench').mkdir()
        (self.repo / path).write_text('# Benchmark\n')
        (self.repo / 'bench/guide.md').write_text('# Running the benchmark\n')
        self.call('git', 'add', 'bench')
        self.call('git', 'commit', '-m', 'entry point')
        self.call('git', 'push', 'origin', 'main')
        self.install()
        main, _, name, env, draft = self.start_batch([
            dict(name='code', branch='feat/docs/code', request='Fix output.', manual=False),
            dict(name='guide', direction='docs', branch='feat/messages/guide', request='Link the guide.', manual=False)])
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', draft, env=env)
        self.confirm(name, env)
        children = {row['title']: row for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']}

        def submit(title, body):
            child = children[title]
            tree = self.repo / '.git/featsship' / child['id']
            actor = dict(env, MULTICA_ISSUE_ID=child['id'], MULTICA_AGENT_ID=child['assignee_id'], MULTICA_COMMENT_ID='')
            command = (MULTICA, 'sop', 'run', 'multica-featssship-develop-review')
            self.call(*command, cwd=tree, env=actor)
            with (tree / path).open('a') as readme:
                readme.write(body)
            self.call('git', 'commit', '-am', title, cwd=tree)
            result = self.call(*command, 'submit', '--summary', 'Update entry point',
                               '--changes', json.dumps({path: 'Updates the README.'}), cwd=tree, env=actor, ok=False)
            return json.loads(result.stdout)

        rejected = submit('feat(message): code', 'Manual\n' * 50)
        self.assertEqual(rejected['status'], 'develop')
        self.assertIn(path, rejected['error']['message'])
        self.assertIn('docs direction', rejected['error']['message'])
        accepted = submit('feat(docs): guide', '[Guide](guide.md)\n')
        self.assertEqual(accepted['status'], 'review')

    def test_update_preserves_active_copies_and_seeds_manual_label_for_new_children(self):
        self.install()
        skill = 'multica-featssship-develop-review'
        template = Path('.agents/skills') / skill
        controller = self.repo / template / 'controller.py'
        previous = '# existing child controller'
        controller.write_text(previous)
        active = self.repo / '.git/featsship/active' / template
        shutil.copytree(controller.parent, active)
        controller.with_name('config.json').write_text('{"DEBUG": false}')
        self.assertEqual(self.installer('update')['status'], 'finished')
        self.assertEqual((active / controller.name).read_text(), previous)
        self.assertNotIn('manual', self.read_answers())

        main, thread, name, env, path = self.start_batch([{'name': 'repair', 'request': 'Repair message.'}])
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', str(path), env=env)
        self.confirm(name, env)
        db = self.db()
        child = next(row for row in db['issues'].values() if row.get('parent_issue_id') == main['id'])
        tree = self.repo / '.git/featsship' / child['id']
        self.assertEqual(json.loads((tree / template / 'config.json').read_text()), {'DEBUG': False})
        self.assertEqual((tree / template / controller.name).read_text(), (ROOT / 'delegation/normal/dev-rev/controller.py').read_text())
        self.assertNotIn('manual', self.document(child, DELEGATION_KEY)['issues'][0])
        self.assertIn('manual', {label['name'] for label in child['labels']})

    def test_manual_rework_and_cancel(self):
        main, thread, _, env, child = self.manual_child()
        issue, developer = child['id'], child['assignee_id']
        tree = self.repo / '.git/featsship' / issue
        skill = 'multica-featssship-develop-review'

        def step(*args, ok=True):
            return json.loads(self.call(MULTICA, 'sop', 'run', skill, *args, cwd=tree, env=env, ok=ok).stdout)

        report = self.review_file(self.base, '<!doctype html><html><body>First review.</body></html>')

        def review(message, *flags):
            env['MULTICA_AGENT_ID'] = developer
            step()
            (tree / 'message.txt').write_text(message)
            self.call('git', 'commit', *flags, '-am', child['title'], cwd=tree)
            step('submit', '--summary', message, '--changes', json.dumps({'message.txt': message}))
            env['MULTICA_AGENT_ID'] = config_ref(main)['installed_reviewer_id']
            before_report = config_ref(self.db()['issues'][issue], 'sop.' + skill).get('review_report')
            failed = self.call(MULTICA, 'sop', 'run', skill, 'approve', '--finding', 'Verified.', '--report', report,
                               cwd=tree, env=dict(env, FEATSSSHIP_FAIL_UPLOAD='1'), ok=False)
            self.assertEqual(json.loads(failed.stdout)['status'], 'review')
            self.assertEqual(config_ref(self.db()['issues'][issue], 'sop.' + skill).get('review_report'), before_report)
            Path(report).write_text(f'<!doctype html><html><body>Report for {message}.</body></html>')
            self.assertEqual(step('approve', '--finding', 'Verified.', '--report', report)['status'], 'manual_approve')
            uploads = [call for call in self.db()['calls'] if call[:3] == ['attachment', 'upload', 'review.html']]
            self.assertEqual(uploads[-1][3:], ['--issue', issue, '--replace', '--output', 'json'])
            return config_ref(self.db()['issues'][issue], 'sop.' + skill)['review_report']

        first_report = review('draft')
        self.assertIn('--finding', step('rework', ok=False)['error']['message'])
        finding = 'Use the new product name.'
        command, actor = self.batch_callback(skill, env, 'rework', finding=finding)
        self.call(*command, cwd=tree, env=actor)
        db = self.db()
        self.assertEqual(db['issues'][issue]['status'], 'in_progress')
        self.assertTrue(any('mention://agent/' + developer in row['content'] and finding in row['content']
                            for row in db['comments'] if row['issue_id'] == issue))
        second_report = review('revised', '--amend')
        self.assertEqual((second_report['id'], second_report['url']), (first_report['id'], first_report['url']))
        self.assertEqual(second_report['revision'], first_report['revision'] + 1)
        attachment = self.db()['attachments'][second_report['id']]
        self.assertEqual((attachment['filename'], attachment['artifact_revision']), ('review.html', 2))
        self.assertEqual(attachment['data'], '<!doctype html><html><body>Report for revised.</body></html>')
        self.assertIn('--reason', step('cancel', ok=False)['error']['message'])
        reason = 'The product launch was cancelled.'
        command, actor = self.batch_callback(skill, env, 'cancel', reason=reason)
        self.call(*command, cwd=tree, env=actor)
        db = self.db()
        self.assertEqual(db['issues'][issue]['status'], 'cancelled')
        self.assertIn('/note sub-issue CANCELLED: ' + reason, [row['content'] for row in db['comments']
                      if row['issue_id'] == main['id'] and row.get('parent_id') == thread])
        self.assertFalse(tree.exists())

    def test_packaged_manual_approval(self):
        main, _, name, env, child = self.manual_child()
        issue = child['id']
        tree = self.repo / '.git/featsship' / issue
        skill = 'multica-featssship-develop-review'
        run = (MULTICA, 'sop', 'run', skill)
        self.call(*run, cwd=tree, env=env)
        (tree / 'message.txt').write_text('shipped\n')
        self.call('git', 'commit', '-am', child['title'], cwd=tree)
        self.call(*run, 'submit', '--summary', 'Ship', '--changes', '{"message.txt":"Ship"}', cwd=tree, env=env)
        report = self.review_file(self.base)
        env['MULTICA_AGENT_ID'] = config_ref(main)['installed_reviewer_id']
        self.call(*run, 'approve', '--finding', 'Verified.', '--report', report, cwd=tree, env=env)
        state = config_ref(self.db()['issues'][issue], 'sop.' + skill)
        self.assertEqual(Path(state['workdir']), tree.resolve())
        self.assertEqual(state['remote_lease'], state['commit'])
        command, actor = self.batch_callback(skill, env, 'final_approve')
        skills = self.repo / '.agents/skills'
        activate(self.repo, *hooks(self.repo), dict(skills=[ROOT / 'installation', skills / name, skills / skill,
                                                          skills / 'multica-featssship-devrev-split']))
        result = self.call(*command, cwd=state['workdir'], env=actor)
        saved = config_ref(self.db()['issues'][issue], 'sop.' + skill)
        self.assertEqual(json.loads(result.stdout)['status'], 'done', saved.get('integration_error'))
        self.assertEqual(self.call('git', 'rev-parse', 'main', cwd=self.remote).stdout.strip(), state['commit'])
        self.assertFalse(self.call('git', 'ls-remote', 'origin', 'refs/heads/' + child['metadata']['git_remote_branch']).stdout)
        self.assertFalse(tree.exists())

    def test_live_manual_label_after_submission(self):
        config = self.read_answers()
        config['directions'][0]['test_command'] = 'git rev-parse HEAD >> "$HOME/checks"'
        self.write_answers(config)
        self.install()
        main, thread, name, env, path = self.start_batch([
            {'name': 'local', 'request': 'Add local.', 'manual': False},
            {'name': 'reserved', 'request': 'Add reserved.', 'manual': True}])
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', str(path), env=env)
        self.confirm(name, env)
        reviewer = config_ref(main)['installed_reviewer_id']
        skill = 'multica-featssship-develop-review'
        for title, reserved in [('local', False), ('reserved', True)]:
            subject = 'feat(message): ' + title
            child = next(row for row in self.db()['issues'].values() if row['title'] == subject)
            issue = child['id']
            tree = self.repo / '.git/featsship' / issue
            ref = 'refs/heads/feat/messages/' + title
            env.update(MULTICA_ISSUE_ID=issue, MULTICA_AGENT_ID=child['assignee_id'], MULTICA_COMMENT_ID='')
            def step(*args, ok=True):
                return json.loads(self.call(MULTICA, 'sop', 'run', skill, *args, cwd=tree, env=env, ok=ok).stdout)
            def set_manual(enabled):
                db = self.db()
                db['issues'][issue]['labels'] = [{'name': 'dev'}] + ([{'name': 'manual'}] if enabled else [])
                self.db_path.write_text(json.dumps(db))
            def remote():
                return self.call('git', 'ls-remote', 'origin', ref).stdout.split()
            self.assertEqual('manual' in {label['name'] for label in child['labels']}, reserved)
            self.assertEqual(bool(remote()), reserved)
            self.assertEqual(step()['status'], 'develop')
            (tree / title).write_text('review me\n')
            self.call('git', 'add', title, cwd=tree)
            submit = ('submit', '--summary', title, '--changes', json.dumps({title: 'Adds ' + title}))
            if reserved:
                self.call('git', 'commit', '-m', title, cwd=tree)
                wrong = self.call('git', 'rev-parse', 'HEAD', cwd=tree).stdout
                rejected = step(*submit, ok=False)
                self.assertEqual(rejected['status'], 'develop')
                self.assertIn(subject, rejected['error']['message'])
                self.assertEqual(self.call('git', 'rev-parse', 'HEAD', cwd=tree).stdout, wrong)
                self.assertEqual(remote(), [child['metadata']['git_base_commit'], ref])
                self.call('git', 'commit', '--amend', '-m', subject, cwd=tree)
            else:
                command = next(part for part in child['description'].split('`') if part.startswith('git commit '))
                self.call(*shlex.split(command), cwd=tree)
            result = step(*submit)
            self.assertEqual(result['status'], 'review')
            db = self.db()
            self.assertFalse(db.get('wakeups'))
            mention, = [c for c in db['comments'] if c['issue_id'] == issue and 'mention://agent/' + reviewer in c['content']]
            self.assertEqual(mention['parent_id'], json.loads(db['issues'][issue]['metadata']['sop.' + skill])['reply_parent'])
            commit = self.call('git', 'rev-parse', 'HEAD', cwd=tree).stdout.strip()
            self.assertEqual(remote(), [commit, ref] if reserved else [])
            report = self.review_file(self.base, f'<html><body>{title}</body></html>', name=f'{title}.html')
            self.assertIn('Reviewer', step('approve', '--finding', 'Self-review', '--report', report,
                                           ok=False)['error']['message'])
            env['MULTICA_AGENT_ID'] = reviewer
            db = self.db()
            del db['issues'][issue]['labels']
            self.db_path.write_text(json.dumps(db))
            self.assertEqual(step('approve', '--finding', 'Verified.', '--report', report, ok=False)['status'], 'review')
            set_manual(not reserved)
            before = len(self.db()['calls'])
            result = step('approve', '--finding', 'Verified.', '--report', report)
            reads = [call for call in self.db()['calls'][before:] if call[:3] == ['issue', 'label', 'list']]
            self.assertEqual([call[3] for call in reads], [issue])
            if not reserved:
                self.assertEqual(result['status'], 'manual_approve')
                self.assertIn('human approval questionnaire', result['instruction'])
                self.assertFalse(remote())
                db = self.db()
                state = json.loads(db['issues'][issue]['metadata']['sop.' + skill])
                owner = state['owner']
                self.assertEqual((owner['issue_id'], owner['thread'], owner['id']), (main['id'], thread, None))
                card = next(row for row in db['comments'] if row['id'] == state['questionnaire']['que_comment_id'])
                self.assert_approval_options(card['content'].split('\n', 1)[1], 'final_approve')
                wake = db['wakeups'][state['label_wakeup']]
                self.assertEqual((wake['event'], wake['mode'], wake['agent_id']), ('issue.labels_changed', 'continuous', reviewer))
                callback = ('final_approve', '--on-label-change', commit)
                self.assertIn(' '.join(callback), wake['instruction'])
                db['issues'][issue]['labels'].append({'name': 'other'})
                self.db_path.write_text(json.dumps(db))
                self.assertEqual(step(*callback, ok=False)['status'], 'manual_approve')
                self.assertEqual(self.db()['comments'], db['comments'])
                set_manual(False)
                self.assertEqual(step(*callback[:-1], 'stale', ok=False)['status'], 'manual_approve')
                result = step(*callback)
            self.assertEqual(result['status'], 'done')
            self.assertNotIn('human approval', result['instruction'])
            self.assertFalse(self.db().get('wakeups'))
            self.assertFalse(remote())
            self.assertFalse(tree.exists())
            self.assertEqual(self.call('git', 'rev-parse', 'main', cwd=self.remote).stdout.strip(), commit)
            self.assertEqual((self.base / 'checks').read_text().splitlines().count(commit), 3)

    def test_split_questionnaire_uses_child_threads_and_direction_developer(self):
        config, direction_developer = self.read_answers(), str(uuid.uuid4())
        config['directions'].append(dict(name='base', type='exp', developer_id=direction_developer))
        self.write_answers(config)
        db = self.db()
        db['agents'][direction_developer] = {'id': direction_developer, 'name': 'Direction Developer',
            'runtime_id': self.ids['runtime'], 'workspace_id': self.ids['workspace']}
        self.db_path.write_text(json.dumps(db))
        self.install()
        paths = self.experiment_paths()
        main, thread, name, env, path = self.start_batch([
            {'name': 'repair', 'request': 'Repair benchmark.', 'direction': 'message',
             'title': 'fix(old): Repair benchmark', 'github_issue': 'https://github.com/owner/repo/issues/1'},
            {'name': 'clip-curves', 'request': 'Develop a variant.', 'direction': 'base', 'experiment': paths}])
        run = (MULTICA, 'sop', 'run', name, 'refresh', '--config-file', str(path))
        self.assertIn('module and variant action', self.call(*run, env=env, ok=False).stdout)
        reviewer_id = config_ref(main)['installed_reviewer_id']
        for revision in ('initial', 'edited'):
            draft = json.loads(path.read_text())
            draft['issues'][1].update(module='Curves / B', action='clip curves' if revision == 'edited' else 'sample')
            draft['issues'][0]['request'] = revision
            if revision == 'edited':
                draft['issues'][1]['questions'][:] = ['Is the variant valid?', 'What changed?']
            path.write_text(json.dumps(draft))
            guidance = json.loads(self.call(*run, env=env).stdout)['instruction']
            self.assertIn('one short paragraph naming only fields changed', guidance)
            published = self.db()['issues'][main['id']]
            owner = json.loads(published['metadata']['sop.' + name])['owner']
            self.assertEqual((owner['issue_id'], owner['thread'], owner['id']), (main['id'], thread, None))
            row = published['attachments'][-1]
            self.assertIn(urlsplit(row['markdown_url']).path, guidance)
            resolved, experiment = json.loads(row['data'])['resolved']
            self.assertNotIn('test_command', experiment)
            self.assertEqual(experiment['experiment'], paths)
            self.assertEqual(experiment['scope'], 'solution/clip-curves/')
            self.assertEqual(resolved['request'], revision)
            self.assertTrue(resolved['manual'])
            self.assertNotIn(resolved['questions'][0], guidance)
            if revision == 'initial':
                self.call(MULTICA, 'sop', 'run', name, 'request_changes', '--change-request', 'Edit request',
                          env={**env, 'MULTICA_COMMENT_ID': str(uuid.uuid4())})
                saved = self.assert_wakeup_after_save(main, name, thread, 'edit')
                self.assertEqual(saved['attachment_id'], row['id'])
                self.assertEqual(saved['change_request'], 'Edit request')
                self.assertIn('Edit request', saved['output']['instruction'])

        def retry_after_branch_conflict(branch, command, actor):
            self.call('git', 'branch', branch)
            self.assertIn(branch, self.call(*command, env=actor, ok=False).stdout)
            self.call('git', 'branch', '-m', branch, 'occupied/' + branch)
            self.call(*command, env=actor)

        retry_after_branch_conflict('feat/messages/repair', *self.batch_callback(name, env))
        db = self.db()
        children = [row for row in db['issues'].values() if row.get('parent_issue_id') == main['id']]
        shipping, = [row for row in children if row['title'] == 'fix(message): Repair benchmark']
        self.assertIn('https://github.com/owner/repo/issues/1', shipping['description'])
        review, = [row for row in children if row['assignee_id'] == reviewer_id]
        self.assertEqual(review['title'], 'rev-exp(Curves / B): clip curves')
        self.assertNotEqual(shipping['assignee_id'], reviewer_id)
        self.assertIn('prepared feature worktree', shipping['description'])
        self.assertTrue((self.repo / '.git/featsship' / shipping['id'] / '.codegraph/codegraph.db').is_file())
        self.assertIn('No integration or push-to-main', review['description'])
        review_thread = next(row['id'] for row in db['comments'] if row['issue_id'] == review['id'])
        review['title'] = 'Edited display title'
        self.db_path.write_text(json.dumps(db))
        env.update(MULTICA_ISSUE_ID=review['id'], MULTICA_AGENT_ID=reviewer_id, MULTICA_COMMENT_ID='')
        skill = 'multica-featssship-devrev-split'
        self.call(MULTICA, 'sop', 'run', skill, '--thread', review_thread, env=env)
        retry_after_branch_conflict('feat/base/clip-curves', (MULTICA, 'sop', 'run', skill, 'prepare'), env)
        db = self.db()
        developer, = [row for row in db['issues'].values() if row.get('parent_issue_id') == review['id']]
        self.assertEqual(developer['title'], 'dev-exp(Curves / B): clip curves')
        state = json.loads(db['issues'][review['id']]['metadata']['sop.' + skill])
        self.assertEqual(developer['assignee_id'], direction_developer)
        self.assertEqual(state['owner']['issue_id'], developer['id'])
        self.assertEqual(state['owner']['thread'], state['developer_thread'])
        forwarded = next(row for row in db['comments'] if row['id'] == state['questionnaire']['forwarded_comment_id'])
        self.assertEqual(forwarded['parent_id'], state['developer_thread'])
        self.assertTrue(any(call[:2] == ['attachment', 'upload']
                            and call[2].endswith('/multica-featssship-devrev-split-state.html')
                            for call in db['calls']))
        tree = Path(state['worktree'])
        self.assertTrue((tree / '.codegraph/codegraph.db').is_file())
        folder = tree / 'solution/clip-curves'
        self.assertIn('Scope: solution/clip-curves/', developer['description'])
        self.assertIn(str(folder), forwarded['content'])
        self.assertEqual((folder / 'score').read_text(), '0')
        self.assertFalse((self.repo / 'solution/clip-curves').exists())
        image, answer = str(uuid.uuid4()), str(uuid.uuid4())
        db['attachments'][image] = dict(id=image, content_type='image/png', markdown_url='/image', issue_id=developer['id'])
        question = state['questionnaire']['que_comment_id']
        db['comments'].append({'id': answer, 'issue_id': review['id'], 'parent_id': question,
                               'content': 'Candidate ready', 'revision': 1})
        self.db_path.write_text(json.dumps(db))
        env.update(MULTICA_COMMENT_ID=answer)
        def candidate(commit):
            return self.call(MULTICA, 'sop', 'run', skill, 'candidate_ready', '--issue', review['id'],
                             '--commit', commit, '--summary', 'Variant', '--visual-attachment', image, env=env, ok=False)
        self.assertIn('working-tree', json.loads(candidate(state['base']).stdout)['error']['message'])
        (folder / 'score').write_text('8')
        (folder / 'pipeline.txt').write_text('source -> output\n' * 1024)
        self.call('git', 'add', folder, cwd=tree)
        reference = tree / paths['solution'] / 'score'
        self.assertEqual(reference.read_text(), '0')
        command = next(part for part in developer['description'].split('`') if part.startswith('git commit '))
        reference.write_text('9')
        self.call(*shlex.split(command), '-a', cwd=tree)
        wrong = self.call('git', 'rev-parse', 'HEAD', cwd=tree).stdout.strip()
        self.assertIn('reference unchanged', json.loads(candidate(wrong).stdout)['error']['message'])
        reference.write_text('0')
        self.call('git', 'commit', '--amend', '-a', '--no-edit', cwd=tree)
        self.assertEqual(self.call('git', 'log', '-1', '--format=%s', cwd=tree).stdout.strip(), 'exp(Curves / B): clip curves')
        commit = self.call('git', 'rev-parse', 'HEAD', cwd=tree).stdout.strip()
        db = self.db()
        db['attachments'][image]['issue_id'] = str(uuid.uuid4())
        self.db_path.write_text(json.dumps(db))
        self.assertIn('Developer issue', json.loads(candidate(commit).stdout)['error']['message'])
        db = self.db()
        db['issues'][developer['id']]['attachments'] = [dict(db['attachments'][image], issue_id=developer['id'])]
        self.db_path.write_text(json.dumps(db))
        route = 'Connected source to output. Public checks passed.'
        self.call(MULTICA, 'sop', 'run', skill, 'candidate_ready', '--issue', review['id'], '--summary', route, env=env)
        state = self.assert_wakeup_after_save(review, skill, review_thread, 'review')
        self.assertEqual(state['submission'], f"https://app.fixture.invalid/fixture/issues/{review['id']}#comment-{question}")
        self.assertIn(state['submission'], state['output']['instruction'])
        self.assertEqual((state['route'], state['commit'], state['visual']['id']), (route, commit, image))
        saved = self.db()['issues'][review['id']]['metadata']['sop.' + skill]
        self.assertLessEqual(len(saved.encode()), 8192)
        self.assertNotIn('pipeline.txt', saved)
        self.assertNotIn('source -> output', saved)
        self.assertIn('/image', state['output']['instruction'])
        self.assertIn('Is the variant valid?\nWhat changed?', state['output']['instruction'])

    def test_retry_before_child_link_and_repeated_completion(self):
        self.install()
        previous = []
        for event in ('confirm', 'hotpatch'):
            main, thread, name, env, path = self.start_batch([{'name': event, 'request': 'Fix it.'}])
            run = (MULTICA, 'sop', 'run', name)
            if event == 'confirm':
                self.call(*run, 'refresh', '--config-file', path, env=env)
                command, actor = self.batch_callback(name, env)
            else:
                command, actor = (*run, event), env
            failed = self.call(*command, env=dict(actor, FEATSSSHIP_FAIL_KEY=DELEGATION_KEY), ok=False)
            self.assertIn('Interrupted before metadata write', failed.stdout)
            db = self.db()
            child, = [row for row in db['issues'].values()
                      if row.get('parent_issue_id') == main['id'] and row['status'] == 'backlog']
            self.assertNotIn(DELEGATION_KEY, child['metadata'])
            self.assertEqual(set(db['issues'][main['id']]['metadata']), {*main['metadata'], 'sop.' + name})
            self.call(*command, env=actor)
            previous.append((child['id'], thread))
            db = self.db()
            self.assertEqual(db['issues'][main['id']]['metadata'], main['metadata'])
            self.assertEqual(sum(call[:2] == ['issue', 'create'] and main['id'] in call for call in db['calls']), len(previous))
            for child_id, original_thread in previous:
                child = db['issues'][child_id]
                self.assertEqual(child['status'], 'todo')
                self.assertEqual(self.document(child, DELEGATION_KEY)['dispatch_thread'], original_thread)

    def test_confirm_resumes_after_remote_branch_metadata_failure(self):
        self.install()
        main, _, name, env, path = self.start_batch([dict(name='reserve', request='Fix it.', manual=True)])
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        command, actor = self.batch_callback(name, env)
        failed = self.call(*command, env=dict(actor, FEATSSSHIP_FAIL_KEY='git_remote_branch'), ok=False)
        self.assertIn('Interrupted before metadata write', failed.stdout)
        child, = [row for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']]
        self.assertEqual(child['status'], 'backlog')
        self.assertNotIn('git_remote_branch', child['metadata'])
        branch = 'feat/messages/reserve'
        ref = 'refs/heads/' + branch
        self.assertEqual(self.call('git', 'ls-remote', 'origin', ref).stdout.split(), [child['metadata']['git_base_commit'], ref])
        self.call(*command, env=actor)
        db = self.db()
        resumed, = [row for row in db['issues'].values() if row.get('parent_issue_id') == main['id']]
        self.assertEqual((resumed['id'], resumed['status']), (child['id'], 'todo'))
        self.assertEqual(resumed['metadata']['git_remote_branch'], branch)
        self.assertEqual(db['issues'][main['id']]['metadata'], main['metadata'])

    def test_confirm_rejects_unrelated_remote_at_same_base(self):
        self.install()
        main, _, name, env, path = self.start_batch([dict(name='claimed', request='Fix it.', manual=True)])
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        command, actor = self.batch_callback(name, env)
        self.call('git', 'push', 'origin', 'HEAD:refs/heads/feat/messages/claimed')
        for _ in range(2):
            self.assertIn('already claimed', self.call(*command, env=actor, ok=False).stdout)
        child, = [row for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']]
        self.assertEqual(child['status'], 'backlog')
        self.assertNotIn('git_remote_branch', child['metadata'])

    def test_dispatch_completion_help_and_reentry(self):
        from packages import build
        name = 'multica-featssship'
        skills = self.repo / '.agents/skills'
        build('delegation', skills / name)
        build('feature', skills / 'multica-featssship-develop-review')
        (skills / name / 'config.json').unlink()
        config = self.read_answers()
        config.update(manual=True, installed_developer_id=str(uuid.uuid4()),
                      installed_reviewer_id=str(uuid.uuid4()))
        self.write_answers(config)
        thread = self.env['MULTICA_COMMENT_ID']
        items = [{'name': 'callback', 'request': 'Ship callback fix.'}, {'name': 'retry', 'request': 'Ship retry fix.'}]
        task = self.base / 'main-task'
        task.mkdir()
        env = {**self.env, 'MULTICA_ISSUE_ID': self.ids['installer'], 'MULTICA_AGENT_ID': self.ids['main'],
               'MULTICA_WORKSPACE_ID': self.ids['workspace'], 'MULTICA_SOP_SKILL_ROOTS': str(skills)}
        run = (MULTICA, 'sop', 'run', name)
        self.call(*run, '--thread', thread, '--config', json.dumps({'issues': items}), cwd=task, env=env)
        state = config_ref(self.db()['issues'][self.ids['installer']], 'sop.' + name)
        self.call(*run, 'refresh', '--config-file', state['draft']['path'], cwd=task, env=env)
        db = self.db()
        main = db['issues'][self.ids['installer']]
        row = db['attachments'][config_ref(main, 'sop.' + name)['attachment_id']]
        reference = dict(issue_id=main['id'], filename=row['filename'], attachment_id=row['id'])
        batch = json.loads(row['data'])
        command, actor = self.batch_callback(name, env)
        self.call('git', 'branch', 'feat/messages/retry')
        result = self.call(*command, cwd=task, env=actor, ok=False)
        self.assertIn('already claimed', result.stdout, result.stderr)
        first_child, = [row for row in self.db()['issues'].values()
                        if row.get('parent_issue_id') == main['id'] and row['status'] == 'todo']
        child_id = first_child['id']
        self.assertEqual(first_child['title'], 'feat(message): callback')
        self.call('git', 'branch', '-m', 'feat/messages/retry', 'fixture-claimed')
        result = self.call(*command, cwd=task, env=actor)
        self.assertEqual(json.loads(result.stdout)['status'], 'FINISHED')
        child = self.db()['issues'][child_id]
        self.assertEqual(child['status'], 'todo')
        self.assertEqual({label['name'] for label in child['labels']}, {'dev', 'manual'})
        worktree = self.repo / '.git/featsship' / child_id
        self.assertEqual(self.call('git', 'branch', '--show-current', cwd=worktree).stdout.strip(),
                         'feat/messages/callback')
        metadata = self.db()['issues'][main['id']]['metadata']
        self.assertNotIn('sop.' + name, metadata)
        self.assertEqual(config_ref(child, DELEGATION_KEY), {**reference, 'index': 0})
        self.assertEqual(self.document(child, DELEGATION_KEY), batch)
        self.assertEqual(sum(call[:2] == ['issue', 'create'] for call in self.db()['calls']), 2)

        help_text = self.call(MULTICA, 'sop', 'run', name, '--help', cwd=task, env=env).stdout
        self.assertEqual(help_text.strip(), (skills / name / 'SKILL.md').read_text().split('---', 2)[2].strip())
        self.assertEqual(self.db()['issues'][main['id']]['metadata'], metadata)
        new_thread = str(uuid.uuid4())
        failed = self.call(MULTICA, 'sop', 'run', name, '--thread', new_thread, '--config', '{}', cwd=task, env=env, ok=False)
        self.assertIn('error', json.loads(failed.stdout))
        self.assertNotIn('sop.' + name, self.db()['issues'][main['id']]['metadata'])
        result = self.call(MULTICA, 'sop', 'run', name, '--thread', new_thread, cwd=task, env=env)
        self.assertEqual(json.loads(result.stdout)['status'], 'edit')
        state = json.loads(self.db()['issues'][main['id']]['metadata']['sop.' + name])
        draft = json.loads(Path(state['draft']['path']).read_text())
        self.assertEqual(draft['issues'], [{'direction': 'message'}])
        self.assertEqual(draft['dispatch_thread'], new_thread)
        self.assertNotEqual(Path(state['draft']['path']).name, reference['filename'])
        self.assertEqual(self.document(child, DELEGATION_KEY), batch)
