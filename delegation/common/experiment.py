"""Dispatch a Reviewer-owned experiment child."""
from pathlib import Path
from featssship import cli, comment, git


def exp_label(issue_id):
    labels = cli('label', 'list')
    labels = labels.get('labels', []) if isinstance(labels, dict) else labels
    label = next((row for row in labels if row['name'] == 'exp'), None)
    label = label or cli('label', 'create', '--name', 'exp', '--color', '#8b5cf6')
    cli('issue', 'label', 'add', issue_id, label['id'])


def dispatch_experiment(child, request):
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
