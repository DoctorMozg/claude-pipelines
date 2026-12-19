# Approved Unit Execution

Use this procedure only for an orchestration change unit with `skill: mz-dev-pipe:build`, `execution-profile: approved-unit-v1` and a readable `execution-contract`. Standalone build and ordinary worker mode keep the full build pipeline. The debug and polish approved-unit procedures reuse several sections below by name. This profile replaces research, replanning and repeated production reviews with approved inputs, local TDD and later grouped reviews. It does not change initial planning.

## Entry and approved inputs

Read the brief, the contract and `<PLUGIN_ROOT>/shared/worker-mode.md`. Require `approved: true`, `procedure_version: v1`, `unit_id`, exactly the matching approved unit in `units`, `source_plan`, `tooling`, `reading_list` and `test_strategy`. The contract supplies absolute `helper_path` and `dag_path`; check these identify the orchestrator helper and approved DAG, rather than deriving either from the build plugin directory. Confirm unit id, spec, owns, verify, repository and dependency identities match the dispatched unit. Read the named plan, tooling evidence and relevant reading list. A plan path or approval flag alone is insufficient: acceptance criteria, owned paths, verification command, test strategy and dependency/interface context must be explicit and internally consistent. Missing inputs return `STATUS: BLOCKED` with the missing facts. Do not invent a plan, run new research or silently downgrade a malformed selected profile.

Resolve PROJECT_ROOT inside the unit worktree. Create the usual v2 build state, including `worker_unit`, `unattended: worker`, branch and starting commit. Use a stable task directory for this unit within that worktree. Record the profile, contract identity, open acceptance criteria, last observed result and next check. Preserve valid artifacts on recovery; never reset or overwrite them before checking receipts.

Write `plan.md` as an execution projection of the approved unit: its original spec, acceptance criteria, owns, dependencies, test strategy, optional `risk_level` / `invariant_matrix` (when present in the contract or DAG unit; never invent boilerplate matrices for low-risk units) and verification. This does not constitute a new planning or approval pass. Write `context.md` naming the approved reading list and required dependency/interface context, and `tooling.md` from validated supplied tooling evidence. Do not fabricate `research.md`. If the test writer or coder needs additional facts, return the precise blocker instead of dispatching research/planner agents.

Check test authorability before dispatch: the contract must identify observable behaviors, runnable test framework/command, expected interfaces and required fixtures or boundary substitutes. An infrastructure failure, absent runner or unclear interface is not an expected RED result. Missing authorability blocks implementation.

## Local command and phase receipts

Every agent dispatched in this procedure gets the short-reply instruction from `<PLUGIN_ROOT>/shared/worker-mode.md`, "Subagent reports": write the full report to a named file, reply with `STATUS`, the path and at most 10 lines, and read the file only when detail is needed.

Use the supplied absolute `helper_path` under the caller's authorized Bash permissions; the helper belongs to mz-orchestrate, not mz-dev-pipe. Do not add an unrestricted Python grant. If those permissions are unavailable, return the required command as a blocker. The worker's state is `<PROJECT_ROOT>/.mz/orchestrate/execution.json`, never the controller's writable sidecar. Controller DAG and metadata are read-only.

Set `<state_path>` to `<PROJECT_ROOT>/.mz/orchestrate/execution.json`. Substitute absolute paths and the actual unit ID and phase inside the quotes.

```text
python3 "<helper_path>" --dag "<dag_path>" --state "<state_path>" init
python3 "<helper_path>" --dag "<dag_path>" --state "<state_path>" check --request "<check_request_path>" --compact
python3 "<helper_path>" --dag "<dag_path>" --state "<state_path>" phase-save --request "<phase_request_path>"
python3 "<helper_path>" --dag "<dag_path>" --state "<state_path>" phase-resume --unit "<unit_id>" --phase "<phase>"
```

The helper checks the checkout recorded in the receipt. If you pass `--worktree` explicitly, use the same canonical checkout path as in the phase request.

Write each check request with `id`, `worktree`, `command`, `timeout_seconds` and `cache_context: null`. Run known commands directly through this helper, not through tooling/test/lint runner agents. Disable shell tracing (`set +x`) around any sensitive preparation; the helper redacts secrets and `<private>` blocks before verification logs, receipts or tails persist, and worker summaries (`checks.md`, `red_run.md`, `decisions.md`, final report) must redact secrets before writing or returning. Use the receipt as the status summary and open relevant log sections for test evidence or diagnostics. A RED command normally returns a failing exit; inspect the actual test outcomes before classifying it. Default null cache context always executes. Only a complete, explicitly justified hermetic identity may use `cache_context: {complete: true, toolchain: <identity>, extra_inputs: [...]}`. Same command text alone never permits reuse. Commands that rewrite files, fail or time out produce no reusable successful check.

After each completed stage, write a phase request containing `unit`, `phase`, `worktree`, nonempty `inputs` and `artifacts` path lists, `status: complete`, `procedure_version: v1` and `dependency_identity`. Dependency identity binds every dependency to its current semantic digest and head commit, or context result artifact hash; use `{}` only with no dependencies. Inputs include the approved contract, approved plan/context, relevant tooling and actual stage source/test files. Artifacts include the real stage report and output files. Never record an agent summary or a successful helper invocation as proof that a semantic gate passed.

For approved in-module tests, put the entire test region, including test-only setup and test-selection attributes, between two unique comment lines in the shared source file. Record the exact delimiter lines in `tests.md`. Use the same `test_regions` map for `test_author`, `test_review` and `red` phase requests. Put each shared file's canonical absolute path in `inputs` only, and map that path to `{"start": "<first delimiter line>", "end": "<last delimiter line>"}`. Use the literal lines without line endings. The helper binds the inclusive region bytes and rejects ambiguous delimiters. Keep separate tests, fixtures and other evidence as whole-file inputs. Implementation and verification always bind the whole source file.

On retry in the same retained worktree, query `phase-resume` for `test_author`, `test_review`, `red`, `implementation`, `local_verification` and `verification` in order (debug and polish query only their own required phases). Read recovered artifacts and obey invalidation of changed stages and successors. If `local_verification` is the first missing or stale phase, enter "verification and return" with the retained implementation. Run and record the distinct local checks before returning to the wrapper, even if a prior wrapper check passed. A new worktree cannot reuse old worktree receipts. No agent is resumed or forked. If a review must run again, instantiate every reviewer fresh and qualify it again.

## test_author

Before coding a risky change (or whenever the contract or unit supplies an `invariant_matrix` / `invariants` array), map each invariant row (`id`, `category`, `invariant`, neighboring `adjacent_case`, and valid preservation `control`) and applicable failure scenario to an expected outcome and executable test target in `tests.md`; skip matrix ceremony on low-risk units that carry no `invariant_matrix`. Consider missing, malformed and partial inputs, interruption and recovery, resource cleanup, repeated operations, incompatible states, filesystem or dependency errors and existing behavior to preserve. Derive outcomes from the contract. Escalate ambiguous product decisions.

Dispatch `pipeline-test-writer` using its existing opus pin in TDD/RED mode, with `effort: medium` on the Agent call because the approved contract already carries the test strategy. Supply the approved `plan.md`, `context.md` instead of the full pipeline's research.md, test strategy, owns constraints and named existing tests/fixtures. Require realistic user scenarios, boundaries, errors and required cross-unit interactions, with expectations taken from the accepted behavior. Include an independently specified adjacent case for public contracts, persisted data or shared workflows when applicable. It may edit only owned test paths, never production code (except the approved, marked test region of an in-module test in a shared source file) or mocks of the implementation under test. Existing tests may change only when the approved unit explicitly allows it. Map each case to its expected baseline outcome, including intended preservation passes.

Write `tests.md` mapping each acceptance criterion to test files and test names, with any cross-unit integration cases called out. Re-read those test files. Save `test_author` receipt with the written tests and coverage map. Verify: every promised behavior has an executable test target and production code outside approved test regions remains untouched.

## test_review

Challenge missing scenarios before RED. Check that tests distinguish neighboring failure modes and include a valid control; when the unit carries an `invariant_matrix`, verify every matrix row has both its `adjacent_case` failure-mode test and its preservation `control` test mapped in `tests.md`, without demanding speculative matrices on low-risk units. For repairs, verify coverage of the broken invariant beyond the reported example.

Use build's `testing.md` Phase 4 "Mechanical checks" before every full review dispatch and before any finding-specific confirmation. Use check requests from "Local command and phase receipts" and the scoped argv, hook result and freshness rules in "verification and return". Bind passing logs and any named deferral to the reviewed test inputs in the phase artifacts. After any writer or fixer changes, refresh the test inventory, coverage map and `test_author` receipt before dispatch. Mechanical repairs count only against `MAX_MECHANICAL_REPAIRS` (3, from build `SKILL.md` Constants), leaving the review and RED counters unchanged.

Read `<PLUGIN_ROOT>/shared/review-isolation.md`. Before dispatch, qualify two fresh independent reviewers with explicit allowed inputs and rubric; neither uses forks, resumes, author transcript or inherited findings. Mandatory isolation unavailable means this gate is unavailable and implementation remains blocked. Finish both independent reviews before reporting qualification failures; an unqualified PASS is never approval.

Dispatch the same two local roles as full build, in parallel with their explicit test-only sonnet model selection: `pipeline-test-reviewer` for coverage and quality, and `pipeline-code-reviewer` for test craftsmanship. Keep each role within its mandate (`pipeline-test-reviewer`: acceptance/invariant coverage, boundary cases and meaningful assertions; `pipeline-code-reviewer`: test determinism, isolation and test code craftsmanship—never speculative production architecture or out-of-scope product extensions). Emit the normal manifest and rollup. Give them approved plan/acceptance criteria, tests.md, actual test files and a named minimal reading list. Require both valid PASS verdicts. Preserve the review artifacts separately as `test_review_<n>.md` and `test_code_review_<n>.md`.

Repair findings through the opus test writer, retaining test-only scope, then read and apply `<PLUGIN_ROOT>/skills/build/references/test-review-repair.md` for each repair round. Keep the limit of three review rounds. Exhaustion blocks unless the following handoff is available.

### One finding-specific confirmation

After round three, prepare a confirmation only when both qualified roles completed full reviews and exactly one blocking finding remains. Assign it a stable ID and record its acceptance criterion and allowed test path. Before the repair, preserve the reviewed test inputs and both full review artifacts in the ignored worker task directory. Have the test writer fix just that finding. The delta must be bounded to one named test or one new self-contained test, with no changes to shared fixtures, setup, runner configuration or unrelated tests. Confirm the rest of the test inventory and the approved plan, ownership and dependency inputs are unchanged. If the effect cannot be bounded or either review was missing, return the ordinary blocker.

Refresh the `test_author` receipt and coverage map against the repaired tests. Write `test_review_followup.json` in the ignored worker task directory with the unit ID, current base and worktree, dependency identity, finding ID and criterion, changed test target and the paths and SHA-256 hashes of reviewed and repaired inputs, delta and both original review artifacts. Return the retry lines below under `## Blocker` so the wrapper passes them through and the controller can offer one confirmation within the existing unit retry budget. This handoff records an outstanding finding.

```text
retry: test-review-findings
retry-evidence: <absolute path of test_review_followup.json>
STATUS: BLOCKED
```

On a controller-authorized retained-worktree retry, read the `recovery-evidence` field from brief metadata and revalidate the artifact hashes, current base, approved contract, dependency identity, test delta and refreshed `test_author` receipt. Record the attempt as consumed in worker state before dispatch. If the inputs are missing, stale, or the change or its effects exceed the recorded scope, reopen both full reviews under the existing retry budget. Never consume this confirmation twice.

Send both fresh qualified roles `Mode: test-review-finding-followup` outside the evidence, the finding ID, its objective criterion, the bounded test delta, the current test/coverage artifacts and only context needed to check its effects. Exclude full prior reviewer reports, author notes and suggested verdicts. Each role confirms its own lens on the changed tests and reports new defects it sees. Combine the separate follow-up PASS artifacts with the original qualified coverage only for unchanged inputs. If either reviewer cannot bound the impact, reopen both full reviews. A remaining or new blocker fails the follow-up and returns the ordinary blocker. Proceed only when both roles have current qualified coverage.

Save `test_review` receipt only after both pass, binding review artifacts and current test bytes. Verify: behavior coverage, meaningful assertions and test code quality pass before any coder dispatch. The confirmation does not satisfy RED.

## red

Run the newly authored test targets through a check request and write `red_run.md`: command, full output log path, each expected failure/error, unexpected passes and iteration count. Assert failures reflect missing behavior or required missing implementation symbols. Missing tools, fixture/setup failures, syntax errors, permission failures and unrelated dependency errors block rather than satisfy RED.

Every test of new or corrected behavior must fail for its expected reason. Report expected preservation passes separately. Return unexpected passes to the test writer; after any test edit invalidate its test_review receipt and repeat fresh local reviews before rerunning RED. Keep the full build limit of two RED repair iterations. Save `red` phase receipt only once the expected outcomes are demonstrated; the failing command itself is not a successful check receipt. Record the baseline and exact command, fixtures and setup to repeat on GREEN. Verify: zero unexpected outcomes and no infrastructure failures.

For in-module tests, record the exact missing-symbol diagnostic against the named case and deferred check. Exercise unaffected cases independently. Snapshot the test region of any shared source file separately so subsequent production edits can be distinguished from edits to the test.

## implementation

Capture any approved comparable benchmark baseline before the production edit using the existing harness or planned benchmark, unless the brief supplies a valid baseline. Record the command, workload, result or blocker in `checks.md`.

After validated RED only, dispatch one `pipeline-coder` using its existing opus pin for this already approved unit. Supply plan.md, context.md, applicable repository instructions, owns, the exact failing test names from tests.md and red_run.md. Require exact approved behavior, no test edits or deletion, no weakened checks or config changes, no unrelated refactoring, and `decisions.md` for non-obvious choices. Aim for source files under 300 lines where splitting by responsibility helps. A disputed test or unexpected compatibility/dependency decision needs the controller's direction.

Run GREEN checks through the helper while implementing, reserving the exact unit verify command for the wrapper as below; tell the coder this command assignment explicitly. Have the coder remove any dead code/debug artifacts introduced by its own changes once GREEN is restored, then recheck. Do not dispatch the standalone optimizer/research/planner or production reviewers here. Check changed paths and test hashes against approved ownership and reviewed tests. Record the production file list and acceptance map in `implementation.md`, then save `implementation` receipt. Verify: approved behavior implemented without altering the reviewed tests.

Once GREEN, and before the receipt, run the simplify pass in `<PLUGIN_ROOT>/skills/build/references/simplify-pass.md`, taking green checks through the helper. This also covers every repair that changes production code.

### First GREEN mechanics

Tell the coder to preserve the exact reviewed test regions and their delimiter lines in any approved shared source file. On the first passing run of an affected test, run its deferred checks through the helper before accepting GREEN or saving the implementation receipt. If a deferred check is the exact wrapper command, record it as `pending-wrapper` and require its result before accepting that check as GREEN. For checks run locally, include the command, actual exit, log and checked bytes in the implementation evidence. Use check-only commands on shared production/test files.

Send test diagnostics to the test writer, with edits limited to owned tests or the approved test regions. Recheck on the candidate and renew affected review, baseline and GREEN evidence after test edits. Reproduce RED on the original production baseline with the repaired test regions in an isolated copy. Keep the implementation candidate and existing review and RED limits. If the required evidence cannot be restored, block with the diagnostic.

## verification and return

Repeat the RED invocation on the candidate and run relevant regression, lint/format and configured type checks through check requests using supplied tooling. Where pre-commit is configured, use `pre-commit run --files <explicit task paths>` for lint/format and record which checks it covers. Keep fixers off unrelated edits. Check changes to fixtures, assertions, test selection, skips, lint suppressions and CI conditions against approved scope and require independent behavioral evidence. Record absent tooling, command/log paths, working state and outcomes in `checks.md`. After a required failure, fix within scope and rerun affected checks only while reviewed inputs stay intact and a safe rerun is available. Otherwise return blocked.

Before submitting a scoped hook request, check literal argv against owned paths and the worktree's NUL-delimited `git ls-files -z --cached --others --exclude-standard` inventory. Quote each existing in-tree path separately. Include owned new files and omit task-deleted or renamed-away paths. Reject malformed, missing, foreign or unresolved arguments. Use check-only mode or an isolated checkout if the hook could touch unrelated dirty files.
Require exactly one `--files` selector. Reject repo-wide or ref-based selectors and option-like file arguments. Accept `./` for leading-dash filenames and strip it only when comparing paths.
Take the command exit from the receipt's `exit_code`. Open its full unfiltered `log` for hook results. Record the exact launch command, checked state, log path and each hook's observed applicability and outcome in `checks.md`. The scoped argument list starts with `run` and includes options and paths. Distinguish a skipped hook and unavailable tooling from a failure or a pass.
Snapshot earlier test inputs by exact path, including untracked inputs, and compare bytes or hashes after the fixer, regardless of exit. Use the receipt's fingerprints as checkout-level evidence. If test inputs changed, list them, mark earlier evidence stale and return blocked without retrying the mutating hook. The controller arranges renewed non-mutating tests and affected independent reviews on the changed bytes, keeping the new evidence separate.

Exercise the approved Definition of Done scenarios through the normal user entry point wherever the unit can run in its worktree. Record steps, expected and observed results, plus any approved benchmark comparisons, in `checks.md`. Leave scenarios that require integration explicitly pending for the controller, with the entry point and expected outcome in the handoff. If the wrapper's exact `verify` command already covers a scenario, let the wrapper execute it once and identify that coverage in `checks.md`.

The worker wrapper owns the unit's exact `verify` command and the `verification` receipt. Mark the command `pending-wrapper` in `checks.md` and name each planned GREEN, lint or type check it covers. The wrapper runs it once and records its result.

After all distinct required local checks pass, save a `local_verification` phase receipt. Bind the current candidate's full source and test inputs, including changed fixtures or configuration, and include `checks.md` and the actual local check logs as artifacts. Keep any earlier phase's bound artifacts intact while writing these results. When the wrapper command covers all required checks, record that coverage explicitly in `checks.md` and bind the report. A stale phase, failed required check or missing evidence blocks return to wrapper verification.

Return files, acceptance coverage, test review verdicts, RED evidence, checks, decisions and pending wrapper verification. Set `implementation: implemented`, `review: pending`, and `verify: pending-wrapper`. A local `STATUS: DONE` means this selected build procedure finished; the wrapper may still fail verification. It does not mean the unit or its dependents are review-approved. Leave build state `Status: running` with `what_remains` explicit about wrapper verification and cohort production code/design review; do not label all full-build phases complete or invent question-review telemetry. The wrapper records its local completion independently, and the controller tracks pending grouped review.

Use the caller's exact report fields and nesting when given. If the caller requests short disposition lines, append them as one contiguous terminal block in the requested order. Each line is only its label and bare value, with no bullets, markup, parentheses, annotations or intervening blank lines. Put all diagnostics before the block.
Make `STATUS: BLOCKED` the last line while a required local check remains failed or its evidence is stale. Write the status only once. A pending wrapper has no result.

The orchestrator owns fresh qualified production code/design reviews on immutable grouped integration snapshots, immediate individual risk reviews, dependency release and final integration completeness. None of those gates is satisfied by local implementation or merge status. Preserve user model selections and existing role pins throughout.
