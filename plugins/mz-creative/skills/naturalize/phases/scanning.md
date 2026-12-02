# Phase 1: Scan and Fact Inventory

`<task>` below is `<PROJECT_ROOT>/.mz/task/<task_name>`, or the file's subfolder `<task_name>/<file-slug>` in a multi-file worker run, so findings and fact files never collide. `input.md` there holds the verbatim input from Phase 0. The research files in 1.1 belong to the whole run and sit at the task root, `<PROJECT_ROOT>/.mz/task/<task_name>`.

Run every `<TEXT_CHECKS>` and `PUNCTUATION_CHECK` call as a command of its own, not chained with `;`, `&&` or a pipe, because each Bash grant matches one command. Expand `<TEXT_CHECKS>` to the command in SKILL.md Constants, absolute path included.

## 1.1 Newer patterns (`research:yes` only)

Skip this step unless the user passed `research:yes`, or when an earlier file of a multi-file worker run already did it. Otherwise dispatch `pipeline-web-researcher` (mz-base) with this brief:

```
Topic: AI-generated text patterns reported in 2025 and 2026 (phrases, sentence templates, punctuation tells)
Sources to prioritize: Wikipedia "Signs of AI writing" (its era tags), peer-reviewed corpus studies, Graphite's AI tells
Banned: AI-generated pattern lists, undated blogs, social posts
Output: one row per pattern, tab-separated, in this column order:
family<TAB>tier<TAB>era<TAB>pattern<TAB>acceptable<TAB>target<TAB>note
- family: kebab-case group name
- tier: 1 (wrong on any single use), 2 (wrong when two cluster in a paragraph), 3 (wrong only when dense across the document) or report (list only)
- era: 2023, 2025, 2026 or timeless
- pattern: a Python regex matched case-insensitively against one sentence
- acceptable: when the hit is fine in context, or empty
- target: the plain move that replaces it, such as "cut the phrase" or "name who said it"
- note: the source URL
Return the rows and a short note on the sources inline.
```

The brief carries no pattern list, since the scan drops a row that duplicates a shipped one. The researcher is read-only, so write its rows yourself to `<PROJECT_ROOT>/.mz/task/<task_name>/extra_patterns.tsv`, under the header line `family<TAB>tier<TAB>era<TAB>pattern<TAB>acceptable<TAB>target<TAB>note` with real tabs, and its prose verbatim to `<PROJECT_ROOT>/.mz/task/<task_name>/web_research.md`. Neither file ever goes to `expert-naturalizer`. Set `ExtraPatterns` in `state.md` and add both paths to `FilesWritten`. With no usable rows, set `ExtraPatterns: none` and continue.

## 1.2 Scan the input

```
<TEXT_CHECKS> scan <task>/input.md --out <task>/findings.json [--patterns <PROJECT_ROOT>/.mz/task/<task_name>/extra_patterns.tsv]
```

Pass `--patterns` only when `ExtraPatterns` names a file. Stdout's first line is the summary (`Pattern density: <x> per 1,000 words (<n> findings, <w> words)`); `findings.json` holds the flagged spans, each with its family, tier, line and positive target.

- **Exit 0**: the scan ran. Zero findings is a valid result, and Phase 2 still dispatches `expert-naturalizer`: the scan can't see structural templates, so the agent checks the text against the structural reference and returns clean text unchanged. Never skip the dispatch or copy the input to the output yourself.
- **Exit 2** naming `extra_patterns.tsv` in its stderr line: delete the line it names from that file and run the scan once more. A second exit 2 on the file sets `ExtraPatterns: none`, records a concern, and runs the scan without `--patterns`.
- **Exit 2** on the input, or `python3` missing: set `Status: failed` with the stderr in `what_remains` and stop. Rewriting without findings would be a blind pass.

## 1.3 Fact inventory

```
<TEXT_CHECKS> facts <task>/input.md --out <task>/facts.json
```

`facts.json` lists every fact unit (code, URLs, versions, dates, quotes, numbers, names, negations, qualifiers) that the rewrite has to keep. Stdout is one summary line, `Units: <n> (...)`. Exit 2 is handled as in 1.2: `Status: failed` with the stderr.

## 1.4 Record and route

Read `words` from `findings.json`. Update `state.md`: `Phase: 1`, `phase_complete: true`, `FindingsFile`, `FactInventory`, `InputWords`, and add `findings.json` and `facts.json` to `FilesWritten`. Emit the two summary lines in the chat.

With `mode:audit`, continue with `<SKILL_DIR>/phases/audit.md`. Otherwise continue with `<SKILL_DIR>/phases/rewriting.md`.
