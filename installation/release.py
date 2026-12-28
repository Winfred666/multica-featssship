"""Check the shipping contracts on the workflows loaded by the native validator."""
from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from featssship import git, run

REPORT_PATHS = (
    'conclusion show_evidence evidence draw_route route free_form preview free_form edit free_form',
    'show_evidence conclusion', 'draw_route conclusion', 'free_form conclusion',
)

PATHS = {
    'installation': (
        'edit publish outer_decide confirm finished update finished next_stage stage_edit publish',
        'outer_decide request_edit edit', 'request_edit stage_edit',
        'confirm retired uninstall remove uninstalled', 'confirm repair resume repair', 'resume retired',
        'edit uninstall', 'stage_edit uninstall', 'outer_decide uninstall', 'finished uninstall', 'repair uninstall',
    ),
    'delegation': (
        'edit refresh outer_decide confirm FINISHED', 'outer_decide request_changes edit',
        'edit hotpatch FINISHED',
    ),
    'feature': (
        'develop submit merge_result review conclusion', *REPORT_PATHS,
        'free_form approve approval manual_approve final_approve merge_result done',
        'show_evidence rework', 'draw_route rework', 'free_form rework',
        'show_evidence cancel', 'draw_route cancel', 'free_form cancel',
        'approval final_approve', 'review rework develop', 'manual_approve rework',
        'develop cancel FINISHED', 'review cancel', 'manual_approve cancel',
        'merge_result integration_error environment_repaired merge_result', 'integration_error rework',
        'integration_error report_conflict conflict_decide use_upstream integration_error',
        'conflict_decide use_incoming integration_error', 'conflict_decide custom_resolution integration_error',
        'done amend amending push merge_result',
    ),
    'split-feature': (
        'ready prepare develop candidate_ready review measure measurement report conclusion', *REPORT_PATHS,
        'free_form submit manual_approve approve integration integrate merge_result done',
        'merge_result manual_approve', 'done amend amending push integration',
        'measurement manual_heal rework', 'manual_heal cancel',
        'ready setup_fault ready', 'measurement review rework', 'manual_approve rework develop', 'manual_approve cancel FINISHED',
    ),
}


def reachable(starts, edges):
    seen = set()
    pending = list(starts)
    while pending:
        node = pending.pop()
        if node not in seen:
            seen.add(node)
            pending.extend(target for source, target in edges if source == node)
    return seen


def check_development(workflow, context, repo, remote):
    def step(event, **kwargs):
        return workflow.options[event].action(SimpleNamespace(event=event, **kwargs), context)

    (repo / 'pending').write_text('product edit')
    context.update(phase='develop', agent_id='developer', skill='feature')
    binding = context['binding']
    submission = dict(thread='request', summary='trial', changes='{"result":"trial"}', main_subject='fix: product edit')
    binding['test_command'] = 'false'
    with patch('controller.cli'):
        if step('submit', **submission).get('phase') != 'integration_error':
            raise ValueError('Failed submission must enter recovery.')
        context['phase'] = 'integration_error'
        binding['test_command'] = 'true'
        if step('environment_repaired').get('phase') != 'review':
            raise ValueError('Submission recovery bypassed review.')
        context['phase'] = 'develop'
        if step('submit', **submission).get('phase') != 'review':
            raise ValueError('Submission bypassed review.')
    base = git(remote, 'rev-parse', 'main')
    commit = context['state']['commit']
    if git(remote, 'show', 'main:pending') != 'product edit' or git(repo, 'rev-parse', commit + '^') != base:
        raise ValueError('Submission must publish MAIN and rebase the feature.')
    context.update(phase='free_form', issue_identifier='DEV')
    context['state'].pop('report_id', None)
    context['state']['workdir'] = str(repo)
    data = repo / 'cases.json'
    data.write_text('{"Failed": 1, "Passed": 2}')

    def approve():
        with patch('common.upload_issue_file', return_value=dict(id='report', issue_id=context['issue_id'],
                   uploader_id='reviewer', artifact_revision=1)):
            return step('approve')['phase']

    with patch('integration.cli', return_value=[]) as cli:
        with TestCase().assertRaisesRegex(ValueError, 'Reviewer'):
            approve()
        context['agent_id'] = 'reviewer'
        with TestCase().assertRaisesRegex(ValueError, 'Preview'):
            step('approve')
        with patch('review_flow.review_issue_url', return_value='https://example.org/DEV'):
            step('conclusion', verdict='Pass', result='Retry passed', meaning='Ready', work='nonvisual', failures='yes')
        step('evidence', data_file=data, caption='Checks')
        step('route', input='Change', method='Test', settings='Offline', output='Success', evaluation='Exit code')
        step('preview')
        if approve() != 'final_approve':
            raise ValueError('DEV review must route to final approval without manual.')
        labels = [{'name': 'manual'}]
        cli.side_effect = lambda *args: labels if args[1] == 'label' else {'id': 'wake', 'enabled': True}
        if approve() != 'manual_approve':
            raise ValueError('DEV review must route to manual approval.')
        context['phase'] = 'manual_approve'
        if step('final_approve', on_label_change=commit).get('accepted') is not False or git(remote, 'rev-parse', 'main') != base:
            raise ValueError('Label change bypassed pending manual approval.')
        cli.assert_called_with('issue', 'label', 'list', context['issue_id'])
        labels.clear()
        if step('final_approve', on_label_change=commit).get('phase') != 'done' or git(remote, 'rev-parse', 'main') != commit:
            raise ValueError('Removing manual must publish the approved revision.')


def check_experiment(workflow, context, repo, remote, cli):
    import adoption

    integrate = workflow.options['integrate'].action
    args = SimpleNamespace(event='integrate')
    state = context['state']
    context['issue'].update(id=context['issue_id'], title='rev-exp(trial): test', parent_issue_id='main')
    measured = dict(base=git(repo, 'rev-parse', 'HEAD'), commit=state['commit'], approved_module='trial')
    context['issue']['metadata'][adoption.EVALUATION_KEY] = measured
    context.update(phase='integration', agent_id='delegator', native_issue_id='main', skill='split-feature')
    state.update(base=measured['base'], developer_issue_id='child')
    with (patch('adoption.cli', cli), patch('adoption.link_config') as evidence,
          patch('adoption.variants', return_value=(context['issue'], [])), patch('adoption.prepare_hook', return_value=None)):
        with patch('shipping.push_parent') as lost_push:
            with TestCase().assertRaises(ValueError, msg='EXP integration bypassed publication or remote verification.'):
                integrate(args, context)
            lost_push.assert_called_once_with(repo, 'main', measured['commit'], '--no-recurse-submodules', hooks=None)
        if evidence.called or not Path(state['worktree']).exists() or any(call.args[1] in ('update', 'status') for call in cli.call_args_list):
            raise ValueError('EXP closed before verifying publication.')
        integrate(args, context)
    if git(remote, 'rev-parse', 'main') != measured['commit']:
        raise ValueError('EXP must publish the measured revision.')
    evidence.assert_called_once_with(context['issue_id'], dict(measured, integrated=measured['commit']), adoption.EVALUATION_KEY)
    cli.assert_any_call('issue', 'update', context['issue_id'], '--status', 'done', '--no-start')
    cli.assert_any_call('issue', 'status', 'child', 'done')


def check_shipping(role, workflow, context):
    with TemporaryDirectory() as directory, patch.dict(os.environ, PATH=os.environ['PATH'], HOME=directory, clear=True):
        root = Path(directory).resolve()
        repo, remote = root / 'main', root / 'origin.git'
        tree = repo / '.git/featsship' / ('child' if role == 'split-feature' else context['issue_id'])
        git(root, 'init', '--bare', '-b', 'main', str(remote))
        git(root, 'clone', str(remote), str(repo))
        git(repo, 'config', 'user.name', 'Fixture')
        git(repo, 'config', 'user.email', 'fixture@users.noreply.github.com')
        git(repo, 'commit', '--allow-empty', '-m', 'base')
        git(repo, 'push', 'origin', 'main')
        git(repo, 'worktree', 'add', '-b', 'trial', str(tree))
        (tree / 'result').write_text('measured')
        git(tree, 'add', 'result')
        git(tree, 'commit', '-m', 'trial')
        context['binding'].update(repository=str(remote), parent_branch='main', branch='trial', title='trial')
        context.update(save_state=Mock(), issue={'metadata': {}})
        context['state'].update(worktree=str(tree), commit=git(tree, 'rev-parse', 'HEAD'))
        with ExitStack() as cleanup, patch('shipping.cli', return_value={'id': 'child', 'metadata': {}}) as cli:
            cleanup.callback(os.chdir, Path.cwd())
            os.chdir(repo)
            if role == 'feature':
                check_development(workflow, context, repo, remote)
            else:
                check_experiment(workflow, context, repo, remote, cli)
        if tree.exists():
            raise ValueError(f'{role}: publication must release the worktree.')


def check_approval(role, workflow):
    gate = 'manual_approve' if 'feature' in role else 'outer_decide'
    context = dict(phase=gate, issue_id='issue', native_issue_id='issue', native_comment_id=None,
                   initial={}, args=SimpleNamespace(thread='request'), record={'thread': 'request'},
                   binding=dict(main_issue_id='main', dispatch_thread='request', delegator_id='delegator',
                                reviewer_id='reviewer', developer_id='developer'),
                   issue={},
                   state=dict(report_id='report', variant='trial', commit='revision',
                              submission='submission', route='route', visual=None, reply_parent='request', workdir='.'))
    owner = workflow.states[gate].owner(context)
    expected_issue = 'main' if 'feature' in role else 'issue'
    if owner['id'] is not None or owner['thread'] != 'request' or owner['issue_id'] != expected_issue:
        raise ValueError(f'{role}: {gate} must address the original request thread.')
    if 'feature' in role and owner['attachment_id'] != 'report':
        raise ValueError(f'{role}: missing approval attachment.')
    events = {'split-feature': ('approve', 'rework', 'cancel'), 'delegation': ('confirm',)}
    required = 'current delegation questionnaire' if role == 'delegation' else 'Only a human answer'
    for event in events.get(role, ()):
        with patch('controller.reserve', create=True), TestCase().assertRaisesRegex(
                ValueError, required, msg=f'{role}: {event} bypassed the required answer.'):
            workflow.options[event].action(SimpleNamespace(event=event), context)
    if 'feature' in role:
        check_shipping(role, workflow, context)


def check_graph(role, workflow):
    paths = [path.split() for path in PATHS[role]]
    expected = {edge for path in paths for edge in zip(path, path[1:])}
    terminal = 'uninstalled' if role == 'installation' else workflow.FINISHED
    nodes = set(workflow.nodes) - ({workflow.FINISHED} if role == 'installation' else set())
    edges = {(source, target) for source, targets in workflow.adjacency.items() for target in targets}
    if workflow.initial != paths[0][0]:
        raise ValueError(f'{role}: invalid entry {workflow.initial}')
    if missing := nodes - reachable([workflow.initial], edges):
        raise ValueError(f'{role}: unreachable nodes {sorted(missing)}')
    if trapped := nodes - reachable([terminal], {(target, source) for source, target in edges}):
        raise ValueError(f'{role}: no terminal path from {sorted(trapped)}')
    if edges != expected or set(workflow.edges) != edges:
        raise ValueError(f'{role}: unexpected transitions {sorted(edges - expected)}, missing {sorted(expected - edges)}')
    if not all(callable(option.action) for option in workflow.options.values()):
        raise ValueError(f'{role}: missing transition callback.')
    for name, state in workflow.states.items():
        if state.final or (name != terminal and not state.precheck):
            raise ValueError(f'{role}: invalid gate or early finish at {name}')
        if state.options:
            targets = set(workflow.adjacency[name])
            for inactive in (True, False):
                choices = workflow.choices(state, {'phase': name, 'retire_only': inactive})
                allowed = {'uninstall'} if inactive else targets - ({'uninstall'} if name != 'finished' else set())
                if role != 'installation' or {choice.name for choice in choices} != allowed:
                    raise ValueError(f'{role}: invalid choices at {name}')
    branches = {'feature': {'approval', 'merge_result'}, 'split-feature': {'measurement', 'merge_result'}}.get(role, set())
    if set(workflow.branches) != branches or any(branch.select for branch in workflow.branches.values()):
        raise ValueError('Only review, measurement and publication actions may select the next phase.')
    check_approval(role, workflow)


def validate(role, bundle):
    with TemporaryDirectory() as directory:
        probe = Path(directory)
        shutil.copyfile(bundle / 'SKILL.md', probe / 'SKILL.md')
        (probe / 'controller.py').write_text(
            f'import sys\nsys.path.insert(0, {str(bundle.resolve())!r})\nfrom controller import workflow\n'
            f'sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\nfrom release import check_graph\n'
            f'check_graph({role!r}, workflow)\n')
        run('multica', 'sop', 'dev', 'validate', directory)


def release(installed=None):
    from packages import SOURCES, build

    with TemporaryDirectory() as directory, patch.dict(os.environ, PYTHONPYCACHEPREFIX=directory + '/cache'):
        bundles = (build(role, Path(directory) / role) for role in SOURCES) if installed is None else map(Path, installed)
        for role, bundle in zip(SOURCES, bundles, strict=True):
            run(sys.executable, '-m', 'compileall', '-q', str(bundle))
            validate(role, bundle)


def pre_push():
    refs = sys.stdin.buffer.read()
    if len(sys.argv) > 2 and os.access(sys.argv[2], os.X_OK):
        subprocess.run(sys.argv[2:], input=refs, check=True)
    if not refs:
        return release()
    for line in refs.decode().splitlines():
        _, commit, _, _ = line.split()
        if not commit.strip('0'):
            continue
        with TemporaryDirectory() as directory:
            archive = subprocess.check_output(['git', 'archive', commit, 'installation', 'delegation', '.githooks'])
            subprocess.run(['tar', '-x', '-C', directory], input=archive, check=True)
            env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
            subprocess.run([sys.executable, 'installation/release.py'], cwd=directory, env=env, check=True)


if __name__ == '__main__':
    try:
        if sys.argv[1:2] == ['--pre-push']:
            pre_push()
        else:
            release(sys.argv[2:] if sys.argv[1:2] == ['--installed'] else None)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f'Release rejected: {error}')
