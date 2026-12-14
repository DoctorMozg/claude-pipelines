<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/hero/mz-creative.webp" alt="Mozg Creative Panels: expert panels &amp; writing" width="100%"></p>

# Mozg Creative Panels (`mz-creative`)

mz-creative adds five skills and 22 agents to Claude Code. Two run a panel of thinkers over your idea: `/brainstorm` generates options and `/expert` critiques a proposal. Three write: `/document` for technical docs, `/copywrite` for promotional copy, and `/naturalize` for text that reads like AI wrote it. It's for developers, founders and writers who want an idea pressure-tested from several angles, or docs and copy grounded in their own repo.

<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/gifs/mz-creative.gif" alt="/brainstorm: you approve a panel of five lenses, they ideate in parallel, synthesis merges the ideas into A, B and C, and voting stops when one idea reaches 3 votes" width="100%"></p>

**Works in:** Claude Code and Cowork. All five skills dispatch agents, and claude.ai chat loads skills without their agents, so the pipelines don't run there.

## Installation

```bash
claude plugin marketplace add DoctorMozg/claude-pipelines
claude plugin install mz-creative
```

Installing `mz-creative` also installs [mz-base](https://github.com/DoctorMozg/claude-pipelines/tree/master/plugins/mz-base), its dependency.

## Skills

### `/brainstorm`: Multi-Lens Ideation Panel

Picks 5 of the 16 lenses for you to approve. They then ideate in parallel, a panelist merges the ideas, and all five vote. It repeats for up to 5 rounds, stopping when one idea gets 3 votes. If none does, the report gives the top 2 or 3 with the vote split. Ideas are credited to their lens.

```
/brainstorm a pricing model for the new API tier
/brainstorm how to onboard non-technical admins to the dashboard
```

**Pipeline**: Panel selection, panel approval, parallel ideation, synthesis, voting rounds, then the report

### `/expert`: Delphi-Style Expert Consultation

Runs a fixed 3-round critique of one proposal by 5 lenses you approve first. Each panelist writes strengths, weaknesses, risks, suggestions, 1-5 scores and a confidence level. A neutral synthesizer summarizes each round, and panelists may change position after reading it. Every claim in the final report is tagged with its lens and round, such as `[lens-cto R2]`.

```
/expert review my proposed event-bus architecture in src/events/
/expert critique this RFC: <paste>
```

**Pipeline**: Intake, optional codebase scan, panel approval, 3 rounds (views, reactions, final positions), each followed by a synthesis, then the report

**Modifiers**: `scope:branch|global|working` has `expert-researcher` scan the repo first so critiques cite real code (default: none). `branch` is files changed on this branch, `working` uncommitted changes, `global` every file git doesn't ignore. `@doc:<path>` ingests an existing brief or RFC.

### `/document`: Technical Documentation Pipeline

Researches the codebase, drafts Diátaxis-aligned documentation (tutorial, how-to, reference, explanation, README, API), then runs the naturalize pass. Claims are grounded in real source, with no fabricated APIs. The result lands in `.mz/reports/`. A `@doc:` file you polish is left as it was.

```
/document write a README for the auth module
/document type:reference scope:branch the new webhook endpoints
/document @doc:docs/api.md polish the existing API reference
```

**Pipeline**: Codebase research, research approval, `expert-technical-writer` (opus), then auto-naturalize (sonnet)

**Modifiers**: `scope:branch|global|working` limits the research (default `global`). `type:tutorial|howto|reference|explanation|readme|api|all` (default `all`, the writer chooses). `@doc:<path>` polishes an existing document.

### `/naturalize`: AI-Text Rewriter

Rewrites AI-sounding text in one pass, with no approval gate. A local script scans the text first and lists the flagged spans: stock phrases, mechanical antithesis, fractal summaries, five-paragraph templates and similar patterns. `expert-naturalizer` edits only those spans and the template shapes a structural reference describes. Text with no findings comes back unchanged. Checks then confirm that every fact unit (code, URLs, versions, dates, numbers, names, quotes, negations) survived and that the rewrite introduced no new tell, with one fix-only re-dispatch if either fails. A script also checks the prose for banned punctuation (em and en dashes, semicolons, ellipsis characters, arrows). Given a file, it overwrites it in place, keeps the original under `.mz/task/`, and shows a diff. Pasted text comes back in chat.

The report gives pattern density, never a probability that a model wrote the text, and states how many fact units were preserved ("units preserved"). The skill improves how text reads and keeps its facts. It does not try to evade detectors. It never runs or calls an AI detector. To score text with one, run the detector's own tool yourself, such as Pangram's Python SDK, which returns a `fraction_ai_assisted` field ([docs](https://docs.pangram.com/sdk/python)).

With `voice:` it moves the text toward one writer's measured habits for the audience, such as final periods, commas and tone markers in chat. It does not impersonate the writer. `allow:` lets chosen punctuation through for a register that uses it. Use it on machine-sounding text, not as a proofreader for human writing.

```
/naturalize <paste your text here>
/naturalize @file:docs/intro.md
/naturalize research:yes @file:blog_draft.md
/naturalize preserve:leverage,robust @file:docs/risk.md
/naturalize voice:@file:notes/my-voice.md register:chat @file:reply.md
/naturalize allow:em-dash @file:cover_letter.md
/naturalize mode:audit @file:docs/intro.md
/naturalize mode:profile register:chat @file:samples/chat_1.md @file:samples/chat_2.md
```

**Pipeline**: optional web research, deterministic scan and fact inventory, `expert-naturalizer` (sonnet) edits the flagged spans, then fact, tell and punctuation checks (one fix-only retry), then in-place overwrite with a diff. `mode:audit` stops after the scan and writes a report. `mode:profile` skips the rewrite and measures samples.

**Modifiers**: `@file:<path>` (rewrite that file in place). `mode:audit` (report only: lists what reads as machine-written by priority and leaves the input as it was). `mode:profile` (measures `@file:` samples per register and writes a voice profile that `voice:` can read later). `register:<name>` (names the audience for `voice:`, and in profile mode groups the samples that follow it, default `general`). `preserve:<terms>` (comma-separated terms kept verbatim). `voice:@file:<profile>`. `allow:<punctuation>` (`em-dash`, `en-dash`, `semicolon`, `ellipsis`, `arrow`). `research:yes` (pulls newer AI-pattern data for that run and adds it to the scan).

### `/copywrite`: Promotional Copywriting Pipeline

Researches positioning and the project's existing voice, drafts copy in the format you ask for, then runs the naturalize pass. It won't invent metrics or named customers: the brief you approve lists the evidence available, and gaps are flagged as open questions.

```
/copywrite format:landing for the new analytics tier
/copywrite format:announcement @brief:specs/v2_release.md
/copywrite format:email scope:branch launch email for the rate-limit feature
```

**Pipeline**: Positioning and codebase tone research, brief approval, `expert-copywriter` (opus), then auto-naturalize (sonnet)

**Modifiers**: `format:landing|email|announcement|social|changelog|pitch` (required, asked for if missing). `scope:branch|global|working` for tone-matching against the repo's existing copy (default `global`). `@brief:<path>` (strongly recommended).

## Lens roster

The 16 lens agents (all opus) serve both `/brainstorm` and `/expert`.

| Domain         | Lenses                                           |
| -------------- | ------------------------------------------------ |
| Engineering    | engineer, cto, devops, security                  |
| Product/Market | product, data, seo                               |
| Creative       | artist, storyteller                              |
| Theoretical    | mathematician, scientist, philosopher, historian |
| Strategic      | economist, futurist                              |
| Human factors  | psychologist                                     |

## Support agents

| Agent                      | Model  | Role                                 |
| -------------------------- | ------ | ------------------------------------ |
| `expert-researcher`        | sonnet | Codebase research for `/expert`      |
| `expert-round-synthesizer` | sonnet | Summary between Delphi rounds        |
| `expert-report-writer`     | sonnet | Final `/expert` report               |
| `expert-technical-writer`  | opus   | Documentation for `/document`        |
| `expert-naturalizer`       | sonnet | AI-pattern rewriter                  |
| `expert-copywriter`        | opus   | Copy in the six `/copywrite` formats |

The `/expert` round synthesizer starts as a new instance and reads only the current round's panel outputs under the [review isolation contract](shared/review-isolation.md). Startup instruction omission still needs runtime qualification for later rules and hook context. Independent panel work finishes before isolation failures are reported, and an unavailable required synthesis leaves the round incomplete. Later-round critics deliberately receive the earlier summary and their own critique, and the final report writer reads all rounds.

## Writing pipelines

`/document` and `/copywrite` share one shape. The naturalize pass is mandatory. If it blocks, you get the un-naturalized draft and a warning.

```
├─ Phase 1: Research
│     └─ codebase scope + tone match (plus competitive positioning for /copywrite)
├─ Phase 1.5: Approval gate
│     └─ research or brief shown in chat, then Approve / Reject
├─ Phase 2: Write
│     └─ expert-technical-writer | expert-copywriter (opus)
└─ Phase 3: Auto-naturalize (mandatory)
      └─ expert-naturalizer edits scanned spans in place; facts and new tells are checked
```

Output locations:

```
.mz/task/<YYYY_MM_DD>_<skill>_<slug>/
├── state.md                                   every skill
├── panel.md, ideas_round_<N>*.md, history.md  brainstorm
├── intake.md, research.md, panel.md,
│   iter_<N>_<lens>.md, round_<N>_summary.md   expert (research.md only with scope:)
├── research.md                                document
├── brief.md                                   copywrite
├── input.md, output.md, findings.json, findings_after.json,
│   facts.json, facts_diff.json, extra_patterns.tsv,
│   web_research.md, voice.md, samples/,
│   profile_metrics.json                       naturalize (extra_patterns.tsv and
│                                              web_research.md only with research:yes,
│                                              voice.md only with voice:, samples/ and
│                                              profile_metrics.json only with mode:profile)
├── <file-slug>/                               naturalize multi-file worker run: one folder per file
│                                              with its own working files and report.md
└── pre_naturalize.md, findings.json,
    findings_after.json, facts.json,
    naturalize_report.md                       document and copywrite (naturalize pass)

.mz/reports/<YYYY_MM_DD>_<skill>_<slug>.md     final output of every skill
```

## Workflows

- **Brainstorm to copy**: `/brainstorm <positioning angles>`, then `/copywrite format:landing @brief:<brainstorm report>`.
- **Research or build to docs**: `/deep-research` (mz-research-pipe) or `/build` (mz-dev-pipe), then `/document type:reference`.

## T3 Code

Everything here is optional and happens only when the session runs in T3 Code, including this plugin installed in Codex under T3, and anywhere else nothing changes.

- `/brainstorm`, `/expert`, `/document` and `/copywrite` show the panel, brief or research at their approval gate through T3's `send_to_user` tool, in full, instead of as a plain chat message. Over 4000 characters, a message goes out as a short summary plus the artifact's path.
- `/naturalize` adds a blind pairwise judge from the other model family, Codex when the run is on Claude and Claude Opus when it is on OpenAI. The judge runs on a rewrite only, after the fix round: two T3 child agents each get the original and the rewrite in a different order, without being told which is which, and say which reads as written by a person and which facts one text has that the other lacks. The report prints the result on a `Judge:` line, and the judge only reports: it changes no text and never blocks. Passing `reviewer-family:claude` skips it. For a different reviewer, add `T3 cross reviewer: <provider>/<model>` to your project's `CLAUDE.md`.
- `/expert` also renders a one-screen summary page of its final report in the thread, while the markdown report stays the source of truth.
- Once a provider hits its usage limit, it is skipped until its reset time, recorded in `.mz/t3-providers.md`.

## Data and network

The plugin runs inside your Claude Code session and has no server of its own. As in any session, your prompts and the files Claude reads go to the model you use. Beyond that:

- **No hooks, no telemetry.** mz-creative ships no hooks or MCP servers, and nothing is sent to the author. It runs two local entry points from `scripts/`, both used by `/naturalize`. The other files there are the pattern table and the Python modules `text_checks.py` imports. `forbidden-punctuation.sh` checks the rewrite and prints `file:line: <name> <char>` per banned character in prose. It skips code, URLs, quotes and preserved terms, and writes nothing. `text_checks.py` scans for patterns, inventories fact units and measures writing samples. It uses only the python3 standard library, reads only the files it is given, writes JSON only into `.mz/task/`, and makes no network call. `/document` and `/copywrite` run it too in their naturalize pass, so `python3` must be on your PATH.
- **Files and git.** Task state and working files go to `.mz/task/<task_name>/` and reports to `.mz/reports/`, both under the project root. `/document` and `/copywrite` put their output there rather than editing your files. `scope:` runs read-only git commands (`diff`, `ls-files`, `status`, `log`, `merge-base`), and the skills pre-approve no commit, fetch or push.
- **`/naturalize` overwrites your file.** With `@file:<path>`, it saves the original to `.mz/task/<task_name>/input.md`, overwrites the file without asking, and shows a diff. Pasted text changes no file, and neither do `mode:audit` and `mode:profile`, which write only their report or profile and their task files under `.mz/`.
- **Approval gates.** `/brainstorm`, `/expert`, `/document` and `/copywrite` stop once for Approve or Reject. Other replies are feedback, and a missing answer is never approval. Before the gate they only plan: panel selection, an optional `/expert` codebase scan, or codebase and positioning research. Panelists, drafting and the naturalize pass run after approval.
- **Web access uses Claude Code's WebSearch and WebFetch.** It happens in `/copywrite` research for `landing`, `pitch` and major `announcement` formats, before the brief gate. `/brainstorm` lenses may also look up data or precedent. `expert-researcher` uses it only with `scope:`, and `/naturalize research:yes` goes through mz-base's `pipeline-web-researcher`. The two writers have the tools, but `/document` and `/copywrite` don't ask for web use. `expert-naturalizer` has no web tools.
- **Under T3 Code, `/naturalize` can send your text to another provider.** The blind judge gets both the original and the rewrite, so the full text of the file or passage goes to another installed agent, which runs under its own account and provider (OpenAI for Codex). `reviewer-family:claude` turns it off. `/expert` also writes its summary page as `summary.html` in `.mz/task/<task_name>/`, and quota state goes to `.mz/t3-providers.md`. The T3 tools are a local MCP server.

## Support

- Issues: <https://github.com/DoctorMozg/claude-pipelines/issues>
- Email: drmozg@gmail.com
- Privacy: [PRIVACY.md](https://github.com/DoctorMozg/claude-pipelines/blob/master/PRIVACY.md)

## License

[MIT](https://github.com/DoctorMozg/claude-pipelines/blob/master/LICENSE)
