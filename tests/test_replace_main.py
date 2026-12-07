import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


class ReplaceMainTests(unittest.TestCase):
    def test_retirement_requires_a_fresh_confirmed_root_and_preserves_other_state(self):
        path = Path(__file__).resolve().parents[1] / 'installation/controller.py'
        function = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'replace_main')
        old = {'workspace_id': 'workspace', 'project_id': 'project', 'metadata': {'featssship.config': '{}'}}
        platform = Mock(return_value=old)
        scope = {'cli': platform, 'CONFIG_KEY': 'featssship.config', 'config_ref': lambda issue: {'issue_id': 'installer'}}
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), 'exec'), scope)
        state = {'main_issue_id': 'old-main', 'status': 'finished', 'retained': 'keep'}
        context = {'state': state, 'issue': {'workspace_id': 'workspace', 'project_id': 'project'}}
        scope['replace_main'](SimpleNamespace(change_request='Add CLI and install a fresh MAIN.'), context)
        self.assertEqual(state['retired_main_issue_id'], 'old-main')
        self.assertEqual(state['retained'], 'keep')
        self.assertNotIn('main_issue_id', state)
        self.assertEqual([call.args[:2] for call in platform.call_args_list],
                         [('issue', 'get'), ('issue', 'status'), ('issue', 'metadata')])
        self.assertIn("('replace', 'edit')", path.read_text())
        self.assertIn("('outer_decide', 'confirm')", path.read_text())


if __name__ == '__main__':
    unittest.main()
