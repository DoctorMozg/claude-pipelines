# Review triage (Shipment focus)

The controller enforces **shipment focus** always—across `manual`, `auto` and `resume` modes, and across **grouped**, **repair** and **shipment** final reviews—before deciding any group verdict, repair dispatch or shipment gate. Run deterministic triage through `EXEC triage --request <path>`. Preserve the original reviewer reports, `raw_verdict`, proposed severity and evidence. Reviewers never receive earlier triage or ledger decisions.

## Triage matrix and mandatory overrides

1. After ledger filtering (`<TASK_DIR>/settled.md`), evaluate each new or re-raised finding on its realistic **trigger** in a supported workflow, observable **impact** (`cosmetic`, `low`, `moderate`, `high`, `critical`), **frequency** (`routine`, `occasional`, `rare`, `exceptional`) and concrete **evidence**. Multiple reviewers agreeing or a synthetic reproducer shows confidence in the mechanism, not routine frequency.
1. **Mandatory overrides always block**, even on `low` impact or `exceptional` inputs:
   - `supported_regression`: confirmed regression of previously passing or supported behavior.
   - `acceptance_violation`: violation of an explicit acceptance case in the approved spec or plan.
   - `invariant_violation`: violation of a stated invariant.
   - `data_loss`: credible risk of data loss, silent corruption or irreversible damage.
   - `privacy_security_risk`: material privacy or security risk (credential exposure, auth/permission bypass, injection).
   - `broken_core_workflow`: broken core workflow in supported use.
     A general preference for nicer diagnostics alone does not require every exotic native checkout encoding; a wrong warning location under a Unix checkout containing invalid UTF-8 is auto-deferred, whereas the same input causing a write to the wrong file or data loss blocks.
1. **Impact × frequency matrix** (when no mandatory override applies):
   - `low` and `cosmetic` impact at **all frequencies** (`routine`, `occasional`, `rare`, `exceptional`) → **auto-defer** (`Minor`).
   - `moderate` impact at `rare` or `exceptional` frequency → **auto-defer** (`Minor`).
   - `moderate` impact at `occasional` frequency, and `high` impact at `exceptional` frequency → **assess exposure and recovery**: auto-defer only when concrete evidence shows bounded/low exposure and easy/recoverable recovery; otherwise **block** (`Critical`).
   - All other combinations (`moderate` at `routine`; `high` at `routine`, `occasional` or `rare`; `critical` at any frequency) → **block** (`Critical`).
1. **Reviewer role boundaries**: Each reviewer role blocks directly only within its mandate (`code`: functional correctness, acceptance criteria, invariants, regressions, security/privacy and data integrity; `design`: interface contracts, persisted formats and `.design.md` decisions; `size`: `explicit_size_limit`, `responsibility_bloat`, `architectural_boundary` and `growth_regression`). Any finding outside a reviewer's mandate—especially `size` (`code-lens-over-engineering`) findings on functional edge cases, helper duplication or optional simplifications, and `design` findings on local naming or formatting—cannot fail that role gate directly: `EXEC triage` tags it `out_of_role: true`, `origin_role: "<role>"`, `routed_to: "controller_triage"`, auto-deferring advisory categories (`helper_duplication`, `optional_simplification`, `style`, `naming`) unless a mandatory override applies, and evaluating routed functional claims on their actual shipment-focus merits.
1. **Non-waivable gates**: Triage never waives failed required checks (test suite, verify, lint, format, type checks, Definition of Done or benchmarks), review isolation requirements, or required review coverage (including size review artifacts when triggered and all panel vendors). Missing checks, isolation or coverage set `disposition: blocked`.
1. **Minor and auto-deferred findings consume no gate, retries or repair**: A review with complete checks, isolation and coverage whose findings all auto-defer passes with `disposition: accepted_with_deferrals` (preserving `raw_verdict`), opens no out-of-plan or findings gate, increments no retry counter, and spends no repair round.
1. Record the trigger, impact, frequency, decision and reason in `execution.json` and the round summary. For each severity reduction append a `downgraded` entry to `<TASK_DIR>/settled.md` with `severity: Minor`, describing the defect class so equivalent inputs stay covered while reconsidering increased risk (wider exposure, higher impact/frequency or a new mandatory override). Render `<TASK_DIR>/deferred.md` (`- class: … | location: <file:line> | trigger: … | impact: … | by: triage or user | reason: … | round: …`), `<PROJECT_ROOT>/.mz/reports/<task_name>_deferred.md` and `<PROJECT_ROOT>/.mz/reports/deferred.md`.

The user can defer any finding at the out-of-plan gate or the shipment findings gate, including one triage kept blocking. Record it with `by: user`, preserve that user decision across later rounds unless new evidence increases risk, and keep `<TASK_DIR>/settled.md` aligned (`downgraded`, `severity: Minor`, user's reason).
