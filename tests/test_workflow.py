from datetime import UTC, datetime
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlsplit
import uuid

ROOT = Path(__file__).resolve().parents[1]
MULTICA = shutil.which('multica')
sys.path.insert(0, str(ROOT / 'installation'))
from install import defaults
from unittest.mock import patch
from featssship import CONFIG_KEY, config_ref, delegation_config, feature_branch, request_config


class BranchNamingTests(unittest.TestCase):
    def test_subject_survives_refresh_without_profiles(self):
        installed = {'directions': [{'name': 'ui', 'questions': ['Works?']}]}
        batch = {'issues': [{'name': 'sort', 'title': 'Restore order: latest first'},
                            {'name': 'badge', 'title': 'dev-rev-fix(old): Update badge'},
                            {'name': 'show-history'}]}
        draft = delegation_config(installed, batch, {}, 'main', 'thread')
        expected = ['feat(ui): Restore order: latest first', 'fix(ui): Update badge', 'feat(ui): show history']
        for key in ('issues', 'resolved'):
            self.assertEqual([item['title'] for item in draft[key]], expected)
        self.assertEqual(draft['resolved'][0]['questions'], ['Works?'])
        self.assertEqual(delegation_config(installed, draft, {}, 'main', 'thread'), draft)

    def test_direction_types_and_review_questions(self):
        installed = {'review_question_profiles': {'minimal': 'small?', 'simplify': 'less?'},
                     'directions': [{'name': 'ui', 'prerequisites': ['api'], 'questions': ['works?']},
                                    {'name': 'base', 'type': 'exp', 'questions': ['stored?']}]}
        title = 'Develop: rev-refactor(old): reduce'
        batch = {'issues': [dict(title=title, direction='ui', questions=['usable?']),
                            dict(title=title, direction='base', module='曲线 (A/B)', action='clip:  high peaks', review_question_profile='minimal')]}
        dev, exp = delegation_config(installed, batch, {}, 'main', 'thread')['resolved']
        self.assertEqual((dev['type'], dev['title']), ('dev', 'refactor(ui): reduce'))
        self.assertEqual(dev['questions'], ['less?', 'usable?'])
        self.assertEqual(dev['prerequisites'], ['api'])
        self.assertEqual((exp['type'], exp['title']), ('exp', 'exp(曲线 (A/B)): clip:  high peaks'))
        self.assertNotIn('review_question_profile', exp)
        installed['directions'][1]['type'] = 'other'
        with self.assertRaisesRegex(ValueError, 'dev or exp'):
            request_config(batch, installed, index=1)

    def test_direction_developer_precedence(self):
        installed = {'installed_developer_id': 'global', 'directions': [
            {'name': 'frontend', 'developer_id': 'direction'}, {'name': 'backend'}]}
        for item, developer in (
            ({'direction': 'frontend'}, 'direction'),
            ({'direction': 'backend'}, 'global'),
            ({'direction': 'frontend', 'developer_id': 'explicit'}, 'explicit'),
        ):
            with self.subTest(item=item):
                self.assertEqual(request_config({'issues': [item]}, installed, index=0)['developer_id'], developer)

    def test_fresh_review_presets_and_manual_default(self):
        with patch('install.cli', return_value={}):
            installed = defaults({'assignee_id': 'installer'})
        self.assertTrue(installed.pop('manual'))
        direction = installed['directions'][0]
        self.assertEqual(direction['type'], 'dev')
        profiles = installed['review_question_profiles']
        self.assertNotEqual(profiles['minimal'], profiles['simplify'])
        direction['questions'] = ['Works?', 'Accessible?']
        item = {}
        for kind in ('feat', 'fix', 'chore', 'simplify', 'refactor'):
            item['title'] = kind + '(ui): change'
            binding = request_config({'issues': [item]}, installed, index=0)
            profile = 'simplify' if kind in ('refactor', 'simplify') else 'minimal'
            self.assertEqual(binding['questions'], [profiles[profile], 'Works?', 'Accessible?'])
            self.assertTrue(binding['manual'])
        installed['manual'] = False
        item['review_question_profile'] = 'minimal'
        direction['questions'].insert(0, profiles['minimal'])
        binding = request_config({'issues': [item]}, installed, index=0)
        self.assertEqual(binding['questions'], [profiles['minimal'], 'Works?', 'Accessible?'])
        self.assertFalse(binding['manual'])
        for manual in (True, False):
            installed['manual'] = not manual
            item['manual'] = manual
            self.assertIs(request_config({'issues': [item]}, installed, index=0)['manual'], manual)

    def test_configured_short_branch_names(self):
        for prefix in ('feat/frontend', 'fix/cli'):
            self.assertEqual(feature_branch({'name': 'work', 'branch_prefix': prefix}, 'tree-horizontal-more'),
                             prefix + '/tree-horizontal-more')
        with self.assertRaisesRegex(ValueError, 'short kebab-case'):
            feature_branch({'name': 'work'}, '../another-branch')


class WorkflowFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='featssship-fixture-')
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.repo = self.base / 'target'
        self.remote = self.base / 'origin.git'
        self.env = {key: value for key, value in os.environ.items() if not key.startswith('MULTICA_')}
        self.env.update(HOME=str(self.base), GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@users.noreply.github.com',
                        GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@users.noreply.github.com')
        self.env.pop('SYMBOLIC_SOP_ERROR_REPO', None)
        self.call('git', 'init', '--bare', '--initial-branch=main', str(self.remote), cwd=self.base)
        self.call('git', 'clone', str(self.remote), str(self.repo), cwd=self.base)
        (self.repo / 'message.txt').write_text('baseline\n')
        self.commit('baseline')
        self.call('git', 'push', 'origin', 'main')
        self.ids = {name: str(uuid.uuid4()) for name in ('workspace', 'project', 'main', 'runtime', 'installer')}
        self.db_path = self.base / 'native.json'
        db = {'workspace_id': self.ids['workspace'], 'calls': [], 'agents': {
            self.ids['main']: {'id': self.ids['main'], 'runtime_id': self.ids['runtime'], 'workspace_id': self.ids['workspace'],
                               'model': 'fixture', 'thinking_level': 'high'}},
            'projects': {self.ids['project']: {'id': self.ids['project'],
            'workspace_id': self.ids['workspace'], 'description': 'Existing project context.'}},
            'issues': {}, 'comments': []}
        db['issues'][self.ids['installer']] = {'id': self.ids['installer'], 'workspace_id': self.ids['workspace'],
            'project_id': self.ids['project'], 'title': 'Install shipping', 'description': '',
            'assignee_id': self.ids['main'], 'assignee_type': 'agent', 'status': 'in_progress', 'labels': [], 'metadata': {}}
        trigger = str(uuid.uuid4())
        db['comments'].append({'id': trigger, 'issue_id': self.ids['installer'], 'parent_id': None,
                               'content': 'Fixture installation request', 'author_type': 'member', 'revision': 1})
        self.env['MULTICA_COMMENT_ID'] = trigger
        self.db_path.write_text(json.dumps(db))
        fixture = self
        class NativeTransport(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                url = urlsplit(self.path)
                if url.path == '/api/config' or url.path.startswith('/api/workspaces/'):
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(b'{"daemon_app_url":"https://app.fixture.invalid"}' if url.path == '/api/config'
                                     else b'{"slug":"fixture"}')
                    return
                if not (url.path.startswith('/api/issues/') and url.path.endswith('/comments')):
                    self.send_error(404)
                    return
                rows = [row for row in fixture.db()['comments'] if row['issue_id'] == url.path.split('/')[3]]
                thread = parse_qs(url.query).get('thread', [None])[0]
                if thread:
                    index = {row['id']: row for row in rows}
                    def root(row):
                        while row.get('parent_id'):
                            row = index[row['parent_id']]
                        return row['id']
                    rows = [row for row in rows if root(row) == root(index[thread])]
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(rows).encode())
            def do_PUT(self):
                issue = self.path.removeprefix('/api/issues/')
                update = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                db = fixture.db()
                row = db['issues'][issue]
                if update.get('expected_revision') != row['revision']:
                    return self.send_error(409)
                row.update(status=update['status'], revision=row['revision'] + 1)
                actor = db['issues'][row['parent_issue_id']]['assignee_id']
                db.setdefault('timeline', {})[issue] = [dict(actor_id=actor, details=dict(to=row['status']))]
                fixture.db_path.write_text(json.dumps(db))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(row).encode())

            def do_POST(self):
                if not (self.path.startswith('/api/issues/') and self.path.endswith('/comments')):
                    self.send_error(404)
                    return
                data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                db = fixture.db()
                row = {'id': str(uuid.uuid4()), 'issue_id': self.path.split('/')[3], 'revision': 1, **data}
                db['comments'].append(row)
                fixture.db_path.write_text(json.dumps(db))
                self.send_response(201)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(row).encode())
        server = HTTPServer(('127.0.0.1', 0), NativeTransport)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.env['MULTICA_SERVER_URL'] = 'http://127.0.0.1:' + str(server.server_port)
        self.env['MULTICA_TOKEN'] = self.ids['main']
        binaries = self.base / 'bin'
        binaries.mkdir()
        for name in ('node', 'npm', 'npx', 'google-chrome'):
            (binaries / name).symlink_to(shutil.which('true'))
        if dot := shutil.which('dot'):
            renderer = binaries / 'dot'
            renderer.write_text(f'#!/bin/sh\nHOME="{Path.home()}" exec "{dot}" "$@"\n')
            renderer.chmod(0o755)
        indexer = binaries / 'codegraph'
        indexer.write_text('#!/bin/sh\n[ "$1" = init ] || exit 0\nmkdir -p "$3/.codegraph" && touch "$3/.codegraph/codegraph.db"\n')
        indexer.chmod(0o755)
        script = binaries / 'multica'
        script.write_text('#!' + sys.executable + '\nimport os, runpy, sys\nif sys.argv[1:2] == [\"sop\"]: os.execv(' + repr(MULTICA) + ', [' + repr(MULTICA) + ', *sys.argv[1:]])\nrunpy.run_path(' + repr(str(ROOT / 'tests/fake_multica.py')) + ", run_name='__main__')\n")
        script.chmod(0o755)
        python = binaries / 'python3'
        python.write_text(f'#!/bin/sh\nexport MULTICA_CLI_PATH="{script}"\nexec "{sys.executable}" "$@"\n')
        python.chmod(0o755)
        self.env.update(PATH=str(binaries) + os.pathsep + os.environ['PATH'], FEATSSSHIP_FAKE_DB=str(self.db_path))
        config = {'repository': str(self.remote), 'delegator': {'name': 'Delegator', 'runtime_id': self.ids['runtime'], 'model': 'fixture', 'thinking_level': 'high'}, 'developer': {'name': 'Developer', 'runtime_id': self.ids['runtime'], 'model': 'fixture'},
                  'reviewer': {'name': 'Reviewer', 'runtime_id': self.ids['runtime'], 'model': 'fixture'},
                  'directions': [{'name': 'message', 'branch_prefix': 'feat/messages', 'scope': 'message.txt', 'questions': ['Does message.txt say shipped?'],
                                  'test_command': 'test -f message.txt'}]}
        self.write_answers(config)

    def call(self, *words, cwd=None, env=None, ok=True):
        process = subprocess.run(words, cwd=cwd or self.repo, env=env or self.env, text=True, capture_output=True, input='')
        if ok:
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        return process

    def commit(self, message):
        self.call('git', 'add', 'message.txt')
        self.call('git', 'commit', '-m', message)

    def python_project(self):
        (self.repo / 'pyproject.toml').write_text(
            '[project]\nname="fixture"\nversion="1.0"\n'
            'dependencies=["tree-sitter==0.25.2", "tree-sitter-language-pack==0.13.0"]\n')
        subprocess.run(['uv', 'sync', '--offline', '--python', sys.executable],
                       cwd=self.repo, capture_output=True, check=True)
        self.call('git', 'add', 'pyproject.toml', 'uv.lock')
        self.call('git', 'commit', '-m', 'Lock Python requirements')
        self.call('git', 'push', 'origin', 'main')
        return self.repo / '.venv/bin/python'

    def experiment_paths(self, checker=None, name='check score.py', solution='solution/variant/'):
        if not (self.repo / 'uv.lock').exists():
            self.python_project()
        entry = 'benchmark/scripts/rev/' + name
        if checker is None:
            checker = """#!/usr/bin/env python3
import os, sys
from pathlib import Path
if os.getenv('BENCH_DEBUG') == '1':
    assert Path(sys.argv[1]).is_absolute() and (Path(sys.argv[1]) / 'score').read_text().isdecimal()
else:
    assert 'BENCH_DEBUG' not in os.environ
    os.execlp('judge', 'judge', 'submit', sys.argv[1])
"""
        (self.repo / entry).write_text(checker)
        (self.repo / entry).chmod(0o755)
        (self.repo / solution).mkdir(parents=True)
        (self.repo / solution / 'score').write_text('0')
        pair = dict(benchmark=entry, solution=solution)
        manifest = self.repo / 'bench_solution_maps.json'
        manifest.write_text(json.dumps([*json.loads(manifest.read_text()), pair]) + '\n')
        self.call('git', 'add', solution, manifest)
        self.call('git', 'commit', '-m', 'Prepare experiment')
        self.call('git', 'push', 'origin', 'main')
        return dict(benchmark=entry, args=[solution])

    def assert_benchmark_links(self, tree):
        for name in ('benchmark/data', 'benchmark/scripts/rev', 'benchmark/results/rev'):
            self.assertTrue((tree / name).is_symlink())
            self.assertTrue((tree / name).samefile(self.repo / name))

    def db(self):
        return json.loads(self.db_path.read_text())

    def report_path(self, issue):
        tree = self.repo / '.git/featsship' / issue
        return (tree if tree.is_dir() else self.repo) / '.multica/featssship/results' / issue / 'review.html'

    def review_draft(self, env, skill, previous):
        issue = env['MULTICA_ISSUE_ID']
        state = config_ref(self.db()['issues'][issue], 'sop.' + skill)
        path = self.report_path(issue)
        self.assertIn(str(path), state['output']['instruction'])
        page = path.read_text()
        if previous:
            self.assertEqual(page, previous['data'])
        else:
            self.assertIn(f'<a href="https://app.fixture.invalid/fixture/issues/{issue}">{issue}</a>', page)
            stamp = datetime.fromisoformat(page.split('<time datetime="')[1].split('"')[0])
            self.assertEqual(stamp.tzinfo, UTC)
            self.assertIn(stamp.strftime('%Y-%m-%d %H:%M UTC'), page)
        target = state.get('submission') or state['feature'].rsplit('](', 1)[1][:-1]
        self.assertIn(target, state['output']['instruction'])
        edit = f'<p>Verified <a href="{target}">this revision</a>.</p><meter value="1">Passed</meter>'
        return path, page.replace('</h1>', '</h1>' + edit)

    def review_report(self, env, skill, target=None, *, style='',
                      visual='<figure><table><tr><th>Checks</th><td>Passed</td></tr></table></figure>'):
        state = config_ref(self.db()['issues'][env['MULTICA_ISSUE_ID']], 'sop.' + skill)
        target = target or state.get('submission') or state['feature'].rsplit('](', 1)[1][:-1]
        report = self.report_path(env['MULTICA_ISSUE_ID'])
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(f'<!doctype html><html>{style}<body><a href="{target}">submission</a>'
                          f'<section><p>Verified.</p>{visual}</section></body></html>')
        return str(report)

    def incomplete_reports(self, env, skill):
        yield self.review_report(env, skill, style='<style>section { display:none }</style>')
        for visual in ('<figure></figure>', '', '<img src="plot.png">', '<figure><table></table></figure>',
                       '<table><tr><td>  </td></tr></table>', '<svg></svg>', '<video></video>', '<canvas></canvas>'):
            yield self.review_report(env, skill, visual=visual)

    def stale_reports(self, env, skill, submission):
        report = self.report_path(env['MULTICA_ISSUE_ID'])
        yield str(report)
        alternate = report.with_name('new.html')
        alternate.write_text(Path(self.review_report(env, skill)).read_text())
        yield str(alternate)
        pin = submission.split('/issues/')[1]
        for prefix in ('./', 'https://elsewhere.invalid/fixture/issues/', 'https://app.fixture.invalid/other/issues/'):
            yield self.review_report(env, skill, prefix + pin)

    def published_report(self, issue, previous=None):
        report, = [row for row in self.db()['attachments'].values()
                   if row.get('issue_id') == issue and row['filename'] == 'review.html']
        self.assertEqual(report['data'], self.report_path(issue).read_text())
        if previous:
            self.assertEqual((report['id'], report['markdown_url']), (previous['id'], previous['markdown_url']))
            self.assertGreater(report['artifact_revision'], previous['artifact_revision'])
            self.assertNotEqual(report['data'], previous['data'])
        return report

    def assert_wakeup_after_save(self, issue, skill, parent, status):
        db = self.db()
        calls = db['calls']
        wake, = [c for c in calls if c[:4] == ['issue', 'wakeup', 'create', issue['id']]]
        options = dict(zip(wake[4::2], wake[5::2]))
        self.assertEqual((options['--agent-id'], options['--parent']), (issue['assignee_id'], parent))
        self.assertEqual((options['--mode'], options['--kind']), ('once', 'at'))
        self.assertIn(f'Resume {status} in {self.repo} with `multica sop run {skill}`', options['--instruction'])
        saves = [c for c in calls[:calls.index(wake)] if c[:6] == [
            'issue', 'metadata', 'set', issue['id'], '--key', 'sop.' + skill]]
        state = json.loads(saves[-1][saves[-1].index('--value') + 1])
        self.assertEqual(state['status'], status)
        self.assertNotIn('questionnaire', state)
        self.assertFalse(any('mention://agent/' + issue['assignee_id'] in row['content']
                             for row in db['comments'] if row['issue_id'] == issue['id']))
        return state

    def document(self, issue, key=CONFIG_KEY):
        reference = config_ref(issue, key)
        if not reference:
            return {}
        owner = self.db()['issues'][reference['issue_id']]
        return json.loads(next(row['data'] for row in reversed(owner['attachments']) if row['filename'] == reference['filename']))

    def read_answers(self):
        return self.document(self.db()['issues'][self.ids['installer']])

    def write_answers(self, config):
        db = self.db()
        owner = db['issues'][self.ids['installer']]
        reference = {'issue_id': owner['id'], 'filename': 'featssship-config.json'}
        owner['metadata'][CONFIG_KEY] = json.dumps(reference)
        attachment = {'id': str(uuid.uuid4()), 'filename': reference['filename'], 'data': json.dumps(config),
                      'created_at': str(len(db.setdefault('attachments', {}))).zfill(10)}
        db['attachments'][attachment['id']] = attachment
        owner.setdefault('attachments', []).append(attachment)
        self.db_path.write_text(json.dumps(db))

    def installer(self, *args, ok=True):
        env = {**self.env, 'MULTICA_ISSUE_ID': self.ids['installer'],
               'MULTICA_AGENT_ID': self.ids['main'], 'MULTICA_WORKSPACE_ID': self.ids['workspace'],
               'MULTICA_SOP_SKILL_ROOTS': str(getattr(self, 'installer_package', ROOT / 'installation').parent)}
        result = self.call(MULTICA, 'sop', 'run', 'multica-featssship-installation', *args, env=env, ok=ok)
        return json.loads(result.stdout)

    def install(self):
        if self.installer()['status'] != 'finished':
            self.installer('publish', '--patch', '{}')
            self.assertEqual(self.installer('confirm')['status'], 'finished')

    def manual_child(self, *, exp=False):
        if exp:
            config = self.read_answers()
            config['directions'].append(dict(name='trial', type='exp'))
            self.write_answers(config)
        self.install()
        if exp:
            self.call('git', 'push', 'origin', 'main')
        main, thread, name, env, path = self.start_batch([dict(name='repair', direction='message', request='Repair message.', manual=True)])
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        self.confirm(name, env)
        child, = [row for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']]
        env.update(MULTICA_ISSUE_ID=child['id'], MULTICA_AGENT_ID=child['assignee_id'], MULTICA_COMMENT_ID='')
        return main, thread, name, env, child

    def start_batch(self, items):
        db = self.db()
        main = next(row for row in db['issues'].values() if row['title'].startswith('MAIN DEV:'))
        thread = str(uuid.uuid4())
        db['comments'].append({'id': thread, 'issue_id': main['id'], 'parent_id': None,
                               'content': 'Batch request', 'revision': 1})
        self.db_path.write_text(json.dumps(db))
        name = 'multica-featssship-' + self.ids['project'][:8]
        env = {**self.env, 'MULTICA_ISSUE_ID': main['id'], 'MULTICA_AGENT_ID': main['assignee_id'],
               'MULTICA_WORKSPACE_ID': self.ids['workspace'], 'MULTICA_COMMENT_ID': thread}
        self.call(MULTICA, 'sop', 'run', name, '--thread', thread, '--config', json.dumps({'issues': items}), env=env)
        state = json.loads(self.db()['issues'][main['id']]['metadata']['sop.' + name])
        return main, thread, name, env, Path(state['draft']['path'])

    def assert_approval_attachment(self, issue, skill, row, before):
        db = self.db()
        question = config_ref(db['issues'][issue], 'sop.' + skill)['questionnaire']
        card, forward = db['comments'][before:]
        self.assertEqual(card['id'], question['que_comment_id'])
        self.assertEqual(forward['id'], question['forwarded_comment_id'])
        self.assertIn('#comment-' + card['id'], forward['content'])
        self.assertEqual(json.loads(card['content'].split('\n', 1)[1])['attachment_id'], row['id'])
        self.assertNotIn(row['markdown_url'], card['content'] + forward['content'])
        self.assertGreater(row['artifact_revision'], 0)
        return card, forward

    def assert_approval_options(self, body, approve):
        choices = json.loads(body)['next_step']
        self.assertEqual([(row['instruction'], shlex.split(row['command'])[4:-2]) for row in choices], [
            ('Approve', [approve]), ('Rework', ['rework', '--finding', '<finding>']),
            ('Cancel', ['cancel', '--reason', '<reason>'])])

    def batch_callback(self, name, env, event='confirm', author='member', *, question=None, **inputs):
        db = self.db()
        issue = env['MULTICA_ISSUE_ID']
        question = question or config_ref(db['issues'][issue], 'sop.' + name)['questionnaire']['que_comment_id']
        card = next(row for row in db['comments'] if row['id'] == question)
        options = json.loads(card['content'].split('\n', 1)[1])['next_step']
        commands = [shlex.split(row['command']) for row in options]
        command, = [cmd for cmd in commands if cmd[4] == event]
        for key, value in inputs.items():
            command[command.index(f'<{key}>')] = value
        reply = str(uuid.uuid4())
        payload = json.dumps(dict(args=command[4:], que_comment_id=question))
        db['comments'].append(dict(id=reply, issue_id=issue, parent_id=question, revision=1,
                                   author_type=author, content=f'!sop-remote {name} ' + payload))
        self.db_path.write_text(json.dumps(db))
        return command, dict(env, MULTICA_COMMENT_ID=reply)

    def confirm(self, name, env):
        command, actor = self.batch_callback(name, env)
        return self.call(*command, env=actor)


class CallbackRoutingTests(unittest.TestCase):
    def test_cross_issue_mention_uses_saved_owner_thread_and_surfaces_refusal(self):
        from types import SimpleNamespace
        from thread import deliver_handoff, handoff_on_save, post, reply_parent

        context = {'issue_id': 'owner', 'native_issue_id': 'owner', 'native_comment_id': 'answer', 'agent_id': 'reviewer',
                   'args': SimpleNamespace(thread=None), 'skill': 'shipping', 'state': {'status': 'review', 'workdir': 'repo'}}
        reply_parent(context)
        with patch('thread.cli') as cli:
            post(context, 'Config', attachment='config.json')
            self.assertEqual(cli.call_args.args, ('issue', 'comment', 'add', 'owner', '--content-stdin',
                                                  '--parent', 'answer', '--attachment', 'config.json'))
        context.update(native_issue_id='display', native_comment_id='display-answer')
        handoff_on_save(context, 'reviewer', 'Recover')
        with patch('thread.mention', return_value='@reviewer'), patch('thread.comment') as reply:
            reply.return_value = {'trigger_outcomes': [{'target_id': 'reviewer', 'status': 'blocked',
                                                       'reason_code': 'runtime_offline'}]}
            with self.assertRaisesRegex(SystemExit, 'runtime_offline'):
                deliver_handoff(context)
            reply.assert_called_once()
            self.assertEqual(reply.call_args.args[::2], ('owner', 'answer'))


if __name__ == '__main__':
    unittest.main()
