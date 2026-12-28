---
name: multica-featssship-devrev-split
description: Review automatically measured experiments and hand human-approved results to MAIN.
metadata: {sop: symbolic}
---

MAIN prepares the Reviewer (REV) issue, its Developer (DEV) child, the variant
worktree and the questionnaire. Dispatch wakes only Developer. MAIN and Reviewer
run repository-local SoP commands from the target repository root.

Developer works from the prepared DEV worktree root. Use the public check
command in the DEV issue, commit the variant and answer the linked
`candidate_ready` question on REV. In `--summary`, describe the method and public
checks in one short paragraph. In `--changes`, map the three largest changed
paths to behavior summaries as JSON. Commit any required pipeline and link
the visual as the project requires. Keep pipeline code, paths and links out
of the summary and review. Developer does not run this SoP.

The callback repeats the public check, pins the commit and measures it privately.
Until scored misses reach `experiment.max_attempts`, only Developer receives
a new question after each miss. Revise the variant and resubmit. Keep private
inputs, logs and results isolated from Developer and candidate code.

Reviewer wakes once on a pass (`report`) or the last allowed miss
(`failure_report`). From REV, resume with
`multica sop run multica-featssship-devrev-split` and follow the report
instructions. Return suspect passes for rework. Otherwise submit the report
for a human decision. Only a pass can be approved. Rework requires a revised
commit from the same Developer, fresh measurement and a new decision. Cancel
ends both issues. Neither Developer nor Reviewer merges or pushes main.

After human approval, only MAIN runs the following command on the MAIN issue
from the target repository root.

```sh
multica sop run multica-featssship-devrev-split integrate --issue "$REVIEWER_ISSUE_ID"
```

If publication or verification fails, preserve both issues and the worktree.
Resolve the blocker and retry the same command. Never dispatch another DEV issue.
