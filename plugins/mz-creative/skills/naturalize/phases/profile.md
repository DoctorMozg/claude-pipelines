# Phase: Voice Profile (`mode:profile`)

A profile measures a writer's samples and records the numbers, per register, in a file that `voice:@file:` reads later. `<task>` is `<PROJECT_ROOT>/.mz/task/<task_name>`. Phase 0 already wrote each sample verbatim to `<task>/samples/<register>_<n>.md` and listed them in `ProfileSamples`. Every step below reads those copies, never the user's files, and nothing rewrites a sample.

## 1. Measure the samples

Run on its own, with one `<register>=<path>` per `ProfileSamples` entry and absolute paths:

```
<TEXT_CHECKS> profile --sample <register>=<task>/samples/<register>_<n>.md ... --out <task>/profile_metrics.json
```

Stdout is one summary line, `Registers: <name> (<n> samples, <w> words[, low evidence: <reasons>]), ...`. Emit it in the chat. Exit 2 sets `Status: failed` with its stderr in `what_remains` and stops, because a profile without measured numbers would be guesswork.

## 2. Dispatch expert-naturalizer

`profile_path` is `<PROJECT_ROOT>/.mz/reports/<task_name>.md`. If that file already exists, append `_v2`, `_v3` to the name until it doesn't.

```
Mode: profile
Samples:
<register>: <task>/samples/<register>_<n>.md
<one line per sample, in ProfileSamples order>
Profile metrics: <task>/profile_metrics.json
Output file: <profile_path>
```

Expand every placeholder to an absolute path. Dispatch it as a single Agent tool call with `subagent_type: expert-naturalizer` and wait for it. Update `state.md` before and after, with `Phase: profile`.

## 3. Validate the profile

Read `profile_metrics.json` and `profile_path`, then check:

1. `profile_path` exists and is non-empty, and the agent emitted `STATUS: DONE` or `STATUS: DONE_WITH_CONCERNS`.
1. Every register in the JSON's `registers` has a `## Register: <name>` section.
1. Each such section has a `- Sentence length: median <m>, p90 <p> words` line whose two numbers equal that register's `sentence_length.median` and `sentence_length.p90` as numbers (`27` and `27.0` match).
1. Each section's `Evidence:` line says `ok` when the register's `low_evidence` list is empty and names its reasons otherwise.

The numbers belong to the script, so a sentence-length line that disagrees with the JSON is corrected in place with Edit to the JSON's values and recorded as a concern. A missing register section is a concern for the final block, not a reason to dispatch again. On `BLOCKED`, escalate via AskUserQuestion. On `NEEDS_CONTEXT`, re-dispatch once with the missing context.

## Final output

Set `Phase: complete`, `Status: complete`, `phase_complete: true`, `what_remains: []` and `FileUpdateApplied: n/a` in `state.md`, and add `profile_metrics.json` and `profile_path`, relative to the project root, to `FilesWritten`. Count samples and registers from the JSON, copy each register's `low_evidence` reasons, then emit:

```
Voice profile complete.
Task dir:  .mz/task/<task_name>/
Profile:   <profile_path, relative to the project root> (pass it as voice:@file:<that path>)
Samples:   <n> in <r> registers
Low evidence: none | <register>: <reasons>
File update: none (profile mode)
```

List any concern from step 3 below the block.
