# Phase 3: Check and Apply

`<task>`, `output_path` and `report_path` are as in `<SKILL_DIR>/phases/rewriting.md` 2.1. `voice.md` and `extra_patterns.tsv` sit at the task root, `<PROJECT_ROOT>/.mz/task/<task_name>`, even when `<task>` is a file's subfolder. Every number below comes from a script's stdout or JSON; never estimate one.

## 3.1 Run the checks

Run each command on its own, not chained with `;`, `&&` or a pipe, because each Bash grant matches one command. Keep every exit code and stdout.

1. Punctuation: `<PUNCTUATION_CHECK> <preserve flags> <allow flags> <output_path>`. `<preserve flags>` is one `--preserve '<term>'` per `PreserveTerms` entry and `<allow flags>` one `--allow <name>` per `AllowedPunctuation` entry, or nothing. It checks prose only; code, URLs, quotes and preserved terms are skipped, and `report_path` isn't checked at all.
1. Facts: `<TEXT_CHECKS> facts <task>/input.md <output_path> --out <task>/facts_diff.json`. Stdout opens with `Units preserved: <a>/<b>`, then one `dropped <kind>: <text> (line <n>)` or `added <kind>: <text> (line <n>)` line per changed unit.
1. Tells and rhythm: `<TEXT_CHECKS> scan <output_path> --out <task>/findings_after.json --baseline <task>/findings.json`, plus `--patterns <PROJECT_ROOT>/.mz/task/<task_name>/extra_patterns.tsv` when `ExtraPatterns` names a file. With `voice:`, add `--profile <PROJECT_ROOT>/.mz/task/<task_name>/voice.md`, and `--register <name>` when the report's `**Register**` names a `## Register: <name>` section of `voice.md` (without it only `## Constants` caps apply). Stdout gives the density and findings before and after, `introduced <family>: "<span>" (line <n>)` lines, the rhythm line with any `rhythm <reason>` lines, `Clean sentences kept: <a>/<b>`, and `marker over <marker>: ...` lines.
1. Copied runs, only with `voice:`: `<TEXT_CHECKS> copy <output_path> --input <task>/input.md --against <PROJECT_ROOT>/.mz/task/<task_name>/voice.md`. Stdout opens with `Copied runs: <n>`, then one `copied: "<span>" (line <n>)` line per run.

Exit 0 means the check is clean and exit 1 that it printed lines. Exit 2 means it couldn't run: that check is `not run` with its stderr, and the others still count. A `PUNCTUATION_CHECK` exit 2 sets `PunctuationCheck: not run`.

## 3.2 Classify the results

- **Punctuation**: every stdout line goes to the fix. `PunctuationCheck: clean` or `concerns`.
- **Facts**: read `**Units changed on purpose**` in `report_path`. A `dropped` or `added` line of kind `code`, `url` or `version` always goes to the fix, even when the report lists it, because exact technical text never changes for style. A line of another kind is explained when a listed unit has the same kind and the same text. The script collapses whitespace in a label and cuts one over 80 characters, ending it with `…`. For a cut label, drop the `…` and match the rest as a prefix of the listed text. Every other fact line goes to the fix. `FactCheck: clean` (no lines), `explained` (all lines explained) or `concerns`.
- **Tells**: every `introduced` line goes to the fix. `rhythm` lines are concerns only and never go to a fix, because asking for rhythm invites programmatic wobble. `TellCheck: clean` or `concerns`.
- **Voice**: every `marker over` line goes to the fix. `VoiceCheck: clean`, `concerns`, or `n/a` without `voice:`.
- **Copies**: every `copied:` line goes to the fix. `CopyCheck: clean`, `concerns`, or `n/a` without `voice:`.

## 3.3 One fix-only re-dispatch

When any line went to the fix, send one dispatch to `expert-naturalizer` and wait for it. `MAX_FIX_DISPATCHES` is 1: there is never a second fix and never a second rewrite.

```
Mode: fix
Input file: <task>/input.md
Output file: <output_path>
Report file: <report_path>
Findings file: <task>/findings_after.json
Medium: <the Medium line of the rewrite dispatch, or omit it>
Allowed punctuation: <the allow: names, or omit this line>
Lines to fix:
<every line that went to the fix, verbatim, grouped by check>
```

Set `FixDispatched: yes` and update `state.md` before and after. Then run every check in 3.1 once more and classify again as in 3.2, reading the report afresh, since the fix may list units it kept changed on purpose. Whatever is still left stays in the state keys and the final block; it is never sent to another dispatch. A `BLOCKED` or `NEEDS_CONTEXT` from the fix leaves the rewrite as it was and the first round's results stand. Without lines to fix, set `FixDispatched: no`.

## 3.4 Append the checks to the report

Read `report_path`, then append this section after its last line with the Edit tool, never a Bash redirect (a sandbox may mount the folder read-only), filled from the final run of each check:

```
## Checks
- Units preserved: <a>/<b>
- Pattern density: <x> to <y> per 1,000 words (findings <n> to <m>)
- Tells introduced: none | <family: span>, ...
- Rhythm: burstiness <b> to <a> | skipped (<reason>)
- Clean sentences kept: <a>/<b>
- Punctuation: clean | <lines> | not run: <reason>
- Voice markers: within profile | <marker over cap> | no profile
- Copied from exemplars: none | <runs> | no profile
```

A check that couldn't run writes `not run: <stderr>` after its label. The cross-family judge adds its own line in 3.5. A rhythm regression adds its `rhythm` reasons in parentheses after the rhythm values.

## 3.5 Cross-family judge (T3 Code)

An optional blind pairwise check that reports and never blocks: it changes no text, adds no fix dispatch and sets no concern. Follow `<PLUGIN_ROOT>/shared/review-isolation.md`, "Cross-family reviewer (T3 Code)", and `<PLUGIN_ROOT>/shared/host-t3.md`; this orchestrator delegates. It runs on a rewrite only, once the fix round is over. Detect the host once and record `host:` and the `cross-family:` line in `state.md`. A plain host records `unavailable (plain host)`, `reviewer-family:claude` records `off`, worker mode records `unavailable (plain host)`, and each skips the rest.

1. Start two children with `delegate_task` (`role: "review"`, `mode: "async"`, the target host-t3.md picks), one per order. Each brief holds the two texts inline as `Text A` and `Text B`, the original and `output_path` in one order and swapped in the other, and never says which is the rewrite. It asks which text reads as written by a person, and which fact units (numbers, names, versions, code, URLs, claims) one text has that the other lacks. It asks for the reply `MORE_HUMAN: A|B|neither` followed by the fact lines. Keep both `taskId`s in `state.md`.
1. Collect both (`t3_background_wait` while they run, then `task_status`). Map each answer back to original or rewrite. Both orders naming the rewrite give `rewrite`, both naming the original give `original`, and any disagreement or `neither` gives `tie`. Fact lines go in as `changed` when either order lists one.
1. Append `- Cross-family judge: <rewrite|original|tie>, facts <unchanged|changed: list> (<provider>/<model>, both orders)` to the report's `## Checks` and fill the `Judge:` line of the final block. A judge that failed or returned nothing usable gives `failed (<reason>)` there. A `changed` fact line or an `original` result is shown to the user and nothing more.

## 3.6 Apply

- **Inline input** (`InputSource: inline`): show the rewritten text from `output_path` in the chat. Set `FileUpdateApplied: n/a`.
- **File input** (`InputSource: file:<path>`): read `output_path` and write its contents to `<path>` with the Write tool, not `cp`, so the user's file-edit permissions apply. Ask nothing, since the original stays in `input.md`. Then run `diff -u <task>/input.md <path>` on its own; exit 1 only means the files differ. Show the diff in the chat, cut to its first 60 lines with a note giving the full command when it runs longer. Set `FileUpdateApplied: yes`.

If `<path>` can no longer be written, leave it alone, set `FileUpdateApplied: no`, and point the user at `output_path`.

## Final output

Set `Phase: complete`, `Status: complete`, `phase_complete: true` and `what_remains: []` in `state.md`, and add `facts_diff.json` and `findings_after.json` to `FilesWritten`. Then emit the final block defined in SKILL.md under Verification, filled from the final run of each check, with `report_path` as this run set it. Every check left at `concerns` or `not run` shows its lines or reason in that block. In worker mode those lines also go under `## Concerns`, and the unit ends `STATUS: DONE_WITH_CONCERNS`.
