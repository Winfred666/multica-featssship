"""Dispatch a Reviewer-owned experiment child."""
from pathlib import Path
import subprocess
import tempfile

from exp_layout import PATHS, benchmark_env, bubblewrap, driver_command, public_path, restore_experiment
from project_python import check_python, main_root, python_script
from featssship import EXP_SCRIPTS, EXP_SOLUTION, check_repo, cli, comment, git


def validate_experiment(request, bases, *, dispatch=False):
    settings = request.get('experiment', {})
    entry = settings.get('test_entry', '')
    template = settings.get('solution_template', '').rstrip('/')
    checker = Path(entry)
    if not entry.startswith(EXP_SCRIPTS) or '..' in checker.parts or entry != str(checker) or checker.name == 'review.py':
        raise ValueError(f'Set experiment.test_entry to a task or comparison checker under {EXP_SCRIPTS}, not review.py.')
    if not template.startswith(EXP_SOLUTION) or '..' in Path(template).parts or template != str(Path(template)):
        raise ValueError(f'Set experiment.solution_template to an experiment-specific baseline subdirectory of {EXP_SOLUTION}.')
    public = settings.get('public_entry')
    if not isinstance(public, str) or public != str(Path(public)) or not public_path(Path(public)):
        raise ValueError('Set experiment.public_entry to a tracked public script under benchmark/.')

    repo = main_root()
    check_repo(repo, request)
    driver_command(repo, repo / entry)
    for name in PATHS['data'].values():
        if not (repo / name).is_dir():
            raise ValueError(f'Restore the local {name} directory in MAIN.')
    branch = request['parent_branch']
    if branch not in bases:
        parent = 'refs/remotes/origin/' + branch
        git(repo, 'fetch', '--no-recurse-submodules', '--no-write-fetch-head', 'origin', '+refs/heads/' + branch + ':' + parent)
        bases[branch] = git(repo, 'rev-parse', parent + '^{commit}')
    base = bases[branch]
    tree = ('--no-replace-objects', '--literal-pathspecs', 'ls-tree', '--format=%(objectmode)', base, '--')
    if git(repo, *tree, template) != '040000':
        raise ValueError('experiment.solution_template must be a committed directory on ' + branch + '.')
    if git(repo, *tree, public) not in ('100644', '100755'):
        raise ValueError('Commit experiment.public_entry on ' + branch + '.')
    env = check_python(repo, request)
    if dispatch:
        check_public_entry(repo, base, template, request['scope'], public, env)
    return base


def check_public_entry(repo, base, template, scope, public, env):
    try:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            solution = restore_experiment(repo, root, base, scope, template=template)
            command = driver_command(repo, root / public, 'public_entry')
            if env is None and python_script(root / public):
                env = check_python(repo)
            result = subprocess.run([*bubblewrap(repo, root, scope), '--', *command, solution],
                                    cwd=root, env=benchmark_env(root, env), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as error:
        raise ValueError(f'Cannot run experiment.public_entry in Bubblewrap: {error}') from None
    if result.returncode:
        raise ValueError(f'experiment.public_entry {public} exited {result.returncode} with only {scope}. Check argv[1] and public imports.')


def exp_label(issue_id):
    labels = cli('label', 'list')
    labels = labels.get('labels', []) if isinstance(labels, dict) else labels
    label = next((row for row in labels if row['name'] == 'exp'), None)
    label = label or cli('label', 'create', '--name', 'exp', '--color', '#8b5cf6')
    cli('issue', 'label', 'add', issue_id, label['id'])


def dispatch_experiment(child, request):
    if not (child.get('metadata') or {}).get('git_base_commit'):
        cli('issue', 'metadata', 'set', child['id'], '--key', 'git_base_commit',
            '--value', request['git_base_commit'], '--type', 'string')
    exp_label(child['id'])
    message = '/note Experiment review thread.'
    roots = cli('issue', 'comment', 'list', child['id'], '--roots-only')
    thread = next((row for row in roots if row['content'] == message), None) or comment(child['id'], message)
    description = (request['request'] + '\n\nScope: ' + request['scope'] + '\n\nVariant: ' + request['name'] +
                   '\n\nReviewer owns this experiment. From ' + str(main_root()) +
                   ', run `multica sop run multica-featssship-devrev-split --thread ' + thread['id'] + '`. '
                   'No integration or push-to-main. Hidden inputs stay outside shared settings.\n\n' +
                   Path(__file__).with_name('PROJECT.md').read_text().strip())
    cli('issue', 'update', child['id'], '--description-stdin', '--no-start', input=description)
