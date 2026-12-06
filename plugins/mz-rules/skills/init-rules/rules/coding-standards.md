## Error Handling

- Catch only errors you can meaningfully handle; let unexpected ones propagate and fail loudly.
- Never swallow an exception — an empty `except` or catch-then-`return None` turns a clear crash into a silent bug found far later.
- Validate input where it enters the system (user input, network, files, external APIs). Don't re-validate the same value in every internal call.
- Error messages say what failed and with which value. Prefer specific error types over generic ones.

## Comments

- Use comments for WHY, not WHAT.
- Code should be self-documenting if possible.
- Comments should explain business logic or non-obvious decisions.
- Comments must be in English.

## Testing

- Test business logic through observable outcomes. Cover distinct user scenarios, relevant edge cases and failure paths, along with normal use.
- Derive expected results from the requirement or known examples. Avoid copying the production algorithm into the test or asserting only that code ran or a mock was called.
- When a change affects a public contract, persisted data, or a shared workflow, verify one adjacent case that the main acceptance scenario could miss. Derive its expectation from a requirement, invariant, trusted fixture, or documented behavior of an existing caller.
- Group tests into suites by feature, and share setup instead of repeating it in each test.
- Size new tests like the neighboring ones; don't add tests nobody needs.

## Architecture

- Keep modules loosely coupled, each with one clear responsibility. Keep I/O, business logic, and presentation apart.
- Prefer small functions that do one thing.
- Pass dependencies in where that makes code testable. Add an interface or layer only when a second implementation or caller exists; a test double counts.
