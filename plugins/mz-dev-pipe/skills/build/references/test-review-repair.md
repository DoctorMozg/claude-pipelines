# Test review repair rounds

Apply this procedure to the repair rounds of the `test_review` gate. The caller names the two reviewer roles, their artifacts, the mechanical checks and how receipts are recorded.

Round 1 is a full review by both roles. Every later round, bounded or full, stays within the caller's limit of three rounds.

After blocking findings, the test writer repairs them with test-only scope. Then dispatch two fresh, independently qualified roles, each with `Mode: test-review-repair` in its instructions outside the reviewed evidence.

Give both roles these labelled fields: `Finding IDs:` (stable IDs of the open findings), `Acceptance criteria:` (the criterion behind each finding), `Delta:` (the before/after test change), `Coverage map:` (refreshed against the repaired tests) and `Context:` (only what is needed to check the effects).

Exclude earlier reviewer reports, their file paths, verdicts and author reasoning from both prompts. Never quote an earlier verdict line; asking for the usual verdict line at the end is fine.

The test reviewer reads only the affected scope: the changed tests and the tests, fixtures and criteria they touch. Either role may block on any affected behavior, including an unchanged line.

Reopen full review for both roles, without repair mode, when the repair changes a shared fixture, config, dependency or the plan.

Also reopen full review when a recorded hash is stale, meaning an input hash in the caller's latest `test_author` receipt or a hash binding a check log to the reviewed tests no longer matches the bytes under review, or when the impact cannot be bounded, including when a role returns `STATUS: BLOCKED` asking for it.

A reopened round counts against the same cap of three rounds.

Missing, incomplete, unqualified or stale verdicts keep the gate blocked.

Record the `test_review` receipt only when both roles provide current qualified coverage of the current test bytes, then verify RED before dispatching implementation.

A bounded repair-round verdict covers only the delta and its affected scope, never the whole test inventory. Combine it with the latest full qualified coverage only for test inputs unchanged since that full review, and bind both artifact sets and the round mode in the receipt. Two bounded verdicts never add up to full coverage.

Run the mechanical checks before each repair round dispatch too. Mechanical failures go back to the test writer outside the review-round counter.

Each reviewer's short reply must carry its isolation, `VERDICT:` and `STATUS:` lines, because the gate reads them.

After round three, the caller's finding-specific confirmation applies unchanged. A scoped repair round within the cap does not widen it.

That confirmation needs round three itself to be a full review by both roles, so after a bounded round three it is unavailable and the ordinary blocker applies; earlier full rounds do not count.
