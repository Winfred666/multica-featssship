# Optional EXP mutation tools

MAIN, append only the selected bullets to each EXP child’s existing
`issues[].request` (the Developer brief). Choose either, both or neither.
These options stay within `develop` and add no states or settings.

```markdown
- When a rejected submission returns to develop, ask **Community Researcher** one public question for relevant papers or an alternative approach. Share only public details. Test one change from the answer against its parent on the same DEV cases.
- From round one, use [ShinkaEvolve](https://github.com/SakanaAI/ShinkaEvolve) outside Git in your Developer workspace with public DEV inputs only. Keep a local tree of parents, hypotheses, changes, DEV scores and authorized REV scores (otherwise only the returned outcome). Branch from an earlier parent to try a different mechanism after a miss.
```

## ShinkaEvolve in round one

Start in a fresh directory outside Git in the Developer workspace. Use Python
3.10+ and an approved model within budget. The example assumes `gpt-5-mini`
access via `OPENAI_API_KEY` in the environment.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install shinka-evolve==0.0.8
```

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

## Choose the next mutation

Compare `round1/gen_1/main.py` with the seed. Keep the tree outside Git and
model prompts. Log each REV score explicitly released to Developer (P1 and P2
in this fictional example). Otherwise copy only the returned outcome. Never
retrieve private inputs, logs or scores.

```text
Parent → child   Hypothesis                 Change              DEV    REV
Root A           Nearest pairs suffice      Greedy matching     0.72   Unsubmitted
├─ A → B         Weak pairs hurt accuracy   Raise cutoff        0.76   Target missed
└─ A → C         Early picks block matches  Global assignment   0.84   P1 0.81, P2 0.78
```

B improved DEV but missed on REV. If MAIN selected Community Researcher,
ask “Which papers address greedy matching that blocks better pairs?” If the
answer suggests global assignment, test it in C from A. Stop tuning B’s cutoff.

Bring only the chosen change into the scoped variant. Run the DEV issue’s
public check, commit and answer `candidate_ready`. The callback runs
`benchmark_rev` privately. Reviewer starts on a pass or when scored misses reach
`experiment.max_attempts`. Only MAIN integrates after human approval.
