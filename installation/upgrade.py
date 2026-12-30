"""Sync upstream and redeploy the workflows with rollback on failure."""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from featssship import active_pair, check_active, git, lock_installation, run
from install import launch
from project_python import main_root
from packages import ROOT, SEPARATE_CHECKOUTS, bundles, skill_name

INSTALLER = skill_name('installation')
SKILLS = Path('.agents/skills')


def checkouts(context):
    if ROOT == Path.cwd() / 'installation' and context['args'].event == 'update':
        issue, state = context['issue'], context['state']
        target = Path(state['target'])
        pair = json.loads(active_pair(target, issue['project_id']).read_text())
        if (pair['install'], pair['main'], pair['target']) != (issue['id'], state['main_issue_id'], str(target)):
            raise ValueError('The saved checkout does not belong to this Install and MAIN pair.')
        os.chdir(target)
    repo = main_root('.')
    origin = repo / SKILLS / INSTALLER / 'source.json'
    source = Path(json.loads(origin.read_text())['path']).resolve() if origin.is_file() else None
    if source == repo:
        raise ValueError(SEPARATE_CHECKOUTS)
    workspace = os.getenv('MULTICA_TASK_WORKSPACES_ROOT')
    roots = [repo, source] if source else [repo]
    if Path.cwd() != repo or (workspace and any(root.is_relative_to(Path(workspace).resolve()) for root in roots)):
        raise ValueError('Run from the shared MAIN root with both checkouts outside Multica task workspaces.')
    context.update(repo=repo, source=source)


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


@contextmanager
def sync(context, prepare):
    repo, source = context['repo'], context['source']
    project, main_id = context['issue']['project_id'], context['state'].get('main_issue_id')
    path = active_pair(repo, project)
    skills = repo / SKILLS
    scratch = path.with_suffix('.merge')
    with lock_installation(repo, project, switching=True), TemporaryDirectory(dir=path.parent) as backup, ExitStack() as undo:
        check_active(context['issue'], 'install')
        resources = undo.enter_context(ExitStack())
        if not source:
            if not (ROOT.parent / '.git').exists():
                raise ValueError('Rebuild the installer from a separate featsship source checkout.')
            source = context['source'] = path.with_suffix('.source')
            if not source.is_dir():
                git(repo, 'clone', '--no-local', str(ROOT.parent), str(source))
        merge(source, scratch, undo)
        config, issue, main = prepare()
        names = [(INSTALLER, INSTALLER), *bundles(project, config, installed=skills).values()]
        for folder, _ in names:
            live = skills / folder
            if live.exists():
                saved = shutil.copytree(live, Path(backup) / folder, symlinks=True)
                undo.callback(saved.rename, live)
            undo.callback(shutil.rmtree, live, ignore_errors=True)
        if context['previous']:
            resources.callback(launch, repo, ROOT / 'install.py', context['previous'], context['issue_id'], main_id, '--restore')
        launch(repo, source / 'installation/install.py', config, issue, main)
        discovered = {row['name']: Path(row['path']) for row in json.loads(run('multica', 'sop', 'list', cwd=repo))}
        for folder, name in names:
            if discovered.get(name) != skills / folder:
                raise ValueError(f'{name} must load from {skills / folder}, got {discovered.get(name)}')
            run('multica', 'sop', 'dev', 'validate', str(skills / folder))
        yield issue, main, undo
        if scratch.exists():
            git(source, 'worktree', 'remove', str(scratch))
        undo.pop_all()
