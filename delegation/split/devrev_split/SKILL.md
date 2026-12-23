---
name: multica-featssship-devrev-split
description: Measure experiment revisions and hand human-approved results to MAIN.
metadata: {sop: symbolic}
---

Reviewer runs `multica sop run multica-featssship-devrev-split --thread <thread>`
using the thread in the Reviewer exp issue description, from the target repository.
Prepare the Developer exp child, then wait
for its native questionnaire answer. Developer does not run this SoP.
Developer commits in the prepared worktree and answers `candidate_ready` with
`--summary`: one short route paragraph covering the method and public checks.
Commit any required pipeline and link the visual as the project requires.
Keep pipeline code, paths and links out of the summary and review.

Reviewer inspects the pinned variant and runs `measure`. Use the protected
results and direction questions for `submit --review TEXT`. Give one
self-contained paragraph: conclusion first, strongest measured comparison,
material tradeoff. Disclose unavailable evidence. The SoP appends the original
route, candidate record and any linked visual in MAIN's dispatch thread.
Wait for the human questionnaire. Rework returns to the same Developer for
a revised commit, a new measurement and a fresh decision. Cancel ends both
issues. Neither experiment role merges or pushes main.

On approval, only MAIN runs the handoff command from the target checkout
on the MAIN issue, `multica sop run multica-featssship-devrev-split integrate --issue <Reviewer issue ID>`.
If publication or verification fails, preserve both issues and the worktree.
Resolve the blocker and retry the same command. Never dispatch another DEV issue.
