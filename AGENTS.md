# Developing orca-featssship

Read [README.md](README.md) and [SKILL.md](SKILL.md). Use native Orca execution and Git, not a second workflow store. Keep project configuration, question text, credentials, logs, private paths and run evidence outside version control.

For source changes run `python3 -B -m unittest discover -s tests` and `git diff --check`. Keep tests focused on changed behavior. For delegated work follow the task’s scope and tests. Submit one commit, amend corrections, and never push from a worker. Review is read-only. Do not discard local work, replace hooks or resolve a human decision yourself.
