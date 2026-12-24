"""Dispatch a Reviewer-owned experiment child."""
from pathlib import Path
from featssship import EXP_SCRIPTS, EXP_SOLUTION, check_repo, cli, comment, git


def validate_experiment(request, bases):
    settings = request.get('experiment', {})
    entry = settings.get('test_entry', '')
    template = settings.get('solution_template', '').rstrip('/')
    checker = Path(entry)
    if not entry.startswith(EXP_SCRIPTS) or '..' in checker.parts or entry != str(checker) or checker.name == 'review.py':
        raise ValueError(f'Set experiment.test_entry to a task or comparison checker under {EXP_SCRIPTS}, not review.py.')
    if not template.startswith(EXP_SOLUTION) or '..' in Path(template).parts or template != str(Path(template)):
        raise ValueError(f'Set experiment.solution_template to an experiment-specific baseline subdirectory of {EXP_SOLUTION}.')

    repo = Path(git(Path(__file__).resolve().parent, 'rev-parse', '--show-toplevel'))
    check_repo(repo, request)
    branch = request['parent_branch']
    if branch not in bases:
        parent = 'refs/remotes/origin/' + branch
        git(repo, 'fetch', '--no-recurse-submodules', '--no-write-fetch-head', 'origin', '+refs/heads/' + branch + ':' + parent)
        bases[branch] = git(repo, 'rev-parse', parent + '^{commit}')
    base = bases[branch]
    rows = git(repo, '--no-replace-objects', '--literal-pathspecs', 'ls-tree', '-z',
               '--format=%(path) %(objectmode)', base, '--', entry, template)
    modes = dict(row.rsplit(' ', 1) for row in rows.split('\0') if row)
    if modes.get(entry) not in ('100644', '100755') or not (
            entry.endswith('.py') or git(repo, '--no-replace-objects', 'cat-file', 'blob', base + ':' + entry).startswith('#!')):
        raise ValueError('experiment.test_entry must be a committed Python or shebang script on ' + branch + '.')
    if modes.get(template) != '040000':
        raise ValueError('experiment.solution_template must be a committed directory on ' + branch + '.')
    return base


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
                   '\n\nReviewer owns this experiment. From ' + str(Path(git(Path(__file__).resolve().parent, 'rev-parse', '--show-toplevel')).resolve()) +
                   ', run `multica sop run multica-featssship-devrev-split --thread ' + thread['id'] + '`. '
                   'No integration or push-to-main. Hidden inputs stay outside shared settings.\n\n' +
                   Path(__file__).with_name('PROJECT.md').read_text().strip())
    cli('issue', 'update', child['id'], '--description-stdin', '--no-start', input=description)
