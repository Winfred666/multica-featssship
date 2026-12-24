"""Run MAIN's local driver and guide the Reviewer through measurement and reporting."""
from pathlib import Path
import subprocess
import tempfile

from exp_layout import PATHS, driver_command, link_benchmarks
from featssship import git
from project_python import check_python, main_root

RESCUE = ('If a valid-format solution halts abnormally, rescue the review pipeline and run measure on the same '
          'commit without weakening the rules, changing data or editing the solution.')

REWORK_GUIDANCE = 'Use rework --finding with a public reason for an invalid format or a measured target miss.'
REVIEW_GUIDANCE = (
    'outer_decide already authorized scoring. Inspect the pinned solution without editing it. Run measure. '
    f'{RESCUE} {REWORK_GUIDANCE} Keep private inputs, logs and results protected.')
REPORT_GUIDANCE = (
    'Before submit, attach one self-contained HTML page linking to the pinned submission by its full permalink. '
    'If available in a SiYuan notebook or the skill hub, run `multica sop run one-page-report`; '
    'otherwise write the page directly. In either case, lead with the conclusion, show visual evidence of '
    'the measured baseline-to-candidate comparison and material tradeoff, then explain the Developer route.\n'
    'MAIN receives exactly two paragraphs: one self-contained, conclusion-first Reviewer paragraph with the '
    'strongest measured baseline-to-candidate comparison and material tradeoff; then the Developer route copied '
    'verbatim with traceable links. Do not dump raw score JSON, repeated branch/worktree identifiers or internal '
    'protocol records into the delivery prose.\n'
    'Use the protected comparison to answer the questions. In --review, submit only the Reviewer paragraph '
    'with an inline link to the attachment. Keep private inputs and logs out of both the page and the review. '
    'The SoP appends the linked Developer route.')


def needs_heal(state):
    return state.get('passed') is False and state['failure_count'] >= 5


def review(context):
    state = context['state']
    details = [state['variant'] + ' @ ' + state['commit'], state['route']]
    if state['visual']:
        details.append(state['visual']['url'])
    details.extend(context['binding']['questions'])
    if state.get('passed') is False and not needs_heal(state):
        details.append('Target missed. ' + REWORK_GUIDANCE)
    else:
        if 'passed' in state and state['passed'] is None:
            details.append('Unscored. Inspect the protected diagnostics before proceeding.')
        details.append(REVIEW_GUIDANCE)
    return {'instruction': '\n'.join(details)}


def evaluate(context):
    state, binding = context['state'], context['binding']
    worktree = Path(state['worktree'])
    repo = main_root(worktree)
    try:
        env = check_python(repo, binding)
    except ValueError as error:
        raise context['error']('benchmark_setup', str(error), RESCUE) from None
    try:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for revision, path in ((state['base'], PATHS['scripts']['common']), (state['commit'], binding['scope'])):
                git(worktree, '--no-replace-objects', '--literal-pathspecs', '--work-tree', directory,
                    'restore', '--source', revision, '--worktree', '--', path)
            solution = root / binding['scope']
            for link in solution.rglob('*'):
                if link.is_symlink():
                    link.resolve().relative_to(solution)
            link_benchmarks(worktree, root)
            command = driver_command(repo, root / binding['experiment']['test_entry'])
            result = subprocess.run([*command, solution], cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, ValueError, RuntimeError):
        raise context['error']('benchmark_setup', 'Cannot submit to the private benchmark.', RESCUE) from None
    return {0: True, 10: False}.get(result.returncode)


def report(context):
    state = context['state']
    details = [state['variant'] + ' @ ' + state['commit'], 'Submission: ' + state['submission'], state['route']]
    if 'baseline_score' in state:
        details.append(f"Baseline {state['baseline_score']}")
    return {'instruction': '\n'.join([*details, *context['binding']['questions'], REPORT_GUIDANCE])}
