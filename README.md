# orca-featssship

Ship one tested commit per request with an independent review. Orca owns the Run, tasks, dispatches, messages and decisions. Git owns the branches, worktrees and published revisions. There is no board, server or background scheduler.

## Install or update

Use Python 3.11+, Git with `merge-tree --merge-base`, authenticated GitHub CLI and an Orca runtime with supervised workers. From an Orca coordinator in the target checkout, read [SKILL.md](SKILL.md) and the version-matched `orca skills get orchestration`. Use the session’s Orca executable throughout.

1. Register the target with Orca. Verify its GitHub origin, branch and access. Inspect existing hooks and agree on privacy and source checks before changing anything.
2. Keep a trusted, persistent source checkout. In the target root, create a Run and draft a **private** installation form. Replace these placeholders with the project’s exact questions and policy references:

```json
{
  "kind":"install", "repository":"owner/repo", "parent":"main",
  "github":{"policy":"preserve","source_checks":"private guide or plugin reference"},
  "developer":"codex", "reviewer":"codex", "manual":true,
  "profiles":{"minimal":"Exact minimal Q1", "simplify":"Exact simplification Q1"},
  "directions":{"general":{"type":"dev","prefix":"feat/general",
    "scope":["."],"prerequisites":[],"test":"git diff --check HEAD^ HEAD",
    "questions":["Does the change meet the request?"]}}
}
```

```sh
orca orchestration run-create --environment local --objective "Ship a reviewed change"
python3 "$SOURCE/forms.py" draft "$PRIVATE/install.json" install-1
```

3. Show the human the complete proposal. Only the coordinator may record the answer using the [decision procedure](SKILL.md#decisions). Confirmation installs a pinned copy in Git’s private common directory and links `.agents/skills/orca-featssship` locally. Never commit local configuration or receipts.

To update, fast-forward the trusted source. Start with the active installation’s `install.json`, edit only what changed and confirm a **new** revision from the updated source. Existing batches keep their pinned skill and settings. Never update a running worker’s copy.

## Delegate

Describe the outcome and acceptance evidence. Draft one batch, inspect the resolved JSON and confirm it before dispatch:

```json
{"kind":"batch","developer":"codex","reviewer":"pi",
 "items":[{"name":"parser","title":"fix(general): parse empty input",
  "request":"Handle empty input without changing valid results.",
  "scope":["src/parser.py"],"questions":["Does empty input return the documented result?"]}]}
```

```sh
S=$(cd .agents/skills/orca-featssship && pwd -P)
python3 "$S/forms.py" draft "$PRIVATE/batch.json" batch-1
```

Set `developer` and `reviewer` independently before confirmation. Each worker selector resolves from item → batch → direction → installation. Check the expanded form before confirming. Even when both use the same agent CLI, review requires a separate worker.

The commit subject must match the confirmed `type(direction): action`. Use an installed direction and one of `feat`, `fix`, `simplify`, `refactor`, `chore`, `docs`, `test`, `perf`, `style`, `build`, `ci`, `revert`, `delete`. By default `simplify` and `refactor` select the simplification question; other types select minimization. Set `profile` to override. Q1 is inherited once, followed by the selected acceptance questions verbatim.

Scope entries are repository-relative files or directories. Use `needs` for other item names and direction `prerequisites` for required directions. For an already shipped prerequisite, supply `evidence` mapping direction to full published SHA.

Independent items can run concurrently. Each gets one branch and workspace, with fresh supervised workers for implementation and review. `manual:false` skips only the human integration decision. Read [Develop and review](SKILL.md#develop-and-review) for submission, retries and cleanup. Research stops at review. [Experiments](SKILL.md#private-experiments) require separate accounts and never integrate.
