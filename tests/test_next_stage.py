"""Installed CLI, isolated issue handoff and local target and featssship repositories."""
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
from unittest.mock import patch

from test_workflow import MULTICA, ROOT, WorkflowFixture, config_ref
from featssship import CONFIG_KEY, ROLE_IDS, active_pair, feature_config, lock_installation, read_config, request_config

INSTALL = 'multica-featssship-installation'
DEV = 'multica-featssship-develop-review'
KEY = 'sop.' + INSTALL
STAGE = 'Release 2 / 客户验收 + QA'
GUIDE = Path('installation/SKILL.md')


class NextStageTests(WorkflowFixture):
    def git(self, repo, *args):
        return self.call('git', *args, cwd=repo).stdout.strip()

    def setUp(self):
        super().setUp()
        self.binding = active_pair(self.repo, self.ids['project'])
        self.source, self.upstream = self.base / 'source', self.base / 'published'
        self.skills = self.repo / '.agents/skills'
        self.installer_package = self.skills / INSTALL
        self.git(self.base, 'init', '-b', 'main', str(self.upstream))
        for folder in ('installation', 'delegation', '.githooks'):
            shutil.copytree(ROOT / folder, self.upstream / folder, ignore=shutil.ignore_patterns('__pycache__'))
        self.git(self.upstream, 'add', '.')
        self.git(self.upstream, 'commit', '-m', 'Published installer')
        self.git(self.base, 'clone', str(self.upstream), str(self.source))
        self.build(self.installer_package)
        with (self.upstream / 'delegation/normal/dev-rev/controller.py').open('a') as script:
            script.write("\nworkflow.states['develop'].description += ' Use the upstream release check.'\n")
        self.git(self.upstream, 'commit', '-am', 'New release')

    def build(self, destination, **kwargs):
        return self.call(sys.executable, '-c', "from packages import build; import sys; build('installation', sys.argv[1])",
                         str(destination), cwd=self.source / 'installation', **kwargs)

    def propose(self, revise=False, **settings):
        self.assertEqual(self.installer('next_stage', '--stage', STAGE)['status'], 'stage_edit')
        draft = {'install': {'title': 'Install ' + STAGE, 'description': 'Carry resources into ' + STAGE},
                 'main': {'title': 'MAIN ' + STAGE, 'description': 'Delegate E2E for ' + STAGE},
                 'settings': {'milestone': STAGE, **settings}}
        self.assertEqual(self.installer('publish', '--patch', json.dumps(draft))['status'], 'outer_decide')
        if revise:
            self.assertEqual(self.installer('request_edit', '--change-request', 'Include mobile')['status'], 'stage_edit')
            draft['main']['description'] += ' including mobile'
            self.installer('publish', '--patch', json.dumps({'main': draft['main']}))
        return draft

    def test_distinct_checkouts_required_before_build_or_fetch(self):
        self.install()
        alias = self.base / 'alias'
        alias.symlink_to(self.repo)
        (self.installer_package / 'source.json').write_text(json.dumps({'path': str(alias)}))
        previous = self.binding.read_bytes()
        fetched = self.repo / '.git/FETCH_HEAD'
        fetched.write_text('untouched')
        self.stopped()
        self.assertIn('separate', self.installer('next_stage', '--stage', STAGE, ok=False)['error']['message'])
        self.assertEqual(fetched.read_text(), 'untouched')
        self.assertEqual(self.binding.read_bytes(), previous)
        destination = self.source / '.agents/skills' / INSTALL
        self.assertIn('separate', self.build(destination, ok=False).stderr)
        self.assertFalse(destination.exists())

    def menu(self, result):
        self.assertEqual(result['status'], 'finished', result)
        self.assertEqual([step['command'].split()[4] for step in result['next_step']], ['update', 'next_stage', 'uninstall'])

    def stopped(self, *args):
        result = self.installer('update', *args)
        self.menu(result)
        self.assertRegex(result['instruction'], r'(?s)Update stopped.*next_stage')

    def test_failed_creation_and_archived_delegator(self):
        db = self.db()
        db['agents']['old'] = dict(db['agents'][self.ids['main']], id='old')
        self.db_path.write_text(json.dumps(db))
        self.installer()
        self.installer('publish', '--patch', '{"delegator":{"id":"old"}}')
        shim = self.base / 'bin/multica'
        shim.rename(shim.with_suffix('.py'))
        shim.write_text('#!/bin/sh\nif [ "$1 $2" = "issue create" ]; then echo denied >&2; exit 1; fi\nexec "$0.py" "$@"\n')
        shim.chmod(0o755)
        self.assertIn('denied', self.installer('confirm', ok=False)['error']['message'])
        shim.with_suffix('.py').replace(shim)
        db = self.db()
        issue, = db['issues'].values()
        self.assertFalse(set(ROLE_IDS.values()).intersection(config_ref(issue) or {}))
        db['agents']['old']['archived_at'] = '2026-12-18'
        issue['metadata'][CONFIG_KEY] = json.dumps(dict(config_ref(issue), installed_delegator_id='old'))
        self.db_path.write_text(json.dumps(db))
        self.assertIn('archived', self.installer('confirm', ok=False)['error']['message'])
        self.installer('request_edit', '--change-request', 'Use the active worker.')
        self.installer('publish', '--patch', json.dumps({'delegator': {'id': self.ids['main']}}))
        self.assertEqual(self.installer('confirm')['status'], 'finished')
        install, main = self.db()['issues'].values()
        self.assertEqual(main['parent_issue_id'], install['id'])
        self.assertEqual((install['status'], main['status']), ('in_review', 'backlog'))
        self.assertEqual(config_ref(install, KEY)['main_issue_id'], main['id'])
        self.assertEqual(main['assignee_id'], self.ids['main'])
        self.assertEqual(config_ref(main), config_ref(install))
        self.assertTrue(set(ROLE_IDS.values()) <= config_ref(main).keys())

    def test_update_keeps_main_and_syncs_source_and_settings(self):
        self.env['MULTICA_TASK_WORKSPACES_ROOT'] = str(self.base)
        self.assertIn('shared MAIN', self.installer(ok=False)['error']['message'])
        self.env['MULTICA_TASK_WORKSPACES_ROOT'] = str(self.base / 'tasks')
        guide = self.source / GUIDE
        guide.write_text(guide.read_text().replace('description: ', 'description: DIY '))
        self.git(self.source, 'commit', '-am', 'Local installer rules')
        self.install()
        self.menu(self.installer())
        for command in [('upgrade',), ('publish', '--patch', '{}')]:
            self.assertEqual(self.installer(*command, ok=False)['error']['code'], 'invalid_transition')
        before = self.binding.read_bytes()
        main = json.loads(before)['main']
        db = self.db()
        db['issues'][main]['parent_issue_id'] = None
        self.db_path.write_text(json.dumps(db))
        old = config_ref(db['issues'][main])
        self.git(self.source, 'remote', 'set-url', 'origin', str(self.base / 'offline'))
        self.stopped('--patch', '{"manual":false}')
        self.assertEqual(config_ref(self.db()['issues'][main]), old)
        self.assertNotIn('manual', self.read_answers())
        self.git(self.source, 'remote', 'set-url', 'origin', str(self.upstream))
        settings = self.read_answers()
        project, docs = settings['directions']
        self.assertEqual((docs['name'], docs['type']), ('docs', 'dev'))
        settings['directions'] = [project]
        project['test_command'] = 'make check'
        self.write_answers(settings)
        self.menu(self.installer('update'))
        self.assertEqual(self.read_answers()['directions'], [project, docs])
        self.assertIn('upstream release check', (self.skills / DEV / 'controller.py').read_text())
        self.assertIn('description: DIY ', (self.installer_package / 'SKILL.md').read_text())
        latest = self.db()['issues'][self.ids['installer']]['attachments'][-1]['id']
        self.assertEqual(config_ref(self.db()['issues'][main]), dict(old, attachment_id=latest))
        docs.update(branch_prefix='notes', questions=['Are links current?'])
        settings['directions'].append(docs)
        self.menu(self.installer('update', '--patch', json.dumps(dict(directions=settings['directions'], manual=False))))
        self.menu(self.installer('update'))
        self.assertEqual(self.binding.read_bytes(), before)
        issues = self.db()['issues']
        self.assertEqual(len(issues), 2)
        self.assertIsNone(issues[main]['parent_issue_id'])
        new = config_ref(issues[main])
        self.assertEqual(new, dict(old, attachment_id=new['attachment_id']))
        self.assertEqual(config_ref(issues[self.ids['installer']]), new)
        with patch.dict(os.environ, self.env, clear=True):
            self.assertNotEqual(read_config(old)['directions'], settings['directions'])
            self.assertEqual(read_config(new)['directions'], settings['directions'])
            self.assertFalse(read_config(new)['manual'])

    def test_update_resumes_reviewer_after_conflict_decision(self):
        main, _, _, env, child = self.manual_child()
        tree = self.repo / '.git/featsship' / child['id']
        skill = tree / '.agents/skills' / DEV
        reviewer = config_ref(main)['installed_reviewer_id']

        def step(*args):
            return json.loads(self.call(MULTICA, 'sop', 'run', DEV, *args, cwd=tree, env=env).stdout)

        step()
        message = tree / 'message.txt'
        message.write_text('incoming\n')
        self.git(tree, 'commit', '-am', child['title'])
        (self.repo / 'message.txt').write_text('upstream\n')
        self.commit('Change main')
        self.git(self.repo, 'push', 'origin', 'main')
        step('submit', '--summary', 'Repair', '--changes', '{"message.txt":"Repair"}')
        env['MULTICA_AGENT_ID'] = reviewer
        self.assertIn('Rebase conflict in message.txt', step()['instruction'])
        table = '| File | Upstream | Incoming |\n| --- | --- | --- |\n| message.txt | upstream | incoming |'
        step('report_conflict', '--comparison', table)
        decision = config_ref(self.db()['issues'][child['id']], 'sop.' + DEV)
        self.assertEqual(decision['delivery']['issue_id'], main['id'])
        self.assertIn(table, decision['output']['instruction'])
        command, actor = self.batch_callback(DEV, env, 'custom_resolution', steer='Keep both lines.')
        parent = config_ref(self.db()['issues'][child['id']], 'sop.' + DEV)['reply_parent']
        conflict = message.read_text()
        (skill / 'config.json').write_text('{"DEBUG":false}')
        for name, old in [('controller.py', 'from thread import wake_callback'), ('thread.py', 'def wake_callback(): pass')]:
            (skill / name).unlink()
            (skill / name).write_text(old)
        self.assertNotIn('Update stopped', self.installer('update')['instruction'])
        self.assertEqual((skill / 'config.json').read_text(), '{"DEBUG":false}')
        self.assertEqual(message.read_text(), conflict)

        self.call(*command, cwd=tree, env=actor)
        db = self.db()
        wake, = db['wakeups'].values()
        self.assertEqual((wake['agent_id'], wake['parent'], wake['mode']), (reviewer, parent, 'once'))
        self.assertIn(f'Resume integration_error in {tree} with `multica sop run {DEV}`', wake['instruction'])
        self.assertEqual(sum('mention://agent/' + reviewer in c['content'] for c in db['comments']
                             if c['issue_id'] == child['id']), 1)
        resumed = step()
        self.assertEqual(resumed['status'], 'integration_error')
        self.assertIn('Keep both lines.', resumed['instruction'])
        self.assertIn(table, resumed['instruction'])
        self.assertNotIn('git rebase --abort', resumed['instruction'])

    def test_update_keeps_docs_experiment_as_the_default(self):
        self.install()
        other = self.read_answers()['directions'][0]
        project = dict(name='docs', type='exp', branch_prefix='custom')
        self.write_answers(dict(self.read_answers(), directions=[project]))
        for _ in range(2):
            self.assertNotIn('Update stopped', self.installer('update')['instruction'])
        original, docs = self.read_answers()['directions']
        self.assertEqual(original, project)
        self.assertTrue(docs['is_docs'])
        self.assertNotEqual(docs['name'], 'docs')
        main, _, name, _, draft = self.start_batch([
            dict(name='trial', request='Measure speed.'),
            dict(name='guide', direction=docs['name'], request='Link the guide.')])
        state = config_ref(self.db()['issues'][main['id']], 'sop.' + name)
        self.assertIn(f'DEV direction "{docs["name"]}"', state['output']['instruction'])
        trial, guide = json.loads(draft.read_text())['resolved']
        self.assertEqual((trial['direction'], trial['type'], trial['branch']), ('docs', 'exp', 'custom/trial'))
        self.assertEqual((guide['direction'], guide['type']), (docs['name'], 'dev'))
        multiple = dict(directions=[original, other, docs])
        self.assertIsNone(request_config({'issues': [{}]}, multiple, index=0)['direction'])

    def test_install_reuses_dev_docs_and_preserves_custom_directions(self):
        from directions import default_docs, LEGACY_SCOPE
        project = dict(self.read_answers()['directions'][0], name='docs', type='dev', developer_id=self.ids['main'])
        custom = dict(default_docs('docs-dev', LEGACY_SCOPE), questions=['CAD examples?'])
        self.write_answers(dict(self.read_answers(), directions=[custom, project]))
        self.install()
        saved = self.read_answers()
        self.assertEqual(saved['directions'], [custom, dict(project, is_docs=True)])
        self.assertEqual(request_config({'issues': [{'direction': 'docs'}]}, saved, index=0)['docs_direction'], 'docs')

    def test_update_migrates_installed_docs_once_and_preserves_pinned_routing(self):
        self.check_docs_update(patched=False)

    def test_first_patched_update_from_source_migrates_installed_docs_once(self):
        self.check_docs_update(patched=True)

    def check_docs_update(self, *, patched):
        project = dict(self.read_answers()['directions'][0], name='docs', scope='CAD guides', branch_prefix='custom')
        custom = dict(project, name='docs-dev', branch_prefix='other')
        self.write_answers(dict(self.read_answers(), directions=[custom, project]))
        with (self.installer_package / 'featssship.py').open('a') as script:
            script.write('\nfrom functools import partial\nwith_docs = partial(with_docs, pinned=True)\n')
        self.install()
        before = self.read_answers()
        main = json.loads(self.binding.read_text())['main']
        old = config_ref(self.db()['issues'][main])
        self.assertEqual(before['directions'][-1]['name'], 'docs-dev-2')
        expected = dict(before, directions=[custom, dict(project, is_docs=True)])
        if patched:
            expected['manual'] = False
            env = dict(self.env, MULTICA_AGENT_ID=self.ids['main'], MULTICA_WORKSPACE_ID=self.ids['workspace'],
                       MULTICA_ISSUE_ID=self.ids['installer'], MULTICA_SOP_SKILL_ROOTS=str(self.upstream))
            first = json.loads(self.call(MULTICA, 'sop', 'run', INSTALL, 'update', '--patch', '{"manual":false}',
                                         '--issue', self.ids['installer'], env=env, cwd=self.upstream).stdout)
        else:
            first = self.installer('update')
        revisions = []
        for index in range(2):
            result = self.installer('update') if index else first
            self.assertNotIn('Update stopped', result['instruction'])
            db = self.db()
            owner = db['issues'][self.ids['installer']]
            self.assertEqual(config_ref(owner, KEY)['workdir'], str(self.repo))
            new = config_ref(db['issues'][main])
            self.assertEqual(new, config_ref(owner))
            self.assertEqual(new, dict(old, attachment_id=owner['attachments'][-1]['id']))
            self.assertEqual(self.read_answers(), expected)
            revisions.append(new['attachment_id'])
        self.assertEqual(revisions[0], revisions[1])
        with patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(read_config(old)['directions'], before['directions'])

    def test_first_refresh_after_update_keeps_the_draft_source(self):
        self.install()
        main, _, name, env, draft = self.start_batch([{'name': 'draft', 'request': 'Edit message.'}])
        self.assertIn('`multica sop run multica-featssship`', main['description'])
        self.assertIn('`multica sop run multica-featssship --thread', (self.skills / name / 'SKILL.md').read_text())
        original = json.loads(draft.read_text())
        self.menu(self.installer('update', '--patch', '{"manual":false}'))
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', draft, env=env)
        current = self.db()['issues'][main['id']]
        self.assertNotEqual(config_ref(current), original['source'])
        row = self.db()['attachments'][config_ref(current, 'sop.' + name)['attachment_id']]
        self.assertEqual(json.loads(row['data']), original)

    def test_suffixed_install_keeps_its_pending_batch_and_command_across_update(self):
        from packages import build
        self.install()
        legacy = 'multica-featssship-' + self.ids['project'][:8]
        folder = (self.skills / 'multica-featssship').rename(self.skills / legacy)
        build('delegation', folder, name=legacy)
        main, _, name, env, draft = self.start_batch([{'name': 'pending', 'request': 'Edit message.'}], name=legacy)
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', draft, env=env)
        db = self.db()
        state = config_ref(db['issues'][main['id']], 'sop.' + name)
        reviewed, = json.loads(db['attachments'][state['attachment_id']]['data'])['resolved']
        direction = dict(self.read_answers()['directions'][0], branch_prefix='feat/new', test_command='make new')
        (folder / 'batch.py').unlink()
        self.menu(self.installer('update', '--patch', json.dumps({'directions': [direction], 'manual': False})))
        self.assertFalse((self.skills / 'multica-featssship').exists())
        self.assertEqual(config_ref(self.db()['issues'][main['id']], 'sop.' + name), state)
        self.confirm(name, env)
        child, = [i for i in self.db()['issues'].values() if i.get('parent_issue_id') == main['id']]
        with patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(feature_config(child), reviewed)
        tree = self.repo / '.git/featsship' / child['id']
        self.assertEqual(self.git(tree, 'branch', '--show-current'), reviewed['branch'])
        self.assertIn(f"Test: `{reviewed['test_command']}`", child['description'])
        self.assertIn('manual', {label['name'] for label in child['labels']})
        *_, draft = self.start_batch([{'name': 'later', 'request': 'Edit again.'}], name=legacy)
        later, = json.loads(draft.read_text())['resolved']
        self.assertEqual((later['branch'], later['test_command'], later['manual']), ('feat/new/later', 'make new', False))

    def test_broken_main_returns_to_menu_then_next_stage_recovers(self):
        self.install()
        pair = json.loads(self.binding.read_text())
        self.stopped('--patch', json.dumps({'delegator': {'id': self.ids['main']}}))
        db = self.db()
        main = db['issues'][pair['main']]
        for status, archived in [('failed', None), ('backlog', 'yesterday'), (None, None)]:
            main['status'] = status
            db['agents'][main['assignee_id']]['archived_at'] = archived
            if not status:
                del db['issues'][pair['main']]
            self.db_path.write_text(json.dumps(db))
            self.stopped()
            self.assertEqual(self.db()['issues'].keys(), db['issues'].keys())
            self.assertEqual(self.db()['agents'], db['agents'])
            self.assertEqual(self.db()['issues'].get(pair['main']), db['issues'].get(pair['main']))
            self.assertEqual(json.loads(self.binding.read_text()), pair)
        self.propose(delegator={'id': self.ids['main']})
        self.assertEqual(self.installer('confirm')['status'], 'retired')
        main = self.db()['issues'][json.loads(self.binding.read_text())['main']]
        self.assertNotEqual(main['id'], pair['main'])
        self.assertEqual(main['assignee_id'], self.ids['main'])

    def test_retarget_through_next_stage_keeps_dispatched_settings(self):
        self.env.update(GIT_SSH_COMMAND=shlex.join(['sh', '-c', shlex.join(['git', 'upload-pack', str(self.remote)])]),
                        GIT_SSH_VARIANT='ssh', GIT_ALLOW_PROTOCOL='file:ssh')
        for folder in (self.installer_package, self.source / 'installation'):
            with (folder / 'guardrails.py').open('a') as script:
                script.write('\ndef equip(repo, config): pass\n')
        ssh = 'git@github.com:Winfred666/cadrep.git'
        https = 'https://github.com/Winfred666/cad-hycon.git'
        dev = dict(name='dev', type='dev', scope='.', branch_prefix='feat/dev', test_command='make dev', questions=['Works?'])
        exp = dict(dev, name='exp', type='exp', branch_prefix='exp', test_command='evaluate.py')
        self.git(self.repo, 'remote', 'set-url', 'origin', ssh)
        self.write_answers(dict(self.read_answers(), repository=ssh, directions=[dev, exp]))
        self.install()
        old, _, name, env, _ = self.start_batch([{'name': 'fix-dev', 'direction': 'dev', 'request': 'Fix dev.'}])
        self.call(MULTICA, 'sop', 'run', name, 'hotpatch', env=env)
        child, = [i for i in self.db()['issues'].values() if i.get('parent_issue_id') == old['id']]
        directions = [dict(dev, name=d, scope=d + '/', branch_prefix='feat/' + d, test_command='make ' + d)
                      for d in ('bench', 'docs')] + [exp]
        self.git(self.repo, 'remote', 'set-url', 'origin', https)
        self.stopped('--patch', json.dumps({'repository': https}))
        self.propose(revise=True, repository=https, directions=directions)
        self.assertEqual(len(self.db()['issues']), 3)
        self.assertEqual(self.installer('confirm')['status'], 'retired')
        issues = self.db()['issues']
        new = issues[json.loads(self.binding.read_text())['main']]
        self.assertEqual(issues[old['id']]['status'], 'cancelled')
        self.assertNotEqual(old['id'], new['id'])
        new_batch = {'source': config_ref(new), 'issues': [{'direction': d['name']} for d in directions]}
        with patch.dict(os.environ, self.env, clear=True):
            prior = feature_config(issues[child['id']])
            self.assertEqual((prior['repository'], prior['direction'], prior['test_command']), (ssh, 'dev', 'make dev'))
            for index, direction in enumerate(directions):
                item = request_config(new_batch, index=index)
                self.assertEqual(item['repository'], https)
                self.assertEqual(item['type'], direction['type'])
                if direction['type'] == 'dev':
                    for key in ('scope', 'test_command'):
                        self.assertEqual(item[key], direction[key])
                    continue
                self.assertEqual(item['experiment'], dict(benchmark_rev='', benchmark_dev='', args=[]))
                self.assertEqual(item['scope'], '')

    def test_dispatch_blocked_through_renewal_and_rollback(self):
        hook = self.installer_package / 'project.py'
        hook.write_text("def install(repo, config):\n    (repo / 'pool').write_text(config['main_issue_id'])\n")
        self.install()
        main, _, name, env, draft = self.start_batch([{'name': 'pending', 'request': 'Preview'}])
        command = [MULTICA, 'sop', 'run', name]
        with lock_installation(self.repo, self.ids['project'], switching=True):
            blocked = self.call(*command, env=env, ok=False)
            self.assertIn('Stage activation in progress', blocked.stdout)
        self.call(*command, 'refresh', '--config-file', draft, env=env)
        callback = {key: env[key] for key in ('MULTICA_ISSUE_ID', 'MULTICA_AGENT_ID', 'MULTICA_COMMENT_ID')}
        with hook.open('a') as script:
            script.write("    import os, subprocess\n"
                         f"    result = subprocess.run({command!r}, env=dict(os.environ, **{callback!r}),\n"
                         "                            capture_output=True, text=True, timeout=10)\n"
                         "    with (repo / 'attempts').open('a') as log: log.write(result.stdout)\n"
                         "    if config.get('milestone') and not (repo / 'online').exists(): raise RuntimeError('Pool offline')\n")
        self.propose()
        before = self.git(self.source, 'rev-parse', 'HEAD')
        self.assertIn('Pool offline', self.installer('confirm')['instruction'])
        self.assertEqual(self.git(self.source, 'rev-parse', 'HEAD'), before)
        self.assertEqual((self.repo / 'pool').read_text(), main['id'])
        self.assertEqual(json.loads(self.call(*command, env=env).stdout)['status'], 'outer_decide')
        candidates = self.db()['issues']
        self.assertEqual(len(candidates), 4)
        self.assertFalse(any(row.get('duplicate_of') for row in candidates.values()))
        (self.repo / 'online').touch()
        self.assertEqual(self.installer('resume')['status'], 'retired')
        self.assertEqual(candidates.keys(), self.db()['issues'].keys())
        pair = json.loads(self.binding.read_text())
        self.assertNotEqual(pair['install'], self.ids['installer'])
        self.assertIsNone(candidates[pair['install']]['parent_issue_id'])
        self.assertEqual(candidates[pair['main']]['parent_issue_id'], pair['install'])
        self.assertEqual((self.repo / 'attempts').read_text().count('Stage activation in progress'), 3)

    def test_diy_conflict_and_resume(self):
        config = self.read_answers()
        guide = (self.source / GUIDE).read_text()
        config.update(delegation_sop='custom-dispatch', resource='preview-db')
        config['directions'][0].update(test_command='make e2e', questions=['Does preview pass E2E?'])
        self.write_answers(config)
        (self.installer_package / 'project.py').write_text(
            "def install(repo, config): (repo / 'preview').write_text(config['resource'] + config['main_issue_id'])\n")
        (self.source / GUIDE).write_text(guide.replace('description: ', 'description: DIY '))
        self.git(self.source, 'commit', '-am', 'Local installer rules')
        (self.repo / 'message.txt').write_text('Uncommitted project edit')
        self.install()
        before = self.db()
        config = self.read_answers()
        previous = json.loads(self.binding.read_text())
        self.assertIn('`multica sop run custom-dispatch`', before['issues'][previous['main']]['description'])
        self.assertIn('cannot rename', self.installer('update', '--patch', '{"delegation_sop":"renamed"}')['instruction'])
        (self.skills / DEV / 'config.json').write_text('{"DEBUG": false, "local": true}')
        (self.upstream / GUIDE).write_text(guide.replace('description: ', 'description: Published '))
        self.git(self.upstream, 'commit', '-am', 'Update guidance')
        draft = self.propose()
        self.assertEqual(self.read_answers(), config)
        self.assertEqual(len(self.db()['issues']), 2)
        self.assertEqual(self.installer('confirm')['status'], 'repair')
        self.assertIn(str(GUIDE), next(iter(self.db()['wakeups'].values()))['instruction'])
        self.assertEqual(json.loads(self.binding.read_text()), previous)
        self.assertEqual(len(self.db()['issues']), 2)
        self.assertIn('description: DIY ', (self.source / GUIDE).read_text())
        self.assertNotIn('upstream release check', (self.skills / DEV / 'controller.py').read_text())
        merge = self.binding.with_suffix('.merge')
        (merge / GUIDE).write_text(guide.replace('description: ', 'description: DIY Published '))
        self.git(merge, 'add', str(GUIDE))
        with lock_installation(self.repo, self.ids['project']):
            self.assertIn('installation is busy', self.installer('resume')['instruction'])
            self.git(self.repo, 'commit', '--allow-empty', '-m', 'Publish approved experiment')
            self.git(self.repo, 'push', 'origin', 'main')
            head = self.git(self.repo, 'rev-parse', 'HEAD')
        self.assertEqual(self.installer('resume')['status'], 'retired')
        pair = json.loads(self.binding.read_text())
        self.assertEqual(pair, json.loads(active_pair(self.source, self.ids['project']).read_text()))
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), head)
        issues = self.db()['issues']
        self.assertEqual(len(issues), 4)
        attachment, = issues[pair['install']]['attachments']
        for role in ('install', 'main'):
            old, new = issues[previous[role]], issues[pair[role]]
            self.assertEqual(old['duplicate_of']['id'], new['id'])
            self.assertNotEqual(config_ref(old)['attachment_id'], attachment['id'])
            self.assertEqual(config_ref(new), dict(config_ref(old), issue_id=pair['install'], attachment_id=attachment['id']))
            self.assertEqual(new['assignee_id'], old['assignee_id'])
            for field, expected in draft[role].items():
                self.assertEqual(new[field], expected)
                self.assertEqual(old[field], before['issues'][old['id']][field])
        self.assertEqual([step['command'].split()[4] for step in self.installer()['next_step']], ['uninstall'])
        self.ids['installer'] = pair['install']
        self.menu(self.installer())
        self.assertEqual(config_ref(issues[pair['install']], KEY)['workdir'], str(self.repo))
        self.assertEqual(self.read_answers()['milestone'], STAGE)
        self.assertEqual(self.read_answers()['directions'], config['directions'])
        self.assertIn('upstream release check', (self.skills / DEV / 'controller.py').read_text())
        self.assertIn('DIY Published ', (self.installer_package / 'SKILL.md').read_text())
        self.assertEqual((self.repo / 'preview').read_text(), 'preview-db' + pair['main'])
        self.assertEqual((self.repo / 'message.txt').read_text(), 'Uncommitted project edit')
        self.assertTrue(json.loads((self.skills / DEV / 'config.json').read_text())['local'])
