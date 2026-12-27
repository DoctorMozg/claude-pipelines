---
paths:
  - '**/*.rs'
  - '**/Cargo.toml'
---

## Rust modules and ownership

- At 300–400 lines, check whether a module mixes responsibilities. Split along boundaries such as parsing, domain decisions and I/O. Keep cohesive code together.
- Keep items private by default. Use the narrowest visibility that callers need. Moving tests or splitting a module shouldn't expand the crate's public API.
- Pass dependencies such as clocks and storage into the code that uses them. A value or function often suffices. Introduce a trait when implementations vary.
- Borrow for temporary access (`&str`, `&[T]`) and take ownership when storing or transferring data. Before cloning to satisfy the borrow checker, check whether a shorter borrow works.
- Prefer a single owner for mutable state. Keep lock scopes short and release synchronous guards before `.await`.

## Rust errors and safety

- Return `Result` for recoverable failures and propagate with `?`. Preserve the cause when adding context. Keep errors matchable where callers need to distinguish failures.
- Handle invalid input without panicking. For an invariant that justifies a panic, use `expect` with the reason it must hold. Reserve bare `unwrap` for obvious cases such as test setup.
- Keep unsafe blocks small. Explain why the operation's safety requirements hold in a nearby `SAFETY:` comment. Document the caller's obligations under `# Safety` on public unsafe functions.

## Rust tests

- Put unit tests in a neighboring file. For `src/parser.rs`, declare `#[cfg(test)] mod tests;` and put the tests in `src/parser/tests.rs`. Use `tests/` at the crate root for public API integration tests.
- Check observable results against independent examples or invariants. Cover malformed input and failure paths. Inject test dependencies instead of changing process-wide environment variables or global hooks in parallel tests.

## Rust checks

- Follow the project's toolchain, hooks, CI commands and feature matrix. Use its configured runner, including nextest where specified. Preserve separate doctest checks.
- With no project override, run `cargo fmt --check`, `cargo check`, `cargo clippy --all-targets` and `cargo test`. For a whole workspace use `cargo fmt --all --check` and add `--workspace` to the other commands. Enable all features together only when supported.
- Handle `unused_must_use` by checking or propagating the result. For `clippy::let_underscore_future`, decide whether to await, spawn or explicitly drop the future. Fix `clippy::await_holding_lock` by ending the guard's scope before suspension. Remove unnecessary `.clone()` calls flagged by `clippy::clone_on_copy`.
- Respect Cargo lint levels and the project's warnings policy. Scope any necessary exception to the smallest item and explain why it applies. Never relax workspace lints to pass a check.
