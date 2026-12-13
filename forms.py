"""Draft private forms; apply one witnessed human decision at a time."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from graphlib import TopologicalSorter

from environment import git
from native import Run, encode, form, orca, require

HERE = Path(__file__).resolve().parent
FILES = ('SKILL.md', 'forms.py', 'native.py', 'ship.py', 'environment.py', 'score.py')
FIELDS = {'manual', 'developer', 'reviewer', 'questions', 'scope', 'test', 'resources', 'profile'}
ITEM = FIELDS | {'title', 'name', 'request', 'needs', 'amends', 'evidence'}
TITLE_TYPES = ('feat', 'fix', 'simplify', 'refactor', 'chore', 'docs', 'test', 'perf', 'style', 'build', 'ci', 'revert', 'delete')


def strings(values):
    return isinstance(values, list) and values and all(isinstance(v, str) and v.strip() for v in values)


def resolve(config, item):
    require(not item.keys() - ITEM, 'Unknown request field')
    match = re.fullmatch(r'([a-z]+)\(([a-z][a-z0-9_-]*)\): \S(?:[^\r\n]*\S)?', item['title'])
    require(match and re.fullmatch('[a-z0-9]+(-[a-z0-9]+)*', item['name']), 'Use type(direction): action and kebab-case name')
    action, direction = match.groups()
    require(action in TITLE_TYPES, 'Allowed title types: ' + ', '.join(TITLE_TYPES))
    require(direction in config['directions'], 'Unknown direction: ' + direction)
    selected = config['directions'][direction]
    options = {k: v for k, v in config.items() if k in FIELDS} | selected | item
    mode = options.get('type', 'dev')
    require(mode in ('dev', 'research', 'exp') and type(options['manual']) is bool, 'Bad mode or approval policy')
    require(strings([options[k] for k in ('developer', 'reviewer', 'request', 'test')]), 'Missing request, worker or test')
    require(strings(options['scope']) and strings(options['questions']), 'Need scope paths and acceptance questions')
    require(all(not Path(p).is_absolute() and '..' not in Path(p).parts for p in options['scope']), 'Repository paths only')
    require(all(k in ('prepare', 'check', 'cleanup') and strings(v)
                for k, v in options.get('resources', {}).items()), 'Resources take argv arrays')
    profiles = config['profiles']
    profile = options.get('profile', 'simplify' if action in ('simplify', 'refactor') else 'minimal')
    require(profile in ('minimal', 'simplify') and not set(profiles.values()).intersection(options['questions']),
            'Select Q1 once, supply Q2 onward verbatim')
    require(mode != 'exp' or (options['test'] == 'evaluate.py' and not options.get('resources')
                              and not item.get('amends') and strings([options['evaluation'][k]
                              for k in ('host', 'workspace', 'runtime')])), 'Experiments require a provisioned Reviewer')
    branch = selected.get('prefix', 'feat/' + direction) + '/' + item['name']
    git('.', 'check-ref-format', '--branch', branch)
    return options | dict(direction=direction, type=mode, branch=branch, profile=profile,
                          questions=[profiles[profile], *options['questions']])


def check_target(config):
    require(config['kind'] == 'install' and Path(git('.', 'rev-parse', '--show-toplevel')) == Path.cwd(),
            'Run at target checkout root')
    require(git('.', 'branch', '--show-current') == config['parent'], 'Wrong target branch')
    repository = config['repository']
    require(re.fullmatch(r'[\w.-]+/[\w.-]+', repository), 'Need owner/repo')
    for flags in ([], ['--push']):
        urls = git('.', 'remote', 'get-url', *flags, '--all', 'origin')
        require(urls.removesuffix('.git') in ('https://github.com/' + repository, 'git@github.com:' + repository),
                'Check GitHub fetch and push origins')
    policy = config['github']
    require(policy['policy'] == 'preserve' and strings([policy['source_checks']]),
            'Inspect hooks first. Reference a trusted plugin or private initialization guide.')
    profiles = config.get('profiles', {})
    require(strings([profiles.get('minimal'), profiles.get('simplify')])
            and profiles['minimal'].strip() != profiles['simplify'].strip(), 'Need distinct minimal and simplify Q1 profiles')
    directions = config['directions']
    require(directions, 'No directions')
    for key, direction in directions.items():
        require(set(direction.get('prerequisites', [])) <= directions.keys(), 'Unknown prerequisite')
        resolve(config, dict(name='probe', title=f'feat({key}): probe', request='probe'))
    list(TopologicalSorter({k: d.get('prerequisites', []) for k, d in directions.items()}).static_order())


def prepare(config):
    check_target(config)
    subprocess.run(['gh', 'repo', 'view', config['repository'], '--json', 'nameWithOwner,visibility,defaultBranchRef'], check=True)
    git('.', 'ls-remote', '--exit-code', 'origin', 'refs/heads/' + config['parent'])
    hooks = Path(git('.', 'rev-parse', '--git-path', 'hooks'))
    print('Preserve hooks:', hooks, [p.name for p in hooks.glob('*') if not p.name.endswith('.sample')])
    print('Check privacy and source using:', config['github']['source_checks'])


def batch(data):
    config = json.loads((HERE / 'install.json').read_text())
    check_target(config)
    workers = {k: v for k, v in data.items() if k not in ('kind', 'items')}
    require(workers.keys() <= {'developer', 'reviewer'}, 'Unknown batch field')
    items = [resolve(config, workers | item) for item in data['items']]
    names = {i['name'] for i in items}
    require(items and len(names) == len(items), 'Use distinct item names')
    graph = {}
    for item in items:
        deps = set(item.get('needs', []))
        for key in item.get('prerequisites', []):
            matches = [i['name'] for i in items if i['direction'] == key]
            if matches:
                deps.update(matches)
            else:
                commit = item.get('evidence', {}).get(key, '')
                require(re.fullmatch('[0-9a-f]{40}', commit), 'Supply published revision for ' + key)
                git('.', 'merge-base', '--is-ancestor', commit, 'origin/' + config['parent'])
        require(deps <= names, 'Unknown item dependency')
        graph[item['name']] = item['needs'] = sorted(deps)
    list(TopologicalSorter(graph).static_order())
    return dict(kind='batch', installation=HERE.name, items=items)


def install(key, config):
    prepare(config)
    orca('worktree', 'current')
    root = Path(git('.', 'rev-parse', '--path-format=absolute', '--git-common-dir')) / 'orca-featssship'
    root.mkdir(mode=0o700, exist_ok=True)
    dest = root / key
    link = Path('.agents/skills/orca-featssship')
    require(not os.path.lexists(link) or (link.is_symlink() and link.resolve().parent == root),
            'Preserve existing unrelated skill')
    require(not git('.', 'ls-files', '--', str(link)), 'Do not overwrite tracked files')
    if not dest.exists():
        with tempfile.TemporaryDirectory(dir=root) as staging:
            for f in FILES:
                shutil.copyfile(HERE / f, Path(staging, f))
            Path(staging, 'install.json').write_text(encode(config))
            Path(staging).rename(dest)
    require(json.loads((dest / 'install.json').read_text()) == config, 'Installation collision')
    link.parent.mkdir(parents=True, exist_ok=True)
    if subprocess.run(['git', 'check-ignore', '-q', str(link)]).returncode:
        with (root.parent / 'info/exclude').open('a') as exclude:
            exclude.write('\n/' + str(link) + '\n')
    with tempfile.TemporaryDirectory(dir=link.parent) as tmp:
        pointer = Path(tmp, 'skill')
        pointer.symlink_to(dest)
        pointer.replace(link)


def draft(run, path, revision):
    data = json.loads(Path(path).read_text())
    if data['kind'] == 'install':
        prepare(data)
    else:
        require(data['kind'] == 'batch', 'Expected install or batch')
        data = batch(data)
    task = run.task('orca-featssship ' + data['kind'] + ' ' + revision, data)
    gate = run.gate(task, 'Confirm ' + task['id'] + ' as shown or request edits?')
    return dict(task=task['id'], gate=gate['id'], form=data)


def decide(run, key, choice, evidence):
    task = run.tasks[key]
    data = form(task)
    require(data['kind'] in ('install', 'batch') and choice in ('confirm', 'edit'), 'Wrong decision')
    if task['status'] == 'completed':
        run.confirmed(key)
        require(choice == 'confirm', 'Already confirmed. Do not edit dispatched work.')
        return json.loads(task['result'])
    receipt = run.decision(task, choice, evidence)
    if choice == 'edit':
        return run.finish(task, receipt, 'failed')
    if data['kind'] == 'install':
        install(key, data)
    return run.finish(task, receipt)


if __name__ == '__main__':
    command, *args = sys.argv[1:]
    print(encode({'draft': draft, 'decide': decide}[command](Run(), *args)))
