# Mutation recipe

MAIN tailors `mutation_recipe` in each EXP `issues[].request`. DEV follows
required steps in order every round, including retries. Hints are optional.

```text
mutation_recipe
1. required  Pick a parent and diagnose one error on public DEV cases.
2. hint      Ask Community Researcher a public question about alternatives.
3. required  Test one change on the same cases and log the result with its parent.
```

## ShinkaEvolve in round one

If MAIN selects [ShinkaEvolve](https://github.com/SakanaAI/ShinkaEvolve),
use public DEV inputs outside Git and MAIN’s EXP environment with
`shinka-evolve==0.0.8`. Use an approved model within budget. Keep API access
in the trusted client. Name each mutation, e.g. `<NAME>higher_cutoff</NAME>`.
The tooltip shows `unnamed` if `metadata.patch_name` is missing or empty.

Publish one comparison PDF per variant, including failures, using
`typst-daily-report` when available. Use “variant name + project” as the sole
project name. Lead with the outcome, show DEV scores and compare GT, baseline
and variant side by side. Highlight changes from the parent in a D2 pipeline
linked to source revisions. Explain terms and cite inspirations in an appendix.
Link the OpenList preview from the local tree and DEV issue. Skip attachments.

Follow the [task template](https://github.com/SakanaAI/ShinkaEvolve/blob/v0.0.8/skills/shinka-setup/SKILL.md).
In `initial.py`, wrap only the mutable part of the public baseline in
`# EVOLVE-BLOCK-START` and `# EVOLVE-BLOCK-END`. In `evaluate.py`, score the
supplied program on fixed public DEV cases with `run_shinka_eval`. Return a
`combined_score` to maximize. Check the seed first.

```sh
python evaluate.py --program_path initial.py --results_dir check
```

If `check/correct.json` reports success and `check/metrics.json` matches the
baseline, try one mutation. The seed counts as generation zero.

```sh
shinka_run --task-dir . --results_dir round1 --num_generations 2 \
  --set 'evo.llm_models=["gpt-5-mini"]' --set evo.embedding_model=none
```

## Trace each variant

In `evaluate.py`, reserve a stable OpenList preview URL (`report_url`) for each
variant before evaluation. Include it in `aggregate_metrics_fn`’s top-level
`text_feedback` string alongside `combined_score`. Syntax errors, failed imports,
missing functions and runtime errors can [skip aggregation](https://github.com/SakanaAI/ShinkaEvolve/blob/v0.0.8/shinka/core/wrap_eval.py#L448-L464).
Immediately after the template’s `metrics, correct, err = run_shinka_eval(...)`,
restore missing feedback while preserving the original verdict and error.

```python
from shinka.core.wrap_eval import save_json_results

if not metrics.get("text_feedback"):
    metrics["text_feedback"] = report_url
    save_json_results(results_dir, metrics, correct, err)
```

The [viewer](https://github.com/SakanaAI/ShinkaEvolve/blob/v0.0.8/shinka/webui/viz_tree.html#L5828-L5832)
displays it as plain text. Publish the PDF at that URL after scoring and
verify the preview and source links. Keep credentials and private REV data
out of the URL, feedback and report.

For variant B below, use “Higher cutoff + Matching” as the project name. Highlight the
cutoff stage and link its label to the saved DEV code. If the D2 print
profile excludes links, put a clickable source key beside the diagram,
using the same stage IDs.

## Choose the next mutation

Compare `round1/gen_1/main.py` with the seed. Keep the tree outside Git and
model prompts. Log each REV score explicitly released to Developer (P1 and P2
in this fictional example). Otherwise copy only the returned outcome. Never
retrieve private inputs, logs or scores.

```text
Parent → child               Hypothesis                 DEV    REV
Root A: greedy matching      Nearest pairs suffice      0.72   Unsubmitted
├─ A → B: higher cutoff      Weak pairs hurt accuracy   0.76   Target missed
└─ A → C: global assignment  Early picks block matches  0.84   P1 0.81, P2 0.78
```

B improved DEV but missed on REV. If MAIN selected Community Researcher,
ask “Which papers address greedy matching that blocks better pairs?” If the
answer suggests global assignment, test it in C from A. Stop tuning B’s cutoff.

Bring only the chosen change into the scoped variant. Run the DEV issue’s
public check, commit and answer `candidate_ready`. The callback runs
`benchmark_rev` privately. Reviewer starts on a pass or when scored misses reach
`experiment.max_attempts`. Only MAIN integrates after human approval.
