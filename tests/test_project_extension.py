from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'installation'))
import install
from packages import build


class ProjectExtensionTests(unittest.TestCase):
    def test_rebuild_preserves_local_extension_and_deploy_applies_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundle = root / 'installer'
            bundle.mkdir()
            extension = bundle / 'project.py'
            extension.write_text("def install(repo, config): (repo / 'preview-hook').write_text(config['test_resource'])\ndef main_description(description, config): return description + '\\nScope table\'\n")
            with patch('packages.subprocess.run'):
                build('installation', bundle)
            self.assertTrue(extension.exists())
            project = {'workspace_id': 'workspace', 'description': ''}
            issue = {'workspace_id': 'workspace', 'project_id': 'project01', 'metadata': {}}
            main = {**issue, 'id': 'main', 'title': 'main', 'description': 'Keep text', 'assignee_type': 'agent'}
            with patch.object(install, '__file__', str(bundle / 'install.py')), \
                 patch.object(install, 'repo_root', return_value=root), \
                 patch.object(install, 'check_repo'), patch.object(install, 'exclude_local'), \
                 patch.object(install, 'link_config'), patch.object(install, 'build'), \
                 patch.object(install, 'cli', return_value=project) as platform:
                command = install.deploy({'test_resource': 'installed', 'delegation_sop': 'multica-featssship-delegate'}, issue, main)
                self.assertTrue(any(c.args[:2] == ('issue', 'update') for c in platform.call_args_list))
                content = next(c.kwargs['input'] for c in platform.call_args_list if c.args[:2] == ('issue', 'update'))
                self.assertEqual(content, 'Keep text\nScope table')
                platform.reset_mock()
                install.deploy({'test_resource': 'installed', 'preserve_main_content': True}, issue, main)
                self.assertFalse(any(c.args[:2] in (('issue', 'update'), ('project', 'update'))
                                     for c in platform.call_args_list))
            self.assertEqual(command, 'multica sop run multica-featssship-delegate')
            self.assertEqual((root / 'preview-hook').read_text(), 'installed')
