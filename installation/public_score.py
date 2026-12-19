"""Measure trusted public projects without access to private evaluation inputs."""
import os
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory

from featssship import git, run
from score import evaluate as private_evaluate, numeric_score


def evaluate(context):
    command = context['binding']['test_command'].strip()
    if command == 'evaluate.py':
        return private_evaluate(context)
    state = context['state']
    if state.get('evaluation_attempted'):
        raise ValueError('Evaluation already attempted. No rerun is permitted.')
    with TemporaryDirectory(prefix='public-score-') as directory:
        candidate = Path(directory) / 'candidate'
        candidate.mkdir()
        archive = Path(directory) / 'candidate.tar'
        git(state['worktree'], 'archive', '--format=tar', '--output=' + str(archive), state['commit'])
        run('tar', '-xf', str(archive), cwd=candidate)
        state['evaluation_attempted'] = True
        context['save_state']()
        result = subprocess.run(shlex.split(command), cwd=candidate, text=True, capture_output=True,
                                env={'PATH': os.environ['PATH'], 'HOME': directory})
        if result.returncode:
            raise ValueError(f'Public scorer failed (exit {result.returncode}). No rerun is permitted.')
        try:
            state['score'] = numeric_score(result.stdout.rstrip().split('\n')[-1])
        except (ValueError, OverflowError):
            raise ValueError('Public scorer must end with a finite JSON score. No rerun is permitted.') from None
        context['save_state']()
