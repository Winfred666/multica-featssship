---
name: multica-featssship-devrev-split
description: Reviewer-owned experiment with addressed development and one private score.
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

Reviewer inspects the pinned variant and runs `measure` with a measured baseline
in the experiment settings or Reviewer issue metadata. Read the measured
comparison and direction questions before `submit --review TEXT`. Give one
self-contained paragraph: conclusion first, strongest measured comparison,
material tradeoff. Disclose unavailable evidence. The SoP appends the original
route, candidate record and any linked visual, then posts once in MAIN's
dispatch thread. Retries reuse the saved score. No merge, integration,
source correction loop or push-to-main.
Missing evaluation inputs or OS
access policy are errors, never synthetic scores. A started evaluation cannot
be rerun, including after failure or interruption.
