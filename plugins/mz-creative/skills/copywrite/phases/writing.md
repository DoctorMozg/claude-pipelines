# Phase 2: Writing + Phase 3: Naturalize Pass

## Phase 2: Writing (expert-copywriter)

### 2.1 Prepare dispatch context

Compute the output path:

```
output_path = <PROJECT_ROOT>/.mz/reports/<YYYY_MM_DD>_copywrite_<slug>.md
```

Use today's date with underscores. Slug derives from topic + format (snake_case, max 20 chars). On collision append `_v2`, `_v3`.

### 2.2 Dispatch expert-copywriter

Dispatch the agent with a compact, task-specific prompt. Do **not** repeat the agent's general instructions — the agent file is self-contained.

Dispatch prompt template:

```
Topic: <one-paragraph summary of what to promote>
Format: <landing | email | announcement | social | changelog | pitch>
Output path: <output_path, absolute>
Source artifacts:
  - <PROJECT_ROOT>/.mz/task/<task_name>/brief.md
  - @brief:<path>  (only if user passed @brief: modifier)
Audience: <copy from brief.md>
Value claim: <copy from brief.md>
Tone decisions: <copy three lines from brief.md>
Format-specific constraints: <copy from brief.md>
Signature vocabulary to preserve: <copy from brief.md codebase tone-match>
Evidence available: <named customers, numbers, behaviors from brief.md>
Open questions / gaps: <copy from brief.md — agent must not invent answers>
```

Dispatch as a single Agent tool call. Use `subagent_type: expert-copywriter`. Wait for its result before Phase 3.

### 2.3 Validate the output

After the agent returns:

1. Verify the output file exists and is non-empty.
1. Verify the agent emitted `STATUS: DONE` or `STATUS: DONE_WITH_CONCERNS`. On `BLOCKED` or `NEEDS_CONTEXT`, re-dispatch once with clarification; if it fails again, escalate to the user via AskUserQuestion.
1. Read the output file. Confirm:
   - Format matches the request (landing has hero+H2 sections; email has subject+body+CTA; etc.)
   - Value claim is present in the first sentence (BLUF)
   - Named customers/numbers in the brief appear in the copy (none invented)
   - CTAs are imperative and single-action
   - Word counts are within format constraints (e.g., social ≤280 chars)

If the file is malformed (wrong format shape, hallucinated metrics, missing CTA), escalate to the user. Do not auto-retry more than once.

Update `state.md`: phase → `writing_complete`, append the output path, relative to the project root, to `FilesWritten`.

## Phase 3: Auto-naturalize Pass (expert-naturalizer)

This phase runs automatically after Phase 2. No approval gate. A script scans the copy, the naturalizer edits only the spans it flagged in place, and the checks afterwards confirm the facts survived. `task_dir` is `<PROJECT_ROOT>/.mz/task/<task_name>`.

### 3.1 Scan the draft

The output path from Phase 2 becomes both the input and the output for the naturalizer (in-place rewrite). The signature vocabulary from `brief.md` is passed as a preserve list — these are project voice anchors and must not be stripped.

1. Read `output_path` and Write it verbatim to `<task_dir>/pre_naturalize.md`. That copy is the baseline for the checks and the backup a revert restores.
1. Run `<TEXT_CHECKS> scan <task_dir>/pre_naturalize.md --out <task_dir>/findings.json` as a command of its own.
1. Run `<TEXT_CHECKS> facts <task_dir>/pre_naturalize.md --out <task_dir>/facts.json` as a command of its own.

If either command exits 2, or can't run at all (exit 126 or 127, or `python3` not found), skip the naturalize pass: keep the Phase 2 output, record `Naturalize: skipped (<stderr>)` in `state.md`, add that reason as a concern line under the final block and go to the final output, as on `BLOCKED`.

### 3.2 Dispatch expert-naturalizer

The `Medium:` line maps the format to the naturalizer's media: `email` → `email`, `social` → `social`, and `landing`, `announcement`, `changelog` and `pitch` → `web`.

Dispatch prompt template:

```
Mode: in-place rewrite
Input file: <output_path from Phase 2>
Output file: <same path — overwrite>
Report file: <task_dir>/naturalize_report.md
Findings file: <task_dir>/findings.json
Fact inventory: <task_dir>/facts.json
Structural reference: <PLUGIN_ROOT>/skills/naturalize/references/structural-patterns.md
Medium: <email | social | web, mapped from the format>
Preserve:
  - All CTAs (call-to-action text, button labels, link anchors)
  - All named customers, product names, version numbers, dates
  - All numbers and metrics
  - All URLs, file paths, email addresses
  - The brief's signature vocabulary, which a finding may flag: <copy from brief.md>
  - Format scaffolding (hero block, H2 headers, subject line, sign-off, etc.)
Long-document handling: <chunk by H2 when findings.json `words` is over 2000, else single pass>
Format awareness: <landing | email | announcement | social | changelog | pitch> — naturalizer must not break the format's structural conventions
```

Expand `<task_dir>` and `<PLUGIN_ROOT>` to absolute paths before dispatching. Dispatch as a single Agent tool call. `subagent_type: expert-naturalizer`. Wait for completion.

### 3.3 Validate the rewrite

After the agent returns:

1. If the agent emitted `STATUS: BLOCKED`, Write `<task_dir>/pre_naturalize.md` back over `output_path` if it changed, record `Naturalize: skipped (naturalizer blocked)` and warn the user that naturalization did not run. Skip the rest of this step.
1. Verify the output file still exists and is non-empty.
1. Read `<task_dir>/naturalize_report.md`; it has `## Naturalization report` with `**Spans edited**` and `**Units changed on purpose**`.
1. Run `<TEXT_CHECKS> facts <task_dir>/pre_naturalize.md <output_path>` as a command of its own. Exit 1 prints one `dropped <kind>: <text> (line <n>)` or `added <kind>: <text> (line <n>)` line per changed unit.
1. Run `<TEXT_CHECKS> scan <output_path> --out <task_dir>/findings_after.json --baseline <task_dir>/findings.json` as a command of its own. Exit 1 prints `introduced` and `rhythm` lines.
1. Read the output file. Confirm:
   - All CTAs preserved verbatim
   - Units preserved and format scaffolding intact (hero block, H2 headers, subject line, etc.)
1. A `dropped` or `added` line of kind `code`, `url` or `version` means a revert, even when the report lists that unit under `**Units changed on purpose**`: Write `<task_dir>/pre_naturalize.md` back over `output_path` and record `Naturalize: reverted (<units>)`, because technical precision outranks style.
1. Every other failing line is a concern, forwarded under the final block. There is no fix re-dispatch here. A check that exits 2 is a concern too, with its stderr.

Update `state.md`: set `Phase: complete`, `Status: complete`, `phase_complete: true` and `what_remains: []`, and record the `Naturalize:` line.

## Final output

Emit the final verification block defined in SKILL.md → Verification:

```
Copywriting pipeline complete.
Task dir:   .mz/task/<task_name>/
Report:     .mz/reports/<YYYY_MM_DD>_copywrite_<slug>.md
Format:     <landing|email|announcement|social|changelog|pitch>
Naturalize: applied (units <a>/<b>, density <x> to <y>, tells introduced <n>) | reverted (<units>) | skipped (<reason>)
Files:
  - brief.md
  - naturalize_report.md
  - <output>.md (post-naturalize)
```

`applied` takes `Units preserved` from the facts diff and `Pattern density` and `Introduced` from the baseline scan. List the concerns from 3.3 below the block, one per line.

## Error Handling within these phases

- `expert-copywriter` returns `BLOCKED` → re-dispatch with clarification once. If still blocked, escalate via AskUserQuestion: offer to write a partial draft or abort.
- `expert-copywriter` returns `NEEDS_CONTEXT` → read the agent's stated missing piece, fix in `brief.md` or dispatch prompt, re-dispatch.
- `expert-copywriter` invents metrics or customers not in the brief → reject the output, re-dispatch with `Evidence available` constraint repeated and an explicit "do not invent" instruction.
- `TEXT_CHECKS` exits 2, or can't run because `python3` is missing, on the draft scan or inventory → skip the naturalize pass and keep Phase 2 output, as 3.1 says.
- `expert-naturalizer` returns `BLOCKED` → keep Phase 2 output as final, warn the user.
- `expert-naturalizer` returns `DONE_WITH_CONCERNS` → forward concerns to the user in the final verification block; do not auto-retry.
- Naturalizer breaks format scaffolding (e.g., strips H2 headers from a landing page) → restore `<task_dir>/pre_naturalize.md` over `output_path`; log the regression as a `DONE_WITH_CONCERNS` note.
