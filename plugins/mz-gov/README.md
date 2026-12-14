<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/hero/mz-gov.webp" alt="Mozg Governance: AI-era dev governance" width="100%"></p>

# Mozg Governance (`mz-gov`)

mz-gov turns a substantial design decision into a reviewed, durable record: an ADR, RFD or design doc in `docs/`, with an AI-provenance block and a human's recorded sign-off. It's for solo developers and small teams building with AI coding agents who want the reasoning behind agent-proposed changes written down and approved by a person. `/govern` first asks you what you want from the decision and researches the code and the options, then routes it to the right artifact and pressure-tests it with a critic panel before asking for sign-off. `/gov-program` governs a whole architecture as one design doc plus child ADRs that cover it fully, and `/gov-design-sync` rebuilds that doc when its ADRs change. `/gov-backfill` mines an existing ungoverned repository — code, git log, `.mz/` memory/tasks, and Claude/Codex/Antigravity session history — using parallel subagents, clusters decisions by meaning at any project scale, puts every heavy ADR through the full critic panel, and writes the human-signed ADR set. `/gov-init` installs a CLAUDE.md policy that tells Claude to run `/govern` on its own, and `/gov-review` audits the records you already have one at a time. `/gov-validate` checks them all together for conflicts and gaps.

**Works in:** Claude Code and Cowork. Installing mz-gov also installs `mz-base`, whose researchers `govern` and `gov-program` dispatch. `govern`, `gov-program`, `gov-design-sync`, `gov-review` and `gov-validate` dispatch agents, which claude.ai chat doesn't load. `gov-init` dispatches none but edits `CLAUDE.md` on disk, so run it in Claude Code.

## Installation

```bash
claude plugin marketplace add DoctorMozg/claude-pipelines
claude plugin install mz-gov
```

## How it works

<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/gifs/wf-govern-build.gif" alt="/govern shapes a decision into an ADR that waits for your sign-off, /build implements the approved decision, and /gov-review audits the record on every axis" width="100%"></p>

An agent **proposes** a decision, a human **approves** it. Every governed decision carries machine-readable provenance (agent, model, timestamp, trigger) and a recorded sign-off, which closes the rubber-stamp gap that AI-authored changes are prone to.

`govern` first screens the decision. A routine change, such as a behavior-preserving refactor, stops there with a one-line exemption note. For anything else it reads the project, its existing records and the code the decision names, then asks you up to four questions in one go: where the decision stands, which options are in play, what matters most, and whether it replaces an existing record. Researchers look into what your answers point at, and the decision is routed to an ADR, RFC/RFD or design doc, drafted from your answers and the research, critiqued, gated behind your sign-off, and then written to `docs/`.

The artifact follows where the decision will stand when the run ends:

| You want to                                     | You get    |
| ----------------------------------------------- | ---------- |
| choose between options with govern's help       | ADR        |
| record a decision you already made              | ADR        |
| put an open question to the team for discussion | RFD        |
| specify how a decided change gets built         | design doc |

"Should we use X or Y?" becomes an ADR: govern's critics weigh the options and your sign-off settles the choice. An RFD is for a decision that has to stay open for other people.

`gov-init` installs a concise governance policy into your `CLAUDE.md` so the pipeline fires on the decisions that matter. `gov-review` first runs a script over the records for the mechanical checks (status, provenance and sign-off, missing sections, supersede links, numbering), then scores each one against a seven-axis completeness rubric. The seventh axis, decision coverage, checks that a design doc with a decision index cites an ADR for every decision it states and still matches those ADRs. `gov-review` never edits records.

`gov-program` works from a different model: the ADRs are the record and the design doc is a view of them. Every statement in the doc either cites an ADR in its decision index or is a given with a source. Three checks cover it. A claim audit quotes the supporting text. A blind probe asks questions in both directions, so what the doc answers should be answerable from the ADRs alone and what the ADRs answer should be answerable from the doc alone. A consistency critic reads the ADRs together. `gov-design-sync` reruns that check when an ADR is added, superseded or changed.

`gov-review` scores one record at a time, so it can't see a problem that sits between records. `gov-validate` reads the whole set. A script checks the links first. Then a consistency critic reads the accepted ADRs together, a blind probe tests each design doc against the ADRs it cites, a code scan looks for choices no record holds, and a thread finder lists the questions records left open. Nothing gets edited, and every finding names its next step.

Critics, claim auditors and probe agents use new instances with explicit drafts, records, rubrics and source lists under the [review isolation contract](shared/review-isolation.md). Coverage answerers never receive the private answer key, and each direction reads only its permitted source set. Startup instruction omission needs runtime qualification for later rules and hook context too. Independent reviews finish before isolation failures are reported. An unavailable mandatory check cannot pass a gate; diagnostic reports may finish with the missing checks disclosed.

## Skills

| Skill               | Command            | Inputs                                                                    | Output                                                                                                 |
| ------------------- | ------------------ | ------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| **govern**          | `/govern`          | A decision/change to govern, optional `artifact:adr\|rfd\|design`, `rich` | A numbered artifact in `docs/` with provenance + human sign-off                                        |
| **gov-init**        | `/gov-init`        | `[project\|global] [--force] [--uninstall]`                               | A sentinel-wrapped governance policy block in `CLAUDE.md`                                              |
| **gov-review**      | `/gov-review`      | `[path-or-glob]`                                                          | A rubric-scored audit report in `.mz/reviews/`                                                         |
| **gov-program**     | `/gov-program`     | `<goal> \| from:<path> \| resume[:<task_name>]`                           | A design doc in `docs/design/` plus child ADRs in `docs/decisions/`, each with provenance and sign-off |
| **gov-design-sync** | `/gov-design-sync` | `<docs/design/NNNN-slug.md>`                                              | The design doc rewritten in place after sign-off, with a revision line and a restamped index           |
| **gov-validate**    | `/gov-validate`    | `[docs dir] [no-code]`                                                    | A ranked report in `.mz/reviews/`, with a next command for each finding                                |
| **gov-backfill**    | `/gov-backfill`    | `[scope] [with-design] [no-history] [resume[:<task_name>]] [advisor:off]` | Retroactive ADRs in `docs/decisions/` (plus optional cluster design docs), clustered by meaning        |

## The govern pipeline

<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/gifs/mz-gov.gif" alt="/govern: a router picks the artifact, four critics pressure-test the draft, a human signs the provenance block, and a numbered record lands in docs/decisions" width="100%"></p>

```
/govern "switch the session store from in-memory to Redis"
  │
  ├─ Phase 0: Setup + AI-provenance capture
  │     └─ gov-provenance-recorder (haiku) — provenance.md, human_signoff: pending
  ├─ Phase 1: Interview
  │     ├─ gov-router (sonnet) — screen: is any artifact needed? no → exemption note, stop
  │     ├─ up to 4 questions: stage, options, priorities, related record → brief.md
  │     └─ pipeline-researcher (code) + pipeline-web-researcher per outside technology → research.md
  ├─ Phase 2: Propose
  │     └─ gov-router (sonnet) — which artifact, how heavy; draft.md from brief + research
  ├─ Phase 3: Discuss  (scaled by decision weight, max 4 iterations)
  │     ├─ heavy → alternatives / reversibility / blast-radius / assumptions (opus, parallel)
  │     │          └─ gov-discussion-synthesizer (sonnet)
  │     └─ light → gov-critic-quick (sonnet, single pass)
  ├─ Phase 4: Decide
  │     └─ human sign-off gate (verbatim artifact + provenance)
  ├─ Phase 5: Record
  │     └─ gov-artifact-writer (sonnet) — docs/decisions|rfcs|design/NNNN-*.md
  └─ Phase 6: Enforce
        └─ link to commit/PR, advance status where warranted, recommend /build
```

Heavy means an RFD, a design doc, an ADR weighing three or more options, or an ADR whose choice is made during the run. Light is left for recording a decision already made between fewer than three options. When nobody can answer the interview, open points become stated assumptions in the draft. The sign-off still needs a person. Phase 6 only recommends the next skill and never runs it.

## The gov-program pipeline

```
/gov-program "design the comment-reply service"
  │
  ├─ Phase 0: Setup
  ├─ Phase 1: Interview + program research
  │     ├─ up to 4 questions: stage, priorities, constraints, related records → brief.md
  │     └─ pipeline-researcher (code) + up to 3 pipeline-web-researcher (prior-art, api) → research.md
  ├─ Phase 2: Decompose
  │     ├─ gov-decomposer (opus) — ledger.md: claims, decisions, givens, research topics
  │     └─ Gate 1: the ledger and the research plan (Approve / Reject)
  ├─ Phase 3: Children
  │     ├─ per-decision research: options / prior-art / api topics, ≤6 web researchers per wave
  │     ├─ gov-router (sonnet) → draft each child ADR
  │     ├─ govern's critics per child (light or heavy path, max 4 iterations)
  │     └─ gov-critic-consistency (opus) — do the drafts agree? (max 6 iterations)
  ├─ Phase 4: Compose
  │     └─ gov-design-composer (opus) — design doc from the ADR drafts and givens alone
  ├─ Phase 5: Coverage  (max 6 fix rounds)
  │     ├─ gov-coverage-auditor (opus) — claim audit, quotes checked by script
  │     ├─ gov-coverage-prober (opus) + gov-coverage-answerer (sonnet) — blind probe, both directions
  │     └─ gaps: doc fixes go to the composer, ADR fixes amend a child or add one
  ├─ Phase 6: Gate 2
  │     └─ one Approve/Reject per artifact, ADRs first, design doc last
  │        any reject → Revise / Abort menu
  └─ Phase 7: Record
        └─ ADRs, then the doc, then link resolution, index stamp and a closing check
```

Each decision in the ledger becomes one child ADR. Small, low-risk choices share one "Minor decisions" ADR, and a decision that an accepted record already covers is reused rather than redrafted. Drafts cite each other with `{{gov:<key>}}` tokens, because numbers can still move before anything is written.

Nothing is recorded until every artifact is approved at Gate 2. Then the ADRs are written first and the design doc last. `scripts/gov-program.sh resolve` swaps the tokens for relative links, `stamp` fills the index's Status and Body hash cells, and `check` has to print `ok:`. An existing record the run reused gets a `Part of` line pointing at the new doc, and Gate 2 lists it. There's no auto-approve at either gate. `resume` or `resume:<task_name>` picks up an unfinished run at its recorded phase, but a gate it reaches still needs its own answer.

## Keeping a design doc in sync

```
/gov-design-sync docs/design/0003-reply-service.md
  │
  ├─ Check:      gov-program.sh check — stale or broken index rows? none → done
  ├─ Regenerate: gov-design-composer (opus) rewrites only the sections the changed ADRs touch
  ├─ Coverage:   claim audit, blind probe, consistency critic when an ADR was added or replaced
  ├─ Sign-off:   change list, diff and the full new doc (Approve / Reject)
  └─ Record:     gov-artifact-writer rewrites the doc in place, then stamp and check
```

`check` reports a row as stale when its ADR was superseded, rejected, deprecated or edited since the doc was composed, or when a new ADR says `Part of` the doc but isn't indexed. It reports a row as broken when the ADR file is missing, a link token was never resolved, or the index was never stamped. A gap that needs an ADR to say more blocks the run before sign-off and points at `/govern`, since the skill never edits a decision. The one change it makes to an ADR is adding a missing `Part of` back link after sign-off.

## Checking the whole record set

```
/gov-validate
  │
  ├─ Facts:  gov-program.sh graph on the links, check on each design doc with an index
  ├─ Scan:   gov-critic-consistency (accepted ADRs), gov-thread-finder (every record),
  │          pipeline-researcher (code, skipped with no-code),
  │          gov-coverage-prober + gov-coverage-answerer (blind probe per design doc)
  └─ Report: .mz/reviews/<task_name>.md, Critical first, one next command per finding
```

There's no approval gate, since nothing is edited. If a check can't run, the report lists it under `Checks not run` instead of calling the set clean. `no-code` skips the code scan, and a path argument points at a docs directory other than `docs/`.

| Kind                | Source                                    | Next command                                                |
| ------------------- | ----------------------------------------- | ----------------------------------------------------------- |
| `conflict`          | consistency critic                        | `/govern supersede <ADR> to settle <the question>`          |
| `hidden-dependency` | consistency critic                        | add the `Depends on:` line it names                         |
| `contradicts-given` | consistency critic                        | `/govern supersede <ADR>`                                   |
| `dangling`          | graph script                              | fix the link or status by hand                              |
| `cites-closed`      | graph script                              | `/govern` to supersede the dependent record                 |
| `one-sided`         | graph script                              | fix the link or status by hand                              |
| `cycle`             | graph script                              | fix the link or status by hand                              |
| `stale-design`      | `check`, probe (ADR to doc)               | `/gov-design-sync <design doc>`                             |
| `design-gap`        | probe (doc to ADR)                        | `/govern <the decision>, Part of <design doc>`              |
| `unrecorded`        | code scan                                 | `/govern record <the choice> (already in code: <evidence>)` |
| `partial`           | code scan                                 | `/govern supersede <record> to add <what it leaves out>`    |
| `open-thread`       | thread finder                             | the `/govern` call the finder names                         |
| `area`              | five or more `unrecorded` or `design-gap` | `/gov-program <the area>`                                   |

`graph` prints `kind<TAB>severity<TAB>path<TAB>detail` for each finding and exits 3 when there are any. The thread finder also reports a `proposed` record older than 30 days as a nit.

```
/gov-validate docs no-code
```

## Backfilling an existing repository

```
/gov-backfill [scope] [with-design] [no-history]
  │
  ├─ Phase 0: Setup & resume check
  ├─ Phase 1: Discover
  │     ├─ gov-history.py discover — repo inventory, git signals, .mz/, redacted Claude/Codex/Antigravity chunks
  │     └─ gov-archaeologist (sonnet, parallel waves ≤6) — code slices + history digests → discovery/*.md
  ├─ Phase 2: Cluster & Gate 1
  │     ├─ gov-clusterer (opus) — semantic clusters scaled to project size (no fixed cap) → ledger.md
  │     ├─ optional missing-rationale questions (with advisor consult) → rationale_notes.md
  │     └─ Gate 1: disclose history sources, clusters & decisions (Approve / Reject / feedback)
  ├─ Phase 3: Draft, critique, consistency & coverage
  │     ├─ gov-router (sonnet) → template + weight per decision
  │     ├─ full critic panel per heavy ADR (4 opus critics + synthesizer) & quick critic per light ADR
  │     ├─ gov-critic-consistency (opus) — within-cluster & cross-cluster consistency
  │     ├─ pipeline-researcher (sonnet) — codebase coverage check against drafted ADRs
  │     └─ optional (with-design): gov-design-composer + claim audit & blind probe per cluster
  ├─ Phase 4: Gate 2 (per-cluster sign-off, resumable)
  │     └─ one Approve/Reject per semantic cluster (revise named ADRs, drop cluster, or abort)
  └─ Phase 5: Record
        └─ provenance, human_signoff, write ADRs (and optional design docs), resolve links, graph/check
```

`/gov-backfill` writes ADRs only (`docs/decisions/`) by default; pass `with-design` to also generate one covering design doc per semantic cluster in `docs/design/`. Pass `no-history` to skip external Claude Code, Codex, and Antigravity session directories. `resume` picks up cleanly at the next unsigned cluster or unfinished phase.

## Artifacts and where they live

| Artifact                      | Location                        | When                                                         |
| ----------------------------- | ------------------------------- | ------------------------------------------------------------ |
| ADR (Nygard or MADR)          | `docs/decisions/NNNN-title.md`  | A decision is made, before or during the run: record the why |
| RFC / RFD (Oxide lifecycle)   | `docs/rfcs/NNNN-title.md`       | A decision stays open for the team: structure the debate     |
| Design doc (Google 5-section) | `docs/design/NNNN-title.md`     | A decision is made: specify the build                        |
| AI-provenance (AgDR)          | embedded in the artifact header | Every governed decision                                      |

The plugin writes durable artifacts to `docs/` and leaves committing them to you. Transient pipeline state lives under `.mz/task/`.

## Agents

All agents are pipeline-only: the skills dispatch them, and you don't call them directly. `govern` and `gov-program` also dispatch two agents from `mz-base`: `pipeline-researcher` for the code and `pipeline-web-researcher` for outside technology the decision depends on. `gov-validate` dispatches `pipeline-researcher` for its code scan, plus `gov-critic-consistency`, `gov-coverage-prober` and `gov-coverage-answerer`.

| Agent                        | Model  | Role                                                                                        |
| ---------------------------- | ------ | ------------------------------------------------------------------------------------------- |
| `gov-router`                 | sonnet | Decides whether an artifact is required, and which                                          |
| `gov-provenance-recorder`    | haiku  | Formats the AI-provenance block                                                             |
| `gov-critic-alternatives`    | opus   | Are the considered options complete? Is the choice justified?                               |
| `gov-critic-reversibility`   | opus   | One-way or two-way door? Is irreversibility warranted?                                      |
| `gov-critic-blast-radius`    | opus   | What does this affect downstream?                                                           |
| `gov-critic-assumptions`     | opus   | What unstated assumptions does this rest on?                                                |
| `gov-critic-quick`           | sonnet | All four lenses in one pass, for lightweight decisions                                      |
| `gov-discussion-synthesizer` | sonnet | Merges the critic panel into one verdict                                                    |
| `gov-artifact-writer`        | sonnet | Writes the numbered durable artifact to `docs/`                                             |
| `gov-audit-reviewer`         | opus   | Scores existing artifacts against the review rubric                                         |
| `gov-decomposer`             | opus   | Splits an architecture into a ledger of claims, decisions, givens and research topics       |
| `gov-design-composer`        | opus   | Writes the design doc as a view of its ADRs, or regenerates the sections changed ADRs touch |
| `gov-coverage-auditor`       | opus   | Splits the doc into claims and quotes the ADR or given behind each                          |
| `gov-coverage-prober`        | opus   | Writes the blind-probe questions and answer key, then grades the answers                    |
| `gov-coverage-answerer`      | sonnet | Answers probe questions from the listed sources alone                                       |
| `gov-critic-consistency`     | opus   | Finds sibling ADRs that conflict, overlap or contradict a given                             |
| `gov-thread-finder`          | sonnet | Lists open threads no record closes, and proposed records left unsigned                     |
| `gov-archaeologist`          | sonnet | Mines architectural decisions from one code slice or redacted history digest                |
| `gov-clusterer`              | opus   | Merges archaeology reports into semantic clusters and a deduplicated backfill ledger        |

## Usage

Govern a decision. The router picks the artifact type. Add `artifact:adr`, `artifact:rfd` or `artifact:design` to force one, and `rich` for the MADR variant of an ADR:

```
/govern "adopt optimistic locking for the inventory table"
/govern "move session storage to Redis" artifact:rfd
```

Install the governance policy so Claude invokes the pipeline on substantial decisions. `project` is the default, and `global` targets `~/.claude/CLAUDE.md`:

```
/gov-init project
```

Audit your existing decision records. With no argument, `/gov-review` checks `docs/decisions`, `docs/rfcs` and `docs/design`:

```
/gov-review docs/decisions
```

Govern a whole architecture from a goal. `from:<path>` starts from an existing design doc or proposal instead, and `resume` continues an unfinished run:

```
/gov-program "design the comment-reply service and record its decisions"
/gov-program from:docs/design/0001-reply-service.md
```

Rebuild a design doc after its ADRs changed. Without a path, it looks for design docs that have a decision index:

```
/gov-design-sync docs/design/0003-reply-service.md
```

Check all records together for conflicts, broken links, stale design docs, unrecorded choices and open threads. `no-code` skips the code scan:

```
/gov-validate
/gov-validate no-code
```

Backfill ADRs for an existing ungoverned repository (or one subsystem), mining code, git, `.mz/`, and auto-detected Claude/Codex/Antigravity project history. Add `with-design` to also compose one design doc per semantic cluster, or `no-history` to skip external session transcripts:

```
/gov-backfill
/gov-backfill auth and billing with-design
/gov-backfill no-history
/gov-backfill resume
```

## T3 Code

Everything here is optional and happens only when the session runs in T3 Code, including this plugin installed in Codex under T3, and anywhere else nothing changes.

- `/govern`, `/gov-init`, `/gov-program`, `/gov-design-sync` and `/gov-backfill` show their approval gate's artifact in full through T3's `send_to_user` tool instead of a plain chat message. Over 4000 characters, a message goes out as a short summary plus the artifact's path.
- `/govern` adds one critic from the other model family to each discuss iteration, Codex when the run is on Claude and Claude Opus when it is on OpenAI. It reads the draft, routing, brief and research and covers the four lenses (considered options, one-way vs two-way door, downstream impact, unstated premises). It is advisory: a finding no lens critic raised counts as `Optional:` at most, and its verdict never enters the panel aggregate. When it fails, the run goes on. Passing `reviewer-family:claude` skips it. For a different reviewer, add `T3 cross reviewer: <provider>/<model>` to your project's `CLAUDE.md`. Once a provider hits its usage limit, it is skipped until its reset time, recorded in `.mz/t3-providers.md`.
- When `/govern` and `/gov-program` each ask the advisor first when they have questions for you or are unsure how to proceed. Each sends a short context packet to an advisor on a stronger model, which settles what the code and research can answer. The choices that are yours still come to you, with its suggestion marked as recommended. Under T3 the advisor is from the other model family (GPT-6.2 Astra when the run is on Claude, Claude Fable 5.2 when it is on OpenAI). Elsewhere it is `pipeline-advisor` on Fable, or Astra in Codex. Either way it runs at most twice per phase. Skip it with `advisor:off`, or set `T3 advisor: <provider>/<model>` in your project's `CLAUDE.md`.

## Data and network

**Decision records and provenance.** `govern` writes to your project's `docs/` only after you approve. Phase 4 shows the full draft, the panel verdict and the provenance block, then asks for Approve or Reject. Approve stamps `human_signoff: <user>@<ISO-8601>` and unlocks `gov-artifact-writer`. Reject writes nothing to `docs/`. There's no auto-approve mode, so an unattended run waits at the gate. Before sign-off, your interview answers (`brief.md`), the research, the draft, routing, critic reviews and `provenance.md` (still `human_signoff: pending`) exist only as scratch files under `.mz/task/`. After sign-off, the record is written to `docs/decisions/`, `docs/rfcs/` or `docs/design/` with the provenance fence in its header, and Phase 6 appends a `## Provenance / Links` section to it.

`gov-program` and `gov-design-sync` follow the same rule. `gov-program` records nothing until every ADR and the design doc are approved at Gate 2, and `gov-design-sync` rewrites the doc in place only after its sign-off. Until then their drafts, research and coverage files are scratch under `.mz/task/`. On approval, `gov-program` also adds a `- Part of:` line to the existing records it reuses, which Gate 2 lists, and `gov-design-sync` adds one to an ADR that lacks the back link.

**CLAUDE.md.** After you approve, `gov-init` writes one block into `./CLAUDE.md` (project scope, the default) or `~/.claude/CLAUDE.md` (global scope). The block sits between `<!-- mz-gov:governance-policy v=<version> start -->` and `<!-- mz-gov:governance-policy end -->` comments, and you see the exact text first. Reject, or no answer, writes nothing. The block is an instruction to Claude: in later sessions that load the file, Claude is told to run `/govern` itself before it builds a substantial, ambiguous design decision into code. `/govern` still stops at the sign-off gate. Global scope puts the instruction in your user-level file, so it applies to every project.

To remove it, run `/gov-init project --uninstall` or `/gov-init global --uninstall`, matching where you installed it. Removal asks for approval too, deletes the block and one adjacent blank line, and never deletes `CLAUDE.md` itself. Re-running without `--force` changes nothing. With `--force`, only the text between the sentinels is replaced.

**GitHub.** Only `govern` touches GitHub, in Phase 6, to find the open PR for the current branch so its URL can go into the artifact. `skills/govern/phases/enforce.md` tries two routes in order: first `gh pr view --json number,url,title`, then a GitHub MCP server if the session has one. The lookup names the repository owner, repository and branch, and no skill reads a token itself. All of it is read-only. The plugin never opens, edits or comments on a PR, and never pushes or commits. If every route fails, or the directory isn't a git repository, the artifact records that no PR was found.

**Local state, hooks and the author.** Task state and scratch files are plain files under `.mz/` at the project root: `.mz/task/<task_name>/` for each run, `.mz/reviews/` for `gov-review` and `gov-validate` reports, and a `decision` entry appended to `.mz/journal.md` when a decision is recorded. mz-gov ships no hooks. `gov-review` runs `scripts/gov-check.sh`, which only reads the records under review and their folders. `gov-program`, `gov-design-sync`, `gov-review` and `gov-validate` run `scripts/gov-program.sh`: `reserve`, `hash`, `check`, `quotes` and `graph` only read, `resolve` edits just the files the run wrote or was approved to change, and `stamp` rewrites the index cells of the design doc. `gov-program` and `gov-design-sync` each append a `decision` entry to `.mz/journal.md` when they record. `gov-validate` writes only under `.mz/`, in its task folder and `.mz/reviews/<task_name>.md`, and edits no record. Nothing is sent to the author. As in any Claude Code session, your prompts and the files Claude reads go to the model you use. [PRIVACY.md](https://github.com/DoctorMozg/claude-pipelines/blob/master/PRIVACY.md) covers the details.

**Web.** `govern` reaches the web in Phase 1, and only when the decision depends on outside technology such as a library, a service, a provider's API or a hosted product, whether as an option or as something every option must handle. It dispatches up to three `pipeline-web-researcher` agents, which send search queries and fetch public pages about that technology. The queries name the technology and the questions your priorities raise, and the researcher gets the decision and your answers to work from. A decision that involves only your own code gets no web research.

`gov-program` uses `pipeline-web-researcher` for `prior-art`, `api` and `options` topics: up to three researchers in its first phase, then the per-decision topics you approve at Gate 1, in waves of at most six. Its queries name the technologies and problems in your goal, and the researcher gets the brief with your answers. `gov-design-sync` does no web research. Code isn't sent to search by any of them.

`gov-validate` does no web research either. Its `pipeline-researcher` dispatch asks only for architectural choices with evidence in the repository, and it is left out with `no-code`.

`gov-backfill` reads the repository, git history, `.mz/` files, and (unless `no-history` is set) project-matched session transcripts under `~/.claude/projects/`, `~/.codex/sessions/`, `~/.gemini/antigravity/brain/`, and `~/.t3/userdata/providers/antigravity/*/antigravity-acp/brain/` via `scripts/gov-history.py`. Everything is read-only, makes no network calls, redacts `<private>...</private>` blocks and common secret patterns before writing digests under `.mz/task/`, and discloses every source root and redaction count at Gate 1. Nothing is written to `docs/` until every active cluster passes Gate 2 sign-off.

- **Under T3 Code, `/govern` can send your decision draft to another provider.** The extra critic receives the draft, routing, brief and research files' text and runs under another installed agent's own account and provider (OpenAI for Codex). `reviewer-family:claude` turns it off. The T3 tools are a local MCP server. Quota state goes to `.mz/t3-providers.md`.
- **The advisor can send context to another provider under T3 Code.** Its packet (the goal, decisions so far, the question and short code excerpts) goes to an agent of the other model family, under that agent's own account. `advisor:off` turns it off.

## Support

- Issues: https://github.com/DoctorMozg/claude-pipelines/issues
- Email: drmozg@gmail.com
- Privacy: https://github.com/DoctorMozg/claude-pipelines/blob/master/PRIVACY.md

## License

[MIT](https://github.com/DoctorMozg/claude-pipelines/blob/master/LICENSE)
