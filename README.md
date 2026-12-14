<p align="center"><img src="assets/hero/mozg-pipelines.webp" alt="mozg-pipelines: multi-agent plugins for Claude Code" width="100%"></p>

# mozg-pipelines

<p align="center">
  <a href="https://github.com/DoctorMozg/claude-pipelines/actions/workflows/pre-commit.yml"><img src="https://img.shields.io/github/actions/workflow/status/DoctorMozg/claude-pipelines/pre-commit.yml?branch=master&amp;label=checks&amp;logo=github&amp;style=flat" alt="checks" /></a>
  <a href="https://github.com/DoctorMozg/claude-pipelines/releases"><img src="https://img.shields.io/github/v/release/DoctorMozg/claude-pipelines?sort=semver&amp;logo=github&amp;label=release&amp;style=flat" alt="GitHub release" /></a>
  <a href="#claude-code"><img src="https://img.shields.io/badge/Claude%20Code-A44716?style=flat&amp;logo=claude" alt="Claude Code" /></a>
  <a href="#codex"><img src="https://img.shields.io/badge/Codex-30343B?style=flat" alt="Codex" /></a>
  <a href="#antigravity-agy"><img src="https://img.shields.io/badge/Antigravity-1A73E8?style=flat" alt="Antigravity" /></a>
  <a href="#t3-code-multi-vendor-host"><img src="https://img.shields.io/badge/T3%20Code-6445A3?style=flat" alt="T3 Code" /></a>
  <a href="#plugins"><img src="https://img.shields.io/badge/Marketplace-6445A3?style=flat" alt="Plugin marketplace" /></a>
  <a href="plugins/mz-orchestrate/README.md"><img src="https://img.shields.io/badge/Orchestration-126B67?style=flat" alt="Agent orchestration" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-1D5EAA?style=flat" alt="License: Apache-2.0" /></a>
</p>

Multi-agent plugins for [Claude Code](https://claude.com/claude-code), [Codex](https://openai.com/codex), and [Antigravity](https://antigravity.google) (`agy`), with optional multi-vendor orchestration under T3 Code. Autonomous development pipelines, code review, deep research, and writing, all as slash commands.

<p align="center"><img src="assets/gifs/multi-cli.gif" alt="One canonical mozg-pipelines repository installs natively into Claude Code via marketplace, renders portable packages with hook bridges for Codex, and installs native plugins, subagents and hooks.json for Antigravity, with T3 Code combining all three vendors in one /orchestrate review panel" width="100%"></p>

| CLI / Host                                                  | Plugins                 | How it installs                                                | Notes                                                                                                                                                                          |
| ----------------------------------------------------------- | ----------------------- | -------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| [**Claude Code**](#claude-code)                             | 14 / 14                 | Native plugin marketplace (`claude plugin`)                    | Full support for all skills, subagents, hooks and `/orchestrate` backends                                                                                                      |
| [**Antigravity (`agy`)**](#antigravity-agy)                 | 12 / 14                 | Native plugin renderer (`mozg_pipelines.antigravity`)          | Native `agents/*.md` (100 subagents), root `hooks.json`, `optimize` via `Workspace="branch"`, `agy -p` memory curator; `mz-rules` and `mz-orchestrate` blocked                 |
| [**Codex**](#codex)                                         | 12 / 14                 | Portable renderer + hook bridge (`mozg_pipelines.codex_hooks`) | Role prompts bundled under `skills/*/references/roles/`, hook bridge for `mz-memory`/`mz-handoff`/`mz-knowledge`; `optimize` excluded, `mz-rules` and `mz-orchestrate` blocked |
| [**T3 Code**](#t3-code-multi-vendor-host) *(optional host)* | Adds multi-vendor layer | Auto-detected via `t3-code` MCP server                         | Cross-family reviewers, advisor delegation, HTML summaries, and multi-vendor `/orchestrate` review panels across Claude, Codex and Antigravity                                 |

See [Quick Start & Installation](#quick-start) below for setup commands for every CLI.

## Workflows

> [!TIP]
> Skills compose. Most real tasks span 3–4 commands across multiple plugins: chain them end-to-end instead of reaching for any single skill in isolation. Click any workflow below to see the flow.

<p align="center"><img src="assets/gifs/ship-feature.gif" alt="A feature idea moves down a conveyor through /deep-research, /build and /review-branch and comes out as a cited report, tested code and a VERDICT: PASS" width="100%"></p>

<details open>
<summary><b>Ship a new feature end-to-end</b> &nbsp;·&nbsp; <code>mz-research-pipe</code> + <code>mz-dev-pipe</code> + <code>mz-dev-git</code> &nbsp;&nbsp;<i>3 plugins</i></summary>

```mermaid
flowchart LR
    A["/deep-research"]:::research --> B["/build"]:::pipe
    B --> C["/review-branch"]:::git
    classDef research fill:#eaeef2,stroke:#57606a,color:#57606a
    classDef pipe fill:#dafbe1,stroke:#1a7f37,color:#1a7f37
    classDef git fill:#ddf6f5,stroke:#1f7373,color:#1f7373
```

1. **`/deep-research`**: survey trade-offs, cite references, pick an approach
1. **`/build`**: research, plan (approval gate), parallel code, review, test
1. **`/review-branch`**: independent final pass before opening the PR

</details>

<details>
<summary><b>Govern a decision, then build it</b> &nbsp;·&nbsp; <code>mz-gov</code> + <code>mz-dev-pipe</code></summary>

<p align="center"><img src="assets/gifs/wf-govern-build.gif" alt="/govern shapes a decision into an ADR that waits for your sign-off, /build implements the approved decision, and /gov-review audits the record on every axis" width="100%"></p>

```mermaid
flowchart LR
    A["/govern"]:::gov --> B["/build"]:::pipe
    B --> C["/gov-review"]:::gov
    classDef gov fill:#f0eaff,stroke:#6639ba,color:#6639ba
    classDef pipe fill:#dafbe1,stroke:#1a7f37,color:#1a7f37
```

1. **`/govern`**: interview you about the decision, research the code and the options, route it to an ADR/RFD/design doc, run the critic panel, record it behind a human sign-off
1. **`/build`**: implement the approved decision (plan, code, review, test)
1. **`/gov-review`**: audit the decision record for completeness before it ages

</details>

<details>
<summary><b>Split a large goal across parallel agents</b> &nbsp;·&nbsp; <code>mz-orchestrate</code></summary>

<p align="center"><img src="assets/gifs/wf-orchestrate.gif" alt="Attached sessions become workers, /orchestrate-plan fans a goal into approved units, /orchestrate runs each in a worktree, merges it into its shipment and opens a PR per shipment" width="100%"></p>

```mermaid
flowchart LR
    A["/orchestrate-attach"]:::orch --> B["/orchestrate-plan"]:::orch
    B --> C["/orchestrate"]:::orch
    classDef orch fill:#ddf4ff,stroke:#0969da,color:#0969da
```

1. **`/orchestrate-attach`** (optional): turn other open sessions into workers, each limited to a purpose such as "only UI"
1. **`/orchestrate-plan`**: interview, parallel codebase research, a plan doc and a reviewed DAG of units, approved at one gate
1. **`/orchestrate`**: starts on approval, then each unit runs in its own worktree and merges into its shipment's branch `orchestrate/<task>/<shipment>` once verified. Each finished shipment gets a suite, a review and a gate, then a pushed branch and a PR (stacked on its parent's PR when it has one), or a local landing with `local`

</details>

<details>
<summary><b>Hunt a production bug</b> &nbsp;·&nbsp; <code>mz-dev-pipe</code></summary>

<p align="center"><img src="assets/gifs/wf-bug-hunt.gif" alt="/debug reproduces and fixes a bug test-first, the blast radius maps every caller, /debug certainty:low confirms the same race without touching code, and /polish loops until the criteria hold" width="100%"></p>

```mermaid
flowchart LR
    A["/debug"]:::pipe --> B["/audit depth:deep scope:branch"]:::pipe
    B --> C["/debug certainty:low"]:::pipe
    C --> D["/polish"]:::pipe
    classDef pipe fill:#dafbe1,stroke:#1a7f37,color:#1a7f37
```

1. **`/debug`**: reproduce, write a regression test, diagnose, fix, verify
1. **`/audit depth:deep scope:branch`**: auto-invokes blast-radius to map every caller, test, and type at risk of the patch
1. **`/debug certainty:low`**: prove or disprove "does the same race exist on the refund path" without touching code
1. **`/polish`**: fix-test-review loop until the criteria are met

</details>

<details>
<summary><b>Take over a legacy codebase</b> &nbsp;·&nbsp; <code>mz-rules</code> + <code>mz-research-pipe</code> + <code>mz-dev-pipe</code> &nbsp;&nbsp;<i>3 plugins</i></summary>

<p align="center"><img src="assets/gifs/wf-legacy.gif" alt="/init-rules scaffolds rules, /explain maps the module, /audit ranks the landmines and previews the blast radius, then the refactor PR opens with the risk known" width="100%"></p>

```mermaid
flowchart LR
    A["/init-rules"]:::rules --> B["/explain"]:::research
    B --> C["/audit"]:::pipe
    C --> D["/audit depth:deep scope:branch"]:::pipe
    classDef rules fill:#ddf4ff,stroke:#0969da,color:#0969da
    classDef research fill:#eaeef2,stroke:#57606a,color:#57606a
    classDef pipe fill:#dafbe1,stroke:#1a7f37,color:#1a7f37
```

1. **`/init-rules`**: install curated coding rules for the detected languages
1. **`/explain`**: multi-angle walkthrough with Mermaid diagrams of the module
1. **`/audit`**: ranked list of landmines and tech-debt hotspots
1. **`/audit depth:deep scope:branch`**: auto-invokes blast-radius to show what shatters before the refactor PR lands

</details>

<details>
<summary><b>Security sweep and remediation</b> &nbsp;·&nbsp; <code>mz-dev-pipe</code> + <code>mz-dev-git</code></summary>

<p align="center"><img src="assets/gifs/wf-security.gif" alt="/audit flags weak spots with file:line evidence, /debug certainty:low drops the false alarms, each real breach gets a regression test and a fix, and /review-branch checks for fallout" width="100%"></p>

```mermaid
flowchart LR
    A["/audit"]:::pipe --> B["/debug certainty:low"]:::pipe
    B --> C["/debug"]:::pipe
    C --> D["/review-branch"]:::git
    classDef pipe fill:#dafbe1,stroke:#1a7f37,color:#1a7f37
    classDef git fill:#ddf6f5,stroke:#1f7373,color:#1f7373
```

1. **`/audit`**: prioritized vulnerabilities with file:line evidence
1. **`/debug certainty:low`**: verify top critical findings, drop false positives
1. **`/debug`**: TDD-style fix anchored on a regression test
1. **`/review-branch`**: catch any fallout the fix introduced elsewhere

</details>

<details>
<summary><b>Design-driven feature</b> &nbsp;·&nbsp; <code>mz-creative</code> + <code>mz-design</code> + <code>mz-dev-pipe</code> &nbsp;&nbsp;<i>3 plugins</i></summary>

<p align="center"><img src="assets/gifs/wf-design-feature.gif" alt="Five lens personas vote on an idea, a Delphi panel critiques it, a design doc clears the WCAG 2.2 AA gate, and /build assembles it against the spec" width="100%"></p>

```mermaid
flowchart LR
    A["/brainstorm"]:::creative --> B["/expert"]:::creative
    B --> C["/design-document"]:::design
    C --> D["/build"]:::pipe
    classDef creative fill:#fbefff,stroke:#8250df,color:#8250df
    classDef design fill:#ffebf0,stroke:#bf3989,color:#bf3989
    classDef pipe fill:#dafbe1,stroke:#1a7f37,color:#1a7f37
```

1. **`/brainstorm`**: 5 lens personas, parallel ideation, vote-to-consensus
1. **`/expert`**: Delphi critique (3 rounds) with dedicated report writer
1. **`/design-document`**: draft, 4-critic loop, WCAG 2.2 AA hard gate
1. **`/build`**: plan, code, review, test against the approved spec

</details>

<details>
<summary><b>Performance rescue</b> &nbsp;·&nbsp; <code>mz-dev-pipe</code></summary>

<p align="center"><img src="assets/gifs/wf-perf-rescue.gif" alt="/audit ranks hotspots, /optimize times a baseline, profiles and races candidates and banks only the verified win, and /polish brings the bar under the SLO line" width="100%"></p>

```mermaid
flowchart LR
    A["/audit"]:::pipe --> B["/optimize"]:::pipe
    B --> C["/polish"]:::pipe
    classDef pipe fill:#dafbe1,stroke:#1a7f37,color:#1a7f37
```

1. **`/audit`**: ranked performance hotspots with evidence and suspected causes
1. **`/optimize`**: measure a baseline, profile the bottleneck, benchmark candidate speedups, bank verified wins
1. **`/polish`**: iterative loop until the SLO actually holds

</details>

<details>
<summary><b>Build a knowledge base from scratch</b> &nbsp;·&nbsp; <code>mz-knowledge</code></summary>

<p align="center"><img src="assets/gifs/wf-knowledge-base.gif" alt="/obsidian-init scaffolds the vault, /vault-ingest fills the inbox, /vault-triage promotes or discards notes, /vault-connect links the permanent notes, and /vault-schema validates them" width="100%"></p>

```mermaid
flowchart LR
    A["/obsidian-init"]:::know --> B["/vault-ingest"]:::know
    B --> C["/vault-triage"]:::know
    C --> D["/vault-connect"]:::know
    D --> E["/vault-schema"]:::know
    classDef know fill:#fff8c5,stroke:#9a6700,color:#9a6700
```

1. **`/obsidian-init`**: bootstrap vault with CLAUDE.md, folders, schema, templates
1. **`/vault-ingest`**: capture voice memos, screenshots, PDFs, YouTube into fleeting notes
1. **`/vault-triage`**: batch-score inbox, promote to permanent, merge duplicates, discard noise
1. **`/vault-connect`**: suggest wikilinks between new and existing notes
1. **`/vault-schema`**: validate all frontmatter against the schema, migrate violations

</details>

<details>
<summary><b>Ingest research into a knowledge base</b> &nbsp;·&nbsp; <code>mz-knowledge</code> + <code>mz-research-pipe</code></summary>

<p align="center"><img src="assets/gifs/wf-research-vault.gif" alt="/deep-research gathers web pages into a report, /vault-research atomizes it into linked notes, /vault-provenance stamps each note, and /vault-answer cites notes and lists unknowns" width="100%"></p>

```mermaid
flowchart LR
    A["/deep-research"]:::research --> B["/vault-research"]:::know
    B --> C["/vault-provenance"]:::know
    C --> D["/vault-answer"]:::know
    classDef research fill:#eaeef2,stroke:#57606a,color:#57606a
    classDef know fill:#fff8c5,stroke:#9a6700,color:#9a6700
```

1. **`/deep-research`**: multi-agent web research on a topic, produces a structured report
1. **`/vault-research`**: atomize the report into permanent notes with link suggestions
1. **`/vault-provenance`**: classify each note's claims by epistemic status
1. **`/vault-answer`**: query the vault with grounded, citation-backed answers

</details>

## Quick Start

Install the same canonical suite into [Claude Code](#claude-code), [Antigravity (`agy`)](#antigravity-agy), or [Codex](#codex), and optionally run inside [T3 Code](#t3-code-multi-vendor-host) to combine multiple agent vendors in one workflow.

### Claude Code

```bash
# Add the marketplace
claude plugin marketplace add DoctorMozg/claude-pipelines

# Install the plugins you need
claude plugin install mz-base           # Standalone agents + skills
claude plugin install mz-rules          # Curated coding rules
claude plugin install mz-dev-git        # Branch & GitHub PR review
claude plugin install mz-dev-pipe       # Autonomous dev pipelines
claude plugin install mz-research-pipe  # Research & content pipelines
claude plugin install mz-creative       # Multi-perspective panels + writing
claude plugin install mz-funny          # Character-voice code roasting
claude plugin install mz-design         # UI/UX design documents
claude plugin install mz-memory         # Cross-session project memory
claude plugin install mz-handoff        # Session handoff after compaction
claude plugin install mz-knowledge      # Obsidian knowledge base
claude plugin install mz-gov            # Development governance
claude plugin install mz-orchestrate    # Run a plan across parallel workers
claude plugin install mz-workspace      # Query dependencies across repositories
```

Installing a plugin also installs the plugins it declares as dependencies. `mz-dev-pipe`, `mz-dev-git` and `mz-creative` bring in `mz-base`. `mz-research-pipe` brings in `mz-base` and `mz-dev-pipe`. `mz-gov` brings in `mz-base`. `mz-orchestrate` brings in `mz-base`, `mz-dev-pipe`, `mz-dev-git` and `mz-creative`.

### Antigravity (`agy`)

Clone this repository once (requires Python 3.12+ with `uv` or `pip install -e .`), then render and install all 12 supported plugins natively into `~/.gemini/config/plugins/`:

```bash
git clone https://github.com/DoctorMozg/claude-pipelines.git
cd claude-pipelines
uv sync

# Render and install all 12 native Antigravity plugins (skills, subagents, hooks.json)
# Add --prune-skills-json if you previously pointed ~/.gemini/config/skills.json at raw plugins/*/skills
PYTHONPATH=src uv run python -m mozg_pipelines.antigravity install --all --prune-skills-json

# Verify installation and run agy plugin validate --strict
PYTHONPATH=src uv run python -m mozg_pipelines.antigravity doctor
agy plugin list
```

To render a single plugin into a custom folder without installing, or uninstall later:

```bash
PYTHONPATH=src uv run python -m mozg_pipelines.antigravity render mz-dev-pipe --output /tmp/mz-dev-pipe --validate-agy
PYTHONPATH=src uv run python -m mozg_pipelines.antigravity uninstall --all
```

Converted `mz-memory` hooks run memory and lesson curation through `agy -p --json-schema`; set `MZ_MEMORY_COMPRESS=0` to opt out.

### Codex

Clone this repository once, then render any of the 12 supported plugins into a portable Codex package and register hooks for hook-bearing plugins (`mz-memory`, `mz-handoff`, `mz-knowledge`):

```bash
git clone https://github.com/DoctorMozg/claude-pipelines.git
cd claude-pipelines
uv sync

# Render a single plugin package (example: mz-dev-pipe and its dependency mz-base)
PYTHONPATH=src uv run python -m mozg_pipelines.codex_hooks render mz-base --output /tmp/codex-plugins/mz-base
PYTHONPATH=src uv run python -m mozg_pipelines.codex_hooks render mz-dev-pipe --output /tmp/codex-plugins/mz-dev-pipe

# For hook-bearing plugins (mz-memory, mz-handoff, mz-knowledge), register hooks safely in ~/.codex/hooks.json
PYTHONPATH=src uv run python -m mozg_pipelines.codex_hooks render mz-memory --output /tmp/codex-plugins/mz-memory
PYTHONPATH=src uv run python -m mozg_pipelines.codex_hooks install /tmp/codex-plugins/mz-memory
PYTHONPATH=src uv run python -m mozg_pipelines.codex_hooks doctor --live
```

Open `/hooks` in Codex after `install` to review and trust the registered hook definitions. Converted `mz-memory` installations enable Codex curation by default (`MZ_MEMORY_COMPRESS=0` opts out). Enable the rendered plugin directories in Codex's plugin manager (`mz-base` first for plugins that declare dependencies in `mozg-dependencies.json`).

### T3 Code (Multi-Vendor Host)

No extra setup is required inside T3 Code: skills detect the `t3-code` MCP server automatically ([shared host contract](plugins/mz-base/shared/host-t3.md)). Under T3 Code, `/build`, `/debug`, `/polish`, and `/review-branch` add a cross-family reviewer by default, and `/orchestrate` lets you assign workers, merges, and **multi-vendor review panels** across Claude, Codex, and Antigravity (for example, `reviews claude, codex, antigravity` at the DAG gate or `T3 reviewer: codex/gpt-6.2-sol, antigravity/gemini-4-neon` in your project instructions).

### Running Skills

After installation, skills are available as slash commands across every supported CLI:

```
/build implement OAuth2 PKCE flow for the auth module
/audit scope:branch security
/debug "KeyError: 'user_id' in process_payment"
/review-branch
```

## Plugins

### [Mozg Base](plugins/mz-base/) (`mz-base`)

Standalone agents and skills for everyday development. No pipeline orchestration: each tool works independently.

<p align="center"><img src="assets/gifs/mz-base.gif" alt="/construct-skill writes a plugin skill test-first: failures logged in red.md, skill written against them, checklist passed, then you approve it" width="100%"></p>

| Skill               | Command                     | What it does                                            |
| ------------------- | --------------------------- | ------------------------------------------------------- |
| **construct-skill** | `/construct-skill <intent>` | Drafts a plugin skill in a marketplace repo, test-first |

3 user-facing agents: code-reviewer (single-file/staged-diff review), technical-writer (source-grounded docs) and pipeline-web-researcher (sourced web research, which other plugins' pipelines also dispatch), plus 5 shared pipeline agents (pipeline-researcher, pipeline-blind-reviewer, code-lens-over-engineering, and the question-review pair pipeline-design-questioner and pipeline-design-answerer). Also ships a `using-mozg-pipelines` routing map that answers "which skill fits". The coding rules and `/init-rules` moved to `mz-rules` in 0.54.0.

Independent and source-bound reviews use explicit inputs and a qualified execution path. Startup instruction omission and fresh conversation history are separate controls, and neither guarantees isolation from nested rules or hooks. Unavailable reviews are reported after independent checks finish, and a missing mandatory review cannot pass its gate. The [shared contract](plugins/mz-base/shared/review-isolation.md) covers Claude, Codex and Antigravity requirements and controlled fallbacks.

**[Full documentation](plugins/mz-base/)**

______________________________________________________________________

### [Mozg Coding Rules](plugins/mz-rules/) (`mz-rules`)

One skill that installs curated coding rules for the languages and tooling it detects, as rule files or CLAUDE.md sentinel blocks, plus a few settings entries Claude Code enforces itself. One approval gate covers every write.

<p align="center"><img src="assets/gifs/mz-rules.gif" alt="/init-rules detects the project's languages and tooling, lights the matching rules among 19, and one approval writes them to .claude/rules/" width="100%"></p>

| Skill          | Command                                                    | What it does                                                        |
| -------------- | ---------------------------------------------------------- | ------------------------------------------------------------------- |
| **init-rules** | `/init-rules [project\|global] [--target=rules\|claudemd]` | Installs curated coding rules as files or CLAUDE.md sentinel blocks |

Ships 20 rules, with the personal, delegation and toolbox groups opt-in. Until 0.54.0 this skill was part of `mz-base`.

**[Full documentation](plugins/mz-rules/)**

______________________________________________________________________

### [Mozg Git Review](plugins/mz-dev-git/) (`mz-dev-git`)

Multi-lens deep review for local branches and GitHub pull requests. Runs six parallel code-review specialists (bugs, security, architecture, performance, maintainability, over-engineering) per change, plus a daily GitHub PR triage and per-PR deep-review pipeline.

<p align="center"><img src="assets/gifs/review-branch.gif" alt="/review-branch fans six lens agents out from the diff, then three blindfolded reviewers see only the raw diff, and one report ends with a verdict" width="100%"></p>

| Skill                | Command                    | What it does                                                                         |
| -------------------- | -------------------------- | ------------------------------------------------------------------------------------ |
| **review-branch**    | `/review-branch [base]`    | Walks every branch change, fans out 6 code-lens agents, produces a structured report |
| **github-review-pr** | `/github-review-pr <URL>`  | Deep-reviews a GitHub PR in an isolated worktree, with severity-labeled findings     |
| **github-scan-prs**  | `/github-scan-prs [repos]` | Triages PRs across repos (review-requested, mentioned, assigned, changes-requested)  |

11 agents total: 2 orchestrators (branch-reviewer, github-pr-reviewer) plus 9 support agents (branch-info-collector, github-pr-scanner, github-pr-info-scorer, github-pr-data-fetcher, code-lens-{bugs,security,architecture,performance,maintainability}). Cross-plugin: branch-reviewer and github-pr-reviewer dispatch `pipeline-web-researcher` from `mz-base` for unfamiliar domain topics, and branch-reviewer adds `code-lens-over-engineering` from `mz-base` as its sixth lens.

**[Full documentation](plugins/mz-dev-git/)**

______________________________________________________________________

### [Mozg Dev Pipelines](plugins/mz-dev-pipe/) (`mz-dev-pipe`)

Multi-agent orchestration skills that run full development workflows. Each skill coordinates specialized agents through phased pipelines with user approval gates.

<p align="center"><img src="assets/gifs/mz-dev-pipe.gif" alt="/optimize races four candidates in separate worktrees, drops the failing ones, times the rest and keeps only the one that clears the 10% bar" width="100%"></p>

| Skill        | Command                     | What it does                                                                                                                 |
| ------------ | --------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| **build**    | `/build <task>`             | Research → plan → code → review → test                                                                                       |
| **audit**    | `/audit [focus]`            | Multi-lens codebase scan (correctness, security, performance, maintainability, reliability) → ranked fixes                   |
| **debug**    | `/debug <bug report>`       | Reproduce → diagnose → regression test (TDD) → fix → verify; `certainty:low` investigates a hypothesis without touching code |
| **polish**   | `/polish <criteria>`        | Iterative fix-test-review loop until criteria are met; also cleans up a scope (behavior unchanged) or strips AI leftovers    |
| **optimize** | `/optimize <target + goal>` | Measure-first loop: baseline → profile → hypothesize → benchmark candidates → bank verified speedups                         |
| **ask**      | `/ask <question>`           | Researches the codebase (and the web when needed) and answers with sources; read-only                                        |

13 specialized agents (planner, plan-reviewer, coder, code-reviewer, test-writer, test-reviewer, test-runner, lint-runner, tooling-detector, optimizer, completeness-checker, measure-runner, perf-candidate).

All pipeline skills support `scope:branch|global|working` to constrain which files agents may edit.

**[Full documentation](plugins/mz-dev-pipe/)**

______________________________________________________________________

### [Mozg Orchestrate](plugins/mz-orchestrate/) (`mz-orchestrate`)

Plans a goal with `/orchestrate-plan`, or takes a plan you have already settled, and runs it as parallel units, each in its own git worktree, on subagents, fresh sessions (`claude --bg` or `claude -p`), Claude sessions you attach as workers, and Codex for the units you name. You approve the unit graph once, and each unit then runs through the mozg skill that fits it (`build`, `debug`, `polish`, `document` or a review), is merged into its shipment's `orchestrate/<task>/<shipment>` branch and verified on the merged tree. A shipment is a self-contained capability that ends as one PR, stacked on another shipment's PR or standing alone. Each gets its own suite, review and gate, and under the default `delivery: pr` its branch is pushed and the PR opened with naturalized text. Pass `local` to keep everything on your machine and fast-forward your branch per shipment instead. Plans can span several repositories.

<p align="center"><img src="assets/gifs/mz-orchestrate.gif" alt="/orchestrate: you approve the DAG once, units run on their own workers and wait for the units they depend on, each one merges into the shipment, and the reviewed shipment opens as one PR" width="100%"></p>

| Skill                  | Command                             | What it does                                                                                                                |
| ---------------------- | ----------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| **orchestrate**        | `/orchestrate <plan>`               | Compile plan → DAG review → DAG gate → dispatch and merge units → per-shipment suite, review and gate → PR or local landing |
| **orchestrate-plan**   | `/orchestrate-plan <goal>`          | Interview → parallel research → plan doc + DAG → review → plan gate → starts /orchestrate                                   |
| **orchestrate-attach** | `/orchestrate-attach [name] [role]` | Turns other open sessions into workers, each limited to a purpose such as "only for review"                                 |
| **orchestrate-detach** | `/orchestrate-detach [name]`        | Releases attached sessions, letting a running unit finish, move elsewhere or cancel                                         |

5 agents (planner, plan-compiler, dag-reviewer, unit-runner, merge-resolver).

**[Full documentation](plugins/mz-orchestrate/)**

______________________________________________________________________

### [Mozg Workspace](plugins/mz-workspace/) (`mz-workspace`)

Use `/workspace-init` to register sibling Git checkouts and add agent guidance. Use `/workspace-scan` to build a dependency snapshot, then `/workspace-query` to find dependencies, consumers, and paths with file evidence.

<p align="center"><img src="assets/gifs/mz-workspace.gif" alt="/workspace-init finds four checkouts, /workspace-scan draws package, api and kafka edges with the files that prove each one, and /workspace-query path traces web to billing-api" width="100%"></p>

______________________________________________________________________

### [Mozg Governance](plugins/mz-gov/) (`mz-gov`)

Lightweight governance for AI-assisted development: turn a substantial design decision into a durable, reviewed artifact (ADR, RFC/RFD, or design doc) carrying an AI-provenance block and an explicit human sign-off. An agent proposes the decision, a critic panel pressure-tests it, and a human approves it before anything lands in `docs/`. A whole architecture can be governed as one design doc whose ADRs cover every statement in it.

<p align="center"><img src="assets/gifs/mz-gov.gif" alt="/govern: a router picks the artifact, four critics pressure-test the draft, a human signs the provenance block, and a numbered record lands in docs/decisions" width="100%"></p>

| Skill               | Command                         | What it does                                                                                                   |
| ------------------- | ------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| **govern**          | `/govern <decision>`            | Interview → research → route artifact → critic panel → human sign-off → numbered record in `docs/`             |
| **gov-init**        | `/gov-init [project\|global]`   | Installs a concise governance policy block into `CLAUDE.md` (sentinel-wrapped)                                 |
| **gov-review**      | `/gov-review [path]`            | Mechanical checks by script, then audits each existing ADR/RFD/design doc against a 7-axis rubric              |
| **gov-program**     | `/gov-program <goal>`           | Splits an architecture into child ADRs plus a design doc they fully cover, with web research per decision      |
| **gov-design-sync** | `/gov-design-sync <design doc>` | Rebuilds a design doc after its ADRs were added, changed or superseded, then rewrites it in place on sign-off  |
| **gov-validate**    | `/gov-validate [docs dir]`      | Read-only check of all records together: conflicts, broken links, stale docs, unrecorded choices, open threads |

17 agents: gov-router (artifact selection via a substantial-vs-ambiguous gate), gov-provenance-recorder, a 4-lens critic panel (alternatives, reversibility, blast-radius, assumptions) scaled by decision weight, gov-critic-quick for the light path, gov-discussion-synthesizer, gov-artifact-writer, gov-audit-reviewer, gov-decomposer, gov-design-composer, the coverage trio (gov-coverage-auditor, gov-coverage-prober, gov-coverage-answerer), gov-critic-consistency and gov-thread-finder. `/govern`, `/gov-program` and `/gov-validate` also dispatch `pipeline-researcher`, and the first two `pipeline-web-researcher`, from `mz-base`. Durable artifacts are committed to `docs/`, and transient state stays in `.mz/task/`.

**[Full documentation](plugins/mz-gov/)**

______________________________________________________________________

### [Mozg Research Pipelines](plugins/mz-research-pipe/) (`mz-research-pipe`)

Research and content skills spun off from `mz-dev-pipe`. They produce reports and rewritten artifacts instead of mutating application code.

<p align="center"><img src="assets/gifs/deep-research.gif" alt="/deep-research splits a topic into four subtopics, waits at an approve gate, sends one web researcher per subtopic, cross-references and writes a report" width="100%"></p>

| Skill             | Command                  | What it does                                                                                         |
| ----------------- | ------------------------ | ---------------------------------------------------------------------------------------------------- |
| **deep-research** | `/deep-research <topic>` | Decompose → approval → parallel web research → cross-reference synthesis → report                    |
| **combine**       | `/combine <task>`        | Synthesizes prior pipeline output (`.mz/research/`, `.mz/task/`, git) into one task-adaptive report  |
| **explain**       | `/explain <scope>`       | Multi-angle code research → comprehensive report with Mermaid diagrams                               |
| **translate**     | `/translate <request>`   | Discovery → glossary → plan → parallel translation → tiered verification, preserving markdown & code |

2 agents: pipeline-translator for translation with project terminology memory, and pipeline-back-translator for blind checks without the original, glossary or memory. `/deep-research`, `/combine`, and `/explain` reuse `pipeline-web-researcher` and `pipeline-researcher` from `mz-base`.

**[Full documentation](plugins/mz-research-pipe/)**

______________________________________________________________________

### [Mozg Creative Panels](plugins/mz-creative/) (`mz-creative`)

Two flavors of skill share this plugin. **Panels** (`/brainstorm` and `/expert`) drive a unified roster of **16 lens agents** (engineer, artist, philosopher, mathematician, scientist, economist, storyteller, futurist, psychologist, historian, cto, data, devops, product, security, seo) through ideation or Delphi-style critique. **Writing pipelines** (`/document`, `/naturalize`, `/copywrite`) produce technical documentation, naturalize AI-generated prose, and write promotional copy, with the `document` and `copywrite` skills running an automatic naturalize pass on every output.

<p align="center"><img src="assets/gifs/mz-creative.gif" alt="/brainstorm: you approve a panel of five lenses, they ideate in parallel, synthesis merges the ideas into A, B and C, and voting stops when one idea reaches 3 votes" width="100%"></p>

| Skill          | Command                     | What it does                                                                                                                                |
| -------------- | --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| **brainstorm** | `/brainstorm <topic>`       | Panel selection → parallel ideation → synthesis → voting rounds                                                                             |
| **expert**     | `/expert <idea>`            | Panel selection → 3 rounds (view → summary → react) → dedicated report writer                                                               |
| **document**   | `/document <topic>`         | Codebase research → user approval → expert-technical-writer → auto-naturalize                                                               |
| **naturalize** | `/naturalize <text\|@file>` | scan → expert-naturalizer edits flagged spans → fact, tell and punctuation checks → in-place overwrite with a diff (or `mode:audit` report) |
| **copywrite**  | `/copywrite <topic>`        | Positioning research → brief approval → expert-copywriter → auto-naturalize                                                                 |

22 agents total: 16 lens personas (shared between brainstorm and expert) plus 6 support agents (expert-researcher, expert-round-synthesizer, expert-report-writer, expert-technical-writer, expert-naturalizer, expert-copywriter).

**[Full documentation](plugins/mz-creative/)**

______________________________________________________________________

### [Mozg Code Roast](plugins/mz-funny/) (`mz-funny`)

Evidence-anchored code roasting in 7 character voices. Each persona is a first-class agent that can only embellish real findings from a static-analysis-plus-docs-plus-web-research dossier, with no fabrication. Pick a voice, point at a file or a branch, get roasted.

<p align="center"><img src="assets/gifs/mz-funny.gif" alt="/do-roast pirate builds a findings dossier, roasts one finding with a citation, a made-up line is stamped NOT IN DOSSIER, and 7 costumed personas line up" width="100%"></p>

| Skill        | Command                        | What it does                                                                            |
| ------------ | ------------------------------ | --------------------------------------------------------------------------------------- |
| **do-roast** | `/do-roast <persona> <target>` | Resolve target → analyze → dossier → persona dispatch → roast report with inline teaser |

7 persona agents (roast-caveman, roast-wh40k-ork, roast-pirate, roast-viking, roast-dwarf, roast-drill-sergeant, roast-yoda), each standalone-invocable as a creative consultant.

**[Full documentation](plugins/mz-funny/)**

______________________________________________________________________

### [Mozg Design Docs](plugins/mz-design/) (`mz-design`)

Iterative design-specification skill that drafts a UI/UX document then refines it through four parallel specialist critics (visual layout, UX flows, color/typography, accessibility) with a WCAG 2.2 AA hard gate. Up to 5 critique iterations until all critics approve and zero contrast violations remain.

<p align="center"><img src="assets/gifs/mz-design.gif" alt="/design-document drafts design.md, four critics review in parallel, and a WCAG contrast gate stays red until everything passes in iteration 2 of 5" width="100%"></p>

| Skill               | Command            | What it does                                                                    |
| ------------------- | ------------------ | ------------------------------------------------------------------------------- |
| **design-document** | `/design-document` | Intake → research → draft → 4-critic loop → WCAG-gated approval → final summary |

8 specialized agents (researcher, document-writer, revision-writer, critique-synthesizer, ui-designer, ux-designer, art-designer, accessibility-specialist) and 3 lazy-loaded reference files (Nielsen heuristics, WCAG thresholds, canonical spec template).

**[Full documentation](plugins/mz-design/)**

______________________________________________________________________

### [Mozg Project Memory](plugins/mz-memory/) (`mz-memory`)

Cross-session project memory that persists knowledge automatically. It injects on session start and again after `/clear` or compaction, captures completed tasks on session end, and selectively injects relevant memory per prompt. It also collects lessons from review findings, failures and your corrections, curates them in the background, and lets you promote the recurring ones into project rules.

<p align="center"><img src="assets/gifs/memory-lessons.gif" alt="A correction becomes a lesson via /memory-note --lesson, its count grows to 3 across sessions, and /lessons-promote writes it into .claude/rules/ after one approval" width="100%"></p>

| Hook               | Event            | What it does                                                                                           |
| ------------------ | ---------------- | ------------------------------------------------------------------------------------------------------ |
| **Memory inject**  | SessionStart     | Injects Pinned, the top lessons, the Digest and the newest log lines on startup, clear, compact        |
| **Memory capture** | SessionEnd       | Logs completed tasks, collects `## Lessons`, starts background curation and compression                |
| **Memory prompt**  | UserPromptSubmit | Injects the memory and lessons matching the prompt; reminds Claude to save a lesson after a correction |

| Skill               | Command                                   | What it does                                                                          |
| ------------------- | ----------------------------------------- | ------------------------------------------------------------------------------------- |
| **memory-note**     | `/memory-note [--log \| --lesson] <note>` | Pins a note through an approval gate, or saves a lesson to the Inbox without one      |
| **lessons-promote** | `/lessons-promote [<ids>]`                | Turns recurring lessons into CLAUDE.md or `.claude/rules/` rules, one gate per lesson |

Background curation and compression run `claude -p` (or `codex exec` / `agy -p` in rendered Codex/Antigravity plugins) on your account, and `MZ_MEMORY_COMPRESS=0` turns both off.

Pairs with `mz-dev-pipe` agents that have native `memory: project` for per-agent persistent memory.

**[Full documentation](plugins/mz-memory/)**

______________________________________________________________________

### [Mozg Session Handoff](plugins/mz-handoff/) (`mz-handoff`)

Each compaction summarizes the previous summary, so a long session drifts. After a few compactions, mz-handoff has Claude write down where the work stands, built from the transcript and git rather than from what the context still remembers. You type `/clear`, and the fresh session picks the file up.

<p align="center"><img src="assets/gifs/mz-handoff.gif" alt="Each compaction copies a fading page; after 3 a handoff is written from transcript and git, you /clear, and a fresh session picks it up" width="100%"></p>

| Hook                | Event                                | What it does                                                                                            |
| ------------------- | ------------------------------------ | ------------------------------------------------------------------------------------------------------- |
| **Handoff session** | SessionStart (startup/clear/compact) | Flags each compaction, loads this terminal's handoff after `/clear`, and lists open handoffs on startup |
| **Handoff stop**    | Stop                                 | After `MZ_HANDOFF_AFTER` compactions (default 3), keeps Claude going once to write a handoff            |

| Skill       | Command                        | What it does                                                                         |
| ----------- | ------------------------------ | ------------------------------------------------------------------------------------ |
| **handoff** | `/mz-handoff:handoff [resume]` | Writes `.mz/handoff/<stamp>.md` from transcript and git facts; `resume` picks one up |

Handoffs share the `.mz/` project root with mz-memory, and parallel terminals each get their own.

**[Full documentation](plugins/mz-handoff/)**

______________________________________________________________________

### [Mozg Obsidian Vault](plugins/mz-knowledge/) (`mz-knowledge`)

Full lifecycle for a personal Obsidian vault: bootstrap, capture, atomize, triage, link, review, and query. Every skill reads the vault's CLAUDE.md for conventions and writes state to `.mz/task/`.

<p align="center"><img src="assets/gifs/mz-knowledge.gif" alt="A fleeting note is atomized into permanent notes, wikilinks connect them in the vault, and /vault-answer cites [[notes]] with an Unknowns list" width="100%"></p>

| Skill                 | Command                             | What it does                                                             |
| --------------------- | ----------------------------------- | ------------------------------------------------------------------------ |
| **obsidian-init**     | `/obsidian-init <vault path>`       | Bootstrap vault with CLAUDE.md, PARA+Zettelkasten folders, schema        |
| **vault-ingest**      | `/vault-ingest <path or URL>`       | Capture voice/image/PDF/YouTube → transcription → fleeting note          |
| **process-notes**     | `/process-notes <note path>`        | Atomize fleeting notes into permanent notes with frontmatter             |
| **vault-triage**      | `/vault-triage`                     | Batch-score inbox notes → promote / merge / discard / defer              |
| **vault-research**    | `/vault-research <report path>`     | Ingest research reports → atomic permanent notes + link suggestions      |
| **vault-schema**      | `/vault-schema [validate\|migrate]` | Validate frontmatter against YAML schema, propose migrations             |
| **vault-connect**     | `/vault-connect <note path>`        | Suggest `[[wikilinks]]` between notes based on content similarity        |
| **vault-provenance**  | `/vault-provenance <note path>`     | Classify claims by epistemic status (first-hand/cited/inferred/received) |
| **vault-answer**      | `/vault-answer <question>`          | Grounded Q&A with inline `[[citations]]` from vault content              |
| **vault-refactor**    | `/vault-refactor <rename spec>`     | Safe bulk renames with link-graph updates and rollback                   |
| **vault-review**      | `/vault-review`                     | Periodic review of permanent notes for staleness and accuracy            |
| **vault-health**      | `/vault-health`                     | Orphan detection, dead wikilinks, missing frontmatter                    |
| **obsidian-bases**    | `/obsidian-bases`                   | Obsidian Bases `.base` file syntax reference (filters, formulas, views)  |
| **obsidian-markdown** | `/obsidian-markdown`                | Obsidian-flavored markdown syntax reference                              |
| **obsidian-cli**      | `/obsidian-cli`                     | Obsidian URI scheme and CLI reference                                    |

11 agents (capture-normalizer, triage-scorer, atomization-proposer, link-suggester, provenance-tracer, schema-validator, vault-query-answerer, vault-refactor-scanner, vault-refactor-writer, vault-audit-collector, moc-gap-detector).

**[Full documentation](plugins/mz-knowledge/)**

## How It Works

Each plugin provides **agents** (specialized worker processes) and **skills** (orchestrator prompts that coordinate agents through multi-phase pipelines).

```
User runs /build "add rate limiting to the API"
  │
  ├─ Phase 0: Setup
  ├─ Phase 1: Researcher agent explores the codebase
  ├─ Phase 2: Planner agent creates the plan
  │    ├─ Plan reviewer validates it (up to 3 rounds)
  │    └─ You approve the plan
  ├─ Phase 3: Test writer writes failing tests (RED)
  ├─ Phase 4: Two test reviewers check them (up to 3 rounds)
  ├─ Phase 5: Test runner confirms they fail
  ├─ Phase 6: Coders implement in parallel waves, one per work unit (GREEN)
  ├─ Phase 7: Code review (up to 3 rounds)
  ├─ Phase 8: Lint, format, and verify the tests pass
  ├─ Phase 9: Final code review (up to 2 rounds)
  ├─ Phase 10: Refactor pass (up to 2 rounds)
  ├─ Phase 11: Completeness checker verifies everything
  └─ Final: Summary report
```

<p align="center"><img src="assets/gifs/build-tdd.gif" alt="/build runs research, plan with a reviewer, your approval, failing tests, parallel coders turning them green, review and a final completeness check" width="100%"></p>

Pipelines are designed around:

- **Parallel fan-out**: independent work units run simultaneously across multiple agents
- **User approval gates**: no code changes without your sign-off on the plan
- **Iterative convergence**: fix, verify and review loops with bounded retries
- **Progressive disclosure**: orchestrators load phase files on-demand to minimize token cost

## Contributing

See [CLAUDE.md](CLAUDE.md) for repository structure and conventions.

Shared reference files are edited in one place, `plugins/mz-base/shared/`. Each plugin that reads them carries a generated copy in its own `shared/` folder: `make vendor-shared` refreshes the copies, and `make test` fails when one drifts.

## Support and Privacy

Report bugs and ask questions in [GitHub Issues](https://github.com/DoctorMozg/claude-pipelines/issues), or email drmozg@gmail.com. [PRIVACY.md](PRIVACY.md) lists what stays on your machine and what each plugin sends out.

## Credits

Some rules in `mz-rules` were inspired by [iamfakeguru/claude-md](https://github.com/iamfakeguru/claude-md).

## License

[Apache-2.0](LICENSE)

See [third-party notices](THIRD_PARTY_NOTICES.md) for upstream attributions.
