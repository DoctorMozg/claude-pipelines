# Worker Mode

mz-orchestrate runs one unit of an approved plan by invoking a skill with a `unit:<path>` token. The user already approved the whole plan at the orchestrator's DAG gate, and nobody is watching this run. Skills that support worker mode follow this file whenever the token is present: `build`, `debug`, `polish`, `document`, `optimize`, `translate`, `naturalize` and `copywrite` for `kind: change` units, `review-branch` and `audit` for `kind: review` units, and `deep-research` and `explain` for `kind: context` units.

## Unit brief

The path, absolute or relative to the project root, points to a markdown file that the orchestrator wrote:

```markdown
# Unit <id>: <title>

- task: <orchestrator task name>
- kind: change | review | context
- skill: <plugin>:<skill>
- owns: <glob>, <glob>
- verify: <command>
- budget-minutes: <positive active-time target in minutes, when supplied>
- budget-breakdown: <implementation=<m>m,verification=<m>m, when supplied>
- budget-id: <unit:<id>:attempt:<n>, when supplied>
- execution-profile: <approved-unit-v1, when supplied>
- execution-contract: <absolute approved execution contract path, when supplied>

## Spec

<self-contained brief: what to build or fix, acceptance criteria, context from finished dependencies>
```

The `## Spec` section is the skill's task description. Other text in the arguments is ignored.

A `review` unit returns findings for the orchestrator's final summary, and a `context` unit returns a report that the orchestrator pastes into the spec of every unit that depends on it. Both own nothing: write only under `.mz/`, and end with `## Report` naming the report file, since the worker hands its full text back.

## Setup

- Derive the task name from the unit id (`<YYYY_MM_DD>_<skill>_<id-slug>`) and start fresh. A `_vN` is fine, but there is no resume gate: the orchestrator retries a unit with a new worker. The `approved-unit-v1` build profile may recover validated stage artifacts in the same retained worktree through execution receipts; it never resumes agent sessions or reuses a reviewer session.
- Record `worker_unit: <path>` and `unattended: worker` in `state.md`. Skip the `MZ_DEV_PIPE_AUTO_APPROVE` check, since worker mode already decides every gate.
- Skip any input-collection question. A missing or empty spec is a blocker.
- Write `state.md` with the Write tool before the first phase starts, and keep it updated as the skill says.

## Pipeline

Worker mode changes who answers the gates, nothing else. Run every phase the skill defines and dispatch every agent it names, even for a small unit. The orchestrator chose this skill for its tests, reviews and checks, and the user approved the plan on the understanding that they would run. Doing the work inline skips the reviews that a merge relies on. If a phase truly doesn't apply, such as no linter detected, say so in the final message the way the skill already does.

The explicit exception is `execution-profile: approved-unit-v1` for complete approved `mz-dev-pipe:build`, `mz-dev-pipe:debug` and `mz-dev-pipe:polish` change units. Follow that skill's approved-unit procedure: reuse approved specification and context, retain the local stages the procedure names (test authorship, both test reviews, RED, implementation and checks for build and debug; the baseline, fix and checks for polish), and defer production code/design reviews to orchestrator cohorts and integration completeness to the final review. Mechanical commands run through the execution helper rather than new runner agents. These are required phase substitutions, not discretionary skipped checks. Missing approval, contract evidence or mandatory reviewer isolation blocks the selected profile. All other skills and standalone invocations keep their normal phases and agents.

## Full-profile change units

A `kind: change` unit on the `full` profile (or with no `execution-profile`) makes exactly these substitutions, and no others. The orchestrator's grouped review re-runs both reviews on the merged snapshot, so a second copy inside the unit only adds cost. They are required substitutions, not skipped checks, and the final message says so.

- **Question review**: skip the skill's question-review step (the design questioner and answerer agents and their grading).
- **Production code review**: run the skill's production code review once, with its normal reviewer agents. Fix the findings it reports, then go on without a re-review round. Findings still open after that fix go under `## Concerns`.
- **Simplify pass**: `mz-dev-pipe:build`, `debug` and `polish` add an over-engineering pass after the review fix, as each skill says.
- **Test reviews, RED, plans, research and every other agent** run as the skill defines.

Standalone skills keep question review and the full review loops.

## Tooling artifact

When the brief names a tooling artifact (a `tooling: <absolute path>` line in the spec handoff), read it and run the known test, lint, format and type-check commands directly with Bash. Do not dispatch `pipeline-tooling-detector`, `pipeline-test-runner` or `pipeline-lint-runner`. Without that line, the skill's normal detection and runner agents apply.

## Subagent reports

Every subagent dispatched in worker mode gets this instruction in its prompt: write the full report to the named file, and reply with `STATUS`, the artifact path and at most 10 lines. Read the file only when the skill needs detail from it. This keeps the unit runner's context small across many dispatches; it applies to each agent the skill dispatches, whichever skill or profile is running.

## Deadline and time budgets

The envelope's `deadline` is when the orchestrator checks in (the 45-minute liveness watchdog), whereas `budget-minutes` is the unit's **advisory active-time soft target** (excluding evidenced waits such as quota or approval gates). Neither authorizes stopping productive mandatory work just because a target is overdue, skipping a required phase, reviewer or check, or expanding `owns` scope.

Startup targets arrive in the Turn-1 dispatch prompt/brief (and re-inject via `SessionStart` on `/clear`, `/compact`, or pre-initialized `codex.sh` worktrees, since fresh Claude Code, T3 and Antigravity sessions fire `SessionStart` before Turn 1 runs `budget-start`). Ongoing reminders run automatically through `mz-base` lifecycle hooks (`PostToolUse` in Claude Code and Codex, including read-only `Read`/`Grep`/`Glob` calls; `PreInvocation` in Antigravity) and through worktree-scoped `<worktree>/.mz/orchestrate/budget-context.json` (plus `<worktree>/.mz/orchestrate/review-budgets.json` for concurrent reviewers and `controller-budget.snapshot.json` for sandboxed checkouts) and `EXEC budget-status` at phase and command boundaries, with zero extra model calls and zero tool-permission expansion:

- Hook resolution stops at the `.git` worktree boundary, binds unit budgets to the owning worker session while ignoring subagents (so child writers and blind reviewers never consume or see parent unit reminders), and disambiguates concurrent reviewers by bound session/agent identity, prompt/transcript `budget_id`, or unique review role (falling back to a safe no-op when a host omits caller identity or cannot disambiguate identical unbound roles). Hooks evaluate at tool/invocation boundaries rather than interrupting a single running command mid-execution, coalescing any thresholds crossed during a long command into one message as soon as it returns.
- Standard budgets notify at **80%**, **95%** and **100% target** (for example, `16m`, `19m` and `20m` on a `20m` target), then **every 5 active minutes overdue** (`25m`, `30m`, `35m`, …) indefinitely until completed or paused on an evidenced wait. Short review budgets (`<= 6m`) emit a single pre-target warning (`4m` on `5m`, `2m` on `3m`), then target and every 5 active minutes overdue. Missed thresholds coalesce into one message without duplicates across restarts or transports.
- At **80%** and **95%**, prioritize core acceptance criteria and redirect optional refactors or polish to follow-ups. At **target** (and when overdue), continue productive mandatory work and required verification, report current phase, remaining mandatory work and an explicit remaining ETA via `EXEC budget-report` (or `what_remains` in `state.md`), and stop with `STATUS: BLOCKED` only if genuinely stalled without progress.

## Gates

- **Approve/Reject gates** (plan, diagnosis, assessment, research): write state, emit Surface 1, skip Surface 2 and continue as on Approve. Log the gate the way unattended mode does, in chat, under `## Auto-approvals`, in the journal and in the final report, with `outcome: auto-approved (worker)` and `authority: mz-orchestrate DAG gate, unit <id>`.
- **Everything else that would ask the user** is a blocker: variant gates, cap-reached menus, "can't reproduce", "no test framework", a scope that matches no files. Never call AskUserQuestion in worker mode. Finish the work that doesn't depend on the answer, write the question and its options to `state.md`, set `Status: blocked`, and end as below with `STATUS: BLOCKED`.

## Scope

- Edits stay inside the brief's `owns` globs. Pass the globs to every agent that writes files, as a hard constraint.
- When the work truly needs a change to an existing file outside `owns`, make the smallest edit and name the file and the reason under `## Concerns`, which makes the result `DONE_WITH_CONCERNS`. Keep it small: at most 2 files and 20 changed lines outside `owns` in all, and no lockfile, migration or new file. The worker commits it with the unit, and the orchestrator accepts it without asking the user unless another unit that can run in parallel owns the file. If the edit would be larger, stop with `STATUS: BLOCKED` instead.
- Don't commit, push, switch branches or create worktrees. The worker that invoked the skill commits the result.

## Final message

End with the skill's usual verification block, then these sections when they apply, then the status line as the very last line:

- `## Files changed`: one path per line.
- `## Verify`: the brief's `verify` command and its result (pass, fail, or not run and why).
- For `approved-unit-v1`, report `implementation: implemented`, `review: pending`, and `verify: pending-wrapper` until the worker wrapper runs the unit command. A successful local build is not a reviewed unit; the orchestrator releases dependents only after qualified cohort review.
- `## Concerns` or `## Blocker`: as in the status protocol.
- `STATUS: DONE`, `STATUS: DONE_WITH_CONCERNS` or `STATUS: BLOCKED`.
