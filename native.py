"""Read Orca's records directly. No task registry or daemon."""
import json
import os
import subprocess
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def encode(value):
    return json.dumps(value, allow_nan=False, separators=(',', ':'))


def orca(*args, full=False, environment='local'):
    default = 'orca-ide' if sys.platform.startswith('linux') and not os.getenv('ORCA_TERMINAL_HANDLE') else 'orca'
    cli = os.environ.get('ORCA_CLI_COMMAND', default)
    cmd = [cli, *args, '--environment', environment, '--json']
    if full:
        cmd.append('--full')
    reply = json.loads(subprocess.run(cmd, text=True, stdout=subprocess.PIPE).stdout)
    require(reply['ok'], reply.get('error'))
    return reply['result']


def native(action, *args):
    return orca('orchestration', action, *args, full=True)


def form(task):
    return json.loads(task['spec'])


class Run:
    def __init__(self):
        self.id = native('run-current')['run']['id']
        rows = native('task-list', '--run', self.id)['tasks']
        self.tasks = {t['id']: t for t in rows}
        self.gates = native('gate-list', '--run', self.id)['gates']

    def task(self, title, spec, deps=()):
        rows = [t for t in self.tasks.values() if t['task_title'] == title]
        if rows:
            require(len(rows) == 1 and form(rows[0]) == spec and json.loads(rows[0]['deps']) == list(deps),
                    'Task key already used. Resume the original or request an edit.')
            return rows[0]
        return native('task-create', '--run', self.id, '--task-title', title,
                      '--spec', encode(spec), '--deps', encode(deps))['task']

    def gate(self, task, question):
        rows = [g for g in self.gates if g['task_id'] == task['id']]
        if not rows:
            require(task['status'] not in ('completed', 'failed', 'dispatched'), 'Too late to add a gate')
            return native('gate-create', '--task', task['id'], '--question', question)['gate']
        require(len(rows) == 1, 'Inspect additional gates before proceeding')
        return rows[0]

    def decision(self, task, choice, evidence):
        gate, = [g for g in self.gates if g['task_id'] == task['id']]
        require(isinstance(evidence, str) and evidence.strip(), 'Supply decision provenance')
        if not evidence.startswith('ctx_'):
            proof = json.loads(evidence)
            require(proof['task'] == task['id'] and proof['decision'] == choice and
                    all(isinstance(proof[k], str) and proof[k].strip() for k in ('human', 'source', 'quote')),
                    'Require the witnessed human decision and its exact source')
            evidence = proof
        else:
            require(form(task)['kind'] == 'land' and not form(task)['request']['manual']
                    and evidence == form(task)['approved_by'], 'No automated confirmation')
        value = dict(task=task['id'], decision=choice, evidence=evidence)
        if gate['status'] == 'pending':
            native('gate-resolve', '--id', gate['id'], '--resolution', encode(value))
        else:
            require(json.loads(gate['resolution']) == value, 'Gate decision differs; do not replay')
        return value

    def finish(self, task, value, status='completed'):
        if task['status'] in ('completed', 'failed'):
            require(task['status'] == status and json.loads(task['result']) == value, 'Different outcome')
        else:
            native('task-update', '--run', self.id, '--id', task['id'], '--status', status, '--result', encode(value))
        return value

    def confirmed(self, key):
        task = self.tasks[key]
        gate, = [g for g in self.gates if g['task_id'] == key]
        require(task['status'] == 'completed' and gate['status'] == 'resolved', 'Await confirmation')
        receipt = json.loads(gate['resolution'])
        require(receipt == json.loads(task['result']) and receipt['task'] == key
                and receipt['decision'] == 'confirm' and receipt['evidence'], 'Not confirmed')
        return form(task)

    def start(self, task, workspace, agent):
        if task['status'] != 'ready':
            return {key: task[key] for key in ('id', 'status')}
        return orca('orchestration', 'worker-start', '--run', self.id, '--task', task['id'],
                    '--worktree', 'id:' + workspace, '--agent', agent)

    def report(self, key, kind, agent, workspace):
        task = self.tasks[key]
        require(task['status'] == 'completed' and form(task)['kind'] == kind, 'Wrong or unfinished task')
        message = json.loads(task['result'])
        dispatch = native('dispatch-show', '--task', key)['dispatch']
        record = native('worker-show', '--dispatch', dispatch['id'])
        dispatch = record['dispatch']
        worker, sender = record['worker'], dispatch['assigneeHandle']
        require(dispatch['runId'] == self.id and dispatch['taskId'] == key
                and dispatch['id'] == worker['dispatchId']
                and dispatch['status'] == 'completed' and worker['state'] == 'succeeded'
                and worker['worktreeId'] == workspace and worker['startOptions']['agent'] == agent
                and message['provenance'] == 'worker_report' and message['outcome'] == 'succeeded'
                and message['messageId'] and sender == message['reportedBy'] == message['completedBy']
                and sender != task['created_by_terminal_handle'] and dispatch['processIncarnation'],
                'Require the supervised worker’s own successful report')
        return dispatch, json.loads(message['body'])
