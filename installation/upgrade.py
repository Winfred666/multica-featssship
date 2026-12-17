"""Upgrade the persistent installer and redeploy through the installation script."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from featssship import active_pair, check_active, check_repo, cli, config_ref, git, lock_installation, repo_root, run
from install import bundles, project_hooks
from packages import SEPARATE_CHECKOUTS, skill_name

INSTALLER = skill_name('installation')
SKILLS = Path('.agents/skills')


def checkouts(context):
    repo = repo_root()
    origin = repo / SKILLS / INSTALLER / 'source.json'
    source = Path(json.loads(origin.read_text())['path']).resolve() if origin.is_file() else None
    if source == repo:
        raise ValueError(SEPARATE_CHECKOUTS)
    workspace = os.getenv('MULTICA_TASK_WORKSPACES_ROOT')
    roots = [repo, source] if source else [repo]
    if Path.cwd() != repo or (workspace and any(root.is_relative_to(Path(workspace).resolve()) for root in roots)):
        raise ValueError('Run from the shared MAIN root with both checkouts outside Multica task workspaces.')
    context.update(repo=repo, source=source)


def installed_options(context):
    if not context['source']:
        return ('update',)
    if not active_pair(context['repo'], context['issue']['project_id']).is_file():
        return ('bootstrap',)
    return ('update', 'upgrade', 'next_stage')


def bind(context, issue, main_id):
    repo, source = context['repo'], context['source']
    if not source:
        return
    path = active_pair(repo, issue['project_id'])
    path.parent.mkdir(parents=True, exist_ok=True)
    link = active_pair(source, issue['project_id'])
    if link.resolve() != path:
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(path)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(dict(install=issue['id'], main=main_id, target=str(repo), source=str(source))))
    temporary.replace(path)


def merge(source, scratch, undo):
    remote = 'upstream' if 'upstream' in git(source, 'remote').splitlines() else 'origin'
    before = git(source, 'rev-parse', 'HEAD')
    location = source
    try:
        git(source, 'fetch', remote, 'main')
        tip = git(source, 'rev-parse', 'FETCH_HEAD')
        if git(source, 'merge-base', before, tip) not in (before, tip) and not scratch.exists():
            git(source, 'worktree', 'add', '--detach', str(scratch), before)
        if scratch.exists():
            location = scratch
            if Path(git(scratch, 'rev-parse', '--path-format=absolute', '--git-path', 'MERGE_HEAD')).exists():
                git(scratch, 'commit', '--no-edit')
            git(scratch, 'merge', '--no-edit', before)
            git(scratch, 'merge', '--no-edit', tip)
            tip = git(scratch, 'rev-parse', 'HEAD')
        location = source
        git(source, 'merge', '--ff-only', '--no-overwrite-ignore', tip)
    except ValueError as error:
        raise ValueError(f'{location}: {error}') from error
    if before != tip and git(source, 'rev-parse', 'HEAD') == tip:
        undo.callback(restore, source, tip, before)


def restore(source, tip, before):
    if git(source, 'rev-parse', 'HEAD') != tip:
        raise ValueError(f'{source} advanced during installation. Preserve the new HEAD.')
    git(source, 'read-tree', '-m', '-u', tip, before)
    git(source, 'update-ref', 'HEAD', before, tip)


def restore_resources(repo, config, installer, main):
    hooks = project_hooks(config, repo / SKILLS / INSTALLER)
    if hooks:
        hooks.install(repo, dict(config, install_issue_id=installer, main_issue_id=main))


def upgrade(args, context, renew=None):
    """```dot
    digraph upgrade { bootstrap [label="Bootstrap?", shape=diamond];
        bootstrap -> idle [label="yes"]; bootstrap -> merge [label="no"];
        idle [label="Check MAIN is idle"]; merge [label="Merge upstream"];
        idle -> installer; merge -> installer; installer -> verify; }
    ```"""
    repo, source = context['repo'], context['source']
    bootstrap = args.event == 'bootstrap'
    issue, config = context['issue'], context['config']
    project, main_id = issue['project_id'], context['state']['main_issue_id']
    path = active_pair(repo, project)
    skills = repo / SKILLS
    scratch = path.with_suffix('.merge')
    with lock_installation(repo, project, switching=True), TemporaryDirectory(dir=path.parent) as backup, ExitStack() as undo:
        check_active(issue, 'install')
        check_repo(repo, config, parent=True)
        resources = undo.enter_context(ExitStack())
        if bootstrap:
            if cli('issue', 'runs', main_id, '--active'):
                raise context['error']('invalid_input', 'Wait for MAIN runs to finish before bootstrap.')
        elif not path.is_file():
            raise ValueError('Pause MAIN and bootstrap the existing installation before renewal.')
        else:
            merge(source, scratch, undo)
        if renew:
            config, issue, main = renew()
        else:
            main = cli('issue', 'get', main_id)
        names = [(INSTALLER, INSTALLER), *bundles(project, config).values()]
        for folder, _ in names:
            live = skills / folder
            saved = shutil.copytree(live, Path(backup) / folder, symlinks=True)
            undo.callback(saved.rename, live)
            undo.callback(live.rename, Path(backup) / (folder + '.failed'))
        resources.callback(restore_resources, repo, context['config'], context['issue_id'], main_id)
        run(sys.executable, str(source / 'installation/install.py'), cwd=repo, input=json.dumps([config, issue, main]))
        discovered = {row['name']: Path(row['path']) for row in json.loads(run('multica', 'sop', 'list', cwd=repo))}
        for folder, name in names:
            if discovered.get(name) != skills / folder:
                raise ValueError(f'{name} must load from {skills / folder}, got {discovered.get(name)}')
            run('multica', 'sop', 'dev', 'validate', str(skills / folder))
        if renew:
            if config_ref(cli('issue', 'get', main['id'])) != config_ref(issue):
                raise ValueError('Successor MAIN does not use the new Install settings.')
            bind(context, issue, main['id'])
            undo.callback(bind, context, context['issue'], main_id)
            result = json.loads(run('multica', 'sop', 'run', INSTALLER, '--issue', issue['id'], cwd=repo))
            if result['status'] != 'finished':
                raise ValueError('The new Install did not load its retained workflow.')
        elif bootstrap:
            bind(context, issue, main_id)
        if not bootstrap and scratch.exists():
            git(source, 'worktree', 'remove', str(scratch))
        undo.pop_all()
