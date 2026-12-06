## Pre-commit

Run formatters and linters through `pre-commit run --files <changed files>` rather than invoking `ruff`, `prettier`, `mdformat`, or `eslint` directly; pre-commit pins tool versions, configuration, and hook order.

Pass only files from the task to local fixers. Use fast, deterministic hooks for local feedback and the project's trusted CI results for required integration or release checks.
