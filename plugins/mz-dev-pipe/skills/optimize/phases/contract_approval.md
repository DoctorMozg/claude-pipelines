# Phase 0.5: Contract Approval

**Approval gate.** No measurement runs before the contract is approved. See `<PLUGIN_ROOT>/shared/approval-gate.md` for the two-surface pattern, the `MZ_DEV_PIPE_AUTO_APPROVE` unattended-mode bypass, and the cost-preview format.

**Draft the contract.** Determine `target_type` (from `type:` or inferred from the target), then assemble `<PROJECT_ROOT>/.mz/task/<task_name>/contract.md`:

- For targets in a code repository, dispatch `pipeline-tooling-detector` with `project_root: <PROJECT_ROOT>` and `output_path: <PROJECT_ROOT>/.mz/task/<task_name>/tooling.md`. Use its project commands to draft the applicable correctness, lint, format and type checks. For a code target, also use it to inform `measure_command` and `change_space`.
- `target_type: container | llm_hyperparams | build_pipeline | system | generic` → propose defaults from domain knowledge. For any domain outside confident coverage, dispatch `pipeline-researcher` (with `WebFetch` / `WebSearch`) for current best practice before drafting. Mark any field you genuinely cannot propose `<NEEDS USER INPUT: ...>`.
- Before asking the user to fill a `<NEEDS USER INPUT: ...>` field or confirm a default, consult the advisor per `<PLUGIN_ROOT>/shared/advisor.md` with a `questions` request: the target, the drafted fields and the key lines of `tooling.md`. Fill what it ANSWERS, and put its recommendation first as "(Recommended)" for the rest. Skip it under `advisor:off`, which is not part of the target.
- `target_type: system` → keep one end-to-end metric and make `change_space` a list of objects, each tagging `{class, domain, paths}`, so the run can attribute the metric across components and follow the bottleneck as it moves between domains.

Contract template:

```yaml
target_system:       "<what is optimized — file::function, image name, service, …>"
target_type:         code        # code | container | llm_hyperparams | build_pipeline | system | generic
metric_name:         <e.g. p95_latency>
metric_unit:         <e.g. ms>
metric_direction:    minimize    # minimize | maximize
target_value:        <number, or null for best-effort within the iteration cap>
baseline_value:      null        # filled by Phase 1
measure_command:     "<command emitting one parseable scalar — a JSON field or a trailing numeric line>"
measure_reps:        10
measure_warmup:      3
noise_ceiling_cv:    0.10        # hard-block if the measured CV exceeds this
correctness_command: "<behavioral test command>"   # or the literal: manual
change_space:        [<allowed transformation classes>]   # objects {class, domain, paths} for target_type: system
scope:               working     # working | branch | global
iteration_cap:       6
```

Specify the representative workload in `contract.md`: normal input sizes and mix, relevant stress cases, environment, and fixture or dataset version. Reuse a benchmark that represents the target. If one is missing and feasible to write, propose a small repeatable harness within the approved scope or task directory. Prepare it after contract approval and before the baseline, and make it available to every candidate. Use the same harness, workload, and environment for the baseline, candidate, and validation measurements.

Identify the benchmark and correctness inputs that must stay fixed, including the harness, fixtures, thresholds and check configuration that select or grade results. Treat these as evaluation inputs. When a legitimate task change also affects a check, explain it at the existing approval gate, verify the affected behavior with an independent check, and establish a new comparable baseline before using its measurements. If the target is itself a check or build pipeline, record an independent acceptance command that confirms which outcomes and coverage it must preserve.

Add a `## Definition of Done` section to `contract.md`. Record the behavior to preserve, with the applicable business logic, edge cases, and distinct user scenarios the correctness command must cover. Derive expected outputs and effects from the behavior contract. Name the normal entry point, setup, workflow steps, and expected outcomes for a real-system check in a safe environment. Mark required checks and record any known blockers and what partial evidence is possible. Refer to the metric and target fields for the performance goal.

For a public contract, persisted-data path or shared workflow, include one adjacent case derived from a documented caller, invariant or trusted fixture. For changes crossing a module or public boundary, identify the normal entry point, affected callers, preserved compatibility and relevant project guidance before approving a candidate. Identify any independent review required for hard-to-reverse effects, including configuration-only changes. Explicitly obtain approval for new or upgraded dependencies or a compatibility break affecting external consumers.

List the project's applicable lint, format, type and test commands under the same section, marking which are covered by `correctness_command` or the approved worker verification command. When the project configures pre-commit, use `pre-commit run --files <candidate paths>` for configured lint and format checks. If the command can rewrite user-owned edits, use an isolated copy of the exact candidate state and apply no fixes from that check automatically.

**This orchestrator** (not a subagent) presents this gate. This step is interactive and must not be delegated.

**Pre-read**: Read `<PROJECT_ROOT>/.mz/task/<task_name>/contract.md` with the Read tool and capture its full contents into context.

**State**: write `state.md` with the artifact path and `what_remains: [awaiting approval: contract]`; `Status` stays `running`.

**Surface 1 — emit the plan message.** Output the contract verbatim as a normal markdown chat message (on T3 Code, per `<PLUGIN_ROOT>/shared/approval-gate.md` and `host-t3.md`). Emit the full verbatim contents of `<PROJECT_ROOT>/.mz/task/<task_name>/contract.md` — do not substitute a path, summary, or placeholder. Structure:

```
## Contract ready for review — optimize

The contract below fully specifies this run: target, metric, the measurement and correctness commands, the allowed change space, and the iteration cap. Every later phase reads it; no measurement runs until you approve it.

<verbatim contents of contract.md>

---
**Approve** → proceed to Phase 1 (Baseline)  ·  **Reject** → mark task aborted, no measurement runs  ·  reply with feedback to revise

Reminder: quiesce the measurement host before approving — background load inflates measurement noise and can hard-block the baseline.
Approve cost (estimated): baseline + profile ≈ 3 agents (test-runner, measure-runner, researcher) × ~18k tokens ≈ ~$<Y.YY> on mixed Sonnet + Haiku
```

Use the `<PLUGIN_ROOT>/shared/approval-gate.md` formula for the dollar estimate.

**Surface 2 — call AskUserQuestion.** A short selector — do not re-embed the contract in the question body, it lives in the plan message above:

- question: `The contract above is ready for review.`
- header: `Contract`
- options: **Approve** — proceed to Phase 1 (Baseline) · **Reject** — mark task aborted, no measurement runs

**Response handling:**

- **Approve** → permitted only if every field is concrete (no `<NEEDS USER INPUT>` remains). Add `- contract approved: .mz/task/<task_name>/contract.md` under `## Decisions` in `state.md`, remove the `awaiting approval` entry, read `phases/baseline.md`, and proceed to Phase 1.
- **Reject** → set `Status: aborted_by_user` and stop.
- **Any other reply (feedback)** → apply the changes / supplied values, overwrite `contract.md`, return to this gate, re-read `contract.md`, and re-emit the entire plan message from scratch with the full new contents — never diff-only, since context compaction may have destroyed the user's memory of earlier iterations. Then re-present the selector. This is a loop — repeat until the user explicitly approves. Never proceed to Phase 1 without explicit approval.
- **Unattended** (`unattended: true` in `state.md`) → `<PLUGIN_ROOT>/shared/approval-gate.md`, "Unattended mode": emit Surface 1, skip Surface 2, continue as on Approve, and log the gate in chat, under `## Auto-approvals`, in the journal and in the final report. An incomplete contract takes the No-answer path instead, with `awaiting answer: fill the <NEEDS USER INPUT> fields` in `what_remains`.
- **No answer** → set `Status: blocked`, keep `awaiting approval: contract`, stop. A missing answer is never approval.
