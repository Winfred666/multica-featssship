---
name: multica-featssship-develop-review
description: Implement, review and submit a delegated feature.
metadata: {sop: symbolic}
---

Run `multica sop run multica-featssship-develop-review` in the prepared issue
worktree. Follow your role’s instructions and stop at handoff.

Reviewer checks the child’s live `manual` label at approval. On a label-change
wakeup, use the supplied `final_approve --on-label-change <approved-commit>`
command. Leave the human questionnaire unanswered if `manual` is still present.
