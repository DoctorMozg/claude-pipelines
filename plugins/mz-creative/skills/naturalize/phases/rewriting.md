# Phase 2: Rewrite (expert-naturalizer)

## 2.1 Paths

```
output_path = <task>/output.md
report_path = <PROJECT_ROOT>/.mz/reports/<task_name>.md
```

`<task>` is the task folder, or the file's subfolder in a multi-file worker run (`phases/scanning.md`). In that case `report_path` is `<task>/report.md`, so each file keeps its own report. Otherwise, if the report file already exists, append `_v2`, `_v3` to its name until it doesn't. Phase 3 and the final block use `report_path` as set here. `input.md`, `findings.json` and `facts.json` in `<task>` come from Phases 0 and 1. For `@file:` input `input.md` is the kept original, so nothing writes to it after setup.

## 2.2 Dispatch expert-naturalizer

Compose a compact dispatch. Don't repeat the agent's general instructions: the agent file is self-contained. Pass the findings file by path and never quote its spans, the pattern table or any word list in the prompt, because naming the words primes the rewriter to use them.

```
Mode: standalone rewrite
Input file: <task>/input.md
Output file: <output_path>
Report file: <report_path>
Findings file: <task>/findings.json
Fact inventory: <task>/facts.json
Structural reference: <the absolute path of <SKILL_DIR>/references/structural-patterns.md>
Preserve: <terms from preserve:, or "none beyond the fact inventory">
Specificity gaps: list each vague claim in the report; the output replaces the user's text, so it carries no [SPECIFICITY NEEDED] marker
Medium: <one of chat, email, docs, web, long-form, README, PR description, social, from the file's extension or path when obvious, else omit this line>
Voice profile: <PROJECT_ROOT>/.mz/task/<task_name>/voice.md   (only with voice:, else omit this line)
Register: <the register: name, or the audience the user named such as "client chat", else omit this line>
Allowed punctuation: <the allow: names, else omit this line>
Long-document handling: <chunk by H2 when InputWords exceeds CHUNK_THRESHOLD, else single pass>
```

Expand every placeholder to an absolute path before dispatching. Dispatch it as a single Agent tool call with `subagent_type: expert-naturalizer` and wait for it. Update `state.md` before and after.

## 2.3 Validate the rewrite

1. `output_path` and `report_path` both exist and are non-empty.
1. The agent emitted `STATUS: DONE` or `STATUS: DONE_WITH_CONCERNS`.
1. `report_path` has `## Naturalization report` with `**Spans edited**` and `**Units changed on purpose**`. If either is missing, record a concern; Phase 3 then treats every fact line as unexplained.
1. `output_path` holds only the rewritten text. If the agent appended a `## Naturalization report` section anyway, move that section and the `---` above it into `report_path`.
1. Every `preserve:` term from the input still appears in the output. Code, URLs, numbers and the other fact units are checked by the facts diff in Phase 3.
1. `output_path` holds no `[SPECIFICITY NEEDED]` marker, because Phase 3 copies it over the user's file. Delete any marker that slipped through with Edit, leaving its sentence as written, and add that sentence to `report_path` under the specificity gaps.

On `BLOCKED`, leave the user's file untouched and escalate via AskUserQuestion. On `NEEDS_CONTEXT`, re-dispatch once with the missing context, usually a clearer preserve list. In worker mode, a `BLOCKED` or an unsettled `NEEDS_CONTEXT` ends the unit as `STATUS: BLOCKED` (SKILL.md, Worker Mode).

Update `state.md`: `Phase: 2`, `phase_complete: true`, and add `output_path` and `report_path`, relative to the project root, to `FilesWritten`. Then continue with `<SKILL_DIR>/phases/checking.md`.
