# Phase 4: Candidate Generation & Verification

**Goal**: Take the top hypothesis from the approved backlog and let measurement — not the model — decide whether it yields a real, behavior-safe speedup worth banking.

Phase 4 is the only phase that changes the target. It is **autonomous within the risk tier**: a low-risk, in-scope, single-artifact change inside `change_space` proceeds with no gate. A change that crosses a boundary triggers the Phase 4.5 pause in `SKILL.md`.

Phase 4 processes **one hypothesis per round**. §4.1-§4.10 are a single round; §4.11 either starts the next round, advances to Phase 5, or advances to Phase 6.

Each round runs in two deliberately split stages:

- **Stage A — implement in parallel.** Up to `CANDIDATE_COUNT` candidates are built concurrently, each in its own worktree. Parallel *implementation* is safe — isolated worktrees never collide.
- **Stage B — measure serially.** Benchmarks run one at a time. Parallel *measurement* is not safe: two benchmarks contending for CPU, cache, and I/O corrupt each other's numbers. This is the deliberate serial-measurement tradeoff — slower wall-clock, trustworthy numbers.

## 4.1 Select the hypothesis

Take the top unattempted hypothesis from `backlog.md`. **First read the `## History` buffer in `state.md`** — every transformation already tried and its outcome. Do not re-dispatch a transformation class already recorded as a `DEAD END` for this bottleneck. If the backlog is exhausted, skip to §4.11.

## 4.2 Stage A — parallel candidate implementation

**Snapshot the base first.** An `isolation: worktree` agent starts from the repository's default branch (or local HEAD under `worktree.baseRef: "head"`), never from the working tree. Without a snapshot, a candidate would miss the user's uncommitted edits and every win promoted in an earlier round, since promotions stay uncommitted. So it would optimize stale code and be measured against a different baseline. Before dispatch, snapshot the working tree into a commit object without touching the user's index, branch, or HEAD:

```bash
<PLUGIN_ROOT>/scripts/optimize-git.sh snapshot refs/mz/optimize/<task_name>/iter<N>-<H#> "mz optimize <task_name> iter<N> <H#> base"
```

It builds the commit in a private index, so it records modified, deleted and untracked files, and tracked files that match an ignore rule. The ref keeps the commit safe from `git gc` until §4.10 deletes it. Record the printed `BASE_SHA` as `base_sha: <BASE_SHA>` in `state.md`.

Before snapshotting, check which working files would be included. Stop if the snapshot would capture a secret-bearing file or unexpected user work the candidate should not receive. Preserve user edits. Bind the snapshot tree to the current running-best result and its declared evaluation inputs. If they differ, do not compare this round with stale evidence.

Dispatch `CANDIDATE_COUNT` `pipeline-perf-candidate` agents in **one** message (parallel), each in its own worktree (`isolation: worktree`).

**Diversification rule.** The candidates must not be four variants of one change. Assign each a *distinct* transformation class — or a distinct mechanism within the hypothesis — drawn from the toolkit's Transformation catalog. Diversity is what makes the round informative: if all four converge on the same edit, the round taught nothing. On a re-entry after a `DEAD END`, the next round diversifies *away* from the failed class entirely.

Once the classes are assigned, emit the pre-dispatch manifest before the Agent calls and pass each role label as the agent's `description`:

```
Dispatching candidate implementation — <N> agents in parallel
Purpose: implement distinct candidates for hypothesis <H#>
- pipeline-perf-candidate — <transformation class, ≤6 words>
- pipeline-perf-candidate — <transformation class, ≤6 words>
```

Dispatch prompt per candidate:

```
Implement ONE performance-optimization candidate. Do not measure it.

Hypothesis:        <H# title and prediction from backlog.md>
Transformation:    <the distinct class assigned to THIS candidate>
Base commit:       <BASE_SHA>
Contract:          <PROJECT_ROOT>/.mz/task/<task_name>/contract.md
History buffer:    <the ## History block from state.md — transforms already tried>
Allowed scope:     <change_space classes + scope paths from the contract>
Evaluation inputs: <fixed harness, correctness fixtures and check configuration>

First pin your worktree to the base commit and verify HEAD equals it; return
STATUS: BLOCKED if it does not. Then implement exactly one change of the assigned
transformation class and commit it. Aim to keep touched source files under 300 lines.
Split along a clear responsibility where useful and within scope. Then run the
correctness command and report its result:

  correctness_command: <correctness_command from contract.md>

Then STOP. Do not benchmark or measure — measurement is serial and orchestrator-driven.

Report: the candidate commit SHA, the diff against the base commit, the correctness
result (pass / fail per test + overall), the transformation class, and which mechanism
from the hypothesis you targeted.

Read the repository guidance that applies to the touched paths. Tie every change to
the measured hypothesis, a contract to preserve, or its verification. Keep the fixed
evaluation inputs unchanged. If the orchestrator explicitly defers a stack check,
record it as pending with the candidate SHA and command.

If your candidate would require a change OUTSIDE the allowed scope — a cross-module
or architectural change, a file outside the scope paths, or a transformation class
not in change_space — do not apply it. Stop, return STATUS: NEEDS_CONTEXT, and put
the specifics under a "Boundary approval needed" section: what it touches, which
boundary it crosses, and why the candidate needs it.
```

**Stack-booting correctness — `target_type: system`.** When `correctness_command` boots a multi-service stack, parallel Stage-A correctness runs collide on host ports and shared resources. The candidate dispatch must then instruct each agent to namespace its stack instance with a per-candidate identifier and bind services to dynamically-allocated host ports. If the stack cannot be namespaced, candidates still implement in parallel but the orchestrator runs the stack-booting correctness step serially, one worktree at a time. Pure file-edit and unit-test correctness always runs in parallel inside the agent.

## 4.3 Stage A gate — candidate returns

Each `pipeline-perf-candidate` agent returns one terminal `STATUS`. As each result arrives, append a `<branch> <path>` entry for its worktree, whatever the status, to `candidate_worktrees:` in `state.md`: the exit sweep in `phases/terminate.md` §6.5 relies on that list after an interruption. Route on the status:

- `STATUS: DONE` — the candidate is implemented and committed on `BASE_SHA`. Require the candidate SHA and passing correctness evidence from the approved command on that candidate, except for an explicit manual checkpoint or a deferred stack check. For a deferred stack check, the orchestrator runs the exact command serially and records its result before Stage B.
- `STATUS: DONE_WITH_CONCERNS` — the candidate is implemented but `correctness_command` failed. Discard it immediately — a faster wrong answer is not a candidate — and record the correctness failure in the history buffer.
- `STATUS: NEEDS_CONTEXT` with a `## Boundary approval needed` section — the candidate needs a change outside the allowed scope. It does not advance yet; it parks the Phase 4.5 boundary pause (§4.6).
- `STATUS: NEEDS_CONTEXT` for a missing dispatch field — re-dispatch the agent with the field supplied, up to `MAX_CANDIDATE_REVIEW_RETRIES` times, then drop the candidate.
- `STATUS: BLOCKED` — a fundamental obstacle the agent cannot get past. Drop the candidate and record it in the history buffer; do not re-dispatch.
- Malformed output (no parseable terminal `STATUS`) — re-dispatch up to `MAX_CANDIDATE_REVIEW_RETRIES` times, then drop.

Once every candidate of the wave has reported, failed or been stopped, emit the post-wave rollup before Stage B:

```
Wave complete (candidate implementation) — <returned>/<dispatched> agents returned
- pipeline-perf-candidate: <STATUS> — <transformation class, ≤8 words>
```

A candidate that returns no `STATUS:` line is listed as `NO RETURN BLOCK` and counted as not-returned.

Before Stage B, verify the candidate commit and inspect its actual diff against `BASE_SHA` for scope and protected evaluation inputs. Confirm the runner will see the candidate state. If a check changed relevant source, fixtures, or build state, restore or recreate the approved run inputs and repeat the affected correctness check. Discard candidates that modify protected inputs or leave a failed or unverified required Stage A check.

## 4.4 Stage B — serial measurement

For each surviving worktree, dispatch `pipeline-measure-runner` — **one per orchestrator turn**, never two in the same message. Wait for each to finish before dispatching the next.

```
Run the candidate measurement for one optimization candidate.

Measurement command:  <measure_command from contract.md>
Run inside worktree:  <candidate worktree path>
Checked state and inputs: <candidate SHA and declared workload, fixture and environment identities>
Repetitions:          <measure_reps>
Warmup repetitions:   <measure_warmup>
Noise ceiling (CV):   <noise_ceiling_cv>
Output artifact:      <PROJECT_ROOT>/.mz/task/<task_name>/measurements/iter<N>_<H#>_candidate<M>.md

Run the warmup reps and discard them, then the measured reps. Parse exactly one
scalar per rep. Compute mean, median, and coefficient of variation. Write the
artifact with the summary statistics and every raw per-rep value.

Never fabricate a number. If a rep errors or emits nothing parseable, report it as
BENCHMARK UNRELIABLE with the raw output — do not substitute a guessed value. State
the measured CV and whether it exceeds the ceiling.
```

## 4.5 Gate each candidate

For each measured candidate, read its measurement artifact and apply, in order:

1. **Reliability gate.** Require the Phase 1 reliability checks on this candidate's artifact, including comparison with the running best under the same approved workload and conditions. Discard an unreliable or mismatched measurement and record why.
1. **Significance gate.** A measured improvement (in the `metric_direction` sense) below `SIGNIFICANCE_THRESHOLD` is a discard. This threshold is the minimum gain the pipeline will bank.
1. **Survivor.** Correctness-green, CV within the ceiling, improvement at or above the threshold → a valid survivor.

Append **every** candidate — survivor and discard alike — to the `## History` buffer in `state.md`: hypothesis, transformation class, measured value, CV, and outcome. The history buffer is what stops a future iteration from re-trying a failed transform.

## 4.6 Boundary pause — when a candidate needs it

If any candidate returned `STATUS: NEEDS_CONTEXT` with a `## Boundary approval needed` section, run the **Phase 4.5 Mid-loop Boundary Pause** in `<SKILL_DIR>/phases/loop_checkpoints.md` for that change. On approval, re-dispatch that candidate agent with the boundary change authorized and repeat the Stage A checks before measuring (§4.4) and gating (§4.5). On rejection, discard it as a `DEAD END` and continue the round. If the proposed strategy changes fixed evaluation inputs, close out the round and return to contract approval and baseline before running a new comparison.

## 4.7 HYPOTHESIS UNVERIFIED check

For each survivor, compare the measured outcome against the hypothesis's *prediction*. If the result contradicts the predicted mechanism — a change predicted to help that did not, or a win whose magnitude or cause does not match the predicted mechanism — tag the hypothesis `HYPOTHESIS UNVERIFIED` in the history buffer. The candidate may still win on measured merit; the *hypothesis* is marked unverified so the next iteration does not over-trust the same reasoning.

## 4.8 Winner promotion

Among survivors, the winner is the candidate with the best measured value (on a tie, lowest CV, then lowest risk). Promote it by applying its commit's diff against `BASE_SHA` to the working tree:

```bash
<PLUGIN_ROOT>/scripts/optimize-git.sh promote <BASE_SHA> <CANDIDATE_SHA> <PROJECT_ROOT>/.mz/task/<task_name>/patches/iter<N>_<H#>.patch
```

Worktrees share the object store, so the candidate commit is readable from the main checkout. The patch is exactly the measured change, and no agent re-types it, so nothing invalidates the measurement. `git apply` writes files only; the user's index and branch stay as they were. Record `winner_patch: <path>` in `state.md`: Phase 5 reverts a rejected promotion with `git apply -R <winner_patch>`.

If it exits 1 with `no longer applies`, the working tree changed after the snapshot. Do not force the patch. Keep it, record `PROMOTION CONFLICT` with the patch path in the history buffer, tell the user which files conflict, and route the round as a `DEAD END` (§4.11).

If the contract's `correctness_command` is `manual`, run the **Phase 4.7 Manual Correctness Checkpoint** in `<SKILL_DIR>/phases/loop_checkpoints.md` now, before continuing — a human must confirm behavior is unchanged before the candidate is banked.

## 4.9 No survivors — DEAD END

If no candidate survived §4.5 for this hypothesis, emit `DEAD END` for it and record it in the history buffer. The round produced no win; §4.11 decides what happens next.

## 4.10 Worktree cleanup

Before §4.11, **remove every candidate worktree** from this round — the winner's patch is already applied and saved under `patches/`; the losers are discarded. Run `<PLUGIN_ROOT>/scripts/optimize-git.sh sweep <task_name> <branch> <path> …`, with each `candidate_worktrees` entry as a branch and path pair, quoting a path that contains spaces. It unlocks and removes each worktree, deletes its branch and the task's base refs, and must print `remaining=0`. Then set `candidate_worktrees: []`. This runs every round, win or `DEAD END`.

## 4.11 Round outcome & routing

- Update `state.md`: `Phase: 4`, `PhaseName: candidate_loop`, the current best measured value, the round's outcome, and the appended `## History` entries.
- Mark the Phase 4 task tracker done.

Then route:

- **A winner was promoted** → proceed to Phase 5. Read `phases/validate_and_results.md`.
- **`DEAD END`, backlog still has hypotheses** → return to §4.1 for the next hypothesis, diversifying the transformation class away from the dead end.
- **`DEAD END`, backlog exhausted** → no hypothesis for this bottleneck produced a win. Proceed to Phase 6 with this iteration recorded as no-gain. Read `phases/terminate.md`.
