"""Private evaluation runs only inside the operator-provisioned Reviewer account."""
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from environment import git
from native import encode, orca, require

POLICY = Path('/etc/orca-featssship/evaluation.json')


def runtime():
    return orca('status')['runtime']['runtimeId']


def candidate(run, dev, item, spec, submission):
    commit = submission['revision']
    for field in ('visual', 'pipeline'):
        path = submission[field]
        entry = git('.', 'ls-tree', commit, '--', ':(literal)' + path)
        require(entry.startswith(('100644 blob ', '100755 blob ')) and
                int(git('.', 'cat-file', '-s', commit + ':' + path)) > 0, 'Require committed pipeline and image')
    require(Path(submission['visual']).suffix.lower() in ('.png', '.jpg', '.jpeg', '.svg', '.webp')
            and submission['visual'] != submission['pipeline'], 'Require distinct visual')
    require(item['evaluation']['runtime'] != runtime() and os.getuid() != 0, 'Require account isolation')
    task = run.task(spec['owner'] + ' evaluate', dict(
        kind='evaluate', batch=spec['batch'], name=spec['name'], developer=dev, revision=commit,
        developer_runtime=runtime(), developer_uid=os.getuid(), direction=item['direction'],
        reviewer_runtime=item['evaluation']['runtime'],
        pipeline=submission['pipeline'], visual=submission['visual'], questions=item['questions'],
        instruction='Only on the provisioned private Reviewer runtime. Inspect candidate, pipeline and visual. '
                    'Use the trusted installed score.py once with this task ID and your review. '
                    'Report its JSON score and review only. No integration.'), [dev])
    return dict(task=task['id'], placement='Operator must verify separate accounts before dispatch')


def numeric_score(output):
    result = json.loads(output)
    value = result.get('score') if isinstance(result, dict) else None
    require(isinstance(result, dict) and set(result) == {'score'} and type(value) in (int, float)
            and math.isfinite(value), 'Invalid score')
    return value


def private_evaluator(task, data):
    for path in (POLICY.parent, POLICY):
        info = path.lstat()
        require(info.st_uid == 0 and not info.st_mode & 0o022 and not path.is_symlink(), 'Untrusted policy')
    policy = json.loads(POLICY.read_text())
    uid = os.geteuid()
    require(uid == os.getuid() == policy['reviewer_uid'] != 0 and
            data['developer_uid'] == policy['developer_uid'] not in (0, uid) and
            data['developer_runtime'] == policy['developer_runtime'] != policy['reviewer_runtime'] == data['reviewer_runtime'] == runtime(),
            'Dedicated unprivileged accounts and distinct runtimes required')
    require(policy['tasks'][task] == [data['developer'], data['direction'], data['revision']]
            and data['kind'] == 'evaluate', 'Not authorized for this candidate')
    directory = Path(policy['evaluators'][data['direction']]).resolve(strict=True)
    info = directory.stat()
    require(info.st_uid == uid and stat.S_IMODE(info.st_mode) == 0o700, 'Require private evaluator')
    script = directory / 'evaluate.py'
    info = script.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o022, 'Untrusted evaluator')
    return directory


def evaluate(task, data, review):
    require(re.fullmatch('task_[a-zA-Z0-9]+', task) and review.strip(), 'Need review and task')
    directory = private_evaluator(task, data)
    receipt = directory / (task + '.json')
    if receipt.exists():
        saved = json.loads(receipt.read_text())
        require(saved['revision'] == data['revision'], 'Attempt already consumed')
        return saved['result']
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        candidate = Path(temp, 'candidate.tar')
        with candidate.open('wb') as output:
            subprocess.run(['git', 'archive', '--format=tar', data['revision']], stdout=output,
                           stderr=subprocess.DEVNULL, check=True)
        receipt.touch(mode=0o600, exist_ok=False)
        process = subprocess.run([sys.executable, 'evaluate.py', '--candidate', str(candidate)],
                                 cwd=directory, capture_output=True, check=True)
        result = dict(score=numeric_score(process.stdout), review=review)
        receipt.write_text(encode(dict(revision=data['revision'], result=result)))
        return result


if __name__ == '__main__':
    try:
        key, spec_file, review_text = sys.argv[1:]
        print(encode(evaluate(key, json.loads(Path(spec_file).read_text()), review_text)))
    except Exception:
        sys.exit('Private evaluation unavailable or attempt consumed. No retry or private diagnostics.')
