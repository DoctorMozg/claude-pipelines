# DAG Schema

`dag.json` is the one source of truth for an orchestration run. The compiler, or `orchestrate-planner` for `/orchestrate-plan`, writes it, `scripts/dag.sh` is the only thing that changes it afterwards, and every gate shows `dag.sh render` of it.

## Contents

- Top level
- Shipments
- Unit fields
- Writing a good unit
- Example

## Top level

```json
{
  "task": "2026_11_22_orchestrate_billing_v2",
  "project": "/home/me/work/app",
  "source": {"path": ".mz/task/2026_11_22_orchestrate_billing_v2/source_plan.md", "kind": "build-plan"},
  "delivery": "pr",
  "shipments": [],
  "units": []
}
```

- `project`: the orchestrating repository, absolute.
- `task`: the task that wrote the DAG, the orchestration itself or the `/orchestrate-plan` task it came from.
- `source.kind`: `markdown`, `build-plan`, `adr`, `design`, `conversation` or `orchestrate-plan`.
- `delivery`: required. `pr` pushes each shipment's branch and opens a pull request for it; `local` keeps everything on the machine and lands each shipment into the start branch.
- `shipments`: required, at least one. The pieces of work that each ship as one pull request; see "Shipments".

## Shipments

A shipment is a group of units that ships together, as one pull request under `delivery: pr` or one landing under `local`. Every unit belongs to exactly one shipment. A small plan is one shipment.

**A shipment is self-contained.** Merged alone, or onto its already-merged parent, it is a complete working capability: its code, tests, wiring and docs are all in it. Never split one feature across shipments to make them smaller, and never leave a half-built feature, a stub, a feature flag or a TODO for a later shipment to finish. Split only between capabilities that each work on their own.

**Size.** A shipment holds at most 5 `change` units, and 2 or 3 is the target. A feature that needs more stays one shipment and says why in `oversize_reason`; `dag.sh lint` rejects more than 5 change units without it. Review and context units don't count toward the cap.

**Stacking.** `parent` names the shipment this one builds on, or is `null`. A shipment has at most one parent, the parent is in the same repo, and the parents form a forest with no cycle. A child's branch starts from its parent's branch and its pull request targets that branch; a root shipment starts from the start branch. Stack only on a real dependency, since a stacked shipment can't merge before its parent.

**Siblings stay apart.** Two shipments where neither is an ancestor of the other are siblings, including two separate trees in one repo. They merge independently, so they share nothing except the literal paths both list in `shared`: at most 3 relative paths, with no `*`, `?` or `[`, such as a lockfile or a registry file that both have to touch. `dag.sh lint` rejects an `owns` overlap between change units of sibling shipments unless the overlapping path is such a literal in both lists. Units in the same shipment or in stacked shipments keep the ordinary rule: units that can run in parallel may not own overlapping paths.

**Dependencies stay inside the stack.** A unit depends on a `change` unit only in its own shipment or in an ancestor shipment. `context` and `review` dependencies may cross shipments, since only their report crosses.

| Field                                                                          | Set by             | Value                                                                                                                                            |
| ------------------------------------------------------------------------------ | ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `id`                                                                           | compiler           | same shape as a unit id, such as `S1_Auth_Model`; unique, and never equal to a unit id                                                           |
| `title`                                                                        | compiler           | a few words                                                                                                                                      |
| `repo`                                                                         | compiler           | absolute path of the repository; every unit of the shipment works in it                                                                          |
| `parent`                                                                       | compiler           | the id of the shipment this one is stacked on, or `null`                                                                                         |
| `shared`                                                                       | compiler           | literal relative paths that sibling shipments may both own; at most 3, default `[]`                                                              |
| `standalone`                                                                   | compiler           | required, non-empty: one or two sentences on why the shipment works merged alone                                                                 |
| `oversize_reason`                                                              | compiler           | optional: why the shipment needs more than 5 change units                                                                                        |
| `status`                                                                       | `dag.sh`           | `pending` (the default), `running`, `done`, `verified`, `open`, `landed`, `merged`, `skipped` or `blocked`                                       |
| `branch`, `base_branch`, `pr_number`, `pr_url`, `landed`, `diff_lines`, `note` | `dag.sh ship-mark` | set as the shipment moves through its flow: its branch and the branch it is based on, the pull request, the landing commit, the size of its diff |

`dag.sh DAG ship-mark <shipment> <status> [key=value ...]` writes the status and any of those keys; `pr_number` and `diff_lines` must be whole numbers. `dag.sh DAG ship-list [status]` prints the shipment ids in tree order, each parent before its children and siblings in array order. `dag.sh DAG render` groups the units under their shipments, and `dag.sh DAG summary` counts shipments by status.

## Unit fields

| Field                                                                                                        | Set by            | Value                                                                                                                                                                                                                      |
| ------------------------------------------------------------------------------------------------------------ | ----------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `id`                                                                                                         | compiler          | the plan's reference for the unit and a short name, such as `WU-2_Invoice_Api` or `Q8a1a_Calendar_Facts`; see "Naming a unit"                                                                                              |
| `title`                                                                                                      | compiler          | a few words                                                                                                                                                                                                                |
| `kind`                                                                                                       | compiler          | `change` (commits on its own branch), `review` (read-only, returns findings) or `context` (read-only, returns a report its dependents get)                                                                                 |
| `repo`                                                                                                       | compiler          | absolute path of the repository the unit works in                                                                                                                                                                          |
| `skill`                                                                                                      | compiler          | a skill from the run's `skills.md` catalog, or `direct`                                                                                                                                                                    |
| `spec`                                                                                                       | compiler          | the self-contained brief the worker gets, in markdown                                                                                                                                                                      |
| `owns`                                                                                                       | compiler          | path globs, relative to `repo`, that the unit may create or change, its tests included; `[]` for a review unit                                                                                                             |
| `depends_on`                                                                                                 | compiler          | ids of units whose merged work this one needs                                                                                                                                                                              |
| `verify`                                                                                                     | compiler          | a shell command run in the unit's worktree that proves the unit; required for `change`                                                                                                                                     |
| `backend`                                                                                                    | compiler          | `auto`, `subagent`, `session`, `codex`, `t3`, `t3:<providerInstanceId>/<model>` or `peer:<name>`                                                                                                                           |
| `env`                                                                                                        | compiler          | optional: the T3 `environmentId` of a linked machine the unit runs on; `change` units only, backend `auto` or `t3`, `repo` the project                                                                                     |
| `exclusive`                                                                                                  | compiler          | `true` runs the unit alone, with no other unit beside it; required for `mz-dev-pipe:optimize`, and set on a checkpoint fix unit                                                                                            |
| `risk`                                                                                                       | compiler          | optional: `"low"`, `"moderate"`, `"high"` or boolean; `"high"` / `true` forces individual cohort review                                                                                                                    |
| `invariants`                                                                                                 | compiler          | optional (`change` units only): proportional invariant matrix `[{id, category, invariant, adjacent_case, control, test_target?}]` where useful                                                                             |
| `assumptions`                                                                                                | compiler          | optional: typed upstream assumptions `[{id, dependency, subject, expected, evidence_paths, kind?}]`; `dependency` must be in `depends_on`                                                                                  |
| `planning_tier`                                                                                              | compiler/`dag.sh` | optional: `"finalized"` (default), `"partial"` (next wave) or `"preliminary"` (future waves); only `"finalized"` units may dispatch                                                                                        |
| `shipment`                                                                                                   | compiler          | required: the id of the shipment the unit belongs to; the shipment's `repo` must equal the unit's `repo`                                                                                                                   |
| `estimate_minutes`                                                                                           | compiler          | required, a positive number: authoritative active-time budget target for the unit (defaults: small `10`, standard `20`, complex `30`; research/repair `10`, planning `15`; individual code/design/re-review `5`, size `3`) |
| `budget_breakdown`                                                                                           | compiler          | optional: `{"implementation_minutes": <positive>, "verification_minutes": <non-negative>}` summing to `estimate_minutes`; parallel cohort reviews use their own separate review budgets                                    |
| `estimate_justification`                                                                                     | compiler          | optional (required above `40` minutes): concrete justification when a unit exceeds 40 minutes, or why a unit above 60 minutes is atomic or dominated by expensive mandatory verification                                   |
| `status`                                                                                                     | `dag.sh`          | `pending`, `running`, `done`, `merged`, `blocked`, `failed` or `skipped`                                                                                                                                                   |
| `attempts`                                                                                                   | `dag.sh`          | how many times the unit was dispatched                                                                                                                                                                                     |
| `base_commit`, `branch`, `head_commit`, `worktree`, `backend_used`, `task_id`, `thread_id`, `result`, `note` | `dag.sh mark`     | set while the unit runs                                                                                                                                                                                                    |
| `started_at`, `ended_at`                                                                                     | `dag.sh mark`     | epoch seconds when the last attempt started and stopped running; `dag.sh summary` estimates the time left from them                                                                                                        |

`protected_retry` is the optional SHA-256 of the retained merge receipt for an exclusive local Codex change. Set it only in the reviewed transition in run.md, Step 5.

A `review` or `context` unit counts as satisfied for its dependents once it is `done`; a `change` unit once it is `merged`. When a unit is dispatched, the report of each `context` unit it depends on is pasted into its spec under `## Context from <id>`, so a context unit is useful only with a dependent, and `dag.sh lint` rejects one without.

## Writing a good unit

- **Naming a unit.** The id names the unit's branch, its worktree and every status line, so it says what the unit is: the plan's own reference for it, then `_` and two or three words in title case, such as `WU-2_Invoice_Api`, `Q3a_Vector_Lookup` or `Q8a1a_Calendar_Facts`. A plan without references numbers its units `U1`, `U2`, …. The reference holds letters, digits and `-`; the words hold letters and digits; the whole id is at most 32 characters. `dag.sh lint` rejects any other shape.
- **One outcome per unit.** Keep one independently verifiable outcome in a unit, including its implementation, tests and required wiring. Prefer `10`–`25` active minutes per unit (defaulting change units to `10` small, `20` standard, `30` complex; context/research and repair `10`; planning `15`; parallel cohort reviews run under separate review budgets of `5` minutes for individual code/design/re-review and `3` minutes for size review). About 10 files and 400 changed lines are review prompts for worker context and reviewability. Assess clean splits above `25` minutes, require a concrete `estimate_justification` above `40` minutes, and recommend splitting above `60` minutes unless the change is genuinely atomic or dominated by expensive mandatory verification (use `budget_breakdown` with `implementation_minutes` and `verification_minutes` summing to `estimate_minutes` when verification runtime is substantial). Split only when you can name a concrete boundary, such as independently usable work, a dependency that needs an intermediate result, or a risky interface that needs its own verification. Record the reason for each split in the planning notes.
- **The spec stands alone.** The worker sees only `spec`, never the plan. Include the goal, the decisions from the plan that bind this unit, the files and interfaces it touches, what its dependencies provide (names, signatures, paths), acceptance criteria, and what is out of scope. A unit that depends on a reference image names its absolute path under the task's `images/` folder and says what it settles; the worker's worktree doesn't hold an untracked image.
- **`owns` is exact.** List every path the unit changes, including tests, fixtures and shared files such as a router, a registry, a manifest or a lockfile. Two units of one shipment, or of stacked shipments, that could run at the same time may not own overlapping paths: `dag.sh lint` rejects that, and the fix is a `depends_on` edge or a split. Units of sibling shipments follow the stricter rule in "Shipments". Globs overlap when one's literal prefix starts with the other's, so `src/api/*` and `src/api/v2.py` clash but `src/api/*` and `src/apiv2/*` don't.
- **Open decisions block.** When the plan leaves a choice open that this unit can't make, the spec names the question and the options and tells the worker to stop with `STATUS: BLOCKED` before writing code. Workers have no other way to ask; `NEEDS_CONTEXT` is not a worker status.
- **`depends_on` follows real needs.** Add an edge when a unit imports, calls, migrates or tests what another unit creates, or when both must touch one shared file. Don't chain units that are independent; parallelism is the point.
- **`verify` proves this unit.** Default to a targeted command that covers the acceptance criteria and affected integration behavior, such as `uv run pytest tests/test_invoice.py -q` or `npm test -- invoice`. Use the repository's documented test runner and record which checks cover the outcome in the spec. Require the full suite when targeted coverage is uncertain, a shared or high-risk change has broad effects, or the source plan or repository requires it. The command runs non-interactively on the unit branch and again on its staged integration merge. Checkpoints and final verification use the full suite. `true` is only for a `review` unit.
- **Proportional risk and invariant matrices.** Classify `risk` (`"low"`, `"moderate"`, `"high"`). Attach an `invariants` array (`id`, `category` in `state | recovery | resource | concurrency | contract | security | data_integrity | workflow`, `invariant`, `adjacent_case` for the neighboring failure mode, and `control` for the valid preservation control) **only where useful**—when the unit crosses persisted state, crash/restart recovery, lock/descriptor/process resources, concurrency, public contract compatibility or security/privacy boundaries. Omit `invariants` on routine low-risk CRUD, wiring, docs or mechanical polish units so plans and workers carry zero matrix bloat.
- **Typed upstream assumptions and rolling-wave tiers.** When a unit consumes an interface, symbol, schema, error contract, storage decision or registry produced by a unit in `depends_on`, attach optional typed `assumptions` (`id` unique per unit, `dependency` in `depends_on`, `subject`, `expected`, non-empty relative `evidence_paths`, and optional `kind` in `contract | api | interface | symbol | schema | error_semantics | storage | registry | file | config | behavior`). For multi-wave plans, rolling-wave planning keeps the complete architecture, `depends_on` graph, shipments, acceptance criteria, `owns`, `verify` and `estimate_minutes` on every unit while marking current frontier units `"finalized"`, next-wave units `"partial"` and deeper future waves `"preliminary"`. Preliminary and partial units never dispatch until a wave checkpoint verifies contracts, ownership, verification and ordering against the actual merged tree and promotes them through `dag.sh refresh-unit`.
- **Surface repeated checks at approval.** `dag.sh DAG verification [execution.json]` groups pending change units with exactly the same command in the same repository. The optional sidecar supplies the most recent successful measurement with matching repository and command. Shell text alone does not tell you the scope. Explain targeted, full, or unknown coverage at either approval gate. The report leaves the DAG unchanged. Change an approved command only through the existing out-of-plan gate.
- **`skill` by intent.** New behavior → `mz-dev-pipe:build`. A defect with a reproduction → `mz-dev-pipe:debug`. Cleanup, dead code, or getting tests and CI green → `mz-dev-pipe:polish`. Documentation → `mz-creative:document`. A read-only check → `mz-dev-git:review-branch` or `mz-dev-pipe:audit` with `kind: review`. A mechanical edit of a few lines that needs no tests → `direct`. Only skills present in `skills.md` may be used.
- **The newer skills need more in the spec.** `mz-dev-pipe:optimize` (a measured speedup or size cut): the target, the measurement command, the metric and its direction, and `exclusive: true`. `mz-research-pipe:translate`: the target language, the source files and `mode:`, one unit per language, each owning its own locale directory. `mz-creative:naturalize` (humanizing prose, usually after a `document` unit): the files, each inside `owns`. `mz-creative:copywrite` (release notes, landing or launch copy): `format:`, the product facts and one literal target path in `owns`. `mz-research-pipe:deep-research` (web research later units need) and `mz-research-pipe:explain` (a walkthrough of existing code later units change): `kind: context`, `owns: []`, `verify: "true"`, the question the dependents need answered, and for deep-research the depth, such as 2 subtopics of about 5 pages, since its default is several times that.
- **`t3` and `env` are named by the plan or the user only.** `t3` means a T3 Code child on the orchestrator's own provider and model, `t3:<providerInstanceId>/<model>` one on another provider the user named, and `env` a linked machine they named. Both need the unit's `repo` to be `project`, because a T3 child starts in the project checkout. A unit with `env` pushes its unit branch to the repository's `origin` and the orchestrator fetches it, so the DAG gate shows it. Under T3 `auto` already runs on `t3`; outside T3 a plain `t3` runs as `auto` and a named provider or an `env` goes to the out-of-plan gate.
- **`backend` stays `auto`** unless the plan or the user names where a unit runs. `codex` is set only when they name Codex for that unit; its skill must be a mozg plugin skill or `direct`, since Codex runs it from its own install. The scheduler routes `auto` units to an attached peer whose role fits, then to a subagent for the project repository, then to a fresh session. `subagent` works only in `project`. `peer:<name>` needs a peer in `peers.json` whose role covers the unit.

## Example

A unit:

```json
{
  "id": "WU-2_Invoice_Api",
  "title": "Invoice API endpoint",
  "kind": "change",
  "repo": "/home/me/work/app",
  "skill": "mz-dev-pipe:build",
  "spec": "## Goal\nAdd `POST /invoices` ...\n\n## Given by WU-1_Invoice_Model\n`Invoice` model in `app/models/invoice.py` ...\n\n## Acceptance\n- 201 with the invoice id ...\n\n## Out of scope\nPDF rendering (WU-4_Invoice_Pdf).",
  "owns": ["app/api/invoices.py", "app/api/__init__.py", "tests/api/test_invoices.py"],
  "depends_on": ["WU-1_Invoice_Model"],
  "verify": "uv run pytest tests/api/test_invoices.py -q",
  "backend": "auto",
  "shipment": "S2_Invoice_Api",
  "estimate_minutes": 25,
  "status": "pending"
}
```

Its shipment, stacked on the one that holds `WU-1_Invoice_Model`:

```json
{
  "id": "S2_Invoice_Api",
  "title": "Invoice API",
  "repo": "/home/me/work/app",
  "parent": "S1_Invoice_Model",
  "shared": [],
  "standalone": "POST /invoices works end to end on the merged Invoice model, with tests and API docs.",
  "status": "pending"
}
```
