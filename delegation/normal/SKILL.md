---
name: multica-featssship
description: Draft a batch for outer approval.
metadata: {sop: symbolic}
---

Inputs: a batch request in MAIN DEV: and optional `--config '{"issues":[{}]}'`.
Dev defaults to `manual: true`. Preserve explicit installation or item overrides
when setting the initial child label. After dispatch, the DEV child’s `manual`
label determines whether human approval is required. Use `review_question_profile`
only to override the question preset. Do not copy preset or direction questions
into the draft.

Give each issue an action or `kind: action`. MAIN writes `kind(direction): action`
to both `issues` and `resolved`, defaulting to `feat` and the short name in words.
Use that exact subject for the DEV title and commit. Only EXP issue titles add `dev-` or `rev-`.

From the target repository in MAIN DEV:, run
`multica sop run multica-featssship --thread <request UUID>`.
Confirmation resolves Git from this installed bundle's target checkout, even
when the callback's saved workdir is MAIN's task context. One confirmation from
an authorized external respondent at [`outer_decide`](./controller.py) covers
the entire batch. MAIN cannot confirm its own batch. Retrying the approved
batch reuses saved children.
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

For each EXP child, independently choose a row from `bench_solution_maps.json`
and copy its `benchmark_dev`, `benchmark_rev` and `solution` into that child’s
`experiment`. Children in the same batch may use different rows.

Dispatch derives each variant path from the child’s name and checks connectivity
offline with `BENCH_DEBUG=1`. The callback scores the candidate. MAIN must obtain
human approval before integrating any EXP candidate.

Only on request for a new benchmark or GT + baseline script, delegate once
as normal `bench_anchor` DEV. Point `request` to the absolute path of
`.agents/skills/multica-featssship-installation/delegation/bench-anchor/SKILL.md`
in MAIN.
For EXP variants, tailor the [mutation_recipe](./PROJECT.md#mutation-recipe) in `request`.
