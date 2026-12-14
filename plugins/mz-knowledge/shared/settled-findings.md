# Settled findings

A review loop runs fresh reviewers each round, and a fresh reviewer doesn't know which findings an earlier round already closed. Without a record, the orchestrator ends up re-grading the same finding every round. This file defines that record and how to apply it.

## Who applies it

Only the orchestrator: the skill or agent that merges review results and decides what goes to repair. Reviewers never receive the ledger, its entries or their reasons. That would hand them author rationale and earlier findings, which `review-isolation.md` forbids. The filter runs after the reviews come back, on the merged findings.

## The ledger

The ledger lives at `<task dir>/settled.md`, where `<task dir>` is the run's `.mz/task/<task_name>/` folder. A consumer that names another path uses that one. Append entries and never rewrite earlier ones.

Record a finding when the orchestrator closes it without changing the code:

- `defended`: the coder or the orchestrator showed, from the code, that the finding is wrong.
- `intended`: the behavior is a decision from the plan, the spec, the user or a `decisions.md` entry.
- `out-of-scope`: valid, but outside what the run may change. It goes to the report's follow-ups.
- `downgraded`: kept, but at a lower severity than the reviewer gave it.

A finding that was fixed is not settled. Don't add it.

One entry per finding:

```markdown
- key: <path>:<defect-slug>
  finding: <one line: what the reviewer claimed>
  outcome: defended | intended | out-of-scope | downgraded
  severity: <the severity it now carries; only for downgraded>
  reason: <one or two sentences, with the concrete case or source that settles it>
  round: <review round or group review id>
```

`<defect-slug>` names the defect in a few words, such as `missing-timeout` or `cap-value-not-passed`. It does not name the reviewer's wording.

## Filtering a new round

For each merged finding, look for a ledger entry with the same key: the same file area (the same function or block, not necessarily the same line) and the same defect. Wording doesn't matter.

- **No match:** keep the finding.
- **Match, and no new case:** drop it. For `downgraded`, keep it at the recorded severity.
- **Match, with a new case:** keep it and label it `re-raised`. A new case is a concrete input or situation that leads to a wrong result, and that the recorded reason doesn't cover. Restating the claim, or raising the severity alone, is not a new case.
- **The finding was fixed and is back:** that is a regression. Keep it, whatever the ledger says.

When unsure whether two findings match, keep the new one. A wrong drop hides a real defect, while a wrong keep costs one more look.

Record the result in `state.md` beside the review round: `settled: <n> dropped, <n> re-raised`. The final report lists the dropped findings with their ledger reasons, so nothing is hidden from the user.

## Writing entries during repair

When a repair dispatch answers a finding with a defense, not a code change, the orchestrator decides whether the defense holds. If it holds, the orchestrator writes the entry. The coder never writes to the ledger.
