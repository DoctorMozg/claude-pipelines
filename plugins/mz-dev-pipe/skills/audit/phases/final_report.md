# Phase 4: Final Report

**Goal**: Turn `findings.md` into a human-readable `summary.md` and report to the user. No approval gate — the report is the deliverable. No code is modified.

## 4.1 Write summary

Read `<PROJECT_ROOT>/.mz/task/<task_name>/findings.md`, plus `shortcuts.md` and `load.md` from the same directory, then write `<PROJECT_ROOT>/.mz/task/<task_name>/summary.md`:

```markdown
# Audit Summary

**Argument**: <original argument or "roam">
**Task directory**: .mz/task/<task_name>/
**Completed**: <timestamp>
**Mode**: report-only (no code was modified)

## Overview
- Scope: <roam / narrowed>
- Files scanned: N
- Lenses run: <list>
- Total findings located (before caps): <raw count>
- Findings in report (after caps): <count>
- Assumed load: <from load.md>
- Findings skipped by caps: <breakdown by severity>

## Findings
Number findings `1.` to `N.` across all severity groups in report order, so the user can say "fix 2 and 5". `F<id>` stays as the cross-reference to `findings.md`.

### Critical
#### <n>. F<id> — <file:line>
- Lens: <lens>
- Confidence: <level>
- What this is: <1-2 sentences on what this code does, for a reader who has never seen it>
- Problem: <what is wrong, one or two sentences>
- Proposed fix: <one line from findings.md>
- If we skip it: <1-2 sentences on the consequence of not fixing it>

### High (top 10 of <total>) / Medium (top 5 of <total>)
(same format as Critical above, numbering continues)

## Deferred shortcuts
One line per `shortcut:` marker collected in research:
- `<file>:<line> — <limit>. Upgrade: <trigger>.` Add `no-trigger` when the marker names no upgrade trigger.

End with `<N> markers, <M> with no trigger.` Write `No shortcut markers.` when there are none. A marked shortcut is not a finding unless the assumed load already crosses its limit; then it is a finding as usual.

## Deferred (listed in findings_capped.md)
- <count> high below the cap
- <count> medium below the cap
- <count> low/advisory findings

## Next Steps
- To have these findings fixed, pass this summary to `build`, `debug`, or `polish`.
- For a deeper pre-PR audit with blast-radius tiering and blinded adversarial lenses, run `audit depth:deep`.
```

## 4.2 Report to user

Display:

- Path to `summary.md` and `findings.md`
- Headline: "Found X findings (N critical, M high, P medium) across K files. Report-only — no code was modified."
- Deferred counts (below-cap + low severity)
- Suggest `/build`, `/debug`, or `/polish` for the user to follow up on specific findings.

Set `Status: complete`, `phase_complete: true`, `what_remains: []`.

Under T3 Code (detect it as `<PLUGIN_ROOT>/shared/host-t3.md` says), render a summary page of the report per `<PLUGIN_ROOT>/shared/render-summary.md` before the final reply; otherwise skip this step. Skip it in worker mode too.
