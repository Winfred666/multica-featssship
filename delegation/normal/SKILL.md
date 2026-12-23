---
name: multica-featssship
description: Draft a batch for outer approval.
metadata: {sop: symbolic}
---

Inputs: a batch request in MAIN DEV: and optional `--config '{"issues":[{}]}'`.
Dev defaults to `manual: true`. Preserve explicit installation or item overrides
when setting the initial child label. After dispatch, only the child’s `manual`
label controls human approval. Use `review_question_profile` only to override the
question preset. Do not copy preset or direction questions into the draft.

Give each issue an action or `kind: action`. MAIN writes `kind(direction): action`
to both `issues` and `resolved`, defaulting to `feat` and the short name in words.
Use that exact subject for the DEV title and commit. Only EXP issue titles add `dev-` or `rev-`.

From the target repository in MAIN DEV:, run
`multica sop run multica-featssship --thread <request UUID>`.
Confirmation resolves Git from this installed bundle's target checkout, even
when the callback's saved workdir is MAIN's task context. Only a human can
confirm. Retrying the approved batch reuses saved children.
The SoP state owns the active batch; a leftover checkpoint cannot block a new
draft. Successful dispatch clears progress and keeps child configuration
references. Later `--help` shows this guide; start the next draft with `--thread <request UUID>` and optional `--config`.

In `edit`, choose `hotpatch` only when the user explicitly requests
a hot patch/fixture, direct patch/fixture or quick patch/fixture. Describing it does not invoke it.

Edit the shown JSON offline and run the returned `refresh --config-file PATH`
command to publish it. On first publication and edits,
reply in one short paragraph naming only fields changed in this draft and linking
the current full config. Do not repeat unchanged settings or questions.

## Before dispatching EXP

MAIN delegates setup and never runs the private benchmark.

- **EXP lacks Reviewer benchmark driver**. Delegate a reviewed DEV to select
  the authorized dataset and implement the driver under `benchmark/scripts/rev/`
  using the example below. Keep private data, checks and results locked in
  `benchmark/{data,scripts,results}/rev/`.
- **EXP lacks Developer baseline**. Delegate a separate reviewed DEV to adapt
  a licensed reference with attribution or write a minimal runnable baseline
  under `solution/<module>/baseline/`. Include a public self-check under
  `benchmark/scripts/dev/` using only `benchmark/data/dev/`.

Wait for all missing prerequisites to land on the parent branch. Before dispatch,
verify that `experiment.test_entry` points to the committed driver file and
`experiment.solution_template` to the committed, runnable baseline directory.
Check that the driver and baseline agree on the entry filename, invocation and
pass criteria.

EXP-Rev’s `measure` passes the absolute submitted solution directory as `argv[1]`.
For `benchmark/scripts/rev/check.py`, replace `solve.py` with the expected entry
and adapt `project_runner` to the project’s isolated runner. Exit 0 only on pass.

```python
import sys
from pathlib import Path
from project_runner import run_isolated

entry = Path(sys.argv[1]) / "solve.py"
if not entry.is_file():
    raise SystemExit(1)
raise SystemExit(0 if run_isolated(entry).passed else 1)
```
