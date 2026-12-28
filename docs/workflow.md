# Developing the shipping SoPs

## Source layout and packages

```text
installation/                  Installer and shared config/CLI helpers
delegation/common/             Shared dispatch, batch drafting and GitHub links
delegation/normal/             Normal delegation controller and SKILL.md
  dev-rev/                     Developer and Reviewer shipping procedure
delegation/split/              Experiment context
  devrev_split/                Experiment review, score adapter and MAIN handoff
```

From `installation/`, use `packages.build('installation', destination)`,
`packages.build('delegation', destination)` or `packages.build('feature', destination)`.
[packages.build](../installation/packages.py) copies helpers/child bundles and validates with
`multica sop dev validate DIRECTORY`. Build the installer at the persistent target's
`.agents/skills/multica-featssship-installation/` using the [README commands](../README.md#installer-agent).
[install.deploy](../installation/install.py) then installs MAIN/shipping bundles under `.agents/skills/`.
Dispatch copies dev-rev into each shipping worktree. Local `update` refreshes future copies and preserves the split entrypoint.
`upgrade` rebuilds all four workflows. Both preserve local `config.json` and
existing shipping worktrees.
Installation deploys `split-feature` alongside `feature`; delegation selects the child workflow from each direction type.
The CLI supplies the engine; each SKILL.md declares `metadata: {sop: symbolic}`.

[DiscoverSOPs](https://github.com/Winfred666/multica-RSI/blob/396df1773ea3629146b3556fd87e4d2c85e868a7/server/internal/cli/sop.go#L43-L99)
finds repository-local `.agents/skills/` from the command working directory.
[save_state](https://github.com/Winfred666/multica-RSI/blob/396df1773ea3629146b3556fd87e4d2c85e868a7/server/internal/cli/sop/wrapper.py#L182-L187)
saves that directory in `sop.<name>.workdir`;
[runRemoteSOP](https://github.com/Winfred666/multica-RSI/blob/396df1773ea3629146b3556fd87e4d2c85e868a7/server/internal/daemon/remote_sop.go#L51-L78)
reruns `multica sop run NAME` there with the daemon environment, not the caller's shell.
Keep the recorded directory/bundles accessible to that runtime. Moving a bundle does
not migrate `workdir`; fresh checkouts do not inherit these local files.

## Outer authorization

Multica 0.8.5 (`945d2f35b`) supports one `State.owner` per questionnaire.
`wrapper.state_owner` keeps only `issue_id`, `thread`, `id` and `content` for
addressed states. `Option` has no responder policy. The native callback does
not supply a trusted per-choice respondent identity to the action. A second
agent owner cannot receive only a subset of the pending question's options.

Keep the agent ID blank for installer `confirm`/`request_edit`, batch
`confirm`/`request_changes` and manual `final_approve`/`rework`/`cancel`.
Agent requests need native per-option authorization or a separate restricted
callback into the same pending state. Do not infer human authority from CLI
arguments, the executing agent or comment text. Human addressing alone does
not prove the identity of a direct local CLI caller.

## Shipping flow

Installation separates agent drafting, outer confirmation and retained installation:

```dot
digraph installation {
  rankdir=LR; node [shape=box];
  edit [label="edit: align config with the requested workflow"];
  outer_decide [label="outer_decide: outer decides in this installation issue/current thread"];
  finished [label="finished: retain the active pair"];
  stage_edit [label="stage_edit: tailor two issues and settings"];
  repair [label="repair: installer resolves the reported error"];
  retired [label="retired: history only"];
  edit -> outer_decide [label="publish JSON merge patch; attach config and change context; end turn silently"];
  outer_decide -> edit [label="request_edit: one change request for agent drafting"];
  outer_decide -> finished [label="confirm: validate, set up roles/local skills and create/reuse MAIN"];
  finished -> finished [label="bootstrap: install locking on an idle existing pair"];
  finished -> finished [label="update: refresh saved MAIN's local delegation and owned context"];
  finished -> finished [label="upgrade: merge upstream and redeploy"];
  finished -> stage_edit [label="next_stage: seed a separate draft"];
  stage_edit -> outer_decide [label="publish"];
  outer_decide -> stage_edit [label="request_edit for a stage"];
  outer_decide -> retired [label="confirm stage: verify and switch pair"];
  outer_decide -> repair [label="stage error"];
  repair -> retired [label="resume"];
  repair -> repair [label="unresolved"];
}
```

Installer `edit` drafts the saved JSON; ask one human question only for unresolved choices.
`publish` attaches the config/change request and enters the native questionnaire in
this installation issue/current thread, then ends the turn silently. Outer `confirm`
executes installation; `request_edit --change-request` returns to drafting.
Drafting creates no roles, local skills or MAIN. The JSON role key is `delegator`.
Independent MAIN receives only the `featssship.config` owner/filename reference;
CEO is subscribed. Saved MAIN/agent IDs survive retries. In `finished`,
[update](../README.md#update) preserves settings, MAIN identity, delegation progress
and in-flight dev-rev copies. Installation does not publish
platform skills or change agent skill assignments. MAIN runs from the persistent
target root; shipping roles use their prepared issue worktree.

Attachment revisions temporarily replace unavailable native mutable deliverables.
`featssship.py` isolates upload and authenticated download/read, with TODOs for native
update/preview. Draft publications carry the change request beside the attachment;
other revisions render empty. The engine publishes the outer questionnaire after the final action. Readers select the latest matching owner/filename. References
remain valid after edits, across issues. Serialize edits; immutable attachments
provide no compare-and-swap. Old revisions remain history.
See [README](../README.md#configuration) for editing.
The installer action graphs live in [its controller](../installation/controller.py).

An [older installation](../README.md#existing-installations) with a rebuilt
installer has no local pair binding. It offers only `bootstrap` until all four
workflows pass verification. The installer checks active MAIN runs. Operators
keep new work paused because old commands cannot acquire the project lock.

For a [next stage](../README.md#next-stage), the installer publishes the proposal
under a separate filename. Confirmation checkpoints the two independent backlog
issues, installs the confirmed JSON on the new Install and links both successors
to it. Each retains its original agent. The successor installer starts in
`finished` with the new MAIN and target workdir, without an old question or thread.

[Upgrade](../installation/upgrade.py) merges the source recorded in the
installer’s `source.json`. Only divergent source histories need a temporary
Git worktree. The shared target remains in place outside task workspaces.
Both paths call [install.deploy](../installation/install.py) and the same project
script. MAIN actions hold a shared project lock. Upgrade holds it exclusively
through installed workflow checks or rollback. Both checkouts read the same
`.multica/featssship/<project-id>.json` binding. Retirement moves older duplicate
links to the latest pair because Multica allows one level of duplicates.

MAIN runs one sequential batch with `--thread <request UUID>` and optional
`--config '{"issues":[{}]}'` (one default item). Agent-owned `edit` shows a JSON
working copy. `refresh --config-file PATH` validates and publishes the whole batch,
including its first publication, then enters addressed-owner `outer_decide`. The final
refresh action requests one short paragraph naming only fields changed in this
revision and linking the current attachment. Edit only `issues`; `resolved` is
regenerated from installation settings and item overrides, never consumed as
input. The engine publishes the questionnaire in the current MAIN thread.
Outer `confirm` dispatches the batch. `request_changes --change-request TEXT`
saves the request in `edit` and wakes MAIN once in the original batch thread.
The revised batch still needs human confirmation. Partial failures retain
checkpoints so `confirm` can retry without restarting successful children.
Once a child exists, resume dispatch rather than editing or refreshing.

MAIN passes a short name;
the configured direction prefix formats the feature branch. The child uses its
prepared issue worktree for one shared [procedure](../delegation/normal/dev-rev/controller.py).

The controller registers each action once and binds routing with native
`Workflow(edges=((source, destination), ...))` pairs as the sole topology.
Branch selectors return outgoing destination names; the integration-result
diamond uses the preceding action’s phase. No target, route-map or static-choice
declarations duplicate the pairs. The CLI compiles the DEBUG HTML from this graph,
including the nested approval and integration-result diamonds.
State retry loops pause normally; no local graph adapter or renderer is used.

Both roles use the current issue folder and the same metadata record. The native
agent ID guards each phase. MAIN's `name: tree-horizontal-more` plus installed
`branch_prefix: feat/frontend` binds `feat/frontend/tree-horizontal-more` before dispatch.
Developer owns develop; Reviewer owns review and integration recovery. Manual approval
is addressed to MAIN's delegator. Neither role names or creates the branch.
Later actions reject another branch or repository; review rejects a changed submitted HEAD.
Integration accepts the approved revision or its scripted rebase checkpoint, not unrelated source edits.
Dispatch prepares the selected local branch and one issue-owned worktree.
For dev, the item’s `manual` boolean overrides the installation default of true.
MAIN uses it once to set the initial child label. At dispatch MAIN reserves a
remote branch for children carrying `manual` and records it in `git_remote_branch`.
The first push leases the base and corrections lease the prior remote submission.
Integration verifies that submission and deletes the owned ref with a lease,
even if the label was removed. Adding the label later creates no remote branch.

### Live manual approval

Change the child’s `manual` label during development or review, including after
submission. No JSON edit or redispatch is needed. Reviewer approves the exact
submitted revision. One `issue label list` result controls both routing and reply
guidance. A failed read stops approval. With the label, MAIN’s delegator receives
the human questionnaire. Without it, the same `final_approve` action runs directly.

While waiting, Multica’s [`issue.labels_changed` trigger](https://github.com/Winfred666/multica-RSI/blob/8bc16cbb3faa9d9f0d0021064e1b905b83481d41/server/migrations/520_collaboration_wakeup_events.up.sql#L153-L162)
wakes Reviewer on any child label addition or removal. It starts an agent run,
so Reviewer runs `multica sop run multica-featssship-develop-review final_approve --on-label-change <approved-commit>`
in the prepared worktree. The command checks the Reviewer, saved revision and
current labels. An unrelated edit leaves the same question pending. Removal
resumes integration with the usual verification and checks. Leaving the wait
removes the wakeup. Multica can pause a rule after 12 runs in an hour and
defaults to 20 runs per continuous event rule. If the rule pauses or permissions
prevent registration, Reviewer can run the same command after removal.
The human questionnaire remains available.

### Integration and recovery

The feature saves its original child reply thread, creating one on first submission
if needed. Native callbacks run in that thread; approval, conflict and completion
cards display separately under MAIN's linked `dispatch_thread`.
Outer approval directly runs the same action; outer rework mentions Developer in
the saved child thread. The engine runs the action and the
integration-result diamond until a State is reached. Integration checks the exact approved HEAD, rebases/tests,
and fast-forwards local main in its clean existing worktree (or atomically advances
its unoccupied ref). A clean rebase hash change alone retains approval and updates
the integrated revision. No feature worktree changes branch. The integration-result
diamond routes all unsuccessful outcomes, including conflicts and rejected pushes,
to Reviewer evaluation and recovery. `rework` selected by Reviewer or outer returns to develop
for fresh submission, review and any required outer approval. Rebase conflicts retain
the interrupted rebase; Reviewer chooses rework when Developer corrections are
needed. Success continues directly through parent push, local feature cleanup and MAIN delivery, then retains `done`
for an explicit outer-requested amendment without another review loop. Completion
reply guidance only requests silent exit; later `done` guidance states the feature
is already pushed and offers amendment.
A rejected push leaves the local feature branch, worktree and bundle intact for
Reviewer recovery. There is no reported state, final-state action or finish command.

Cancellation is available in develop and review for scope, Git/version
infrastructure or edit-budget blockers, and in manual_approve for outer
cancellation. Preserve or commit edits first. The script deletes the local
feature tree/branch, marks the issue cancelled and enters finished without tests,
integration or pushes. Reviewer may invoke this fixed cleanup but remains
read-only for source; approved integration runs the scripted checks. Human acceptance owns done.

State owners resolve native `{id, name}` in the wrapper for actor checks,
handoffs and tiny HTML labels.

The CLI saves the destination and closes the answered questionnaire before the
[`artifacts` hook](../installation/thread.py) delivers the handoff. Submission and
rework send one ordinary mention to the other agent. The sender ends the turn.
Multica [suppresses a task's self-mention on its own issue](https://github.com/Winfred666/multica-RSI/blob/8bc16cbb3faa9d9f0d0021064e1b905b83481d41/server/internal/handler/comment.go#L3439-L3445).
When both the executing agent and issue match the destination, the hook creates
one `at` wakeup in the saved thread with the workdir and bare SoP command.
A failed manual publication wakes Reviewer in `integration_error`. A Reviewer
already running integration receives those choices directly. A refused
wakeup or mention fails the command with the reason and leaves the saved state
available for resumption.

The final review action entering addressed approval returns minimal
reply guidance to explain the changes and end the turn. The engine publishes and
forwards its ordinary questionnaire; no separate wait comment, comment-scanning
approval gate or responder restriction is added. Amendment still requires a separate
explicit outer request. Completion reports to MAIN remain receipt-only `/note`
comments under the original dispatch thread, without mentions or steering. Failures remain errors.
Wrong-role calls exit nonzero on stderr without JSON or writes.

Select `review` to inspect the request, scope and selected questions.
The installation direction's `questions` apply by default; a delegation `questions`
list replaces them. Fresh installs prepend the configured Q1 once: `simplify`
for refactor/simplify titles, `minimal` otherwise, unless the item selects a
`review_question_profile`. Existing installations without profiles retain their
questions. Reviewer accepts the revision with `approve` or requests corrections
with `rework --finding TEXT`.
Question order is presentation order, not per-question stepping or parallel tasks.

The HTML graph comes from `Workflow`; action docstrings explain local logic.
`DEBUG` defaults to `true` in the source bundles and newly built packages' `config.json`.
During native runs, each state change or completion publishes an HTML graph
highlighting the actual resulting state. Selecting a node only inspects its
guidance; it does not advance the workflow. Package rebuilds retain existing
settings, including `DEBUG: false`, so enable `DEBUG` explicitly in older packages.
The CLI uploads the config and graph as independent artifacts, soft-linked via
issue metadata `independent_artifacts`, not ordinary issue-owned attachments.
The graph updates on state changes/completion, not every recall. Publication
failures are written to stderr and do not by themselves fail the SoP. No renderer service
is required. Callbacks use `multica sop run NAME`; the CLI resolves repository-local
skills before installed skills.

Implementation note: delegation declares `edit` and `outer_decide`; runtime-owned `FINISHED`
is the ringed-circle target that deletes only its SOP key and emits callback-free
exit guidance. See `multica sop dev docs` for completion modes.

## Split experiment flow

Follow [MAIN’s setup guide](../delegation/normal/SKILL.md#before-dispatching-exp)
before dispatch. Run MAIN and Reviewer SoP commands from the target repository
root so Multica resolves the repository-local skills. Run Developer commands
from the root of the prepared DEV worktree.

For each variant, MAIN prepares the Reviewer issue (REV), its Developer child
(DEV), the worktree and the questionnaire on REV. MAIN wakes only Developer
by forwarding the question to the DEV thread with a mention. Retrying an
interrupted dispatch reuses the saved pair and base.

Developer commits the variant and answers the linked `candidate_ready` question
via `!sop-remote` with `--summary` and `--changes`. The callback checks the
committed variant with `benchmark_dev`. On failure, fix the variant and retry
the same question. On success, the callback pins the commit and automatically
runs `benchmark_rev` in the [private evaluation environment](#private-evaluation-boundary).

| Private result | Next action |
| --- | --- |
| Miss below `experiment.max_attempts` | Only Developer gets a new question. Revise and resubmit on the same branch without waking Reviewer. |
| Pass | Reviewer wakes once in `report` to audit the candidate. Return a suspect pass for rework or submit the report for human approval. |
| Miss at the limit | Reviewer wakes once in `failure_report` to submit a failure report. A human can request rework or cancel. |

Only scored misses count toward the limit (default 5). Reviewer resumes on REV
with `multica sop run multica-featssship-devrev-split`. Submitting the report
puts both issues `in_review` and forwards one human questionnaire to the
original MAIN thread. A pass opens `manual_approve`. A failure report opens
`manual_heal` with only **Rework** and **Cancel**. Resuming reuses the report
and question.
The callback checks the native member reply to the active question on REV.
The `manual` label has no effect on experiments.

**Approve** hands the pinned commit to MAIN after the decision is saved.
From the MAIN issue, its assigned delegator runs the following command in
the target checkout. The Reviewer issue still owns the checkpoint.

```sh
multica sop run multica-featssship-devrev-split integrate --issue "$REVIEWER_ISSUE_ID"
```

The split package reuses dev-rev's worktree checks, push, local parent update
and cleanup. If main advanced, MAIN replays the measured change from its
original base, keeping the candidate branch intact. It saves the publication
commit before pushing, fetches main again and verifies the commit and its
changes are still present. Only then does it record `integrated` in the
evaluation, close both issues and release the worktree and branch. On conflict,
rejection or failed verification, preserve the pair and retry the same command
after resolving the blocker. An already published revision skips the push.
No DEV issue or new evaluation is needed.

**Rework** returns both issues to `in_progress` and asks the same Developer for a
changed candidate. The callback measures it automatically. A new report and
human decision are required before integration.

**Cancel** closes both as cancelled and releases the local experiment without
changing main.

The existing owner/filename/index config links resolve installation roles,
directions, scope and questions. Developer receives the same public reference.

The callback checks the saved Developer worktree, configured branch and clean
status, then pins the full HEAD. The prepared base must be an ancestor and its
tree must differ. Each variant keeps its own candidate, route and measurement.

An exp direction can provide an `experiment` object. An individual batch item
can override its fields. Set `pipeline` to a repository-relative path only if
the project requires that file. With `require_pipeline: true` and no configured
path, the callback uses the Developer issue's existing `pipeline` metadata.
It checks the file type at the pinned commit without reading or uploading the
source. The path stays out of workflow state and reports. Other projects skip
this check entirely.

Set `visual_attachment` in the experiment settings or Developer issue metadata
to select a linked image. Otherwise the callback looks for one among the issue's
independent artifacts and attachments. Set `require_visual` to require an image.

On a pass or the final allowed miss, `featssship.experiment_evaluation` records
the outcome, miss count, base and candidate commits, variant, route, link to
the Developer answer and any visual. Reviewer compares the candidate with the
baseline in the report.

### Private evaluation boundary

A task credential does not isolate files. Agents sharing a Unix UID can read
each other’s files even with mode 0600. Keep hidden inputs, checks, logs and
results inaccessible to the Developer and candidate code. Never put them in
shared settings, issue comments or SoP state.

If private setup fails or the benchmark returns no score, the attempt count
stays unchanged. After repair, retry the same question on the pinned commit.
Keep the rules, data and solution unchanged. If the fault persists, report it
without private details and leave the question pending.
