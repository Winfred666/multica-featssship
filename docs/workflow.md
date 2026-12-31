# Workflow controllers

- [Install](../installation/controller.py)
- [MAIN](../delegation/normal/controller.py)
- [DEV](../delegation/normal/dev-rev/controller.py)
- [Split EXP](../delegation/split/devrev_split/controller.py)

See [MAIN’s benchmark setup](../delegation/normal/SKILL.md#before-dispatching-exp).

## Private evaluation boundary

A task credential does not isolate files. Agents sharing a Unix UID can read
each other’s files even with mode 0600. Keep hidden inputs, checks, logs and
results inaccessible to the Developer and candidate code. Never put them in
shared settings, issue comments or SoP state.

If private setup fails or the benchmark returns no score, the attempt count
stays unchanged. After repair, retry the same question on the pinned commit.
Keep the rules, data and solution unchanged. If the fault persists, report it
without private details and leave the question pending.
