from contextlib import chdir
import json
import os
from pathlib import Path
from unittest.mock import patch

from test_workflow import MULTICA, WorkflowFixture
from exp_layout import MAP, check_pairs
from packages import build
from featssship import DELEGATION_KEY, config_ref, feature_config, link_config, request_config


GUIDE = '.agents/skills/multica-featssship-installation/delegation/bench-anchor/SKILL.md'


class DelegationScopeTests(WorkflowFixture):
    def test_bench_anchor_is_one_normal_dev_direction(self):
        self.installer_package = build('installation', self.repo / '.agents/skills/multica-featssship-installation')
        self.write_answers(dict(self.read_answers(), directions=[dict(name='trial', type='exp')]))
        self.installer()
        self.installer('publish', '--patch', '{}')
        directions = self.read_answers()['directions']
        anchor, = [d for d in directions if d['name'] == 'bench_anchor']
        self.assertEqual(anchor['type'], 'dev')
        self.installer('request_edit', '--change-request', 'Customize the check.')
        anchor['test_command'] = 'git status --short'
        self.installer('publish', '--patch', json.dumps(dict(directions=directions)))
        self.installer('confirm')
        self.assertEqual([d for d in self.read_answers()['directions'] if d['name'] == 'bench_anchor'], [anchor])
        self.call('git', 'push', 'origin', 'main')
        main, _, name, env, path = self.start_batch([
            dict(name='setup', direction='bench_anchor', request='Set up the benchmark.')])
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        self.confirm(name, env)
        child, = [r for r in self.db()['issues'].values() if r.get('parent_issue_id') == main['id']]
        self.assertEqual(child['title'], 'feat(bench_anchor): setup')
        self.assertIn(anchor['test_command'], child['description'])
        self.assertIn('benchmark/result/dev/bench_anchor/anchor.json', child['description'])
        self.assertIn('multica sop run multica-featssship-develop-review', child['description'])
        self.assertIn(GUIDE, child['description'])
        self.assertTrue((self.repo / GUIDE).is_file())

    def test_retry_after_pair_activation_publishes_one_question(self):
        skill = 'multica-featssship-devrev-split'
        self.write_answers(dict(self.read_answers(), directions=[dict(name='trial', type='exp')]))
        self.install()
        paths = self.experiment_paths()
        previous = self.repo / 'solution/one'
        previous.mkdir()
        (previous / 'score').write_text('9')
        (previous / 'old').touch()
        (self.repo / 'solution/variant/README.md').write_text('Guide')
        self.call('git', 'add', 'solution')
        self.call('git', 'commit', '-m', 'Reference and previous variant')
        self.call('git', 'push', 'origin', 'main')
        main, _, name, env, path = self.start_batch([
            dict(name='one', module='score', action='one', request='Score at least 5.', experiment=paths)])
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        command, actor = self.batch_callback(name, env)
        actor['MULTICA_SOP_SKILL_ROOTS'] = str(self.repo / '.agents/skills')
        failure = dict(actor, FEATSSSHIP_FAIL_KEY='sop.' + skill, FEATSSSHIP_FAIL_AT='2')
        failed = self.call(*command, cwd=self.base, env=failure, ok=False)
        self.assertIn('Interrupted before metadata write', failed.stdout)
        db = self.db()
        review, = [row for row in db['issues'].values() if row.get('parent_issue_id') == main['id']]
        pending = config_ref(review, 'sop.' + skill)
        self.assertEqual((review['status'], pending['status']), ('in_progress', 'develop'))
        self.call(*command, cwd=self.base, env=actor)
        resumed = self.db()
        self.assertEqual(resumed['issues'].keys(), db['issues'].keys())
        state = config_ref(resumed['issues'][review['id']], 'sop.' + skill)
        self.assertEqual((state['status'], state['workdir']), ('develop', str(self.repo)))
        self.call(MULTICA, 'sop', 'run', skill, '--issue', review['id'], env=actor)
        rejected = self.call(MULTICA, 'sop', 'run', skill, 'candidate_ready', '--issue', review['id'],
                             '--summary', 'Parent', '--changes', '{}', env=actor, ok=False)
        self.assertEqual(json.loads(rejected.stdout)['error']['code'], 'unauthorized')
        self.assertEqual(self.db()['comments'], resumed['comments'])
        source, = [row for row in resumed['comments'] if '!sop-render ' + skill in row['content']]
        self.assertEqual(source['id'], state['questionnaire']['que_comment_id'])
        forward, = [row for row in resumed['comments'] if '[Question](' in row['content']]
        self.assertEqual(forward['issue_id'], pending['developer_issue_id'])
        self.assertEqual(forward['id'], state['questionnaire']['forwarded_comment_id'])
        self.assertNotIn('anchor.json', review['description'])
        self.assertNotIn('anchor.json', resumed['issues'][forward['issue_id']]['description'])

        tree = Path(state['worktree'])
        folder = tree / 'solution/one'
        self.assertEqual(list(folder.iterdir()), [folder / 'score'])
        self.assertEqual((folder / 'score').read_text(), '0')
        self.assertEqual((previous / 'score').read_text(), '9')
        self.assertEqual((tree / 'solution/variant/README.md').read_text(), 'Guide')
        self.call('git', 'add', 'solution', cwd=tree)
        self.call('git', 'commit', '-m', 'exp(score): one', cwd=tree)
        env['MULTICA_ISSUE_ID'] = review['id']
        command, actor = self.batch_callback(skill, env, 'candidate_ready', 'agent', summary='Copy', changes='{}')
        self.assertIn('actual changes', self.call(*command, env=actor, ok=False).stdout)

    def test_exp_role_briefs(self):
        config = self.read_answers()
        config['directions'].append(dict(name='trial', type='exp', experiment=dict(require_pipeline=True, require_visual=True)))
        self.write_answers(config)
        self.install()
        anchor = self.repo / 'benchmark/result/dev/bench_anchor/anchor.json'
        anchor.parent.mkdir(parents=True)
        anchor.write_text('{}')
        self.call('git', 'check-ignore', anchor)
        target = 'Reduce curve overshoot. Deliver a clipping function that preserves both endpoints. No hard-coded outputs.'
        questions = ['Does peak error fall by 10% on panel B against the unmodified control within 30 seconds?',
                     'Reject panel lookups and skipped curves before locked scoring.']
        main, _, name, env, path = self.start_batch([
            dict(name='repair', direction='message', request='Repair benchmark.'),
            dict(name='clip-curves', direction='trial', module='Curves', action='clip curves',
                 request=target, questions=questions, experiment=self.experiment_paths())])
        guide = (self.repo / '.agents/skills' / name / 'SKILL.md').read_text()
        self.assertEqual(guide.count('BENCH_DEBUG=1'), 1)
        draft = config_ref(self.db()['issues'][main['id']], 'sop.' + name)
        for prompt in (guide, draft['output']['instruction']):
            self.assertIn('issues[].mutation_recipe', prompt)
            self.assertEqual(prompt.count(GUIDE), 1)
            self.assertIn('shared disqualifiers in request', prompt)
            self.assertIn('questions list for the exact gate', prompt)
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        self.confirm(name, env)
        children = {row['title']: row for row in self.db()['issues'].values() if row.get('parent_issue_id') == main['id']}
        self.assertNotIn(config['directions'][0]['questions'][0], children['feat(message): repair']['description'])
        review = children['rev-exp(Curves): clip curves']
        brief = review['description']
        self.assertTrue(brief.startswith(
            '## Gate / Audit\n\n' + '\n\n'.join(questions) + '\n\n## Read-only target reference\n\n' + target + '\n\nWorkspace:'))
        self.assertNotIn('module dictionary', brief)
        self.assertNotIn('git commit', brief)
        self.assertNotIn('--public', brief)
        self.assertNotIn('multica sop run', brief)
        developer, = [row for row in self.db()['issues'].values() if row.get('parent_issue_id') == review['id']]
        for issue in (review, developer):
            self.assertIn(str(anchor), issue['description'])
            self.assertIn(str(self.repo / GUIDE), issue['description'])
        self.assertNotIn('anchor.json', children['feat(message): repair']['description'])
        brief = developer['description']
        self.assertTrue(brief.startswith(target + '\n\n'))
        self.assertLess(brief.index('module dictionary'), brief.index('local pipeline'))
        self.assertLess(brief.index('Link the required visual'), brief.index('Workspace:'))
        self.assertLess(brief.index('Scope: solution/clip-curves/'), brief.index('--public-python'))
        for private in [*questions, 'sandbox', 'benchmark/scripts/rev/', 'hidden evaluation']:
            self.assertNotIn(private, brief)

    def test_edited_exp_batch_resumes_each_mapping_under_one_confirmation(self):
        self.write_answers(dict(self.read_answers(), directions=[dict(name='trial', type='exp')]))
        self.install()
        variants = ('edges', 'faces', 'curves')
        for variant in variants:
            self.experiment_paths(f"""#!/bin/sh
test "$BENCH_DEBUG" = 1 && test "$#" = 1 &&
test "$1" = "$PWD/solution/{variant}/{variant}" && test -f "$1/score"
""", variant, f'solution/{variant}/base/')
        rows = json.loads((self.repo / MAP).read_text())
        rows[0]['max_attempts'] = 10
        rows[2]['max_attempts'] = 1
        base = self.call('git', 'rev-parse', 'HEAD').stdout.strip()
        items = [dict(name=v, module='CAD', action=v, request='Try ' + v, experiment=row)
                 for v, row in zip(variants, rows, strict=True)]
        main, thread, name, env, path = self.start_batch(items[:1])
        run = (MULTICA, 'sop', 'run', name)
        self.call(*run, 'refresh', '--config-file', path, env=env)
        stale, actor = self.batch_callback(name, env)
        command, edit = self.batch_callback(name, env, 'request_changes', change_request='Include all three variants.')
        self.call(*command, env=edit)
        followup = self.call('multica', 'issue', 'comment', 'add', main['id'], '--parent', thread,
                             '--content', 'Publish the revision.', env=env)
        trigger = json.loads(followup.stdout)['id']
        path.write_text(json.dumps(dict(issues=items)))
        self.call(*run, 'refresh', '--config-file', path, '--thread', thread, env=dict(env, MULTICA_COMMENT_ID=trigger))
        db = self.db()
        state = config_ref(db['issues'][main['id']], 'sop.' + name)
        self.assertEqual(state['delivery'], 'member')
        question = state['questionnaire']['que_comment_id']
        replies = [r for r in db['comments'] if r.get('parent_id') == trigger]
        self.assertIn(question, [r['id'] for r in replies])
        attachment, = [a for r in replies for a in r.get('attachments', [])]
        batch = json.loads(attachment['data'])
        self.assertEqual(batch['dispatch_thread'], thread)
        self.assertEqual([item['experiment'] for item in batch['issues']], rows)
        for row, resolved in zip(rows, batch['resolved'], strict=True):
            expected = row.copy()
            expected['args'] = [expected.pop('solution')]
            self.assertEqual(resolved['experiment'], expected)

        def children():
            return {r['id']: r for r in self.db()['issues'].values() if r.get('parent_issue_id') == main['id']}

        failed = self.call(*stale, env=actor, ok=False)
        self.assertEqual(json.loads(failed.stdout)['error']['code'], 'unauthorized')
        self.assertFalse(children())
        command, confirm = self.batch_callback(name, env)
        failed = self.call(*command, env=dict(confirm, FEATSSSHIP_FAIL_KEY='git_base_commit', FEATSSSHIP_FAIL_AT='3'), ok=False)
        self.assertIn('Interrupted before metadata write', failed.stdout)
        pending = children()
        self.assertCountEqual([row['status'] for row in pending.values()], ['in_progress', 'backlog', 'in_progress'])
        self.call('git', 'commit', '--allow-empty', '-m', 'Advance main')
        self.call('git', 'push', 'origin', 'main')
        self.call(*command, env=confirm)
        resumed = children()
        self.assertEqual(resumed.keys(), pending.keys())
        for child in resumed.values():
            self.assertEqual(child['assignee_id'], main['assignee_id'])
            link = config_ref(child, DELEGATION_KEY)
            self.assertEqual(link['attachment_id'], attachment['id'])
            self.assertEqual((child['status'], child['metadata']['git_base_commit']), ('in_progress', base))
            variant = variants[link['index']]
            self.assertIn(f'Scope: solution/{variant}/{variant}/', child['description'])

    def test_dev_only(self):
        self.install()
        self.assertNotIn('exp_enabled', self.read_answers())
        self.assertNotIn('bench_anchor', [d['name'] for d in self.read_answers()['directions']])
        self.check_handoff([])

    def test_mutation_recipe_requires_an_exp_and_typed_public_hints(self):
        installed = dict(directions=[dict(name='trial', type='exp'), dict(name='code')])
        for direction, step in [('trial', dict(required=1, hint='Compare.')), ('trial', dict(required=True, hint=' ')),
                                ('trial', dict(hint='Compare.')), ('code', dict(required=True, hint='Compare.'))]:
            with self.subTest(direction=direction, step=step), self.assertRaisesRegex(ValueError, 'mutation_recipe'):
                request_config(dict(issues=[dict(direction=direction, mutation_recipe=[step])]), installed, index=0)

    def test_mixed_installation(self):
        config = self.read_answers()
        inherited = dict(solution='solution/stale', data={'rev': 'old/'}, scripts={}, results={},
                         sandbox={}, pipeline='model.py', require_pipeline=True)
        config['directions'].append(dict(name='trial', type='exp', experiment=inherited))
        self.write_answers(config)
        self.install()
        self.assertTrue(self.read_answers()['exp_enabled'])
        (self.repo / 'benchmark/scripts/rev/ranking').mkdir()
        paths = self.experiment_paths("""#!/usr/bin/env python3
import os, sys
from pathlib import Path
role = Path(sys.argv[0]).parts[-3]
assert Path(os.environ['BENCH_DATA']) == Path.cwd() / 'benchmark/data' / role / 'ranking'
assert os.environ['BENCH_DEBUG'] == '1'
with open(Path.home() / 'debug-inputs', 'a') as log:
    print(role, repr(sys.argv[1:]), file=log)
variant = Path(sys.argv[1])
assert variant.is_absolute() and variant.name in ('first', 'second') and (variant / 'score').read_text() == '0'
assert sys.argv[2:] == ['--mode', 'a b', '', '--mode', 'c']
""", 'ranking/score.py')
        paths['args'].extend(['--mode', 'a b', '', '--mode', 'c'])
        trial = dict(direction='trial', module='Ranking', request='Measure the variant.', experiment=paths)
        self.check_handoff([dict(trial, name='first', action='score'), dict(trial, name='second', action='rank', sandbox={})])
        inputs = (self.base / 'debug-inputs').read_text().splitlines()
        self.assertEqual([line.split()[0] for line in inputs], ['dev', 'rev'] * 2)
        self.assertEqual([line[4:] for line in inputs[::2]], [line[4:] for line in inputs[1::2]])

    def check_handoff(self, experiments):
        scope = 'Edit the greeting in message.txt. Keep the sign-off unchanged.'
        main, _, name, env, path = self.start_batch([
            dict(direction='message', name='default', request='Fix spelling.'),
            dict(direction='message', name='greeting', request='Update greeting.', scope=scope),
            *experiments])
        draft = json.loads(path.read_text())
        draft['issues'][0]['experiment'] = {'sandbox': {}}
        draft['issues'][1]['sandbox'] = draft['resolved'][1]['sandbox'] = {'deny_paths': ['message.txt']}
        path.write_text(json.dumps(draft))
        self.call(MULTICA, 'sop', 'run', name, 'refresh', '--config-file', path, env=env)
        self.confirm(name, env)
        children = {config_ref(row, DELEGATION_KEY)['index']: row for row in self.db()['issues'].values()
                    if row.get('parent_issue_id') == main['id']}
        published = self.document(children[0], DELEGATION_KEY)
        for item in published['issues'] + published['resolved']:
            self.assertNotIn('exp_enabled', item)
        with chdir(self.repo), patch.dict(os.environ, self.env, clear=True):
            for index, expected in enumerate(('message.txt', scope)):
                resolved = published['resolved'][index]
                for settings in (published['issues'][index], resolved):
                    self.assertNotIn('sandbox', settings)
                    self.assertNotIn('sandbox', settings.get('experiment', {}))
                self.assertEqual(resolved['scope'], expected)
                self.assertIn('Scope: ' + expected, children[index]['description'])
                self.assertEqual(feature_config(children[index]), resolved)
                self.assertEqual(request_config(draft, index=index), resolved)
                if experiments:
                    self.assert_benchmark_links(self.repo / '.git/featsship' / children[index]['id'])
            for index, item in enumerate(experiments, start=2):
                for document in (draft, published):
                    for entry in (document['issues'][index], document['resolved'][index]):
                        self.assertEqual(entry['experiment'], item['experiment'])
                        self.assertFalse({'sandbox', 'scope'} & entry.keys())
                binding = feature_config(children[index])
                self.assertEqual(binding['scope'], f"solution/{item['name']}/")
                self.assertEqual(binding['experiment'], dict(item['experiment'], pipeline='model.py', require_pipeline=True))
                self.assertIn('Scope: ' + binding['scope'], children[index]['description'])
                self.assertNotIn('--public', children[index]['description'])

    def test_existing_child_follows_main_installer_attachment(self):
        main, _, _, env, child = self.manual_child(exp=True)
        tree = self.repo / '.git/featsship' / child['id']
        commit = child['metadata']['git_base_commit']
        settings = self.read_answers()
        del settings['exp_enabled']
        self.write_answers(settings)
        latest = self.db()['issues'][self.ids['installer']]['attachments'][-1]['id']
        with chdir(tree), patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, 'nonempty list'):
                check_pairs(tree, commit, child)
            link_config(main['id'], dict(config_ref(main), attachment_id=latest))
            check_pairs(tree, commit, child)

    def test_dev_only_publishes_with_unrelated_invalid_map(self):
        main, _, _, env, child = self.manual_child()
        tree = self.repo / '.git/featsship' / child['id']
        skill = 'multica-featssship-develop-review'
        run = (MULTICA, 'sop', 'run', skill)
        self.call(*run, cwd=tree, env=env)
        (tree / MAP).write_text('unrelated')
        self.call('git', 'add', MAP, cwd=tree)
        self.call('git', 'commit', '-m', child['title'], cwd=tree)
        self.call(*run, 'submit', '--summary', 'Add file', '--changes', json.dumps({MAP: 'Unrelated file.'}), cwd=tree, env=env)
        env['MULTICA_AGENT_ID'] = config_ref(main)['installed_reviewer_id']
        report = self.review_report(env, skill)
        result = self.call(*run, 'approve', '--pdf', report, cwd=tree, env=env)
        self.assertEqual(json.loads(result.stdout)['status'], 'manual_approve')
        command, actor = self.batch_callback(skill, env, 'final_approve')
        self.assertEqual(json.loads(self.call(*command, cwd=tree, env=actor).stdout)['status'], 'done')
        self.assertEqual(self.call('git', 'show', 'main:' + MAP, cwd=self.remote).stdout, 'unrelated')

    def test_reviewer_checks_declared_pairs_before_approval_and_publication(self):
        main, _, _, env, child = self.manual_child(exp=True)
        tree = self.repo / '.git/featsship' / child['id']
        skill = 'multica-featssship-develop-review'
        run = (MULTICA, 'sop', 'run', skill)
        self.call(*run, cwd=tree, env=env)
        public = 'benchmark/scripts/dev/check'
        rows = [dict(benchmark_rev='benchmark/scripts/rev/check', benchmark_dev=public, solution='solution/' + name)
                for name in ('one', 'two')]
        dev = self.repo / public
        dev.write_text('#!/bin/sh\ntest "$BENCH_DEBUG" = 1 && grep -qx ready "$1/input" || exit 10\n'
                       'test ! -f benchmark/scripts/rev/check\n')
        dev.chmod(0o755)
        entry = self.repo / rows[0]['benchmark_rev']
        script = """#!/bin/sh
echo "$BENCH_DEBUG ${1##*/}" >> "$HOME/runs"
echo private-output
echo private-error >&2
test "$BENCH_DEBUG" = 1 && cat "$1/input" >/dev/null || exit 10
"""
        entry.write_text(script)
        entry.chmod(0o755)
        manifest = tree / MAP
        for row in rows:
            folder = tree / row['solution']
            folder.mkdir()
            (folder / 'input').write_text('ready')
        broken = tree / 'solution/two/input'
        broken.write_text('broken')
        changes = {path: 'Connect the pair.' for path in (manifest.name, 'solution/one/input', 'solution/two/input')}
        runs = self.base / 'runs'

        def submit(*flags):
            env['MULTICA_AGENT_ID'] = child['assignee_id']
            self.call('git', 'add', *changes, cwd=tree)
            self.call('git', 'commit', *flags, '-m', child['title'], cwd=tree)
            self.call(*run, 'submit', '--summary', 'Connect', '--changes', json.dumps(changes), cwd=tree, env=env)
            env['MULTICA_AGENT_ID'] = config_ref(main)['installed_reviewer_id']
            report = self.review_report(env, skill)
            return (*run, 'approve', '--pdf', report)

        manifest.unlink()
        for data, message in ((None, manifest.name), ([], 'nonempty list'),
                              ([rows[0], dict(rows[1], extra=True)], 'row 2 needs exactly benchmark_rev, benchmark_dev and solution')):
            if data is not None:
                manifest.write_text(json.dumps(data))
            approve = submit() if data is None else submit('--amend')
            failure = json.loads(self.call(*approve, cwd=tree, env=env, ok=False).stdout)
            self.assertEqual(failure['status'], 'review')
            self.assertIn(message, failure['error']['message'])
            self.call(*run, 'rework', '--finding', 'Fix the map.', cwd=tree, env=env)
        manifest.write_text(json.dumps(rows))
        approve = submit('--amend')
        self.assertFalse(runs.exists())
        result = self.call(*approve, cwd=tree, env=env, ok=False)
        self.assertNotIn('private-', result.stdout + result.stderr)
        failure = json.loads(result.stdout)
        self.assertEqual(failure['status'], 'review')
        self.assertIn(public + ' on solution/two exited 10', failure['error']['message'])
        self.assertIn('absolute solution path', failure['error']['message'])
        self.call(*run, 'rework', '--finding', 'Fix the input.', cwd=tree, env=env)
        broken.write_text('ready')
        approve = submit('--amend')
        entry.write_text('#!/bin/sh\nexec sleep 3\n')
        timeout = self.call(*approve, cwd=tree, env=dict(env, BENCH_DEBUG_TIMEOUT='0.1'), ok=False)
        self.assertEqual(json.loads(timeout.stdout)['error']['message'].count('timed out after 0.1s'), 2)
        self.assertIn('absolute solution path', timeout.stdout)
        entry.chmod(0o644)
        denied = self.call(*approve, cwd=tree, env=env, ok=False)
        self.assertIn('execute permission', denied.stdout)
        entry.unlink()
        missing = json.loads(self.call(*approve, cwd=tree, env=env, ok=False).stdout)
        self.assertEqual(missing['status'], 'review')
        message = missing['error']['message']
        self.assertIn(rows[0]['benchmark_rev'], message)
        self.assertIn('Restore the mapped local benchmark_rev executable', message)
        self.assertNotIn('Errno', message)
        entry.write_text(script)
        entry.chmod(0o755)
        self.assertEqual(json.loads(self.call(*approve, cwd=tree, env=env).stdout)['status'], 'manual_approve')
        base = self.call('git', 'rev-parse', 'main', cwd=self.remote).stdout
        entry.write_text('#!/usr/bin/env python3\nimport deleted_comparison\n')
        command, actor = self.batch_callback(skill, env, 'final_approve')
        result = self.call(*command, cwd=tree, env=actor)
        self.assertEqual(json.loads(result.stdout)['status'], 'integration_error')
        self.assertEqual(self.call('git', 'rev-parse', 'main', cwd=self.remote).stdout, base)
        self.assertEqual(self.call('git', 'rev-parse', 'main').stdout, base)
        entry.write_text(script)
        result = self.call(*run, 'environment_repaired', cwd=tree, env=env)
        self.assertEqual(json.loads(result.stdout)['status'], 'done')
        self.assertEqual(runs.read_text().splitlines(), ['1 one', '1 two'] * 3)
