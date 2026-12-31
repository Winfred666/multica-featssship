"""Start the Developer questionnaire from MAIN on the experiment pair."""

import shlex
import shutil
from pathlib import Path

from directions import ANCHOR, ANCHOR_GUIDE
from exp_layout import SUBMISSION, public_checks, run_pair, select_pair, variant_scope
from project_python import main_root
from featssship import (DELEGATION_KEY, bind_direction, check_repo, cli, comment, config_ref, feature_config, git, index_worktree,
                       label_exp, link_config, run)
from thread import dispatch_lock

SPLIT = 'multica-featssship-devrev-split'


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


def reviewer_brief(request):
    return ('## Gate / Audit\n\n' + '\n\n'.join(request['questions']) +
            '\n\n## Read-only target reference\n\n' + request['request'])


def thread(issue_id, message):
    roots = cli('issue', 'comment', 'list', issue_id, '--roots-only')
    row = next((row for row in roots if row['content'] == message), None)
    return (row or comment(issue_id, message))['id']


def prepare(review, request, repo, common, state):
    review_id = review['id']
    base = review['metadata'].get('git_base_commit')
    if not base:
        base = review['metadata']['git_base_commit'] = request['git_base_commit']
        cli('issue', 'metadata', 'set', review_id, '--key', 'git_base_commit', '--value', base, '--type', 'string')
    binding = feature_config(review)
    label_exp(review_id)
    state['review_thread'] = thread(review_id, '/note Experiment review thread.')
    scope = binding['scope']
    review_description = (reviewer_brief(binding) + f'\n\nWorkspace: `{repo}` · Scope: {scope}\n\n'
                          'After handoff, audit a pass, report exhausted attempts or repair the private benchmark. '
                          'No integration or push-to-main.')
    children = cli('issue', 'children', review_id)['unstaged']
    if children:
        if len(children) != 1 or children[0]['assignee_id'] != binding['developer_id'] or children[0]['status'] not in ('backlog', 'in_progress'):
            raise ValueError('Reconcile the existing experiment child before retrying dispatch.')
        child = children[0]
    else:
        child = cli('issue', 'create', '--title', 'dev-' + binding['title'], '--description-stdin',
                    '--parent', review_id, '--project', review['project_id'],
                    '--assignee-id', binding['developer_id'], '--status', 'backlog', input=binding['request'])
    state['developer_issue_id'] = child_id = child['id']
    state['developer_thread'] = thread(child_id, '/note Development questionnaire thread.')
    label_exp(child_id)
    link_config(child_id, config_ref(review, DELEGATION_KEY), DELEGATION_KEY)
    worktree = common / 'featsship' / child_id
    if not worktree.exists():
        git(repo, 'worktree', 'add', '-b', binding['branch'], str(worktree), base)
    if git(worktree, 'branch', '--show-current') != binding['branch']:
        raise ValueError('The candidate worktree belongs to another branch.')
    bind_direction(worktree, binding)
    settings = binding['experiment']
    folder, baseline = worktree / scope, worktree / settings['args'][0]
    if folder != baseline and (not state.get('worktree') or not folder.is_dir()):
        if folder.is_dir():
            shutil.rmtree(folder)
        shutil.copytree(baseline, folder, symlinks=True,
                        ignore=lambda _, names: [n for n in names if n.lower().endswith(('.md', '.markdown'))])
    state.update(status='develop', worktree=str(worktree), base=base)
    link_config(review_id, state, 'sop.' + SPLIT)
    index_worktree(worktree)
    notes = ['Prefer a module dictionary naming responsibilities, inputs and outputs.',
             'Connect the modules in a local pipeline using the project’s format.',
             'If possible, use route-pipeline-method-d2 to compare with baseline and link the variant to its parent in the solutions tree.']
    if settings.get('pipeline') or settings.get('require_pipeline'):
        notes.append('Commit the pipeline required by the project.')
    if settings.get('visual_attachment') or settings.get('require_visual'):
        notes.append('Link the required visual image to this issue.')
    description = (binding['request'] + '\n\n' + ' '.join(notes) +
                   f'\n\nWorkspace: `{worktree}` · Scope: {scope}\n\n'
                   f'Commit with `git commit -m {shlex.quote(binding["title"])}`. '
                   f'For each submission, inspect `git diff --numstat {base} HEAD`. '
                   f'{SUBMISSION} No integration or push-to-main.\n\n' + public_checks(binding, worktree))
    anchor = repo / ANCHOR
    comparison = (f'\n\nUse MAIN’s ignored public `{anchor}` per `{repo / ANCHOR_GUIDE}`. Fill only the Variant column.'
                  if anchor.is_file() else '')
    for issue_id, brief in ((child_id, description), (review_id, review_description)):
        cli('issue', 'update', issue_id, '--description-stdin', '--status', 'in_progress', '--no-start', input=brief + comparison)


def dispatch_experiment(child, request):
    repo = main_root()
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    with dispatch_lock(common, child['id']):
        review = cli('issue', 'get', child['id'])
        state = config_ref(review, 'sop.' + SPLIT) or {}
        if review['assignee_id'] != request['delegator_id'] or review['status'] not in ('backlog', 'in_progress'):
            return
        if review['status'] == 'backlog':
            prepare(review, request, repo, common, state)
        if state.get('status') != 'develop' or state.get('questionnaire', {}).get('forwarded_comment_id'):
            return
    run('multica', 'sop', 'run', SPLIT, '--issue', child['id'], cwd=repo)
