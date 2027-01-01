import json
from unittest.mock import patch

from test_workflow import MULTICA, WorkflowFixture, config_ref
from install import DUTIES, defaults


class InstallationTests(WorkflowFixture):
    def test_standalone_bundles_and_packaged_installer(self):
        from packages import build, skill_name
        from project_python import check_python, detect_stack
        env = dict(self.env, MULTICA_SOP_SKILL_ROOTS=str(self.base))
        for role in ('installation', 'delegation', 'feature', 'split-feature'):
            package = build(role, self.base / (role + '-package'))
            help_text = self.call(MULTICA, 'sop', 'run', skill_name(role), '--help', env=env).stdout
            self.assertEqual(help_text.strip(), (package / 'SKILL.md').read_text().split('---', 2)[2].strip())
            (package / 'config.json').write_text('{"DEBUG": false}\n')
            build(role, package)
            self.assertFalse(json.loads((package / 'config.json').read_text())['DEBUG'])
        self.installer_package = self.base / 'installation-package'
        self.install()
        agents = {a.get('name'): a for a in self.db()['agents'].values()}
        self.assertEqual(agents['Developer']['instructions'], 'Use CodeGraph to understand the repository.')
        self.assertEqual(agents['Reviewer']['instructions'], 'Use Playwright and visualization tools for thorough live '
                         'end-to-end testing. Provide visual artifacts and keep test code in the repository clean.')
        self.assertEqual(set(agents['Developer']['mcp_config']['mcpServers']), {'codegraph', 'context7'})
        self.assertEqual(set(agents['Reviewer']['mcp_config']['mcpServers']), {'playwright'})
        self.assertNotIn('mcp_config', agents['Delegator'])
        (self.repo / 'package.json').write_text('{}')
        (self.repo / 'pyproject.toml').write_text('[project]\nname="fixture"\nversion="1"\n')
        self.assertEqual(detect_stack(self.repo), 'node')
        self.call('uv', 'sync', '--offline')
        self.assertEqual(detect_stack(self.repo), 'python')
        result = self.call('python', '-c', 'import sys; print(sys.executable)', env=check_python(self.repo))
        self.assertEqual(result.stdout.strip(), str(self.repo / '.venv/bin/python'))

    def test_install_role_overrides_without_supported_launcher(self):
        from packages import build
        self.installer_package = build('installation', self.base / 'installation-package')
        with (self.installer_package / 'role_tools.py').open('a') as tools:
            tools.write('\ndef runtime_path(): raise AssertionError("unsupported launcher")\n')
        config = self.read_answers()
        with patch('install.cli', return_value=self.db()['agents'][self.ids['main']]):
            template = defaults({'assignee_id': self.ids['main']})
        for role in ('developer', 'reviewer'):
            config[role] = template[role]
        self.write_answers(config)
        self.installer()
        self.call('git', 'config', '--local', 'featssship.codegraph', 'prior installer')
        overrides = {'developer': {'instructions': 'Custom', 'mcp_config': {'mcpServers': {'custom': {'command': 'custom'}}}},
                     'reviewer': {'instructions': '', 'mcp_config': {}}}
        self.installer('publish', '--patch', json.dumps(overrides))
        self.assertEqual(self.installer('confirm')['status'], 'finished')
        agents = {a.get('name'): a for a in self.db()['agents'].values()}
        self.assertEqual(self.call('git', 'config', '--local', '--get', 'featsship.codegraph', ok=False).returncode, 1)
        for role, settings in overrides.items():
            agent = agents[config[role]['name']]
            self.assertEqual({key: agent[key] for key in settings}, settings)

    def test_agent_cannot_confirm_the_installers_own_draft(self):
        skill = 'multica-featssship-installation'
        self.installer()
        self.installer('publish', '--patch', '{}')
        issue = self.ids['installer']
        env = self.installer_env()
        self.assert_denied(skill, env, 'confirm', self.ids['main'])
        command, actor = self.batch_callback(skill, env, 'request_edit', change_request='Include mobile')
        self.call(*command, env=actor)
        saved = self.assert_wakeup_after_save(self.db()['issues'][issue], skill, self.env['MULTICA_COMMENT_ID'], 'edit')
        self.assertEqual(saved['change_request'], 'Include mobile')

    def test_confirm_reuses_reviewer_without_playwright(self):
        db = self.db()
        worker = db['agents'][self.ids['main']]
        db['agents']['reviewer'] = dict(worker, id='reviewer', instructions='Keep', description='', mcp_config={})
        worker['mcp_config_redacted'] = True
        self.db_path.write_text(json.dumps(db))
        config = self.read_answers()
        config['delegator']['id'] = config['developer']['id'] = self.ids['main']
        config['reviewer']['id'] = 'reviewer'
        self.write_answers(config)
        self.installer()
        self.assertEqual(self.installer('publish', '--patch', '{}')['status'], 'outer_decide')
        self.assertEqual(len(self.db()['issues']), 1)
        self.assertEqual(self.installer('confirm')['status'], 'finished')
        result = self.db()
        db['agents']['reviewer']['description'] = DUTIES['reviewer']
        self.assertEqual(result['agents'], db['agents'])
        install, main = result['issues'].values()
        self.assertEqual((install['status'], main['status']), ('in_review', 'backlog'))
        self.assertEqual(main['parent_issue_id'], install['id'])
        self.assertEqual(config_ref(install, 'sop.multica-featssship-installation')['main_issue_id'], main['id'])
        self.assertEqual(main['assignee_id'], self.ids['main'])
        self.assertEqual(config_ref(main)['installed_reviewer_id'], 'reviewer')

    def test_install_rejects_self_review(self):
        config = self.read_answers()
        config['developer']['id'] = config['reviewer']['id'] = self.ids['main']
        self.write_answers(config)
        self.installer()
        self.installer('publish', '--patch', '{}')
        result = self.installer('confirm', ok=False)
        self.assertIn('distinct MAIN', result['error']['message'])
        self.assertEqual(len(self.db()['agents']), 1)

    def test_install_preserves_project_context(self):
        db = self.db()
        db['projects'][self.ids['project']]['description'] += '\nKeep this footer.'
        self.db_path.write_text(json.dumps(db))
        self.install()
        self.assertIn('Keep this footer.', self.db()['projects'][self.ids['project']]['description'])
