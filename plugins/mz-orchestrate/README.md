<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/hero/mz-orchestrate.webp" alt="Mozg Orchestrate: plans run across parallel workers" width="100%"></p>

# Mozg Orchestrate (`mz-orchestrate`)

Runs a plan you have already settled as parallel units on workers, each unit in its own git worktree. Plan the work wherever you like: with `/orchestrate-plan`, in a conversation, with `/govern`, with `/build`'s planner, in an ADR or a design doc. Then hand the plan to `/orchestrate`. It splits the plan into units with dependencies, asks you to approve that split once, and runs the units through the mozg skill that fits each one (`build`, `debug`, `polish`, `document`, or a review). The units are grouped into shipments, each a self-contained capability that ends as one pull request, stacked on another or standing alone. Each finished unit is merged and verified on its shipment's branch. Its dependents start after production review passes. When a shipment is done it is checked and reviewed as a whole and gets its own gate, while the other shipments keep running. After the DAG gate you are asked only when something leaves the plan, when a shipment's review finds something to fix, and at each shipment gate.

It is for plans with at least a few units that don't touch the same files. For one small change, run `/build` or `/debug` directly: orchestration adds a compile, a DAG review and a gate.

## Install

```bash
claude plugin marketplace add DoctorMozg/claude-pipelines
claude plugin install mz-orchestrate
```

Worker mode needs mz-dev-pipe installed in every session that runs units, mz-creative for documentation, copy and naturalize units, mz-research-pipe for translation and context units, and mz-dev-git wherever the final review runs.

## Quick start

1. Settle a plan. A markdown file is enough:

   ```markdown
   # Invoices

   1. Add the `Invoice` model and migration (`app/models/`, `migrations/`).
   1. Add `POST /invoices` (`app/api/`). Needs the model.
   1. Document the endpoint in `docs/api.md`. Needs the endpoint.
   1. Fix the rounding bug in `app/billing/tax.py` (see issue 212). Independent of the rest.
   ```

1. Run `/orchestrate PLAN.md`. The plan can also be `task:<task_name>` (an `/orchestrate-plan` task, or the `plan.md` of an earlier `/build` run), or nothing at all, which takes the plan in the current conversation.

1. Read the DAG gate. It shows the delivery mode, the shipment tree, and for each unit its skill, backend, owned paths, verify command, dependencies and full spec. Answer **Approve**, **Reject**, or type feedback and the DAG is recompiled. Reply `local` or `pr` alone to switch the delivery mode.

1. Wait. Units 1 and 4 start together. Unit 2 starts when 1 is merged and its production review passes. Unit 3 waits for the same evidence from 2.

1. Answer the gates that come up, if any, then each shipment gate. On **Approve**, the shipment's branch is pushed and its PR opened (`pr`, the default), or your branch is fast-forwarded to it (`local`). The report is at `.mz/reports/<task>.md`, and the HTML page at `.mz/task/<task>/dag.html` shows the run.

## Planning with `/orchestrate-plan`

<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/gifs/wf-orchestrate.gif" alt="Attached sessions become workers, /orchestrate-plan fans a goal into approved units, /orchestrate runs each in a worktree, merges it into its shipment and opens a PR per shipment" width="100%"></p>

With a goal but no plan yet, `/orchestrate-plan <goal>` writes one that is ready to run:

```text
/orchestrate-plan add invoices: model, POST /invoices, docs, and fix the tax rounding bug
```

1. **Interview.** It asks up to 4 questions about whatever the goal and the code leave open: scope, what "done" means, hard limits, which repositories. A clear goal gets no questions. Screenshots and sketches that come with the goal are copied into the task folder, and each unit that needs one gets its path.
1. **Research.** Up to 4 `pipeline-researcher` agents map the code each part of the goal touches, one per repository or major area: files, conventions, test commands and the shared files several changes would edit.
1. **Plan.** `orchestrate-planner` (opus) writes the plan document to `.mz/design/<task>.md` (goal, scope, decisions with their reasons, risks, open questions) and the shipments and units to `dag.json`. `dag.sh lint` checks it, and `orchestrate-dag-reviewer` reviews it for up to 3 rounds.
1. **Plan gate.** You see the plan, the shipment tree, the unit graph and every unit's spec, owned paths and verify command. **Approve**, **Reject**, or type feedback and the planner revises.
1. **Run.** On Approve it starts `/orchestrate task:<task>`. That approval counts as the DAG gate: `/orchestrate` checks that `dag.json` still has the approved hash and lints it against the sessions attached now, then starts the units. If the DAG changed or no longer lints, `/orchestrate` reviews it and shows its own DAG gate.

Planning costs a few researchers, one opus planner and up to 3 sonnet reviews, roughly $2-4. With `MZ_DEV_PIPE_AUTO_APPROVE=1` it asks nothing: open points become assumptions listed in the plan, the gate is approved and logged, and the run that follows never pushes and never lands on your branch.

DAG reviewers start as new instances with the plan, DAG, schema, compiler notes and skill catalog explicitly supplied under the [review isolation contract](shared/review-isolation.md). They do not inherit the planning conversation. Startup instruction omission still needs runtime qualification for later rules and hook context. Independent reviews finish before isolation failures are reported. An unavailable mandatory DAG or final review cannot count as a passing gate.

Grouped reviews after merges run with optional isolation by default. Fresh code and design reviewers still have to pass every group, and the run records their isolation as unqualified. Start Claude Code normally and run `/orchestrate resume <task_name>` to retry unavailable groups. To require qualification for these reviews, launch with `MZ_ORCHESTRATE_GROUP_REVIEW_ISOLATION=required claude`. DAG, worker and final review policies are separate.

## Flow

<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/gifs/mz-orchestrate.gif" alt="/orchestrate: you approve the DAG once, units run on their own workers and wait for the units they depend on, each one merges into the shipment, and the reviewed shipment opens as one PR" width="100%"></p>

```mermaid
flowchart TD
    P[plan: file, conversation, build plan.md] --> C[compile to dag.json]
    C --> L{dag.sh lint}
    L -->|errors| C
    L -->|ok| R[DAG review agent, up to 3 rounds]
    R --> G1{{DAG gate}}
    G1 -->|feedback| C
    G1 -->|Approve| D[dispatch ready units, up to 3 at once]
    D --> S[subagent]
    D --> F[fresh session: claude --bg, or -p]
    D --> A[attached peer session]
    S --> M[merge into orchestrate/task/shipment + verify on merged tree]
    F --> M
    A --> M
    M --> GR[bounded code and design review]
    GR -->|passing review releases dependents| D
    M -->|every 3 merges in a shipment| K[checkpoint: full suite on a probe worktree]
    K -->|red: bisect, add a fix unit| D
    M -->|unit fails, blocks or leaves its files| G2{{out-of-plan gate}}
    G2 -->|Retry / Re-plan / Skip| D
    GR -->|a shipment's units are all reviewed| Y[sync with its base]
    Y --> T[full suite, lint, types and benchmarks]
    T --> V[review unit for the shipment]
    V --> G3{{findings gate}}
    G3 -->|Fix, up to 2 rounds| D
    G3 -->|Continue| TM[PR text naturalized]
    TM --> G4{{shipment gate}}
    G4 -->|Approve, pr| PR[push branch, open PR]
    G4 -->|Approve, local| FF[fast-forward start branch]
    PR --> RP[report in .mz/reports/]
    FF --> RP
    G4 -->|Reject| RP
```

A script computes DAG readiness and statuses (`scripts/dag.sh`). `scripts/execution.py` filters dispatch by current review evidence, freezes review snapshots and records command/phase receipts. `scripts/integrate.sh` owns shipment worktrees, merges, pushes and local landing. `scripts/dag_view.py` renders the HTML view.

## Lean execution and separate reviews

Complete approved orchestration build, debug and polish units automatically use `approved-unit-v1`. Standalone `/build`, `/debug` and `/polish` keep their full workflows. Lean workers reuse the approved spec, dependency context, test strategy and tooling rather than repeating research and planning. Build and debug workers retain test authorship, two independent test reviewers, demonstrated RED, implementation and deterministic GREEN/lint/type checks; a debug worker writes the failing regression test from the approved bug spec. A polish worker records a baseline of the failing gate or findings, fixes it and reruns the checks, without new tests. Missing testable criteria or context is an explicit blocker.

Every build, debug and polish unit also checks its own diff for over-engineering once its code is green, on either profile. A coder applies the findings that keep behavior unchanged, and the pass runs again whenever a review sends the code back.

Production code/design reviews run separately on immutable integration snapshots, grouped by shipment and dependency frontier: at most three units or 400 added/deleted lines. Auth, schema, interface and security risks review individually. Every member retains design-question coverage. Dependent units wait for passing review evidence. Unrelated ready work continues. Each shipment's integration review still checks its complete plan and cross-group interactions after syncing with its base.

Known commands run directly through the helper with bounded summaries and full disk logs. Successful checks reuse evidence only with an explicitly complete hermetic context and matching worktree, Git index/HEAD, tracked/untracked inputs, environment, toolchain and declared external inputs. Unknown context reruns. Recovery reuses validated named phase artifacts in a compatible surviving worktree, and reviewers always start fresh. Backends unable to re-enter a worktree report that recovery limit and start a fresh attempt.

The saved DAG format is unchanged. Execution evidence lives in versioned `execution.json`. Unsupported versions fail closed. A merged commit and an implemented unit are distinct from a reviewed unit. See [execution receipts and grouped review](skills/orchestrate/phases/review_groups.md) for commands and evidence contracts. These changes remove repeated coordination calls, but measured token and latency savings still require paired runtime evaluation.

### Shipment focus, triage and telemetry

- **Pre-persistence secret redaction.** `execution.py`, `codex.sh`, `session.sh`, `integrate.sh` and `dag_view.py` disable shell tracing (`set +x`) around sensitive setup and stream verification output through `execution_redact.py` before logs, hashes, receipt tails, worker summaries or HTML sidecars touch disk.
- **Dispositions vs operational status.** Cohort review records keep the reviewer's `raw_verdict` (`PASS`, `FAIL`, `INCOMPLETE`), the controller's post-triage `disposition` (`accepted`, `accepted_with_deferrals`, `repair_required`, `blocked`) and operational `status` separate, archiving prior failed or superseded submissions in `superseded_evidence` and `evidence_history` while preserving historical unknown or `review-defer` records.
- **Always-on shipment focus and role boundaries.** `execution.py triage` enforces the shipment-focus policy across `manual`, `auto` and `resume` modes in grouped, repair and shipment reviews: `cosmetic`/`low` findings at all frequencies and `moderate` findings at `rare`/`exceptional` frequencies auto-defer; `moderate`/`occasional` and `high`/`exceptional` assess exposure and recovery; mandatory overrides (`supported_regression`, `acceptance_violation`, `invariant_violation`, `data_loss`, `privacy_security_risk`, `broken_core_workflow`) always block; and failed checks, missing isolation or incomplete coverage are never waived. Out-of-role findings—such as `size` (`code-lens-over-engineering`) claims outside `explicit_size_limit`, `responsibility_bloat`, `architectural_boundary` or `growth_regression`—route to `controller_triage` rather than failing the role check directly. Minor and auto-deferred findings consume no gate, retry or repair round.
- **Structured findings and synchronized ledgers.** Findings persist immediately in `execution.json` with stable `class_id` and `invariant_id` keys, deduplicate across rounds and stacked shipments, preserve owner deferrals (`by: user`) unless risk increases, reopen fixed regressions, and render `.mz/task/<task>/deferred.md`, `.mz/reports/<task>_deferred.md`, repository-wide `.mz/reports/deferred.md` and aligned `.mz/task/<task>/settled.md` (`execution.py findings-upsert`, `findings-sync`).
- **Cumulative repair accounting and proportional invariant matrices.** `execution.py repair-status` tracks repairs across direct unit merges, replans, replacement units (`replaces` / `repair_of`) and final `FX*` units, separating invalid/unavailable review evidence from failed reviews and raising `reassess_approach` on the second failed repair of the same invariant, `coverage_analysis` on the third failed review and `recommend_decomposition` on the fifth, while retaining `MAX_REVIEW_REPAIRS = 2` and owner extensions. Planners and `approved-unit-v1` contracts attach proportional `risk` (`low`, `moderate`, `high`) and `invariants` rows (`invariant`, `adjacent_case`, preservation `control`) only on state, recovery, resource, concurrency, contract or security boundaries.
- **Scoped fallbacks, gate consolidation, cache telemetry and metrics.** `execution.py` persists scoped provider fallback authorizations (`review`, `unit`, `shipment`, `until_available`, `run`) with expiry, consolidates related same-revision gates while keeping `protected_retry`, `dag_replan` and `shipment_delivery` approvals distinct, records every exact-tree check cache hit/miss reason and `time_saved_seconds` in `cache_decisions`, and exposes shipment-focus metrics and interquartile ETA ranges across `execution.py metrics`, `dag.sh summary` and `dag_view.py`.

### Adaptive DAG reconciliation and rolling-wave execution

- **Typed upstream assumptions and evidence caching.** Units optionally declare typed `assumptions` (`id`, `dependency` in `depends_on`, `subject`, `expected`, `evidence_paths`, optional `kind`) reusing `unit_digest`, `dependency_identity` and `<TASK_DIR>/units/<id>.design.md` assertions. `execution.py ready` and `execution.py reconcile` (`--stage dispatch` after parent sync and `--stage pre_integration` before `integrate.sh merge`) evaluate assumptions deterministically against the actual integration tree and cache verdicts by `evidence_paths` plus spec/dependency identity, keeping unit `freshness` (`current`, `needs_check`, `needs_refresh`, `blocked`) separate from DAG unit `status` with zero LLM calls on unrelated edits.
- **Selective propagation, pre-merge worker protection and controlled refresh.** Contract changes propagate only to affected pending consumers, transitively only when an intermediate consumer's own exported contract changes, and re-verify running workers before merge while preserving usable worktree commits and phase receipts (`preserved_work`). `execution.py reconcile-refresh` (`dag.sh refresh-unit`) updates implementation details only while preserving `original_spec`, `original_spec_digest` and revision history (`old_digest`, `new_digest`, `trigger`, `evidence`, `reason`); attempts to weaken acceptance criteria, tests, `verify`, `invariants`, `risk` or unapproved `owns` boundaries are blocked, and `protected_retry` bindings stay immutable.
- **Rolling-wave tiers, ownership serialization and replay-validated advisories.** Multi-wave DAGs keep complete architecture, `depends_on` edges, acceptance criteria, `owns`, `verify` and `estimate_minutes` on every unit while marking current roots `"finalized"` across independent shipments in parallel, next-wave units `"partial"` and deeper future waves `"preliminary"` (`execution.py rolling-wave-init`). Unfinalized units never dispatch until `execution.py wave-checkpoint` checks contracts, ownership (including registry/generated paths, running-unit conflicts and concurrent-batch serialization honoring `shipment.shared`), verification and ordering. `execution.py amendment-record` logs path and non-path scope amendments across seven causes with replay deduplication, and `execution.py reconcile-replay` validates `inspect_remaining_consumers` (after two units hit the same mismatch), `recalculate_ownership`, `reconcile_after_contract_repairs` (after three consecutive contract repairs) and `escalate_no_progress` before intervention.
- **Measured deterministic overhead and limitations.** On a local 24-unit, 4-shipment Git-backed benchmark (20 pending consumer units with Python AST contract checks), deterministic cold reconciliation measured ~36 ms (~1.8 ms/unit), cached reconciliation ~29 ms, 24-unit ownership/conflict validation ~1.8 ms, deduplicated advisory replay ~0.1 ms and full wave checkpointing ~22 ms with zero LLM calls. Legacy pre-adaptive runs resume additively with lazy baselines while keeping unrecorded historical metrics `"unknown"`. These figures measure local deterministic script overhead only; end-to-end LLM token, latency or rework savings require paired live runtime evaluation and are not claimed from offline benchmarks.

### Worker time budgets, active-duration reminders and calibration

- **Authoritative unit and parallel review targets.** Every unit reuses its positive `estimate_minutes` as its active-time target (with optional validated `budget_breakdown` where `implementation_minutes + verification_minutes == estimate_minutes`), keeping time budgets distinct from the 45-minute `UNIT_DEADLINE` liveness watchdog and `protected_retry` grants. Role defaults cover `small`/`standard`/`complex` units (`10`/`20`/`30`m), individual `code`/`design`/`re_review` reviewers (`5`m), `size` reviews (`3`m), `research`/`repair` (`10`m) and `planning` (`15`m). Planners, compilers and DAG reviewers prefer `10`–`25`m units, assess splits above `25`m, require explicit `estimate_justification` above `40`m and recommend splitting above `60`m unless atomic or dominated by mandatory verification (`execution.py budget-assess`).
- **Indefinite active-overdue cadence and cross-runtime delivery.** Budgets are advisory soft targets (never authorizing stopping productive mandatory work just because overdue) and track monotonic in-process elapsed time plus persisted UTC resume under `.lock` protection in `execution.json` (`budgets.entries`), keyed by `unit:<id>:attempt:<n>` and `review:<scope>:<role>[:<vendor>]:round:<n>`. On a 20-minute target, worker reminders fire at `16`m (`80%`), `19`m (`95%`), `20`m (`100%`, requesting remaining ETA), and then `25`m, `30`m, `35`m, etc. every 5 active minutes overdue indefinitely until completed or paused; short reviews (`<= 6`m) emit one pre-target warning (`5`m at `4`m, `3`m at `2`m), target and `+5`m active overdue. Missed thresholds coalesce without duplicates across processes, restarts and transports. Startup targets travel in Turn-1 worker/reviewer briefs (because fresh Claude Code, T3 and Antigravity sessions fire `SessionStart` before Turn-1 `budget-start`, whereas `/clear`, `/compact` and pre-initialized `codex.sh` worktrees also inject at `SessionStart`). `mz-base` ships cross-runtime lifecycle hooks (`PostToolUse` including read-only `Read`/`Grep`/`Glob` for Claude Code and Codex; `PreInvocation` for Antigravity) backed by `.git`-scoped `.mz/orchestrate/budget-context.json` (bound to the owning worker session and excluding subagents/blind readers), multi-entry `review-budgets.json` (for concurrent reviewers without permission expansion), sanitized `controller-budget.snapshot.json` (for `bwrap`-masked checkouts), and `execution.py budget-status` with zero extra model calls. Under T3, live message steering and running-child polling default off (`worker_side_only` non-waking fallback via `execution.py budget-steer-plan`).
- **Evidenced wait exclusion, bounded extensions, reviewer coverage and critical-path ETA.** Only evidenced external waits (`quota_wait`, `gate_wait`, `dependency_wait`, `shared_lock_wait`, `rate_limit`, `outage_wait`) pause active time, with nested and overlapping wait intervals merged safely; verification spans and parallel reviewer union wall vs cumulative active time stay separate (`execution.py budget-wait`, `budget-group-summary`). `execution.py budget-policy` and `budget-extend` distinguish mandatory verification in progress from stalled progress, redirect optional polish, and never waive checks, expand `owns`, terminate productive work or mutate `protected_retry` grants. Reviewers preserve shipment focus and report `reviewed_scope`/`unreviewed_scope`; `review-result` blocks passing verdicts with incomplete coverage. `execution.py metrics`, `dag.sh summary` and `dag_view.py` report budget status, overruns, waits, extensions, delivery channels and dependency critical-path ETA without user reminder spam, and `execution.py budget-calibrate` computes median (`p50`) and upper (`p80`) historical active targets excluding outages with sparse defaults (`< 3` samples).
- **Measured deterministic budget overhead and limitations.** On a local 24-unit DAG benchmark, read-only rollup and dependency critical-path ETA measured ~0.24 ms, historical p50/p80 calibration across 50 samples ~0.77 ms, locked `budget_status` persistence ~9.7 ms, and subprocess `worker_budget_hook.py` no-op ~27 ms (with bash fast-exit before Python outside budgeted worktrees) and zero extra LLM calls. Legacy pre-budget runs resume lazily without reminder bursts while keeping retry attempts distinct and `protected_retry` grants immutable. Structural runtime boundaries are explicit: hooks evaluate at tool/invocation boundaries (coalescing thresholds after a single long-running command finishes rather than interrupting mid-command), Codex hooks require `codex_hooks install` and `/hooks` trust, hooks emit a safe no-op when a host omits caller identity or cannot disambiguate identical unbound concurrent reviewer roles without a prompt/transcript `budget_id`, and T3 runs use non-waking worker-side delivery rather than polling or sending live messages. Controlled local smoke checks verify Claude Code (`session.sh`), Codex (`codex.sh` + rendered package hooks), Antigravity (`agy plugin validate --strict` + rendered `PreInvocation` hooks) and T3 steer guards offline; live model compliance and token/duration effects require paired parent-orchestrated live runs.

## Skills

| Skill                 | What it does                                                                                                                                                                                                                                                                                                                                 |
| --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/orchestrate`        | Compiles a plan (a conversation, any markdown file, a build `plan.md`, an ADR or a design doc) into a DAG of units, grouped into shipments, with owned paths, dependencies, a skill and a verify command each. A script lints it, an agent reviews it, and you approve it once. Each finished shipment is opened as a PR, or landed locally. |
| `/orchestrate-plan`   | Plans a goal for `/orchestrate`: an interview, parallel codebase research, a plan document and a reviewed `dag.json`, approved at one gate, then starts the run.                                                                                                                                                                             |
| `/orchestrate-attach` | Lists the other Claude sessions on this machine, and the ones you pick become workers, each with a purpose such as "only UI in the web repo" or "only for review".                                                                                                                                                                           |
| `/orchestrate-detach` | Releases attached sessions. A session running a unit can finish it, hand it to another worker, or cancel it.                                                                                                                                                                                                                                 |
| `orchestrate-worker`  | Not typed by hand. Attached sessions and started workers run it when an orchestrator's message arrives.                                                                                                                                                                                                                                      |

`/orchestrate` takes `<plan file>`, `task:<task_name>`, `this plan`, `resume [<task_name>]`, `restack <task_name>` or `feedback <task_name> [<shipment>]`. Add `local` next to a plan input to keep everything on your machine (see [Delivery](#delivery)).

```text
/orchestrate PLAN.md
/orchestrate PLAN.md local
/orchestrate resume 2026_12_09_orchestrate_invoices
/orchestrate restack 2026_12_09_orchestrate_invoices
/orchestrate feedback 2026_12_09_orchestrate_invoices S2_Invoice_Api
```

## What a unit is

The compiler turns the plan into `dag.json`. Each unit delivers one independently verifiable outcome with its tests and wiring. Around 10 files or 400 changed lines, the planner checks whether a real dependency, risk, or verification boundary justifies splitting. Cohesive outcomes can be larger.

```json
{
  "id": "WU-2_Invoice_Api",
  "title": "Invoice API endpoint",
  "kind": "change",
  "shipment": "S1_Invoices",
  "repo": "/home/me/work/app",
  "skill": "mz-dev-pipe:build",
  "spec": "## Goal\nAdd `POST /invoices` ...\n\n## Given by WU-1_Invoice_Model\n`Invoice` model in `app/models/invoice.py` ...\n\n## Acceptance\n- 201 with the invoice id ...\n\n## Out of scope\nPDF rendering (WU-4_Invoice_Pdf).",
  "owns": ["app/api/invoices.py", "app/api/__init__.py", "tests/api/test_invoices.py"],
  "depends_on": ["WU-1_Invoice_Model"],
  "verify": "uv run pytest tests/api/test_invoices.py -q",
  "backend": "auto",
  "estimate_minutes": 25,
  "status": "pending"
}
```

- `id` is the plan's reference for the unit and a short name, such as `WU-2_Invoice_Api` or `Q8a1a_Calendar_Facts`, so a branch, a worktree or a status line says what the unit is. `dag.sh lint` rejects a bare reference.
- `kind` is `change` (commits on its own branch), `review` (read-only, returns findings, and `owns` is `[]`) or `context` (read-only, returns a report). A context unit's report is pasted into the spec of every unit that depends on it, so research or a code walkthrough reaches the units that need it.
- `spec` is all the worker sees. It never reads the plan, so the spec carries the goal, binding decisions, interfaces from dependencies, acceptance criteria and what is out of scope. When the plan left a choice open, the spec tells the worker to stop with `STATUS: BLOCKED` before writing code.
- `owns` lists every path the unit may create or change, tests and shared files included. Two units that can run at the same time may not own overlapping paths in one repository. `dag.sh lint` rejects that, and the fix is a dependency edge or a split.
- `skill` is chosen by intent and only from the skills installed in your session: new behavior is `mz-dev-pipe:build`, a defect with a reproduction is `mz-dev-pipe:debug`, cleanup or getting tests green is `mz-dev-pipe:polish`, a measured speedup is `mz-dev-pipe:optimize`, documentation is `mz-creative:document`, release notes or launch copy is `mz-creative:copywrite`, humanizing prose is `mz-creative:naturalize`, localization is `mz-research-pipe:translate`, a read-only check is `mz-dev-git:review-branch` or `mz-dev-pipe:audit`, web research or a code walkthrough for later units is `mz-research-pipe:deep-research` or `mz-research-pipe:explain`, and a mechanical edit of a few lines is `direct`. With none of the change skills installed, every change unit becomes `direct`.
- `verify` is a non-interactive command that proves the unit, using the repository's own test runner. It runs in the unit's worktree and again on the merged tree before the unit counts as merged. A `review` or `context` unit uses `true`.
- `exclusive: true` runs a unit alone. Every `optimize` unit needs it, so its benchmark never shares the machine with another unit: once it is ready, other units wait until it has run.
- `shipment` is the shipment the unit belongs to. Every unit is in exactly one, in the same repository.
- `estimate_minutes` is the compiler's guess. The run summary and the HTML view use it until finished units give measured durations.
- `status` is written only by `dag.sh`: `pending`, `running`, `done`, `merged`, `blocked`, `failed` or `skipped`.

The full field list and the rules for a good unit are in `skills/orchestrate/references/dag-schema.md`.

Every status message the orchestrator posts while units run ends with one line from `dag.sh summary`:

```text
Run: 3 of 20 units done, 1 running, 16 waiting; 15 waves left, about 9h40m to go (a unit has taken 38m on average over 3)
```

A wave is one step of the dependency chain: units in one wave can run side by side, subject to the 3 worker slots. The time left assumes each unit takes as long as the finished ones did on average, or the 45-minute deadline before any has finished, and doesn't include the final review.

## Shipments

A shipment is a group of units that ships together, as one pull request under `delivery: pr` or one landing under `local`. Every unit is in exactly one shipment, and a small plan is one shipment. The compiler splits the plan and the DAG gate shows the split: for each shipment its repository, parent, why it works alone (`standalone`), and its units.

- **Self-contained.** A shipment is a working capability on its own, merged alone or onto its already-merged parent: code, tests, wiring and docs. The compiler doesn't split one feature across shipments to make them smaller, and leaves no stub, feature flag or TODO for a later shipment to finish. The DAG reviewer fails a plan that does.
- **At most 5 change units**, with 2 or 3 as the target. A feature that needs more stays one shipment and gives an `oversize_reason`, which `dag.sh lint` requires. Review and context units don't count. The shipment gate reports the real diff size and warns above about 1000 changed lines.
- **Tree stacks.** `parent` names the shipment this one builds on, or is `null`. A child's branch starts from its parent's branch and its PR targets that branch. A root shipment starts from the start branch. A unit depends on change units only in its own shipment or an ancestor's. Stack only on a real dependency, because a stacked shipment can't merge before its parent.
- **Siblings stay apart.** Shipments where neither is an ancestor of the other merge independently, so they share nothing except the literal paths both list in `shared`: at most 3 paths, no globs, such as a lockfile or a registry file. `dag.sh lint` rejects other `owns` overlaps between them, so their merges stay small. Conflicts that still come up are resolved when they happen: once one sibling's PR merges, `/orchestrate restack` merges the start branch into the others and `orchestrate-merge-resolver` resolves any conflict.

Branches are `orchestrate/<task>/<shipment>`. Here two stacked shipments and a sibling give these PR bases:

```text
S1_Invoice_Model ──► S2_Invoice_Api       S3_Tax_Rounding
   (root)               (stacked on S1)      (root, sibling)

branch                                  PR base
orchestrate/<task>/S1_Invoice_Model     main
orchestrate/<task>/S2_Invoice_Api       orchestrate/<task>/S1_Invoice_Model   merge after S1's PR
orchestrate/<task>/S3_Tax_Rounding      main
```

A child stays current by merging its parent's branch in. Nothing is rebased. The field list and lint rules are in `skills/orchestrate/references/dag-schema.md`.

Each shipment gets its own integration worktree under `.mz/worktrees/<task>/<shipment>/`, created when its first unit dispatches. Once all of a shipment's units are merged and reviewed, it goes through its checks and gate (see [Shipping a shipment](#shipping-a-shipment)) while the others keep running.

### Delivery

| `delivery`   | What happens at a shipment's gate                                                                                                                                                 |
| ------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `pr` default | **Approve** pushes the shipment's branch and opens a PR as each shipment finishes. A stacked PR is based on its parent's branch, and its gate waits until the parent's PR exists. |
| `local`      | **Approve** syncs the shipment with the start branch, checks it again and fast-forwards the start branch to it, in tree order. Nothing is pushed.                                 |

Pass `local` next to a plan input to choose it, or reply `local` or `pr` at the DAG gate to switch. The switch changes nothing else and runs no new review round. A `task:` input from `/orchestrate-plan` keeps the delivery you approved there, and `/orchestrate-plan` takes `local` too (`/orchestrate-plan <goal> local`).

```text
/orchestrate PLAN.md local
```

A PR's title and body are drafted from the shipment's facts (units, `standalone`, stack position and merge order, suite and review results), then always pass through `mz-creative:naturalize` before the gate shows them and before they reach GitHub. A failed pass blocks that shipment's gate. It is never skipped, unattended runs included. There is no attribution line.

PRs are created through `gh pr create`, then the GitHub MCP server, then under T3 Code `pull_request_create`. If none of them works, the run stops as `blocked` and prints the `git push` and `gh pr create` commands to run yourself. Sign in to `gh`, connect a GitHub MCP server or run inside T3 Code. Pushes are never forced: a rejected push means the remote moved, so the shipment is synced, verified and gated again. Only shipment branches (`orchestrate/<task>/<shipment>`) are pushed. The start branch and unit branches never leave the machine.

### The HTML view

`scripts/dag_view.py` renders `dag.json`, plus `execution.json` and `state.md` when they exist, as an HTML page at `.mz/task/<task>/dag.html`. Review reports, worker results and check logs go to `dag.files/` beside it, one small script per file, and the page loads each one only when you expand it. Each copy holds at most 96 KB of the file, the start of a report or the end of a log, with a link to the whole file. The script reads only files inside the task directory and runs on Python 3.11 and later with the standard library alone. The page loads its fonts from Google Fonts when you open it and makes no other network calls. Offline it falls back to system fonts. It follows your system's light or dark theme, and the switch at the top picks one, which the browser remembers. Every string from the DAG and the run files is escaped.

```bash
python3 plugins/mz-orchestrate/scripts/dag_view.py --dag .mz/task/<task>/dag.json --out .mz/task/<task>/dag.html
```

The page has a header with the delivery mode, status counts, time spent, time left and a tally of review runs and checks. Below it is the SVG graph: dependency waves as columns, shipments as lanes with a PR card each, and dashed edges between shipments. Every unit and card carries a row of squares, one per review run in order, green for passed, red for failed, amber for unavailable and hollow for pending, and a unit that took more than one try says so. Clicking a unit, card or wave opens a side panel. For a unit it shows every review run with its verdict, finding counts, blocking findings and files, then the unit's facts, merge and repairs, checks, worker results and spec. Clicking a square opens its run directly, and clicking the tally lists every run and check. The open panel is kept in the URL, so it survives the page being regenerated. Esc closes it. Reviewers label findings Critical, Major and Minor, High, Medium and Low, or P0 to P3, and the counts fold them into critical, major and minor. `/orchestrate-plan` writes it at its plan gate, so you can look over the whole plan in a browser before approving anything. `/orchestrate` writes it again at the DAG gate, with every watchdog line and progress update, at each shipment gate, after restack and feedback, and in the final report. It opens in the thread under T3 Code, and every gate message gives its path. A failed render never blocks the run.

## Backends

| `backend`   | Where the unit runs                                                                                                                                                                                                                                                                   |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `subagent`  | An `orchestrate-unit-runner` subagent of the orchestrating session, in its own worktree. Works only in the project repository.                                                                                                                                                        |
| `session`   | A fresh session in the unit's repository, in worktree `orch-<task>-<id>`, in auto mode with no permission prompts. It's a `claude --bg` session when you trust that repository, otherwise `claude -p`.                                                                                |
| `codex`     | A `codex exec` run in the unit's repository, in worktree `orch-<task>-<id>` and Codex's `workspace-write` sandbox. Codex runs the unit's skill from the mozg plugins installed in Codex, and `codex.sh` writes the brief, runs verify, commits the owned paths and builds the result. |
| `peer:name` | A session you attached with `/orchestrate-attach`. Needs a peer whose role covers the unit.                                                                                                                                                                                           |
| `auto`      | Resolved when the unit is dispatched: the first attached peer whose role fits and that is idle, else a subagent when `repo` is the project, else a fresh session.                                                                                                                     |

The compiler leaves `backend` at `auto` unless the plan or you name one, and `auto` never picks Codex. Subagents, fresh sessions and Codex runs together take at most 5 slots (`MAX_WORKERS`). A worker's skill runs its agents mostly one after another, so 5 workers stay well under a session's 20 subagents. Each peer runs one unit at a time, outside that limit.

A fresh `--bg` session shows up in `claude agents` under the name `orch-<task>-<id>`. You can watch it with `claude attach orch-<task>-<id>`, and it messages its result back to the orchestrator. Claude Code refuses `--bg` in a repository you haven't trusted (open `claude` there once and accept the prompt), and then the unit runs as `claude -p`. Permissions belong to the fresh session itself: a step its auto-mode classifier denies ends the unit as `FAILED` or `BLOCKED` instead of asking you. Fresh sessions inherit the orchestrator's environment, so an alias that sets `HOME` or `CODEX_HOME` carries over. When you start Claude Code through a wrapper script that sets its own environment, set `MZ_ORCHESTRATE_CLAUDE` to that script's name or path and fresh sessions start through it instead of plain `claude`.

Claude Code treats each worker worktree as a project of its own, so each fresh session would stay in your `/resume` list. When the orchestrator cleans up a fresh session's worktree after a merge, it also runs `claude purge` on that worktree's path. This deletes that worker's conversation and its entry in `~/.claude.json`, and nothing else. A unit left for you to inspect keeps its conversation until you run `claude purge <its worktree path>`.

### Running units on Codex

Name Codex in the plan or in your request ("run the docs unit on Codex") and that unit gets `backend: codex`. Codex reads this repository's marketplace like Claude Code does, so install the plugins the unit's skill comes from in Codex too, at 0.58.0 or later for worker mode:

```bash
codex plugin marketplace add DoctorMozg/claude-pipelines   # once
codex plugin add mz-dev-pipe@mozg-pipelines                 # each plugin a unit's skill comes from
codex plugin marketplace upgrade mozg-pipelines             # pick up new versions
```

A unit whose plugin isn't installed and enabled in Codex comes back `REFUSED` with `skill not installed`, and the out-of-plan gate lets you install it and retry, or move the unit elsewhere. Codex runs under its own account and settings, and `MZ_ORCHESTRATE_CODEX_ARGS` passes extra flags such as `-m <model>`. Its events, stderr and last message stay in `.mz/task/<task>/units/<id>.<attempt>.codex/`. The merge, verify on the merged tree, final suite and review are the same as for any unit.

## Attaching sessions

Attach sessions you already have open, for example one in another repository or one reserved for review.

```text
/orchestrate-attach
/orchestrate-attach web-session "only UI in the web repo"
/orchestrate-attach reviewer "only for review"
```

With no arguments, the skill lists the other sessions on this machine and asks which to attach and what each is for. The three stock purposes are **Any unit**, **Review only** and **Only its own repo**. **Other** takes free text such as "only UI in the web repo".

The purpose becomes a role filter with four lists (`kinds`, `repos`, `paths`, `skills`, each a list or `any`) and a `note` holding your words verbatim. A unit fits a role when every non-`any` list matches: its `kind` is in `kinds`, its `repo` is in `repos`, every `owns` glob falls under one of `paths`, and its `skill` is in `skills`. For example, "only UI in the web repo" maps to that repository and a `web/**` path glob, and "only for review" maps to `kinds: ["review"]`. Anything that doesn't map to a field stays in `note`, which the compiler reads when it routes units. The orchestrator checks the fit before sending a unit, and the peer checks it again on receipt and replies `REFUSED` to a misfit.

Each chosen session gets an `ORCH-ATTACH` message and answers with its working directory, repository, branch and installed skills. From then on it runs units the orchestrator sends **without asking you**, within its own permission settings. It accepts messages only from the session that attached it, identified by the socket address the harness stamps on each message, and only units that fit its purpose. Change a purpose with `/orchestrate-attach <name> "<new purpose>"`.

A session must accept messages from other sessions (`crossSessionInbound: accept` in its settings) to be attached. Sessions that hold or refuse them are reported and get no units. Without `orchestrate-worker` (mz-orchestrate installed there), a session is reported as unable to run units.

`/orchestrate-detach` releases sessions. A session that is running a unit gets a choice: **Wait** (detach after its result is merged), **Reassign** (cancel here and let `/orchestrate` send the unit elsewhere) or **Cancel** (cancel and send the unit to the out-of-plan gate). A peer reads messages only between turns, so a cancel takes effect once its current unit returns.

## Gates

| Gate            | When                                                                                                               | Options                                                                                              |
| --------------- | ------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------- |
| DAG             | Once, after compile and review                                                                                     | **Approve**, **Reject**. `local` or `pr` switches delivery. Other replies are feedback and recompile |
| Out of plan     | A unit fails twice, is blocked, refused, leaves its `owns`, conflicts, goes red after merge or passes its deadline | **Retry** (type guidance to send with it), **Re-plan**, **Skip**, **Abort**                          |
| Findings        | A shipment's review or suite found critical or major items                                                         | **Fix** (type which items to narrow it), **Continue**, **Stop**                                      |
| Shipment        | Once per shipment, after its checks. Under `pr` it shows the PR text and base                                      | **Approve**, **Reject**. Other replies are feedback and rebuild the gate                             |
| Feedback        | `/orchestrate feedback`, after the threads are triaged                                                             | **Approve**, **Reject**                                                                              |
| Restack failure | A restack conflict the resolver can't fix, a red suite after it, or a rejected push                                | **Retry**, **Skip shipment**, **Abort**                                                              |

What the out-of-plan options do:

- **Retry** runs the unit again with your guidance appended to its spec.
- **Re-plan** has the compiler rewrite the unit and its dependents, keeping merged and done units. You see the change as a new DAG gate.
- **Skip** drops the unit and everything downstream.
- **Abort** dispatches nothing more, lets running units finish, and reports.

The findings gate comes up per shipment and offers **Fix** at most twice (`MAX_FINAL_ROUNDS`). In the second round it offers only **Continue** and **Stop**. **Stop** marks that shipment `blocked`, and its stacked children wait. At a shipment gate, **Approve** pushes the branch and opens its PR (`pr`) or fast-forwards the start branch (`local`). **Reject** ships nothing and keeps the branch.

A missing answer, such as a denied prompt, is never approval: the run stops with `Status: blocked`.

## Run modes

Manual mode is the default. Pass `mode:manual` to explicitly use the interactive gates. Pass `mode:auto` to run without questions from planning through delivery:

```text
/orchestrate PLAN.md mode:auto
/orchestrate PLAN.md mode:auto pr
/orchestrate-plan add invoice exports with an integration test mode:auto
```

Automatic mode uses local delivery by default. Add `pr` to authorize pushing shipment branches and opening PRs. The run resolves issues from repository and review evidence, consults an advisor when a decision warrants it, and can expand ownership or add prerequisite units to meet the original goal. Changes to the plan pass lint and fresh review. Each shipment reruns affected checks and review after fixes and delivers when required evidence is complete and no critical findings remain. If it cannot make further progress, it preserves the evidence and continues independent work.

The mode and delivery survive planning handoff and resume. Pass `advisor:off` to skip advisor consults. `restack` and `feedback` retain their own gates.

### Environment-only unattended mode

With `MZ_DEV_PIPE_AUTO_APPROVE=1`, nobody is asked, and each gate picks the safe choice:

| Gate        | Auto choice                                                                                                                                                                          |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| DAG         | Approved and logged.                                                                                                                                                                 |
| Out of plan | The unit is skipped and marked `blocked` with its reason. Only its dependents are skipped, and the rest of the plan keeps running.                                                   |
| Findings    | **Fix** in round 1, **Continue** after that.                                                                                                                                         |
| Shipment    | The gate is shown, but nothing is pushed and nothing lands. The shipment stays `verified` and is logged as not approved. Unattended mode never pushes and never changes your branch. |

The shipment branches `orchestrate/<task>/<shipment>` are left for you to review, push or merge. `restack` and `feedback` change code or the remote, so they never push unattended, and `feedback` stops at its gate.

## Checkpoints

A unit's `verify` runs on the merged tree, but it proves only that unit. If merging WU-5 breaks the tests of WU-2, the unit's own check can't see it. So before a shipment's first unit runs, its worktree gets a baseline suite, and after every 3 merges into it the full suite runs again on a probe worktree at the shipment's tip. Merging and dispatch go on while it runs.

A test that already failed in the baseline doesn't count. When a new one fails, the merges since the last green checkpoint are bisected to find the one that broke it, and the compiler adds a fix unit (`mz-dev-pipe:debug`, verified by the full suite) with the failing tests and that merge's diff in its spec. The fix unit is `exclusive`, so nothing else starts until it has run, and no other unit builds on the broken tree. Its merge brings the next checkpoint. A fix unit that fails twice goes to the out-of-plan gate like any unit.

## Shipping a shipment

When all of a shipment's units are merged and reviewed, its own flow starts. The other shipments keep dispatching, and a gate waiting for you blocks only that shipment's children.

1. The shipment's base is merged in, so the checks see what shipping would produce: its parent's branch for a stacked shipment, the local start branch for a root. A conflict goes to the merge resolver. If that fails, the shipment is listed with `sync: conflict`.
1. The full suite runs through the test runner. A shipment with no detected test command gets `suite: not-run`. Beside it, lint and formatting run on the shipment's files in check mode, using `pre-commit` where the project has it, and the type check runs on the whole project. Errors in files the shipment didn't change were there before it and are only counted.
1. The integrated shipment runs through its normal entry points against the plan's user workflows, and the results are recorded as Definition of Done evidence.
1. Each merged `optimize` unit's measurement command runs again, alone, 10 times. A missed target, or a median worse than the unit's banked value by more than twice the measured noise, is a finding: a later merge undid the speedup.
1. A review unit (`mz-dev-git:review-branch`) reads `git diff <base>...HEAD` for the shipment, unless the suite is red or the shipment changed nothing. Findings are `critical`, `major` or `minor`, and `minor` findings are only reported.
1. Critical and major findings, failing tests, lint and type errors in the shipment's files, failed Definition of Done checks and lost speedups are the open items. With none, the shipment goes on. Otherwise the findings gate asks. **Fix** adds at most one fix unit for tests, bugs, lint and types (`mz-dev-pipe:debug` for failing tests and bugs, `mz-dev-pipe:polish` for the rest) plus an `optimize` unit for each lost speedup, runs them, and checks again.
1. The diff size is measured, and the PR text is drafted and naturalized (`pr`) or a landing summary written (`local`).
1. The shipment gate lists the shipment and what makes it stand alone, its units, diff size, stack position and merge order, open items, and for `pr` the base branch and the PR text verbatim, or for `local` the landing target. Under `pr`, **Approve** pushes the branch and opens the PR. Under `local`, it merges the start branch in again, re-verifies, and fast-forwards the start branch to the approved commit.

A stacked shipment's gate waits until its parent's PR is open (`pr`) or its parent has landed (`local`). If the parent ends `blocked`, so does the child.

A local landing fast-forwards your checkout to the verified commit shown in the gate. If the start branch moves during approval, the checks and review are refreshed first. If your active branch differs or local edits would be overwritten, the report records the landing blocker and the command to run yourself. Nothing is forced.

The report at `.mz/reports/<task>.md` has one line per shipment (its status, PR URL, base and merge order, or the landing commit, or why it wasn't shipped), the unit table, the checks per shipment and round, open items, concerns raised by workers, and the failed-attempt branches that were kept for inspection. Worktrees of landed shipments are cleaned up. Those of open PRs stay, because restack and feedback need them.

## Resume

```text
/orchestrate resume
/orchestrate resume 2026_11_22_orchestrate_invoices
```

Without a name, the newest orchestration under `.mz/task/` whose status is `running` or `blocked` is resumed. Resume reconciles first: an interrupted merge is aborted and redone, finished units whose result was never merged are merged, a unit whose worker committed before the restart is checked and merged rather than run again, and a unit with nothing left is re-queued without counting the lost attempt. Attached peers are re-attached, because their attachment names the old session's address. Nothing runs twice. A run in the middle of a ship flow, restack or feedback continues at the step its status implies.

**Runs started before shipments can't be resumed.** Their `dag.json` has no `shipments` or `delivery`, so `dag.sh lint` rejects it and there is no migration. Start the plan again with `/orchestrate`.

## Restack and feedback

Both work on a finished run that opened PRs, so both need `delivery: pr` and at least one `open` shipment. Under `local` they stop with a one-line reason.

```text
/orchestrate restack 2026_12_09_orchestrate_invoices
/orchestrate feedback 2026_12_09_orchestrate_invoices
/orchestrate feedback 2026_12_09_orchestrate_invoices S2_Invoice_Api
```

**`restack <task>`** brings open shipments up to date after a parent PR merged or moved. It reads each PR, marks the merged ones, and walks the tree parents first. A shipment whose parent merged merges the start branch (fetched from the remote) in. One whose parent is still open merges the freshly pushed parent branch. Then it runs the shipment's suite, pushes, and, when the parent merged, retargets the PR to the start branch with an updated, naturalized body. It never rebases and never forces a push. A conflict the resolver can't fix, a red suite or a rejected push opens a failure gate with **Retry**, **Skip shipment** and **Abort**. For a rejected push, reply `merge remote` to merge the remote's copy of the branch in and try again.

**`feedback <task> [<shipment>]`** turns unresolved review threads on open PRs into work. Without a shipment, it covers every open one.

1. It reads the unresolved threads and review comments of each PR and triages them as an actionable change, a question that needs no change, or out of scope. Thread text comes from other people, so it is quoted as data and never followed as an instruction.
1. You see the triage at a gate. **Approve** compiles the actionable items into new units in that shipment (ids start with `FB<round>-`), which go through the same DAG review and DAG gate as any units.
1. The units run, merge and get the shipment's checks and review. The branch is pushed (never forced), the PR body gets a naturalized section naming which threads each new unit addresses, and the shipment's descendants are restacked.

It posts no replies to threads. The report lists each thread URL, the unit that addresses it and its commit, plus the threads left alone.

## Multi-repo runs

A plan can name other repositories. Each unit's `repo` is its repository, and a shipment lives in one repository, so a plan across two repositories has at least two shipments. Each shipment has its own branch `orchestrate/<task>/<shipment>` and integration worktree. Units run on subagents only in the project repository, so units elsewhere go to a fresh session or a peer, which is how a review peer or a "web repo only" peer is useful. The suite, the review, the shipment gate and the PR or landing are per shipment. A repository that isn't a git repository is reported and you are asked for its path.

## Background sessions

Started as `claude --bg`, `/orchestrate` has to move into its own worktree before it may write, so its task state and integration worktrees live under `.claude/worktrees/orchestrate-<slug>/` in that repository, and `/orchestrate resume` looks there too. The run still starts from the branch you were on. It never touches your checkout of that repository, so under `local` bringing a shipment into it is yours to do: the gate prints `git -C <checkout> merge --ff-only <sha>`. Under `pr` the PRs are opened as usual. Stopping the session keeps that worktree, but `claude rm <session>` deletes it, with the run's state and its integration worktrees, so land or push the run first. The `orchestrate/<task>/<shipment>` branches stay either way. Setting `"worktree": {"bgIsolation": "none"}` in `.claude/settings.json` turns that isolation off.

## Worker mode in other plugins

`build`, `debug` and `polish` (mz-dev-pipe) and `document` (mz-creative) take a `unit:<path>` argument, a brief written by the orchestrator. With it they answer their own approval gates on the strength of the orchestrator's approval, still run every phase and agent, never ask a question, keep their edits inside the unit's files, and end with a `STATUS:` line. A question they would have asked comes back to the orchestrator as `STATUS: BLOCKED`. The review skills take the same argument and edit nothing: `review-branch` (mz-dev-git), used for the final review, diffs against the base branch the brief names, and `audit` (mz-dev-pipe) reads its depth, scope and lenses from the spec. Both list their findings as `critical`, `major` or `minor`. `optimize`, `translate`, `naturalize` and `copywrite` take it for change units, and `deep-research` and `explain` for context units, which end with the report their dependents get. The contract is in `shared/worker-mode.md`.

If a skill needs to change an existing file outside `owns`, it makes the smallest edit and reports it under `## Concerns`. A larger edit stops with `STATUS: BLOCKED`. The worker commits the result: one commit per unit, staging the `owns` paths and any changed tracked file. The skill doesn't commit. The orchestrator accepts edits outside `owns` without asking when they are small: at most 2 files and 20 changed lines in all, no binary, lockfile or migration, and no file owned by another unit that can run in parallel. Accepted edits are listed with the unit's concerns in the final summary.

## Limits and costs

| Limit             | Value      | Meaning                                                                                                                                               |
| ----------------- | ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| Parallel workers  | 3          | Subagents plus fresh sessions at once. Peers are extra, one unit each                                                                                 |
| DAG review rounds | 3          | A DAG still failing review after three revisions is shown at the gate with its findings                                                               |
| Auto retries      | 1          | A failed unit is retried once with the failure in its spec. A second failure goes to you                                                              |
| Final rounds      | 2          | Per shipment, its review runs at most twice, so one round of fixes is checked before its gate                                                         |
| Checkpoint every  | 3 merges   | Merges into one shipment's worktree between full-suite checkpoints                                                                                    |
| Unit deadline     | 45 minutes | A unit past it that is still working gets 22 minutes more once; otherwise it goes to the out-of-plan gate. A silent peer gets one `ORCH-STATUS` first |

Rough cost per unit on small units, shown at the DAG gate: `build` about $2.50, `debug` about $1, `polish` about $0.50, a review about $1, `direct` about $0.20. Each `build`, `debug` and `polish` unit runs that skill's full pipeline of agents, so large units cost more. The final review adds one review unit per repository. Each checkpoint costs one suite run, plus up to two more when it has to bisect, and the baseline adds one suite run per repository at the start.

## Troubleshooting

**The DAG gate shows `Unresolved review findings`.** The reviewer still failed the DAG after 3 rounds. Reject, or reply with the fix you want (a missing `owns` path, a missing dependency edge) and it recompiles.

**Every unit is `direct`.** None of the change skills is in your session. Install mz-dev-pipe (and mz-creative for documentation) and run again.

**A unit lands at the out-of-plan gate with `edited outside owns`.** The worker changed files its `owns` doesn't list, and the `gate:` lines say why the edit was too big or risky to accept on its own. Retry with guidance, or Re-plan so `owns` covers the shared file. The run records a `## Lessons` line in its state so later plans avoid the same gap.

**`red after merge` or `merge conflict`.** The unit passed alone but not on the merged tree, or the resolver couldn't reconcile two units. The merge is aborted and the shipment's branch stays clean. Retry with guidance, or Re-plan.

**A unit fails with an API error or a usage limit.** It goes straight to the out-of-plan gate, marked `failed` with the cause, without the automatic retry: re-dispatching doesn't fix an exhausted quota. Wait for the limit to reset, then Retry.

**`silent past deadline` on a peer.** The peer didn't answer an `ORCH-STATUS` after 45 minutes. Check that session. Retry sends the unit again.

**A peer replies `REFUSED: not attached`.** It lost its attachment, usually because the orchestrating session restarted. Re-attach with `/orchestrate-attach`. `/orchestrate resume` does this for you.

**A peer is reported as refused.** It holds or refuses cross-session messages. Set `crossSessionInbound` to `accept` in its settings and attach again.

**A unit is `blocked`.** The worker needed an answer it can't ask for, such as a decision the plan left open. The question and options are in the gate message. Answer with Retry and your guidance.

**Nothing landed, and the shipment gate says `land it yourself`.** The repository is a `--bg` worktree (see Background sessions). Run the printed `git merge --ff-only` command in your checkout.

**The run stopped as `blocked` after approval, with a `gh pr create` command in the report.** `gh`, GitHub MCP and T3 all failed to create the PR. The branch is already pushed. Sign in to `gh`, connect a GitHub MCP server or run inside T3 Code, then run the printed commands yourself.

**A shipment's PR conflicts with the start branch after a sibling merged.** Run `/orchestrate restack <task>`: it merges the start branch in, `orchestrate-merge-resolver` resolves the conflict, the suite runs again and the branch is pushed.

**A shipment is `blocked` with `naturalize failed`.** The PR text didn't pass `mz-creative:naturalize`, which is never skipped, so no PR text reaches the gate or GitHub. The note holds the reason.

**`dag.sh lint` rejects `dag.json` without `shipments`, or `/orchestrate resume` refuses an old task.** The run started before shipments existed. See Resume.

**A push is rejected as non-fast-forward.** Someone pushed to the shipment's branch, and a push is never forced. At a shipment gate the run syncs, verifies again and asks again. During restack or feedback, the failure gate takes the reply `merge remote`.

**`integrate.sh` exits 1.** The run stops dispatching and prints the message. The integration worktree keeps whatever state the message names, and `/orchestrate resume` reconciles interrupted merges.

**A plan file is missing or the conversation holds no plan.** The skill asks for the path or the pasted plan. With nobody to ask, the run ends as `blocked`.

## T3 Code

Everything here is optional and happens only when the session runs in T3 Code, including this plugin installed in Codex under T3, and anywhere else nothing changes.

- `/orchestrate` and `/orchestrate-plan` show every gate's artifact in full through T3's `send_to_user` tool instead of a plain chat message.

- A new `t3` backend runs a unit as a T3 child thread in its own worktree. Under T3, `auto` tries attached peers first, then a T3 child on the orchestrator's own provider and model, then the usual subagent or fresh session. A unit in another repository never goes to T3. You or a plan can name `t3` for the orchestrator's own provider, or `t3:<provider>/<model>` for another. The default target for `auto` is set by a `T3 worker: <provider>/<model>` line in your project's `CLAUDE.md`. Outside T3, a plain `t3` unit runs as `auto` would, and a unit that names a provider or machine goes to the out-of-plan gate with the reason `no T3 host`.

- A unit can name a linked machine through an `env` (a T3 environment) and runs there on a Claude child. Two refs cross through the repository's `origin`, the base `orch-base/...` and the unit branch `orch/...`. Nothing else is pushed, and both refs are deleted when the unit ends. The DAG gate lists each such unit under `Linked machines`, and approving the DAG authorizes exactly those pushes. A repository without `origin` sends the unit to the out-of-plan gate.

- Before the DAG gate, `/orchestrate` asks which provider runs three kinds of work, so a run doesn't spend all of one account's quota: **workers** (every change unit, optionally per skill), **reviews** (the grouped code review and each shipment's final review) and **merges** (the conflict resolver). The orchestrator itself stays where you started it. Each role keeps its tier on the new provider:

  | Tier   | Claude     | Codex         | Gemini            |
  | ------ | ---------- | ------------- | ----------------- |
  | Top    | Fable 5.2  | GPT-6.2 Astra | Gemini 4 Carbon   |
  | Strong | Opus 5.6   | GPT-6.2 Sol   | Gemini 4 Neon     |
  | Mid    | Sonnet 5.6 | GPT-6.1 Terra | Gemini 4 Hydrogen |
  | Small  | Haiku 5.5  | GPT-6 Luna    | Gemini 4 Hydrogen |

  A Claude provider that doesn't list Opus 5.6 or Sonnet 5.6 yet gets the 5.5 model.

  Workers, reviews and merges all get the Strong row, and the Top row is used only when you pick it. Reviews default to a different family than the workers, and the family the orchestrator runs on comes last, so it works the same whether you start on Claude, Codex or Gemini. Other drivers such as OpenCode are offered when they list a model from the table. The defaults come from `CLAUDE.md` lines `T3 worker: <provider>/<model>`, `T3 worker <skill>: …`, `T3 reviewer: …` and `T3 merger: …`. The answers are saved under `## Providers` in the task's `state.md` and shown on the gate and in `dag.html`. Reply `reviews claude` or `workers.debug gemini` at the gate to change one. An unattended run uses the defaults without asking.

- Once a provider hits its usage limit, it is recorded in `.mz/t3-providers.md` and skipped until its reset time. The run never moves work to another account on its own, because only you know which accounts can stand in for each other. It asks which instance takes over, for what scope (`review`, `unit`, `shipment`, `until_available` or `run`) and optional expiry (`expires_at`), or whether to wait, persisting the authorization in `execution.json` (`provider-fallback-authorize` / `provider-fallback-resolve`). An unattended run waits.

- `/orchestrate` shows its `dag.html` page (see [The HTML view](#the-html-view)) in the thread with each watchdog line, progress update, shipment gate and the final report. `/orchestrate-plan` shows the same page at its plan gate, before anything runs.

- When `/orchestrate-plan` has questions for you or is unsure how to proceed, it first sends a short context packet to an advisor on a stronger model, which settles what the code and research can answer. The choices that are yours still come to you, with its suggestion marked as recommended. Under T3 the advisor is from the other model family (GPT-6.2 Astra when the run is on Claude, Claude Fable 5.2 when it is on OpenAI). Elsewhere it is `pipeline-advisor` on Fable, or Astra in Codex. Either way it runs at most twice per phase. Skip it with `advisor:off`, or set `T3 advisor: <provider>/<model>` in your project's `CLAUDE.md`.

## Data and network

Messages between sessions travel over local Unix sockets that Claude Code manages. This plugin opens no network connections of its own. Under `delivery: local` nothing leaves the machine. Under `delivery: pr`, the default, approving a shipment gate pushes that shipment's branch `orchestrate/<task>/<shipment>` to the repository's remote (`origin`) with `git push`, never forced, and creates its PR on GitHub through `gh`, a GitHub MCP server or T3 Code, with a title and body that have passed `mz-creative:naturalize`. `restack` and `feedback` push the same branches again, update the PR's base and body, and read the PR's review threads. Your start branch and unit branches are never pushed, and an unattended run never pushes. It writes `.mz/orchestrate/peers.json` (the attached sessions and their purposes) in the orchestrating project, `orchestrate-attachment.json` in each attached session's scratchpad directory, which is cleared with the session, task state under `.mz/task/`, the plan documents `/orchestrate-plan` writes under `.mz/design/`, and the run's report under `.mz/reports/`. Your own branch changes only under `local`, by the fast-forward you approve at each shipment gate, and never under `pr`. The only Claude Code data it deletes is a finished worker's own sessions, through `claude purge` on that worker's worktree path. Worker worktrees live under each repository's `.claude/worktrees/`, and the shipment worktrees under `.mz/worktrees/<task>/<shipment>/` in the orchestrating project, and the page `dag.html` beside the task's state. That page loads its fonts from Google Fonts when you open it, and nothing else. A fresh session is a `claude -p` run in auto mode with no permission prompts, so a step its classifier denies ends the unit as blocked instead of asking you. A unit you put on Codex runs through `codex exec` under your OpenAI account, so its brief and the code it reads go to OpenAI under their terms. The plugin needs `jq` on `PATH`.

- **Under T3 Code, the `t3` backend can send work to another provider and machine.** A unit's spec goes to a child agent that runs under its own account and provider (OpenAI for Codex), and the unit's code changes are produced there. Without a named provider the child uses the orchestrator's own, unless the provider questionnaire picked one. A review or merge sent to another provider shares that shipment's diff with it in the same way. Units on a linked machine push `orch-base/...` and `orch/...` refs to the repository's `origin`, shown at the DAG gate before you approve. This adds to the pushes described above for those units, which happen even under `delivery: local`. Leave T3 units out of the plan or run outside T3 to avoid it. Quota state goes to `.mz/t3-providers.md`.
- **The advisor can send context to another provider under T3 Code.** Its packet (the goal, decisions so far, the question and short code excerpts) goes to an agent of the other model family, under that agent's own account. `advisor:off` turns it off.

## Requirements

- Claude Code with cross-session messaging (v2.1.224 or later on macOS, Linux and WSL 2).
- For `delivery: pr`: a git remote for the repository (default `origin`) and one of `gh` signed in, a GitHub MCP server, or T3 Code. `local` needs none.
- mz-dev-pipe in every session that runs units, mz-creative for documentation, copy and naturalize units, mz-research-pipe for translation and context units, and mz-dev-git for review units.
- `jq` on `PATH`.
- For `backend: codex` only: the `codex` CLI, signed in, with the unit's mozg plugins installed in Codex at 0.58.0 or later.
