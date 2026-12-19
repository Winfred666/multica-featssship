import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
from test_workflow import WorkflowFixture
from install import DUTIES, ROLE_DEFAULTS, agent, role_tools
from featssship import config_ref


class RoleToolsTests(unittest.TestCase):
    def test_remote_defaults_do_not_install_on_wrong_host(self):
        issue = {'assignee_id': 'installer'}
        with patch('install.cli', return_value={'runtime_id': 'local'}), patch('install.provision') as provision:
            with self.assertRaisesRegex(ValueError, 'remote runtime other'):
                role_tools('developer', {'runtime_id': 'other'}, issue)
            self.assertEqual(role_tools('developer', {'runtime_id': 'other', 'mcp_config': {}}, issue), {})
            provision.assert_not_called()

    def test_assigned_codegraph_and_saved_context7_need_only_instructions(self):
        context7 = ROLE_DEFAULTS['developer']['mcp_config']['mcpServers']['context7']
        worker = dict(id='dev', runtime_id='remote', instructions='', description='Keep',
                      mcp_config={'mcpServers': {'context7': context7}})
        with patch('install.cli', side_effect=[[{'name': 'codegraph'}], {}]) as cli, patch('install.provision') as provision:
            agent('developer', {'instructions': 'Read the guide'}, {}, worker)
            provision.assert_not_called()
            cli.assert_called_with('agent', 'update', 'dev', '--instructions', 'Read the guide', input=None)

    def test_partial_setup_merges_only_missing_tools_and_empty_fields(self):
        saved = {'other': True, 'mcpServers': {'codegraph': {'command': 'mine'}, 'custom': {}}}
        worker = dict(id='dev', runtime_id='local', instructions='Keep', description='', mcp_config=saved,
                      model='existing', thinking_level='')
        resolved = {'context7': {'command': 'local-context7'}}
        with patch('install.cli', side_effect=[[], {'runtime_id': 'local'}, {}]) as cli, \
                patch('install.provision', return_value=resolved) as provision:
            agent('developer', {'model': 'new', 'thinking_level': 'high'}, {'assignee_id': 'installer'}, worker)
            self.assertEqual(list(provision.call_args.args[1]), ['context7'])
            self.assertEqual(cli.call_args.args, ('agent', 'update', 'dev', '--description', DUTIES['developer'],
                                                  '--thinking-level', 'high', '--mcp-config-stdin'))
            self.assertEqual(json.loads(cli.call_args.kwargs['input']),
                             {'other': True, 'mcpServers': saved['mcpServers'] | resolved})


class ReusedInstallationTests(WorkflowFixture):
    def test_all_roles_configured_without_local_tool_runtime(self):
        db, config = self.db(), self.read_answers()
        for role in ('delegator', 'developer', 'reviewer'):
            config[role]['id'] = role
            db['agents'][role] = dict(db['agents'][self.ids['main']], id=role, runtime_id='remote',
                                      instructions='Keep', description='Keep',
                                      mcp_config=ROLE_DEFAULTS.get(role, {}).get('mcp_config'))
        self.db_path.write_text(json.dumps(db))
        self.write_answers(config)
        self.install()
        result = self.db()
        state = config_ref(result['issues'][self.ids['installer']], 'sop.multica-featssship-installation')
        self.assertIsNone(state['runtime_path'])
        self.assertFalse([c for c in result['calls'] if c[0] == 'agent' and c[1] in ('create', 'update')])


if __name__ == '__main__':
    unittest.main()
