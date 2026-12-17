"""Installed CLI, isolated issue handoff and local target and featssship repositories."""
import json
from pathlib import Path
import shutil
import sys
import unittest

import test_workflow
from test_workflow import MULTICA, ROOT, config_ref
from featssship import active_pair, lock_installation

INSTALL = 'multica-featssship-installation'
DEV = 'multica-featssship-develop-review'
KEY = 'sop.' + INSTALL
STAGE = 'Release 2 / 客户验收 + QA'
GUIDE = Path('installation/SKILL.md')


class NextStageTests(unittest.TestCase):
    def git(self, repo, *args):
        return self.site.call('git', *args, cwd=repo).stdout.strip()

    def setUp(self):
        site = self.site = test_workflow.WorkflowFixture()
        self.addCleanup(site.doCleanups)
        site.setUp()
        self.binding = active_pair(site.repo, site.ids['project'])
        self.source, self.upstream = site.base / 'source', site.base / 'published'
        self.skills = site.repo / '.agents/skills'
        site.installer_package = self.skills / INSTALL
        self.git(site.base, 'init', '-b', 'main', str(self.upstream))
        for folder in ('installation', 'delegation', '.githooks'):
            shutil.copytree(ROOT / folder, self.upstream / folder, ignore=shutil.ignore_patterns('__pycache__'))
        self.git(self.upstream, 'add', '.')
        self.git(self.upstream, 'commit', '-m', 'Published installer')
        self.git(site.base, 'clone', str(self.upstream), str(self.source))
        self.build(site.installer_package)
        with (self.upstream / 'delegation/normal/dev-rev/controller.py').open('a') as script:
            script.write("\nworkflow.states['develop'].description += ' Use the upstream release check.'\n")
        self.git(self.upstream, 'commit', '-am', 'New release')

    def build(self, destination, **kwargs):
        return self.site.call(sys.executable, '-c', "from packages import build; import sys; build('installation', sys.argv[1])",
                              str(destination), cwd=self.source / 'installation', **kwargs)

    def propose(self, revise=False):
        run = self.site.installer
        self.assertEqual(run('next_stage', '--stage', STAGE)['status'], 'stage_edit')
        draft = {'install': {'title': 'Install ' + STAGE, 'description': 'Carry resources into ' + STAGE},
                 'main': {'title': 'MAIN ' + STAGE, 'description': 'Delegate E2E for ' + STAGE},
                 'settings': {'milestone': STAGE}}
        self.assertEqual(run('publish', '--patch', json.dumps(draft))['status'], 'outer_decide')
        if revise:
            self.assertEqual(run('request_edit', '--change-request', 'Include mobile')['status'], 'stage_edit')
            draft['main']['description'] += ' including mobile'
            run('publish', '--patch', json.dumps({'main': draft['main']}))
        return draft

    def test_distinct_checkouts_required_before_build_or_fetch(self):
        site = self.site
        site.install()
        alias = site.base / 'alias'
        alias.symlink_to(site.repo)
        (site.installer_package / 'source.json').write_text(json.dumps({'path': str(alias)}))
        previous = self.binding.read_bytes()
        fetched = site.repo / '.git/FETCH_HEAD'
        fetched.write_text('untouched')
        for action in [('upgrade',), ('next_stage', '--stage', STAGE)]:
            self.assertIn('separate', site.installer(*action, ok=False)['error']['message'])
        self.assertEqual(fetched.read_text(), 'untouched')
        self.assertEqual(self.binding.read_bytes(), previous)
        destination = self.source / '.agents/skills' / INSTALL
        self.assertIn('separate', self.build(destination, ok=False).stderr)
        self.assertFalse(destination.exists())

    def bootstrap_with_pending_batch(self):
        site = self.site
        (site.installer_package / 'source.json').rename(site.base / 'source.json')
        with (site.installer_package / 'delegation/common/batch.py').open('a') as batch:
            batch.write('\ndef check_main(context, main): pass\n')
        site.install()
        with lock_installation(site.repo, site.ids['project'], switching=True):
            main, _, name, env, draft = site.start_batch([{'name': 'pending', 'request': 'Preview'}])
        self.build(site.installer_package)
        options = site.installer()['next_step']
        self.assertEqual([step['command'].split()[-1] for step in options], ['bootstrap'])
        refused = site.installer('next_stage', '--stage', STAGE, ok=False)
        self.assertEqual(refused['error']['code'], 'invalid_transition')
        db = site.db()
        db['active_runs'] = {main['id']: [{'status': 'running'}]}
        site.db_path.write_text(json.dumps(db))
        self.assertIn('MAIN', site.installer('bootstrap', ok=False)['error']['message'])
        self.assertFalse(self.binding.exists())
        site.db_path.write_text(json.dumps(dict(site.db(), active_runs={})))
        self.assertEqual(site.installer('bootstrap')['status'], 'finished')
        self.assertEqual(json.loads(self.binding.read_text())['main'], main['id'])
        self.assertEqual(len(site.db()['issues']), 2)
        return main, name, env, draft

    def test_standalone_upgrade(self):
        site = self.site
        site.env['MULTICA_TASK_WORKSPACES_ROOT'] = str(site.base)
        self.assertIn('shared MAIN', site.installer(ok=False)['error']['message'])
        site.env['MULTICA_TASK_WORKSPACES_ROOT'] = str(site.base / 'tasks')
        site.install()
        previous = self.binding.read_bytes()
        self.assertEqual(site.installer('upgrade')['status'], 'finished')
        self.assertEqual(self.binding.read_bytes(), previous)
        self.assertIn('upstream release check', (self.skills / DEV / 'controller.py').read_text())
        self.assertEqual(len(site.db()['issues']), 2)

    def test_bootstrap_blocks_dispatch_through_renewal_and_rollback(self):
        site = self.site
        hook = site.installer_package / 'project.py'
        hook.write_text("def install(repo, config):\n    (repo / 'pool').write_text(config['main_issue_id'])\n")
        main, name, env, draft = self.bootstrap_with_pending_batch()
        command = [MULTICA, 'sop', 'run', name]
        with lock_installation(site.repo, site.ids['project'], switching=True):
            blocked = site.call(*command, env=env, ok=False)
            self.assertIn('Stage activation in progress', blocked.stdout)
        site.call(*command, 'refresh', '--config-file', draft, env=env)
        callback = {key: env[key] for key in ('MULTICA_ISSUE_ID', 'MULTICA_AGENT_ID', 'MULTICA_COMMENT_ID')}
        with hook.open('a') as script:
            script.write("    import os, subprocess\n"
                         f"    result = subprocess.run({command + ['confirm']!r}, env=dict(os.environ, **{callback!r}),\n"
                         "                            capture_output=True, text=True, timeout=10)\n"
                         "    with (repo / 'attempts').open('a') as log: log.write(result.stdout)\n"
                         "    if config.get('milestone') and not (repo / 'online').exists(): raise RuntimeError('Pool offline')\n")
        self.propose()
        before = self.git(self.source, 'rev-parse', 'HEAD')
        self.assertIn('Pool offline', site.installer('confirm')['instruction'])
        self.assertEqual(self.git(self.source, 'rev-parse', 'HEAD'), before)
        self.assertEqual((site.repo / 'pool').read_text(), main['id'])
        self.assertEqual(json.loads(site.call(*command, env=env).stdout)['status'], 'outer_decide')
        candidates = site.db()['issues']
        self.assertEqual(len(candidates), 4)
        self.assertFalse(any(row.get('duplicate_of') for row in candidates.values()))
        (site.repo / 'online').touch()
        self.assertEqual(site.installer('resume')['status'], 'retired')
        self.assertEqual(candidates.keys(), site.db()['issues'].keys())
        self.assertEqual((site.repo / 'attempts').read_text().count('Stage activation in progress'), 3)

    def test_stock(self):
        self.renew()

    def test_diy_update(self):
        self.renew(diy=True)

    def test_diy_conflict_and_resume(self):
        self.renew(diy=True, conflict=True)

    def renew(self, diy=False, conflict=False):
        site = self.site
        config = site.read_answers()
        guide = (self.source / GUIDE).read_text()
        if diy:
            config.update(delegation_sop='custom-dispatch', resource='preview-db')
            config['directions'][0].update(test_command='make e2e', questions=['Does preview pass E2E?'])
            site.write_answers(config)
            (site.installer_package / 'project.py').write_text(
                "def install(repo, config): (repo / 'preview').write_text(config['resource'] + config['main_issue_id'])\n")
            (self.source / GUIDE).write_text(guide.replace('description: ', 'description: DIY '))
            self.git(self.source, 'commit', '-am', 'Local installer rules')
            (site.repo / 'message.txt').write_text('Uncommitted project edit')
        site.install()
        before = site.db()
        previous = json.loads(self.binding.read_text())
        head = self.git(site.repo, 'rev-parse', 'HEAD')
        if diy:
            (self.skills / DEV / 'config.json').write_text('{"DEBUG": false, "local": true}')
        if conflict:
            (self.upstream / GUIDE).write_text(guide.replace('description: ', 'description: Published '))
            self.git(self.upstream, 'commit', '-am', 'Update guidance')
        draft = self.propose(revise=not diy)
        self.assertEqual(site.read_answers(), config)
        self.assertEqual(len(site.db()['issues']), 2)
        result = site.installer('confirm')
        if conflict:
            self.assertEqual(result['status'], 'repair')
            self.assertIn(str(GUIDE), next(iter(site.db()['wakeups'].values()))['instruction'])
            self.assertEqual(json.loads(self.binding.read_text()), previous)
            self.assertEqual(len(site.db()['issues']), 2)
            self.assertIn('description: DIY ', (self.source / GUIDE).read_text())
            self.assertNotIn('upstream release check', (self.skills / DEV / 'controller.py').read_text())
            merge = self.binding.with_suffix('.merge')
            (merge / GUIDE).write_text(guide.replace('description: ', 'description: DIY Published '))
            self.git(merge, 'add', str(GUIDE))
            with lock_installation(site.repo, site.ids['project']):
                self.assertIn('installation is busy', site.installer('resume')['instruction'])
                self.git(site.repo, 'commit', '--allow-empty', '-m', 'Publish approved experiment')
                self.git(site.repo, 'push', 'origin', 'main')
                head = self.git(site.repo, 'rev-parse', 'HEAD')
            result = site.installer('resume')
        self.assertEqual(result['status'], 'retired', result)
        pair = json.loads(self.binding.read_text())
        self.assertEqual(pair, json.loads(active_pair(self.source, site.ids['project']).read_text()))
        self.assertEqual(self.git(site.repo, 'rev-parse', 'HEAD'), head)
        issues = site.db()['issues']
        self.assertEqual(len(issues), 4)
        for role in ('install', 'main'):
            old, new = issues[previous[role]], issues[pair[role]]
            self.assertEqual(old['duplicate_of']['id'], new['id'])
            self.assertEqual(config_ref(new), dict(config_ref(old), issue_id=pair['install']))
            self.assertEqual(new['assignee_id'], old['assignee_id'])
            for field, expected in draft[role].items():
                self.assertEqual(new[field], expected)
                self.assertEqual(old[field], before['issues'][old['id']][field])
        self.assertEqual(site.installer()['next_step'], [])
        site.ids['installer'] = pair['install']
        self.assertEqual(site.installer()['status'], 'finished')
        self.assertEqual(config_ref(issues[pair['install']], KEY)['workdir'], str(site.repo))
        self.assertEqual(site.read_answers()['milestone'], STAGE)
        self.assertEqual(site.read_answers()['directions'], config['directions'])
        self.assertIn('upstream release check', (self.skills / DEV / 'controller.py').read_text())
        if diy:
            self.assertIn('DIY Published ' if conflict else 'DIY ', (site.installer_package / 'SKILL.md').read_text())
            self.assertEqual((site.repo / 'preview').read_text(), 'preview-db' + pair['main'])
            self.assertEqual((site.repo / 'message.txt').read_text(), 'Uncommitted project edit')
            self.assertTrue(json.loads((self.skills / DEV / 'config.json').read_text())['local'])
