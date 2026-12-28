"""Dispatch a Reviewer-owned experiment child."""

from exp_layout import run_pair, select_pair, variant_scope
from project_python import main_root
from featssship import check_repo, cli, comment, git


def validate_experiment(request, bases, main, *, dispatch=False):
    repo = main_root()
    check_repo(repo, request)
    branch = request['parent_branch']
    if branch not in bases:
        parent = 'refs/remotes/origin/' + branch
        git(repo, 'fetch', '--no-recurse-submodules', '--no-write-fetch-head', 'origin', '+refs/heads/' + branch + ':' + parent)
        bases[branch] = git(repo, 'rev-parse', parent + '^{commit}')
    base = bases[branch]
    pair = select_pair(repo, base, request['experiment'], main)
    if dispatch:
        run_pair(repo, base, pair, variant_scope(pair, request.get('name')))
    return base


def exp_label(issue_id):
    labels = cli('label', 'list')
    labels = labels.get('labels', []) if isinstance(labels, dict) else labels
    label = next((row for row in labels if row['name'] == 'exp'), None)
    label = label or cli('label', 'create', '--name', 'exp', '--color', '#8b5cf6')
    cli('issue', 'label', 'add', issue_id, label['id'])


def reviewer_brief(request):
    return ('## Gate / Audit\n\n' + '\n\n'.join(request['questions']) +
            '\n\n## Read-only target reference\n\n' + request['request'])


def dispatch_experiment(child, request):
    if not (child.get('metadata') or {}).get('git_base_commit'):
        cli('issue', 'metadata', 'set', child['id'], '--key', 'git_base_commit',
            '--value', request['git_base_commit'], '--type', 'string')
    exp_label(child['id'])
    message = '/note Experiment review thread.'
    roots = cli('issue', 'comment', 'list', child['id'], '--roots-only')
    thread = next((row for row in roots if row['content'] == message), None) or comment(child['id'], message)
    scope = variant_scope(request['experiment'], request['name'])
    description = (reviewer_brief(request) + f'\n\nWorkspace: `{main_root()}` · Scope: {scope}\n\n'
                   f'Run `multica sop run multica-featssship-devrev-split --thread {thread["id"]}`. '
                   'No integration or push-to-main.')
    cli('issue', 'update', child['id'], '--description-stdin', '--no-start', input=description)
