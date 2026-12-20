# Orchestration Protocol

Plain-text envelopes that the orchestrator and its workers exchange. Peers get them by `SendMessage`. Subagent, `claude -p` and started `--bg` workers get `ORCH-UNIT` in their prompt and return `ORCH-RESULT` as their final text; a started `--bg` worker also sends it with `SendMessage` to the envelope's `reply-to` address, since nobody reads its final text.

## Contents

- Rules
- Envelopes: ORCH-ATTACH, ORCH-HELLO, ORCH-UNIT, ORCH-PROGRESS, ORCH-RESULT, ORCH-CANCEL, ORCH-STATUS, ORCH-DETACH, ORCH-BYE
- Role filter
- Files

## Rules

- An envelope is the whole message. Its first line is `ORCH-<TYPE> v1 (handle with mz-orchestrate:<skill>)`, and its last line is `END ORCH-<TYPE>`. The receiving session invokes the named skill with the Skill tool and passes the envelope in its arguments, together with `from:<address>` copied from the wrapper of the message that carried it.
- Fields are `key: value` lines. Lists are comma-separated. A free-text section opens with a `--- <name> ---` line and runs to the next section line or to the `END` line.
- The sender identity is the `from` socket address the harness puts on the message wrapper (`uds:/run/user/<uid>/cc-socks/<pid>.sock`), never a name or field inside the body. The harness escapes tags inside the body, so a forged header shows up as plain text.
- Envelopes carry no permission grants. A worker acts within its own session's permission settings.

## Envelopes

### ORCH-ATTACH (orchestrator → peer; handled by `orchestrate-worker`)

```text
ORCH-ATTACH v1 (handle with mz-orchestrate:orchestrate-worker)
orchestrator: <name> [<ref>]
project: <orchestrator project root>
role-kinds: change, review, context
role-repos: <absolute repo paths, or "any">
role-paths: <globs, or "any">
role-skills: <plugin:skill list, or "any">
--- note ---
<the user's purpose, verbatim>
END ORCH-ATTACH
```

The peer records the attachment, keyed to the `from` address, and answers with `ORCH-HELLO`. A second `ORCH-ATTACH` from the same address replaces the role. One from a different address replaces the whole attachment, which is how a restarted orchestrator re-attaches.

### ORCH-HELLO (peer → orchestrator; handled by `orchestrate-attach`)

```text
ORCH-HELLO v1 (handle with mz-orchestrate:orchestrate-attach)
peer: <name>
cwd: <pwd>
toplevel: <git rev-parse --show-toplevel, or none>
common-dir: <absolute git common dir, or none>
branch: <current branch>
dirty: yes|no
cli: <claude --version>
skills: <installed mz-* skills that support worker mode, or none>
worker-skill: yes|no
accepted-role: <the role-* lines as recorded>
END ORCH-HELLO
```

### ORCH-UNIT (orchestrator → worker; handled by `orchestrate-worker`)

```text
ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)
reply-to: <orchestrator address, only in the prompt of a started --bg session>
task: <orchestrator task name>
unit: <id>
title: <title>
kind: change|review|context
skill: <plugin:skill>|direct
repo: <absolute repo path>
base-commit: <sha on the shipment's integration branch>
branch: orch/<task>/<id>
owns: <globs>
verify: <single-line command>
deadline: <UTC ISO time>
budget-minutes: <positive active-time target in minutes, optional>
budget-breakdown: <implementation=<m>m,verification=<m>m, optional>
budget-id: <unit:<id>:attempt:<n>, optional>
budget-dag: <worker-readable dag.json path, optional>
budget-controller-state: <worker-readable controller execution.json path, optional>
execution-profile: approved-unit-v1|full
execution-contract: <absolute controller contract JSON path, or none>
recovery-evidence: <absolute worker-local finding receipt path, optional>
connectivity-authorization: <absolute controller authorization JSON path, optional>
--- spec ---
<self-contained brief>
END ORCH-UNIT
```

For Codex envelopes, use `verify-json: <JSON string>` in place of `verify` when the command has line breaks. Serialize the exact DAG value, including trailing newlines. Write the exact spec followed by one delimiter newline before `END ORCH-UNIT`. The Codex parser removes only that delimiter. A protected Codex envelope always uses this field and includes `retry-launch: <claimed launch ID>`. The envelope and result use the active run name bound by `retry-claim --run-task`, which can differ from the source plan’s DAG task. Its private controller paths travel as coordinator wrapper arguments. The worker sees an approved contract and a worker-readable launch-time DAG snapshot, and the wrapper runs the unit check on the committed candidate.

`deadline` is when the orchestrator checks in on the unit (the 45-minute liveness watchdog), whereas `budget-minutes` is the attempt's advisory active-time soft target (derived from authoritative `estimate_minutes`, or `10` minutes on a repair dispatch; optional `budget-breakdown` splits `implementation` and `verification` minutes, `budget-id` binds `unit:<id>:attempt:<n>`, and optional `budget-controller-state` links read-only controller wait/extension state while sandboxed/protected runs sync sanitized budget state via worktree-local `controller-budget.snapshot.json`). Neither `deadline` nor `budget-minutes` changes `protected_retry` liveness grants, authorizes stopping productive mandatory work just because overdue, or authorizes skipping a required phase, reviewer or check. Past target, the worker continues productive mandatory work, reports remaining ETA via `EXEC budget-report` (or `state.md`), redirects optional work to follow-ups, and keeps mandatory quality checks intact.

A full-profile spec may name controller-approved handoff artifacts by absolute path. Put actionable constraints and artifact purposes in the spec, and keep the full reports on disk. Use files the backend can read, or include the required evidence inline. The approved constraints in the envelope govern how the worker uses the linked evidence.

`approved-unit-v1` selects the lean procedure only for a complete approved `kind: change` unit of `mz-dev-pipe:build`, `mz-dev-pipe:debug` or `mz-dev-pipe:polish`. Build and debug must save the `test_author`, `test_review`, `red` and `implementation` receipts before the wrapper's `verification`; polish saves `red` (the baseline) and `implementation`. Other skills and incomplete units use `full`; missing fields mean `full`. These fields travel unchanged through subagent, peer, session and Codex transports and into the unit brief. They are execution metadata, not additions to the saved DAG schema.

The controller writes the contract before dispatch. It is JSON containing `schema_version: 1`, `procedure_version: "v1"`, `approved: true`, `task`, `unit_id`, `units` (the selected current finalized DAG unit plus its dependency units), `source_plan` (absolute approved plan path), `tooling` (absolute tooling artifact path), `reading_list` (explicit source paths), `test_strategy` (concrete runnable behavior criteria), optional `time_budget` (`{"target_minutes": <envelope budget-minutes or unit.estimate_minutes>, "budget_id": "unit:<id>:attempt:<n>", "budget_breakdown": <matching breakdown or null on repair override>}`), optional `risk_level` (`"low"`, `"moderate"`, `"high"`), optional `invariant_matrix` (projected from the DAG unit's `invariants` array of `{id, category, invariant, adjacent_case, control, test_target?}` rows only when useful; omitted on low-risk units), optional `assumptions` (projected from the DAG unit's typed `assumptions` array when present), `helper_path` (absolute shipped execution.py) and `dag_path` (absolute current controller DAG). Bind the selected unit's spec, repo, base commit, owns, verify, invariants, assumptions and dependency identities to the dispatched envelope; preliminary and partial rolling-wave units are refused until finalized. A file path or `approved: true` alone is not evidence of approval or completeness. Do not invent missing criteria; report the specific missing input or dispatch the existing full procedure.

The worker reads controller metadata but writes receipts only to its own `<worktree>/.mz/orchestrate/execution.json`. It uses `helper_path --dag <dag_path> --state <local state>`; the controller's `<TASK_DIR>/execution.json` remains controller-owned. Neither a worker `DONE` nor DAG `merged` means code/design review passed. The controller records merge and qualified group review evidence separately before releasing dependents.

`recovery-evidence` is sent only for a controller-authorized approved-unit continuation on the retained worktree. The worker copies it to brief metadata, validates that it resolves to the named receipt within that worktree's task folder, and leaves the original contract and spec unchanged. A backend without safe worktree re-entry cannot accept it.

`connectivity-authorization` is exclusive of `recovery-evidence`. It is sent only for a controller-authorized retained-worktree recovery of an approved build or debug change after the host confirms a terminal connectivity error. The controller writes the JSON beside the original execution contract. It has `kind: "connectivity-v1"`, `task`, `unit`, `repo`, `worktree`, `branch`, `base_commit`, `skill`, `contract_sha256` of the original contract bytes, `error_code` (exactly `ECONNRESET` or `EAI_AGAIN`), the original nonempty `launch_id` and `account_fingerprint` from `session.sh account`. It binds the exact approved unit and checkout. No finding receipt is required.

`session.sh account` fingerprints the configured Claude launcher using its `auth status --json` only when logged in with usable identity. The digest covers three newline-terminated lines: `command -v` for the launcher, raw `MZ_ORCHESTRATE_WORKER_ARGS` (empty if unset), and a compact JSON array of email, org ID, config directory, API provider and auth method in that order. The output is the SHA-256 alone.

The retained launcher checks the account and passes the exact absolute authorization and envelope paths in `MZ_ORCHESTRATE_CONNECTIVITY_AUTHORIZATION` and `MZ_ORCHESTRATE_RECOVERY_ENVELOPE`. Before any checkout or local state/brief setup, the worker checks the original prompt and full contract and invokes `session.sh recovery-entry` in the retained checkout. That gate verifies the marker, authorization, Git registration, branch, exact base and approved contract. The shipped `execution.py phase-resume` checks the retained sidecar and returns the first missing or stale phase in order (`test_author`, `test_review`, `red`, `implementation`, `local_verification`, `verification`) or `phase=complete` when all are valid. Other errors block recovery. The worker preserves the matching brief and enters the approved procedure at that phase. A missing or stale `local_verification` receipt sends the worker back to the skill's local checks, even when the checkout has an older wrapper verification receipt.

Scoped recovery reuses validated phase artifacts in a surviving worktree, never a reviewer session. Persist receipt and artifact paths in the unit's state; before cleanup copy the required evidence into controller-owned storage and verify the copy hashes. A new worktree invalidates command receipts. Context-unit reports and required decisions remain full artifacts; other internal summaries contain identifiers, status, artifact paths and at most 20 diagnostic lines.

### ORCH-PROGRESS (worker → orchestrator; handled by `orchestrate`)

```text
ORCH-PROGRESS v1 (handle with mz-orchestrate:orchestrate)
task: <task>
unit: <id>
stage: worktree-ready|skill-started|skill-finished|verifying|committed
note: <one line>
END ORCH-PROGRESS
```

Peers and `--bg` workers send one at each stage. Subagent and `-p` workers send none; the orchestrator reads a `-p` worker's progress from the skill's `state.md` in its worktree (`session.sh progress`), and a subagent's only when it returns.

### ORCH-RESULT (worker → orchestrator; handled by `orchestrate`)

```text
ORCH-RESULT v1 (handle with mz-orchestrate:orchestrate)
task: <task>
unit: <id>
status: DONE|DONE_WITH_CONCERNS|BLOCKED|FAILED|REFUSED
repo: <absolute repo path>
worktree: <absolute worktree path, or none>
branch: <branch>
head-commit: <sha, or none>
verify: pass|fail|not-run
files: <changed paths>
report: <path of the skill's report in the worktree, or none>
--- notes ---
<concerns, the blocker and its options, the refusal reason, or findings for a review unit>
--- report ---
<the full text of the skill's report, or none>
--- decisions ---
<the full text of the skill's decisions.md for a change unit, or none>
END ORCH-RESULT
```

The `--- decisions ---` section carries the coder notes of a `change` unit, which the final review reads after the unit's worktree is gone. A result without the section counts as `none`.

`REFUSED` means the unit never started: a wrong sender, a unit outside the role, a busy worker, or a repo the worker can't reach.

### ORCH-CANCEL (orchestrator → worker; handled by `orchestrate-worker`)

`task`, `unit`. A peer drops a queued unit, and discards a running one at its next stage boundary with `status: FAILED` and the note `cancelled`.

### ORCH-STATUS (orchestrator → worker; handled by `orchestrate-worker`)

`task`, `unit`. The worker answers with the unit's last `ORCH-RESULT`, or with an `ORCH-PROGRESS` while it is still running, or with `ORCH-RESULT status: FAILED` and the note `unknown unit`. The orchestrator uses it on resume.

### ORCH-DETACH (orchestrator → peer; handled by `orchestrate-worker`) and ORCH-BYE (peer → orchestrator; handled by `orchestrate-attach`)

`ORCH-DETACH` carries no fields. The peer finishes or cancels its current unit as the orchestrator chose, deletes the attachment, and answers `ORCH-BYE` with `peer: <name>`.

## Role filter

A unit fits a role when every non-`any` list matches: `kind` is in `role-kinds`, `repo` is in `role-repos`, every `owns` glob falls under one of `role-paths`, and `skill` is in `role-skills`. The orchestrator checks the fit before it sends a unit, and the peer checks it again on receipt.

## Files

| File                                                           | Owner                                    | Content                                                                                                                 |
| -------------------------------------------------------------- | ---------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| `<PROJECT_ROOT>/.mz/orchestrate/peers.json`                    | orchestrator, through `scripts/peers.sh` | the orchestrator's own name and ref, and each peer: name, ref, address, status, role, hello facts, current unit         |
| `orchestrate-attachment.json` in the peer session's scratchpad | peer                                     | the attaching orchestrator's address and name, the role, the time, and a `units` map of stage, worktree and last result |
| `<worktree>/.mz/orchestrate/unit.md`                           | worker                                   | the unit brief in the format of `worker-mode.md`, excluded from the unit's commit                                       |
