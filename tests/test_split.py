"""Small contract checks; no real hidden evaluation inputs are used."""
import json
import os
import runpy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'installation'), str(ROOT / 'delegation/common'),
                str(ROOT / 'delegation/split/devrev_split'), str(ROOT / 'delegation/normal/dev-rev')]
from packages import build
from exp_layout import MAP, layout, run_pair, select_pair
from exp_sandbox import bubblewrap, link_benchmarks
from featssship import git, request_config


class SplitContractTests(unittest.TestCase):
    def test_rebuilt_installer_removes_old_routing_only(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'installer'
            old = [target / 'delegation' / path for path in
                   ('common/router.py', 'split/controller.py', 'split/SKILL.md',
                    'normal/dev-rev/review.html', 'normal/dev-rev/review_html.py')]
            for path in old:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('obsolete')
            kept = target / 'delegation' / 'common' / 'local-settings.json'
            kept.write_text('{}')
            build('installation', target)
            self.assertTrue(all(not path.exists() for path in old))
            self.assertTrue(kept.exists())


def split_controller():
    with patch.dict(sys.modules, sop=Mock()), patch('featssship.cli'):
        module = runpy.run_path(str(ROOT / 'delegation/split/devrev_split/controller.py'))
    return module['submitted'].__globals__


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        identity = patch.dict(os.environ, GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@users.noreply.github.com',
                              GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@users.noreply.github.com')
        identity.start()
        self.addCleanup(identity.stop)
        git(self.repo, 'init', '-b', 'main')
        layout(self.repo, dict(exp_enabled=True), create=True)
        self.pair = dict(benchmark_rev='benchmark/scripts/rev/check', benchmark_dev='benchmark/scripts/dev/check',
                         args=['solution/reference'])
        entry = self.repo / self.pair['benchmark_rev']
        entry.write_text('#!/bin/sh\ntest "$BENCH_DEBUG" = 1 && test -f "$1/input"\n')
        entry.chmod(0o755)
        dev = self.repo / self.pair['benchmark_dev']
        dev.write_text(entry.read_text())
        dev.chmod(0o755)
        solution = self.repo / self.pair['args'][0]
        solution.mkdir()
        (solution / 'input').write_text('ready')
        self.manifest = json.dumps([dict(benchmark_rev=self.pair['benchmark_rev'], benchmark_dev=self.pair['benchmark_dev'],
                                         solution=self.pair['args'][0])])
        (self.repo / MAP).write_text(self.manifest)
        git(self.repo, 'add', MAP, solution)
        git(self.repo, 'commit', '-m', 'baseline')
        self.base = git(self.repo, 'rev-parse', 'HEAD')
        self.actions = split_controller()
        common = Mock()
        common.request.return_value = dict(daemon_app_url='https://app.fixture.invalid', slug='fixture')
        self.enterContext(patch.dict(sys.modules, common=common))
        self.actions.update(evaluate=Mock(return_value=True), comment=Mock(), git=Mock(wraps=git))
        self.upload = Mock()
        report = self.actions['publish_report'].__globals__
        self.enterContext(patch.dict(report, verified_pdf=Mock(return_value=(b'PDF', 'digest')), cli=self.upload))
        self.enterContext(patch.dict(self.actions['report'].__globals__, report_instructions=Mock(return_value='Report')))

    def variant(self, name, **settings):
        installed = {'installed_reviewer_id': 'reviewer', 'directions': [
            {'name': 'study', 'type': 'exp', 'experiment': settings}]}
        batch = dict(main_issue_id='original-main', dispatch_thread='original-thread',
                     issues=[dict(name=name, module='Sampling', action=name)])
        binding = request_config(batch, installed, index=0)
        tree = self.repo / '.git/featsship' / name
        git(self.repo, 'worktree', 'add', '-b', binding['branch'], str(tree), self.base)
        state = dict(workdir=str(self.repo), worktree=str(tree), base=self.base, developer_issue_id=name,
                     review_thread='review-thread', questionnaire={'que_comment_id': 'question-' + name, 'forwarded_comment_id': 'prompt-' + name})
        context = dict(skill='split-feature', phase='develop', native_comment_id='answer-' + name, native_issue_id='review-' + name,
                       workspace_id='workspace', issue_identifier='review-' + name,
                       state=state, binding=binding, issue_id='review-' + name, issue={'metadata': {}}, save_state=Mock())
        self.actions['cli'].return_value = dict(id=name, metadata={})
        args = SimpleNamespace(summary=f'{name} uses **sampling**.  Public checks passed.', commit=None,
                               visual_attachment=None, changes='{"source": "Updates the candidate."}')
        return tree, args, context

    def test_fresh_worktree_links_only_public_data_from_ignored_symlink(self):
        data = self.repo / 'benchmark/data'
        release = self.repo / '.git/release'
        data.rename(release)
        data.symlink_to(release)
        for role in ('dev', 'common', 'rev'):
            (release / role / 'sample').write_text(role)
        tree, _, _ = self.variant('links')
        link_benchmarks(tree)
        for role in ('dev', 'common'):
            link = tree / 'benchmark/data' / role
            self.assertTrue(link.is_symlink())
            self.assertTrue(link.samefile(release / role))
        self.assertFalse((tree / 'benchmark/data/rev').exists())
        self.assertEqual(git(tree, 'status', '--porcelain'), '')
        subprocess.run([*bubblewrap(self.repo, tree, self.pair['args'][0]), '--', 'sh', '-ec',
                        'test -r benchmark/data/dev/sample && test -r benchmark/data/common/sample && '
                        'test ! -w benchmark/data/dev/sample && test ! -w benchmark/data/common/sample && '
                        'test ! -r "$1/rev/sample" && test ! -r "$2/rev/sample"',
                        'check', data, release], cwd=tree, check=True)

    @patch('exp_layout.installed_exp', return_value=True)
    def test_exp_selection_and_report_check_the_pinned_map(self, installed):
        tree, _, context = self.variant('mapping')
        context['binding'].update(experiment=self.pair, scope=self.pair['args'][0])
        state = context['state']
        manifest = tree / MAP
        manifest.unlink()
        row, = json.loads(self.manifest)
        old = dict(benchmark=row['benchmark_rev'], solution=row['solution'])
        for data, message in ((None, MAP), ([], 'nonempty list'),
                              ([old], 'needs exactly benchmark_rev, benchmark_dev and solution'),
                              ([dict(row, benchmark_dev=row['benchmark_rev'])], 'ignored executable'),
                              ([dict(row, benchmark_dev='benchmark/scripts/dev/missing')], 'Restore')):
            if data is not None:
                manifest.write_text(json.dumps(data))
            git(tree, 'add', MAP)
            git(tree, 'commit', '-m', 'Edit map')
            state['commit'] = git(tree, 'rev-parse', 'HEAD')
            manifest.write_text(self.manifest)
            with self.assertRaisesRegex(ValueError, message):
                select_pair(tree, state['commit'], self.pair, context['issue'])
            with self.assertRaisesRegex(ValueError, message):
                run_pair(tree, self.base, self.pair, self.pair['args'][0], commit=state['commit'])
            with self.assertRaisesRegex(ValueError, message):
                self.actions['submit'](SimpleNamespace(pdf='report.pdf'), context)
        state.update(commit=self.base, variant='mapping', submission='answer', passed=True, failure_count=0,
                     report_id='report', report_digest='digest')
        context['issue']['metadata'][self.actions['EVALUATION_KEY']] = state
        manifest.write_text('[]')
        self.assertEqual(select_pair(tree, self.base, self.pair, context['issue']), self.pair)
        self.actions['submit'](SimpleNamespace(pdf='report.pdf'), context)

    def test_interrupted_variant_preparation(self):
        git(self.repo, 'remote', 'add', 'origin', str(self.repo))
        for name, value in [('naive/score', '0'), ('naive/README.md', 'Guide'), ('curve/score', '9'), ('curve/old', 'old')]:
            path = self.repo / 'solution' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
        git(self.repo, 'add', 'solution')
        git(self.repo, 'commit', '-m', 'Reference and previous variant')
        installed = dict(repository=str(self.repo), directions=[dict(name='trial', type='exp')])
        self.actions.update(repo_root=lambda: self.repo, label_exp=Mock(), link_config=Mock())
        for name in ('new', 'curve'):
            with self.subTest(name=name):
                self.retry_variant(installed, name)

    def retry_variant(self, installed, name):
        item = dict(name=name, module='Sampling', action=name, request='Try a curve.',
                    experiment=dict(self.pair, args=['solution/naive/']))
        binding = request_config(dict(issues=[item]), installed, index=0)
        state = dict(developer_issue_id=name, developer_thread='thread', review_thread='review',
                     questionnaire={'que_comment_id': 'question'})
        context = dict(binding=binding, state=state, issue_id='review', native_issue_id='review', native_comment_id='reply',
                       workspace_id='workspace', issue_identifier='review',
                       issue={'metadata': {'git_base_commit': git(self.repo, 'rev-parse', 'HEAD')}}, save_state=Mock())
        self.actions['cli'].return_value = dict(id=name)
        with patch.dict(self.actions, bind_direction=Mock(side_effect=InterruptedError)):
            with self.assertRaises(InterruptedError):
                self.actions['prepare'](None, context)
        self.actions['prepare'](None, context)
        tree = Path(state['worktree'])
        folder = tree / 'solution' / name
        self.assertEqual(list(folder.iterdir()), [folder / 'score'])
        self.assertEqual((folder / 'score').read_text(), '0')
        self.assertEqual((self.repo / 'solution/curve/score').read_text(), '9')
        self.assertEqual((tree / 'solution/naive/README.md').read_text(), 'Guide')
        git(tree, 'add', 'solution')
        git(tree, 'commit', '-m', binding['title'])
        args = SimpleNamespace(summary='Curve.', commit=None, visual_attachment=None,
                               changes=json.dumps({str(path.relative_to(tree)): 'Replaces the curve.'
                                                   for path in (folder / 'score', folder / 'old')}))
        with self.assertRaisesRegex(ValueError, 'actual changes'):
            self.actions['submitted'](args, context)
        (folder / 'score').write_text('8')
        git(tree, 'commit', '--amend', '-a', '--no-edit')
        self.actions['submitted'](args, context)

    def test_only_clean_changed_descendant_at_full_head(self):
        tree, args, context = self.variant('alpha')
        submit = self.actions['submitted']
        with self.assertRaisesRegex(ValueError, 'Reviewer issue'):
            submit(args, {**context, 'native_issue_id': 'alpha'})
        with self.assertRaisesRegex(ValueError, 'actual changes'):
            submit(args, context)
        (tree / 'source').write_text('candidate')
        with self.assertRaisesRegex(ValueError, 'working-tree'):
            submit(args, context)
        git(tree, 'add', 'source')
        git(tree, 'commit', '-m', 'dev-' + context['binding']['title'])
        wrong = git(tree, 'rev-parse', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'exact commit subject'):
            submit(args, context)
        self.assertEqual(git(tree, 'rev-parse', 'HEAD'), wrong)
        self.assertNotIn('commit', context['state'])
        git(tree, 'commit', '--amend', '-m', context['binding']['title'])
        head = git(tree, 'rev-parse', 'HEAD')
        for args.commit in (head[:10], self.base):
            with self.assertRaisesRegex(ValueError, 'full current'):
                submit(args, context)
        args.commit = None
        state = context['state']
        state['base'] = git(tree, 'commit-tree', 'HEAD^{tree}', '-m', 'unrelated')
        with self.assertRaisesRegex(ValueError, 'is-ancestor'):
            submit(args, context)
        state['base'] = self.base
        state['developer_issue_id'] = 'another'
        with self.assertRaisesRegex(ValueError, 'worktree'):
            submit(args, context)
        state['developer_issue_id'] = 'alpha'
        branch = context['binding']['branch']
        context['binding']['branch'] = 'wrong'
        with self.assertRaisesRegex(ValueError, 'branch'):
            submit(args, context)
        context['binding']['branch'] = branch
        self.actions['cli'].return_value['metadata']['pipeline'] = 'unused.txt'
        submit(args, context)
        self.assertEqual(state['commit'], head)
        self.assertNotIn('pipeline', state)
        self.assertIsNone(state['visual'])

    def test_handoff_requires_explanations_and_reports_the_full_candidate(self):
        tree, args, context = self.variant('ranking')
        for lines in range(1, 5):
            (tree / str(lines)).write_text('line\n' * lines)
        git(tree, 'add', '.')
        git(tree, 'commit', '-m', context['binding']['title'])
        for args.changes in ('prose', '{"4": "Only one file"}'):
            with self.assertRaisesRegex(ValueError, '--changes'):
                self.actions['submitted'](args, context)
        self.actions['comment'].assert_not_called()
        self.assertNotIn('commit', context['state'])
        args.changes = json.dumps({'4': 'Input | output', '3': 'Transform', '2': 'Validate'})
        self.actions['submitted'](args, context)
        issue, report, parent = self.actions['comment'].call_args.args
        self.assertEqual((issue, parent), (context['issue_id'], context['native_comment_id']))
        self.assertIn('+10 / -0 lines across 4 files', report)
        self.assertEqual(report.splitlines()[-3:], [r'| `4` | +4 / -0 | Input \| output |',
                                                   '| `3` | +3 / -0 | Transform |', '| `2` | +2 / -0 | Validate |'])

    def test_candidate_checks_markdown_from_the_prepared_base(self):
        tree, args, context = self.variant('guide')
        (tree / 'notes.MARKDOWN').write_text('details\n')
        git(tree, 'add', '.')
        git(tree, 'commit', '-m', 'notes')
        (tree / 'result').write_text('candidate\n')
        git(tree, 'add', '.')
        git(tree, 'commit', '-m', context['binding']['title'])
        with self.assertRaisesRegex(ValueError, r'notes\.MARKDOWN.*docs direction'):
            self.actions['submitted'](args, context)
        self.assertNotIn('commit', context['state'])

    def test_project_requirements_and_metadata(self):
        tree, args, context = self.variant('beta', require_pipeline=True, require_visual=True)
        args.changes = '{"design.txt": "Records the design."}'
        (tree / 'design.txt').write_text('input -> output')
        git(tree, 'add', '.')
        git(tree, 'commit', '-m', context['binding']['title'])
        submit = self.actions['submitted']
        with self.assertRaisesRegex(ValueError, 'pipeline'):
            submit(args, context)
        child = self.actions['cli'].return_value
        child['metadata']['pipeline'] = 'missing.txt'
        with self.assertRaisesRegex(ValueError, 'pipeline') as error:
            submit(args, context)
        self.assertNotIn('missing.txt', str(error.exception))
        child['metadata']['pipeline'] = 'design.txt'
        with self.assertRaisesRegex(ValueError, 'image'):
            submit(args, context)
        child['attachments'] = [dict(id='attached', issue_id='beta', content_type='image/png', markdown_url='/attached')]
        submit(args, context)
        self.assertEqual(context['state']['visual']['id'], 'attached')
        self.assertNotIn('design.txt', json.dumps(context['state']))

    def test_interrupted_report_reuses_sixth_miss_and_upload(self):
        _, args, context = self.variant('resume')
        actions, state, issue = self.actions, context['state'], context['issue']
        state.update(commit=self.base, variant='resume', route=args.summary,
                     submission='https://app.fixture.invalid/fixture/issues/resume#comment-answer',
                     visual=None, passed=False, failure_count=6)
        issue.update(status='in_progress', assignee_id='reviewer', parent_issue_id='original-main')
        state['status'] = 'failure_report'
        context.update(agent_id='reviewer', args=SimpleNamespace(thread=None))
        actions['feature_config'] = Mock(return_value=context['binding'])
        actions['evaluate'] = Mock()
        metadata = issue['metadata']
        actions['link_config'] = lambda owner, value, key: metadata.update({key: json.dumps(value)})
        self.assertEqual(actions['measure'](None, context)['phase'], 'failure_report')
        key = actions['EVALUATION_KEY']
        evidence = json.loads(metadata[key])
        for mismatch in (dict(commit='other'), dict(passed=True), dict(failure_count=4)):
            with patch.dict(metadata, {key: dict(evidence, **mismatch)}), self.assertRaisesRegex(ValueError, 'Measure'):
                actions['submit'](SimpleNamespace(pdf='report.pdf'), context)
        self.upload.assert_not_called()
        self.upload.return_value = dict(id='report-id', issue_id=context['issue_id'], artifact_revision=1, filename='review.pdf',
                                        uploader_id='reviewer')
        context['save_state'].reset_mock()
        update = Mock(side_effect=[TimeoutError('status update failed'), 'in_review'])

        def finalize(*words):
            if words[1] == 'get':
                return issue
            elif words[2] == context['issue_id']:
                self.assertEqual(words[4], 'in_review')
                issue['status'] = update()

        actions['cli'].side_effect = finalize
        with self.assertRaisesRegex(TimeoutError, 'status update'):
            actions['submit'](SimpleNamespace(pdf='report.pdf'), context)
        self.assertEqual(state['report_id'], 'report-id')
        context['save_state'].assert_called_once_with()
        self.assertEqual(issue['status'], 'in_progress')
        actions['observed'](context)
        result = actions['submit'](SimpleNamespace(pdf='report.pdf'), context)
        self.assertEqual(result['phase'], 'manual_heal')
        self.assertEqual(issue['status'], 'in_review')
        actions['comment'].assert_not_called()
        self.upload.assert_called_once()
        actions['evaluate'].assert_not_called()

    def test_pinned_variants_measure_before_report_and_retry_once(self):
        actions = self.actions
        with patch.dict(actions, evaluate=Mock(return_value=True)):
            for name in ('first', 'second'):
                tree, args, context = self.variant(name, pipeline='flow.txt', baseline_score=4)
                metadata = context['issue']['metadata']
                actions['cli'].return_value['attachments'] = [
                    dict(id=name, issue_id=name, content_type='image/png', markdown_url='/' + name)]
                args.changes = '{"flow.txt": "Connects source to output."}'
                (tree / 'flow.txt').write_text('source -> output\n' * 1024)
                git(tree, 'add', '.')
                git(tree, 'commit', '-m', context['binding']['title'])
                head = git(tree, 'rev-parse', 'HEAD')
                actions['submitted'](args, context)
                self.upload.return_value = dict(id='report-' + name, issue_id=context['issue_id'], artifact_revision=1, filename='review.pdf',
                                                uploader_id='reviewer')
                with self.assertRaisesRegex(ValueError, 'Measure'):
                    actions['submit'](SimpleNamespace(pdf='report.pdf'), context)
                def save(issue, value, key):
                    self.assertEqual(issue, context['issue_id'])
                    metadata[key] = json.dumps(value)
                actions['link_config'] = save
                actions['measure'](None, context)
                actions['measure'](None, context)
                evidence = json.loads(metadata[actions['EVALUATION_KEY']])
                self.assertEqual((evidence['variant'], evidence['commit'], evidence['baseline_score']), (name, head, 4))
                instruction = actions['report'](context)['instruction']
                self.assertIn(head, instruction)
                self.assertIn(context['state']['submission'], instruction)
                self.assertIn('OpenList', instruction)
                self.assertIn('Baseline 4', instruction)
                self.assertIn(context['binding']['questions'][0], instruction)
                actions['submit'](SimpleNamespace(pdf='report.pdf'), context)
                owner = actions['human'](dict(context, phase='manual_approve'))
                self.assertEqual((owner['issue_id'], owner['thread']), ('original-main', 'original-thread'))
                self.assertEqual(owner['attachment_id'], 'report-' + name)
                first, second = owner['content'].split('\n\n')
                self.assertEqual(first, f'/note Review {name}')
                self.assertEqual(second, f'[Developer’s route](https://app.fixture.invalid/fixture/issues/review-{name}#comment-question-{name}): {args.summary} '
                                         f'[candidate {head[:12]}](./review-{name}) · [visual](/{name})')
                public = json.dumps([context['state'], evidence, instruction, owner])
                for omitted in ('flow.txt', 'source -> output'):
                    self.assertNotIn(omitted, public)
                actions['submit'](SimpleNamespace(pdf='report.pdf'), context)
            self.assertEqual(actions['evaluate'].call_count, 4)
        self.assertEqual(self.upload.call_count, 2)
        self.assertEqual(actions['comment'].call_count, 2)
        self.assertEqual(git(self.repo, 'rev-parse', 'main'), self.base)
        self.assertFalse(any(call.args[1] in ('merge', 'push', 'rebase') for call in actions['git'].call_args_list))
