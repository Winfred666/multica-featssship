"""Compile standalone packages from repository-owned procedures."""
import json
from pathlib import Path
import shutil
from exp_layout import EXP_PROMPT
from featssship import git, run
from project_python import main_root

ROOT = Path(__file__).resolve().parent
DELEGATION = ROOT / 'delegation' if (ROOT / 'delegation').is_dir() else ROOT.parent / 'delegation'
SOURCES = {'installation': ROOT, 'delegation': DELEGATION / 'normal',
           'feature': DELEGATION / 'normal/dev-rev',
           'split-feature': DELEGATION / 'split/devrev_split'}
SEPARATE_CHECKOUTS = 'Use separate Git checkouts for featssship source and target MAIN.'
ENGINE_FILES = ('wrapper.py', 'sop.py', 'monitor.py', 'common.py')


def declared_name(path):
    return next(line[6:] for line in path.read_text().splitlines() if line.startswith('name: '))


def skill_name(role):
    return declared_name(SOURCES[role] / 'SKILL.md')


def bundles(project_id, config, *, installed=None):
    folder = skill_name('delegation')
    if installed:
        legacy = folder + '-' + project_id[:8]
        if (installed / legacy / 'SKILL.md').is_file():
            folder = legacy
    workflows = {'delegation': (folder, config.get('delegation_sop', folder))}
    for role in ('feature', 'split-feature'):
        name = skill_name(role)
        workflows[role] = (name, name)
    return workflows


def main_guide(path):
    intro, heading, section = path.read_text().partition('## Before dispatching EXP\n\n')
    if heading:
        intro = intro.replace('Only a human can\nconfirm.', 'An external respondent can confirm the batch.')
        _, separator, tail = section.rpartition('\n\n')
        path.write_text(intro + heading + EXP_PROMPT + separator + tail)


def build(role, destination, *, name=None, settings=None):
    if role not in SOURCES:
        raise ValueError('Unknown bundle: ' + role)
    source = SOURCES[role]
    destination = Path(destination)
    if role == 'installation' and destination.parent.resolve() == (ROOT.parent / '.agents/skills').resolve():
        raise ValueError(SEPARATE_CHECKOUTS)
    if role == 'installation' and destination.parent.parts[-2:] == ('.agents', 'skills'):
        from guardrails import preflight
        repo = main_root(destination.resolve().parents[2])
        if settings is None:
            settings = dict(repository=git(repo, 'config', '--default', '', '--get', 'remote.origin.url'))
        preflight(repo, settings)
    destination.mkdir(parents=True, exist_ok=True)
    for filename in ('config.json', 'directions.py', 'featssship.py', 'thread.py', 'exp_layout.py', 'exp_sandbox.py',
                     'project_python.py'):
        if filename == 'config.json' and (destination / filename).exists():
            continue
        shutil.copyfile(ROOT / filename, destination / filename)
    for filename in ('controller.py', 'SKILL.md'):
        shutil.copyfile(source / filename, destination / filename)
    if (source / 'PROJECT.md').is_file():
        shutil.copyfile(source / 'PROJECT.md', destination / 'PROJECT.md')
    else:
        (destination / 'PROJECT.md').unlink(missing_ok=True)
    if role == 'delegation':
        main_guide(destination / 'SKILL.md')
        for filename in ('batch.py', 'github_issue.py', 'experiment.py', 'environment.py'):
            shutil.copyfile(DELEGATION / 'common' / filename, destination / filename)
    elif role == 'installation':
        from guardrails import POLICY, SOURCE
        (destination / POLICY.parent).mkdir(exist_ok=True)
        shutil.copyfile(SOURCE, destination / POLICY)
        for filename in ('install.py', 'packages.py', 'role_tools.py', 'guardrails.py', 'stage.py', 'upgrade.py', 'uninstall.py'):
            shutil.copyfile(source / filename, destination / filename)
        if (ROOT.parent / '.git').exists():
            (destination / 'source.json').write_text(json.dumps({'path': str(ROOT.parent)}))
        shutil.copytree(DELEGATION, destination / 'delegation', dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('__pycache__'))
        main_guide(destination / 'delegation/normal/SKILL.md')
        for old in ('common/router.py', 'split/controller.py', 'split/SKILL.md',
                    'normal/dev-rev/review.html', 'normal/dev-rev/review_html.py'):
            (destination / 'delegation' / old).unlink(missing_ok=True)
        for old in (destination / 'delegation', destination / 'delegation/dev-rev'):
            for filename in ('SKILL.md', 'controller.py', 'featssship.py', 'github_issue.py', 'config.json'):
                (old / filename).unlink(missing_ok=True)
    elif role == 'feature':
        shutil.copyfile(source / 'integration.py', destination / 'integration.py')
    elif role == 'split-feature':
        for filename in ('score.py', 'adoption.py'):
            shutil.copyfile(source / filename, destination / filename)
    if role in ('installation', 'split-feature'):
        (destination / 'public_score.py').unlink(missing_ok=True)
    for filename in (*ENGINE_FILES, 'DEBUG.md', 'entry.py', 'commit_report.py', 'installation.json'):
        (destination / filename).unlink(missing_ok=True)
    if role in ('feature', 'split-feature'):
        for filename in ('shipping.py', 'review_flow.py', 'diff_report.py'):
            shutil.copyfile(SOURCES['feature'] / filename, destination / filename)
        for old in ('github_issue.py', 'review_html.py', 'review.html'):
            (destination / old).unlink(missing_ok=True)
    for obsolete in (destination / 'roles').glob('*-debug.md'):
        obsolete.unlink()
    if name:
        path = destination / 'SKILL.md'
        lines = path.read_text().splitlines()
        original = next(line[6:] for line in lines if line.startswith('name: '))
        path.write_text('\n'.join('name: ' + name if line.startswith('name:') else line for line in lines).replace(
            'multica sop run ' + original, 'multica sop run ' + name) + '\n')
    run('multica', 'sop', 'dev', 'validate', str(destination))
    return destination
