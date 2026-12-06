# Phase 1: Baseline

**Goal**: Establish a trustworthy, reproducible baseline — the number every later speedup is measured against. This phase profiles nothing and changes nothing; it only confirms the ground is solid before optimization begins.

Phase 1 is a **hard gate**. A failed or blocked required correctness check, a `measure_command` that emits no parseable number, or a benchmark noisier than the contract's `noise_ceiling_cv` stops the run here. The pipeline never optimizes against a baseline it cannot trust.

Keep target and evaluation inputs fixed throughout this phase. Only verification records and measurement artifacts may change.

## 1.1 Establish correctness ground truth

Read `<PROJECT_ROOT>/.mz/task/<task_name>/contract.md` and branch on `correctness_command`.

**Automated** (`correctness_command` is a command) — dispatch `pipeline-test-runner`:

```
Run the correctness suite for this optimization task's baseline.

test_command: <correctness_command from contract.md>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/baseline_test_results.md

Run it and report pass / fail per test plus the overall result. This establishes the
correctness ground truth — the baseline must be green before any optimization begins.
Do not modify any code.
```

The suite must be green. A red baseline is a hard block: with pre-existing failures you cannot tell a regression introduced by a candidate from a failure that was already there. Stop, report which tests fail, and tell the user to fix the suite first (`/debug` for a known failure, `/polish` for general criteria), then re-run `/optimize`. Do not proceed.

`pipeline-test-runner` checks correctness only — pass / fail. It is never the measurement harness; speedup numbers come solely from `pipeline-measure-runner` in step 1.3.

**Manual** (`correctness_command: manual`) — there is no automated suite. Record a manual baseline-behavior reference: capture the observable behavior the optimization must preserve (exact outputs, healthcheck result, response shape, side effects). Present it to the user via AskUserQuestion to confirm it is correct and complete, then write it to `state.md` under `## Manual baseline behavior`. The Phase 4.7 checkpoint compares every winning candidate against this reference.

For either mode, verify the behavior criteria from the contract's `## Definition of Done`. Start the actual system where applicable and run the relevant scenarios through its normal UI, CLI, or API. Record steps and observed results against expectations in `state.md` under `## Definition of Done` with the tree checked. Reuse evidence from a correctness run if it exercised the same real system and recorded the expected outcomes. If a check is unavailable, record the blocker and closest executed check. A failed or blocked required behavior criterion stops the run with that criterion in `what_remains`. Run the leftover sweep before setting the terminal status.

Record the clean revision or dirty working state and the relevant configuration, toolchain and fixed evaluation inputs covered by the baseline. Before measuring or reusing a result, confirm that those inputs and the workload still match; rerun affected checks on the same state used for measurement. Record environment differences and avoid putting secrets in the log or handoff.

## 1.2 Validate the measurement command

Run `measure_command` exactly once and confirm its output carries a machine-parseable scalar — the JSON field the contract names, or a trailing numeric line.

If the command errors, emits nothing parseable, or emits a non-numeric value, this is a hard block. Do not guess a number and do not proceed. Report the command and its actual output, and ask the user to correct `measure_command` so it emits a parseable scalar; a corrected contract returns through the Phase 0.5 approval gate.

This single run only proves the command is well-formed — it is **not** the baseline. Discard its value; warmup effects make one run unreliable.

## 1.3 Measure the baseline

Dispatch `pipeline-measure-runner` — the only source of measurement numbers in this pipeline:

```
Run the baseline measurement for this optimization task.

Measurement command:  <measure_command from contract.md>
Run inside worktree:  <PROJECT_ROOT>
Checked state and inputs: <recorded baseline state and workload, fixture and environment identities>
Repetitions:          <measure_reps>
Warmup repetitions:   <measure_warmup>
Noise ceiling (CV):   <noise_ceiling_cv>
Output artifact:      <PROJECT_ROOT>/.mz/task/<task_name>/measurements/baseline.md

Run the warmup repetitions and discard them, then run the measured repetitions. Parse
exactly one scalar per repetition (the JSON field the command emits, or its trailing
numeric line). Compute mean, median, and coefficient of variation. Write the artifact
with the summary statistics and every raw per-rep value.

Never fabricate a number. If a repetition errors or emits nothing parseable, report it
as BENCHMARK UNRELIABLE with the raw output — do not substitute a guessed value. State
the measured CV explicitly and whether it exceeds the noise ceiling.
```

The orchestrator never computes or narrates a baseline number itself — read it from the artifact.

## 1.4 Hard checks

Read `<PROJECT_ROOT>/.mz/task/<task_name>/measurements/baseline.md` and apply, in order:

1. **Reliability check.** Require a `RELIABLE` artifact, all approved measured repetitions successful, a finite median and finite CV within `noise_ceiling_cv`, and the expected input identity. Missing or failed repetitions, an undefined comparison, stale inputs, or an unreliable artifact hard-block the run. Report the specific reason and keep the raw evidence. If CV is the blocker, quiesce the host and re-run. Raising `noise_ceiling_cv` returns through the Phase 0.5 gate and requires a fresh baseline.
1. **Already-met check.** If the baseline already satisfies `target_value` in the `metric_direction` sense (≤ target for `minimize`, ≥ target for `maximize`) → emit `ALREADY WITHIN BUDGET` and stop **successfully**. Report the baseline value against the target and the Definition of Done evidence from §1.1, including any checks left unverified and why.
1. Otherwise → the baseline is trustworthy and there is real work to do. Continue.

## 1.5 Record and proceed

- Write the measured baseline into `contract.md` `baseline_value` (the field Phase 0.5 left `null`).
- Update `state.md`: `Phase: 1`, `PhaseName: baseline`, the baseline value and CV, the correctness status, and append an iteration-0 entry to the `## History` buffer recording the baseline.
- Mark the Phase 1 task tracker done.

Proceed to Phase 2. Read `phases/profile_and_hypothesize.md`.
