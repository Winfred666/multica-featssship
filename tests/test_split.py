"""Small contract checks; no real hidden evaluation inputs are used."""
import json
import os
import runpy
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'installation'), str(ROOT / 'delegation/common'),
                str(ROOT / 'delegation/split/devrev_split'), str(ROOT / 'delegation/normal/dev-rev')]
from score import numeric_score, evaluate
from packages import build
from featssship import git, request_config


class SplitContractTests(unittest.TestCase):
    def test_score_contract(self):
        self.assertEqual(numeric_score('{"score": 0}'), 0)
        for output in ('{"score":true}', '{"score":NaN}', '{"score":Infinity}',
                       '{"score":1,"hidden":"not public"}', '[]'):
            with self.assertRaises(ValueError):
                numeric_score(output)
        with self.assertRaisesRegex(ValueError, 'already attempted'):
            evaluate({'state': {'evaluation_attempted': True}, 'binding': {}})

    def test_missing_private_policy_does_not_attempt_or_expose_inputs(self):
        context = {'state': {}, 'binding': {}}
        with patch('score.private_evaluator', side_effect=PermissionError('private path/inputs')):
            with self.assertRaisesRegex(ValueError, 'Private evaluation unavailable') as result:
                evaluate(context)
        self.assertNotIn('private path/inputs', str(result.exception))
        self.assertEqual(context['state'], {})

    def test_rebuilt_installer_removes_old_routing_only(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'installer'
            old = [target / 'delegation' / path for path in
                   ('common/router.py', 'split/controller.py', 'split/SKILL.md')]
            for path in old:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('obsolete')
            kept = target / 'delegation' / 'common' / 'local-settings.json'
            kept.write_text('{}')
            build('installation', target)
            self.assertTrue(all(not path.exists() for path in old))
            self.assertTrue(kept.exists())


def split_controller():
    with patch.dict(sys.modules, sop=Mock()):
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
        git(self.repo, 'commit', '--allow-empty', '-m', 'baseline')
        self.base = git(self.repo, 'rev-parse', 'HEAD')
        self.actions = split_controller()
        self.actions.update(cli=Mock(), comment=Mock(), git=Mock(wraps=git))

    def variant(self, name, **settings):
        installed = {'installed_reviewer_id': 'reviewer', 'directions': [
            {'name': 'study', 'type': 'exp', 'questions': ['What changed?'], 'experiment': settings}]}
        batch = dict(main_issue_id='original-main', dispatch_thread='original-thread', issues=[dict(name=name)])
        binding = request_config(batch, installed, index=0)
        tree = self.repo / '.git/featsship' / name
        git(self.repo, 'worktree', 'add', '-b', binding['branch'], str(tree), self.base)
        state = dict(worktree=str(tree), base=self.base, developer_issue_id=name, review_thread='review-thread',
                     questionnaire={'que_comment_id': 'question-' + name, 'forwarded_comment_id': 'prompt-' + name})
        context = dict(native_comment_id='answer-' + name, native_issue_id='review-' + name,
                       state=state, binding=binding, issue_id='review-' + name, issue={'metadata': {}}, save_state=Mock())
        self.actions['cli'].return_value = dict(id=name, metadata={})
        args = SimpleNamespace(summary=f'{name} uses **sampling**.  Public checks passed.', commit=None,
                               visual_attachment=None)
        return tree, args, context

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
        child['attachments'] = [{'id': 'attached'}]
        self.actions['run'] = Mock(return_value=json.dumps(dict(content_type='image/png', markdown_url='/attached')))
        submit(args, context)
        self.assertEqual(context['state']['visual']['id'], 'attached')
        self.assertNotIn('design.txt', json.dumps(context['state']))

    def test_missing_baseline_and_interrupted_report_reuse_score_and_note(self):
        _, args, context = self.variant('resume')
        actions, state, issue = self.actions, context['state'], context['issue']
        state.update(commit='a' * 40, variant='resume', route=args.summary, submission='./resume#comment-answer',
                     visual=None, score=6, evaluation_attempted=True)
        issue.update(status='in_progress', assignee_id='reviewer')
        context.update(agent_id='reviewer', args=SimpleNamespace(thread=None))
        actions['feature_config'] = Mock(return_value=context['binding'])
        actions['evaluate'] = Mock()
        metadata = issue['metadata']
        actions['link_config'] = lambda owner, value, key: metadata.update({key: json.dumps(value)})
        with self.assertRaisesRegex(ValueError, 'baseline_score'):
            actions['measure'](None, context)
        actions['comment'].assert_not_called()
        metadata['baseline_score'] = 0
        actions['measure'](None, context)
        with self.assertRaisesRegex(ValueError, 'comparison'):
            actions['submit'](SimpleNamespace(review='Resume scored 6.'), context)
        review = SimpleNamespace(review='Resume improved from 0 to 6 but took longer.')
        actions['comment'].return_value = {'id': 'posted'}
        update = Mock(side_effect=[TimeoutError('status update failed'), 'in_review'])

        def finalize(*words):
            if words[1] == 'get':
                return issue
            elif words[2] == context['issue_id']:
                self.assertEqual(words[4], 'in_review')
                issue['status'] = update()

        actions['cli'].side_effect = finalize
        with self.assertRaisesRegex(TimeoutError, 'status update'):
            actions['submit'](review, context)
        self.assertEqual(state['delivered'], 'posted')
        self.assertEqual(issue['status'], 'in_progress')
        actions['observed'](context)
        actions['submit'](review, context)
        self.assertEqual(issue['status'], 'in_review')
        actions['comment'].assert_called_once()
        actions['evaluate'].assert_not_called()

    def test_pinned_variants_measure_before_report_and_retry_once(self):
        actions = self.actions
        script = self.repo / 'evaluate.py'
        script.write_text("import sys, tarfile\nwith tarfile.open(sys.argv[2]) as archive:\n"
                          "    print(archive.extractfile('result').read().decode())\n")
        with patch('score.private_evaluator', return_value=script) as evaluator:
            for name, score in [('first', 7), ('second', 9)]:
                tree, args, context = self.variant(name, pipeline='flow.txt', baseline_score=4)
                metadata = context['issue']['metadata']
                actions['cli'].return_value['metadata']['independent_artifacts'] = json.dumps([name])
                actions['run'] = Mock(return_value=json.dumps(dict(content_type='image/png', markdown_url='/' + name)))
                (tree / 'flow.txt').write_text('source -> output\n' * 1024)
                (tree / 'result').write_text(json.dumps({'score': score}))
                git(tree, 'add', '.')
                git(tree, 'commit', '-m', context['binding']['title'])
                head = git(tree, 'rev-parse', 'HEAD')
                actions['submitted'](args, context)
                prompt = actions['review'](context)['instruction']
                self.assertIn(head, prompt)
                (tree / 'flow.txt').write_text('later pipeline')
                (tree / 'result').write_text('not the submitted score')
                git(tree, 'commit', '-am', 'later work')
                conclusion = f'{name} improved quality from 4 to {score} but ran slower.'
                review = SimpleNamespace(review=conclusion)
                with self.assertRaisesRegex(ValueError, 'Measure'):
                    actions['submit'](review, context)
                def save(issue, value, key):
                    self.assertEqual(issue, context['issue_id'])
                    metadata[key] = json.dumps(value)
                actions['link_config'] = save
                actions['measure'](None, context)
                actions['measure'](None, context)
                evidence = json.loads(metadata[actions['EVALUATION_KEY']])
                self.assertEqual((evidence['variant'], evidence['commit'], evidence['score']), (name, head, score))
                instruction = actions['report'](context)['instruction']
                self.assertIn(f'Baseline 4 → candidate {score}', instruction)
                self.assertIn('What changed?', instruction)
                for invalid in ('Looks good.', conclusion + '\n\nextra'):
                    with self.assertRaises(ValueError):
                        actions['submit'](SimpleNamespace(review=invalid), context)
                if name == 'first':
                    actions['comment'].return_value = {'id': 'posted'}
                    actions['submit'](review, context)
                else:
                    actions['comment'].side_effect = TimeoutError('lost response')
                    with self.assertRaises(TimeoutError):
                        actions['submit'](review, context)
                main, note, thread = actions['comment'].call_args.args
                self.assertEqual((main, thread), ('original-main', 'original-thread'))
                first, second = note.split('\n\n')
                self.assertEqual(first, '/note ' + conclusion)
                self.assertEqual(second, f'[Developer’s route](./review-{name}#comment-question-{name}): {args.summary} '
                                         f'[candidate {head[:12]}](./review-{name}) · [visual](/{name})')
                public = json.dumps([context['state'], prompt, evidence, instruction, note])
                for omitted in ('pipeline', 'flow.txt', 'source -> output'):
                    self.assertNotIn(omitted, public)
                actions['cli'].return_value = [dict(id='posted', parent_id=thread, content=note)]
                actions['submit'](review, context)
                actions['submit'](review, context)
                actions['run'].assert_called_once_with('multica', 'attachment', 'get', name)
        self.assertEqual(evaluator.call_count, 2)
        self.assertEqual(actions['comment'].call_count, 2)
        self.assertEqual(git(self.repo, 'rev-parse', 'main'), self.base)
        self.assertFalse(any(call.args[1] in ('merge', 'push', 'rebase') for call in actions['git'].call_args_list))
