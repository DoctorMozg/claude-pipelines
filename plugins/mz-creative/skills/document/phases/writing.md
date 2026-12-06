# Phase 2: Writing + Phase 3: Naturalize Pass

## Phase 2: Writing (expert-technical-writer)

### 2.1 Prepare dispatch context

Compute the output path:

```
output_path = <PROJECT_ROOT>/.mz/reports/<task_name>.md
```

`<task_name>` comes from setup, so it already carries any `_v2`, `_v3` collision suffix and the report shares it.

### 2.2 Dispatch expert-technical-writer

Dispatch the agent with a compact, task-specific prompt. Do **not** repeat the agent's general instructions — the agent file is self-contained.

Dispatch prompt template:

```
Brief: <one-paragraph summary of what to document>
Diátaxis type(s): <e.g., reference, or tutorial+reference, or all>
Output path: <output_path, absolute>
Source artifacts:
  - <PROJECT_ROOT>/.mz/task/<task_name>/research.md
  - @doc:<path>  (only if user passed @doc: modifier)
Polish mode: <yes if @doc: provided, else no>
Word-count guidance: <e.g., 500–1500 for README, 1000–3000 for full reference>
Audience: <e.g., developers integrating the API, end users following a tutorial>
Constraints from research.md: <copy any hard constraints listed there>
```

Dispatch as a single Agent tool call. Use `subagent_type: expert-technical-writer`. Wait for its result before Phase 3.

### 2.3 Validate the output

After the agent returns:

1. Verify the output file exists and is non-empty.
1. Verify the agent emitted `STATUS: DONE` or `STATUS: DONE_WITH_CONCERNS`. On `BLOCKED` or `NEEDS_CONTEXT`, re-dispatch once with clarification; if it fails again, escalate to the user via AskUserQuestion.
1. Read the output file. Spot-check: does it have headers, code examples, and the requested Diátaxis structure?
1. For tutorials and how-tos, trace a representative workflow from its prerequisites to the stated result. Check against the source and any supplied runtime evidence for the documented revision. State which examples have been exercised and which have only static evidence. Carry that distinction into the final report.

If the file is malformed (no headers, no code blocks, wrong language), escalate to the user. Do not auto-retry more than once.

Update `state.md`: phase → `writing_complete`, append the output path, relative to the project root, to `FilesWritten`.

## Phase 3: Auto-naturalize Pass (expert-naturalizer)

This phase runs automatically after Phase 2. No approval gate. A script scans the document, the naturalizer edits only the spans it flagged in place, and the checks afterwards confirm the facts survived. `task_dir` is `<PROJECT_ROOT>/.mz/task/<task_name>`.

### 3.1 Scan the draft

The output path from Phase 2 becomes both the input and the output for the naturalizer (in-place rewrite).

1. Read `output_path` and Write it verbatim to `<task_dir>/pre_naturalize.md`. That copy is the baseline for the checks and the backup a revert restores.
1. Run `<TEXT_CHECKS> scan <task_dir>/pre_naturalize.md --out <task_dir>/findings.json` as a command of its own.
1. Run `<TEXT_CHECKS> facts <task_dir>/pre_naturalize.md --out <task_dir>/facts.json` as a command of its own.

If either command exits 2, or can't run at all (exit 126 or 127, or `python3` not found), skip the naturalize pass: keep the Phase 2 output, record `Naturalize: skipped (<stderr>)` in `state.md`, add that reason as a concern line under the final block and go to the final output, as on `BLOCKED`.

### 3.2 Dispatch expert-naturalizer

Dispatch prompt template:

```
Mode: in-place rewrite
Input file: <output_path from Phase 2>
Output file: <same path — overwrite>
Report file: <task_dir>/naturalize_report.md
Findings file: <task_dir>/findings.json
Fact inventory: <task_dir>/facts.json
Structural reference: <PLUGIN_ROOT>/skills/naturalize/references/structural-patterns.md
Medium: docs
Preserve:
  - All code blocks (fenced and inline)
  - All tables
  - All headers labeled with Diátaxis type tags ([Tutorial], [Reference], etc.)
  - All proper names from the codebase: <comma-separated list of API names from research.md public surface>
  - All version strings, file paths, URLs
  - Technical terms from research.md's public surface that a finding may flag: <list>
Long-document handling: <chunk by H2 when findings.json `words` is over 2000, else single pass>
```

Expand `<task_dir>` and `<PLUGIN_ROOT>` to absolute paths before dispatching. Dispatch as a single Agent tool call. `subagent_type: expert-naturalizer`. Wait for completion.

### 3.3 Validate the rewrite

After the agent returns:

1. If the agent emitted `STATUS: BLOCKED`, Write `<task_dir>/pre_naturalize.md` back over `output_path` if it changed, record `Naturalize: skipped (naturalizer blocked)` and warn the user that naturalization did not run. Skip the rest of this step.
1. Verify the output file still exists and is non-empty.
1. Read `<task_dir>/naturalize_report.md`; it has `## Naturalization report` with `**Spans edited**` and `**Units changed on purpose**`.
1. Run `<TEXT_CHECKS> facts <task_dir>/pre_naturalize.md <output_path>` as a command of its own. Exit 1 prints one `dropped <kind>: <text> (line <n>)` or `added <kind>: <text> (line <n>)` line per changed unit.
1. Run `<TEXT_CHECKS> scan <output_path> --out <task_dir>/findings_after.json --baseline <task_dir>/findings.json` as a command of its own. Exit 1 prints `introduced` and `rhythm` lines.
1. A `dropped` or `added` line of kind `code`, `url` or `version` means a revert, even when the report lists that unit under `**Units changed on purpose**`: Write `<task_dir>/pre_naturalize.md` back over `output_path` and record `Naturalize: reverted (<units>)`, because technical precision outranks style.
1. Compare edited prerequisites, actions and expected results with the checked draft. If their meaning changed, restore the pre-naturalization draft and record the affected steps in the revert reason.
1. Every other failing line is a concern, forwarded under the final block. There is no fix re-dispatch here. A check that exits 2 is a concern too, with its stderr.

Update `state.md`: set `Phase: complete`, `Status: complete`, `phase_complete: true` and `what_remains: []`, and record the `Naturalize:` line.

## Final output

Emit the final verification block defined in SKILL.md → Verification:

```
Documentation pipeline complete.
Task dir:   .mz/task/<task_name>/
Report:     .mz/reports/<task_name>.md
Diátaxis:   <types from the document, e.g., tutorial+reference>
Naturalize: applied (units <a>/<b>, density <x> to <y>, tells introduced <n>) | reverted (<units>) | skipped (<reason>)
Files:
  - research.md
  - naturalize_report.md
  - <output>.md (post-naturalize)
```

`applied` takes `Units preserved` from the facts diff and `Pattern density` and `Introduced` from the baseline scan. List the concerns from 3.3 below the block, one per line, along with the example verification status from 2.3.

## Error Handling within these phases

- `expert-technical-writer` returns `BLOCKED` → re-dispatch with clarification once. If still blocked, escalate via AskUserQuestion: offer to write a partial doc or abort.
- `expert-technical-writer` returns `NEEDS_CONTEXT` → read the agent's stated missing piece, fix in research.md or dispatch prompt, re-dispatch.
- `TEXT_CHECKS` exits 2, or can't run because `python3` is missing, on the draft scan or inventory → skip the naturalize pass and keep Phase 2 output, as 3.1 says.
- `expert-naturalizer` returns `BLOCKED` → keep Phase 2 output as final, warn the user.
- `expert-naturalizer` returns `DONE_WITH_CONCERNS` → forward concerns to the user in the final verification block; do not auto-retry.
