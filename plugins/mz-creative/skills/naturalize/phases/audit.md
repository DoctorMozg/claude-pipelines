# Phase: Audit (`mode:audit`)

An audit reports what reads as machine-written and leaves the input exactly as it was. It runs after `<SKILL_DIR>/phases/scanning.md`, so `<task>/input.md`, `<task>/findings.json` and `<task>/facts.json` already exist. `<task>` is `<PROJECT_ROOT>/.mz/task/<task_name>`. There is no `output.md`, no apply step and no fix dispatch.

## 1. Punctuation lines on the input

Run on its own, not chained with `;`, `&&` or a pipe:

```
<PUNCTUATION_CHECK> <preserve flags> <allow flags> <task>/input.md
```

`<preserve flags>` and `<allow flags>` are built as in `<SKILL_DIR>/phases/checking.md` 3.1, or are empty. Keep its stdout. Exit 1 only means the input has banned punctuation, which is what the audit reports, so it isn't a failure. Exit 2 sets `PunctuationCheck: not run` and the dispatch says `Punctuation lines: not run: <stderr>`.

## 2. Dispatch expert-naturalizer

`report_path` is `<PROJECT_ROOT>/.mz/reports/<task_name>.md`. If that file already exists, append `_v2`, `_v3` to the name until it doesn't.

Pass the findings file by path and never quote its spans, the pattern table or any word list in the prompt.

```
Mode: audit
Input file: <task>/input.md
Report file: <report_path>
Findings file: <task>/findings.json
Fact inventory: <task>/facts.json
Structural reference: <the absolute path of <SKILL_DIR>/references/structural-patterns.md>
Medium: <one of chat, email, docs, web, long-form, README, PR description, social, from the file's extension or path when obvious, else omit this line>
Punctuation lines:
<the punctuation check's stdout verbatim, or "none" on exit 0, or "not run: <stderr>">
```

Expand every placeholder to an absolute path. Dispatch it as a single Agent tool call with `subagent_type: expert-naturalizer` and wait for it. Update `state.md` before and after, with `Phase: audit`.

## 3. Validate the report

1. `report_path` exists and is non-empty, and the agent emitted `STATUS: DONE` or `STATUS: DONE_WITH_CONCERNS`.
1. The report opens with `# Naturalize audit:` and holds the summary line `P0 <n>, P1 <n>, P2 <n>, judgment calls <n>` and the `Pattern density:` line.
1. It has all five sections: `## P0: fix first`, `## P1: clear tells`, `## P2: polish`, `## Judgment calls` and `## Leave as is`.
1. Items quote their span in double quotes with a line number, as `- line <n>: "<span>" (...)`. A section may say `none` instead.
1. For `@file:` input, run `diff -u <task>/input.md <path>` on its own. Exit 0 is expected. If the user's file changed, Write the contents of `input.md` back to `<path>` and record a concern, because an audit never edits the input.

A missing section, summary line or quoted span is a concern for the final block, not a reason to dispatch again. On `BLOCKED`, escalate via AskUserQuestion. On `NEEDS_CONTEXT`, re-dispatch once with the missing context.

## Final output

Set `Phase: complete`, `Status: complete`, `phase_complete: true`, `what_remains: []` and `FileUpdateApplied: n/a` in `state.md`, and add `report_path`, relative to the project root, to `FilesWritten`. Take the counts from the report's summary line and the density from `pattern_density` in `findings.json`, then emit:

```
Naturalize audit complete.
Task dir:  .mz/task/<task_name>/
Report:    <report_path, relative to the project root>
Input:     <source> (<words> words)
Findings:  P0 <n>, P1 <n>, P2 <n>, judgment calls <n>
Patterns:  density <x> per 1,000 words
File update: none (audit mode)
```

List any concern from step 3 below the block.
