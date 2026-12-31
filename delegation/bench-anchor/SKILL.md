---
name: bench-anchor
description: For bench_anchor DEV only. Prepare a requested benchmark or GT + baseline script once for later EXP comparisons.
---

## Prepare the benchmark

MAIN is the first checkout in `git worktree list --porcelain`. Reuse or create
one ignored EXP `.venv` there. Fill missing API and Docker settings in MAIN's
ignored `.env` from authorized sources. Track only placeholders in the root
`.env.example` (allow `!/.env.example` if needed).
Have trusted `benchmark_dev` and `benchmark_rev` scripts automatically load
only their required keys from MAIN's `.env`. Run candidates in isolation with
public inputs and a clean environment. Keep credentials and private REV data
out of candidate reach, Git, logs and artifacts. Name missing prerequisites
without revealing values.

Download an authorized baseline with the dataset from the official site or
run it locally. Score ground truth (GT) and baseline with the official harness
on the same public cases, settings and seed. Save scores and outputs beside
MAIN's ignored `benchmark/result/dev/bench_anchor/anchor.json`. Example:

```json
{
  "data": "axes-dev@v3", "harness": "axes-eval@v2", "seed": 7,
  "gt_source": "axes-labels@v3", "baseline_source": "solution/axes/base@v1",
  "metric": {"name": "absolute_axis_error", "unit": "px", "better": "lower"},
  "view": {"size_px": [320, 180]}, "collection": "collection.json",
  "template": "grid/release/figure.typ",
  "cases": [
    {"id": "center", "kind": "representative", "roi_xywh": [109, 60, 107, 60],
     "gt": {"score": 0, "overview": "center/gt.png"},
     "baseline": {"score": 4, "overview": "center/baseline.png"}},
    {"id": "right", "kind": "edge", "roi_xywh": [213, 60, 107, 60],
     "gt": {"score": 0, "overview": "right/gt.png"},
     "baseline": {"score": 12, "overview": "right/baseline.png"}}
  ]
}
```

## Compare once, reuse the views

Give `dense-visual-grid` one input row per case with aligned official full
frames in `gt` and `baseline`. Show at most two rows: the overview and one
shared detail. Let the renderer choose magnification. Record each error region
from `rules.json` → `evidence.rows[].zoom` as left, top, width, height in pixels
or `null` for overview only. Keep the independently reviewed `release/` intact
with its `figure.typ`, cells, preview and signed `rules.json`.

In `typst-daily-report`, use `add_grid_evidence --path …/release/figure.typ`.
For the setup `review.pdf`, reserve a blank Variant column beside the grid in
`report.typ` under `// Layout`. A null cell means a failed build.

Set this default in the project's EXP instructions: DEV and REV read the same
`anchor.json`, match cases, metrics, views and regions, and add only Variant
to a copy of the collection. Review and import the new three-column release.
Report mismatches to MAIN. Preserve the original JSON, assets and signed reports.
