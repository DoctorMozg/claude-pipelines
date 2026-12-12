# Phase 1: Discover — Inventory, History Extract and Parallel Archaeology

Mine the existing system from two independent angles before clustering: what the code actually does, and what git, `.mz/`, and agent session history say about why it was built that way. Nothing here writes to `docs/`.

## Inputs (from Phase 0)

- `PROJECT_ROOT`, `TASK_DIR`, `Scope`, `History` (`yes` | `no`) from `state.md`.

## Step 1.1: Extract inventory, git signals, `.mz/` and agent history

Run `<HISTORY_SCRIPT>` to build deterministic, read-only, redacted digests under `<TASK_DIR>/history/`:

```bash
<HISTORY_SCRIPT> discover "<PROJECT_ROOT>" --out "<TASK_DIR>/history" <add --no-history when History is no>
```

Check exit status:

- Exit 0 → read `<TASK_DIR>/history/inventory.md` and `<TASK_DIR>/history/sources.md`.
- Non-zero → escalate stderr via AskUserQuestion (`header: "Discover"`); do not silently skip discovery.

Also Glob `<PROJECT_ROOT>/docs/decisions/[0-9][0-9][0-9][0-9]-*.md`, `docs/design/[0-9][0-9][0-9][0-9]-*.md`, and `docs/rfcs/[0-9][0-9][0-9][0-9]-*.md` to assemble the `Existing records` list (path, title, and status for each, or `none`).

## Step 1.2: Partition the repository into code slices and history chunks

Read `<TASK_DIR>/history/inventory.md` and plan parallel archaeology slices scaled to the project's actual size and `Scope`:

- **Code slices**: split the codebase by top-level packages, services, layers, or functional directories so each slice is a focused unit one `gov-archaeologist` can inspect thoroughly:
  - Tiny repo (< 30 files): 1–2 code slices (e.g. `core`, `infra-and-config`).
  - Medium repo (30–250 files): 3–6 code slices following real subsystem boundaries plus one slice for manifests/infra/CI.
  - Large repo or monorepo (> 250 files): as many slices as the directory structure warrants (grouped by service/package/layer), with no fixed upper bound.
  - If `Scope` names a specific area (e.g. `auth and billing`), restrict code slices to that area plus shared manifests/schemas it touches.
- **History chunks**: one `history`-mode slice for each non-empty digest produced under `<TASK_DIR>/history/`:
  - `git_signals.md` (if it holds commits)
  - `mz_signals_*.md` (each chunk)
  - `claude_history_*.md`, `codex_history_*.md`, `antigravity_history_*.md` (each chunk, when `History: yes`)

Skip any slice whose `<TASK_DIR>/discovery/<slice>.md` already exists (for `resume`).

## Step 1.3: Parallel archaeology waves

Pack all code slices and history chunks into waves of at most **MAX_WAVE** (6) `gov-archaeologist` (model: **sonnet**) dispatches. Wait for each wave to return before starting the next.

Before each wave, emit the pre-dispatch manifest:

```
Dispatching archaeology wave <k> — <N> agents in parallel
Purpose: extract implemented architectural decisions and historical rationale
- gov-archaeologist — code: <slice slug> (<paths>)
- gov-archaeologist — history: <digest filename>
```

Prompt for each `code`-mode `gov-archaeologist`:

```
Mine the architectural decisions implemented in this codebase slice.

Mode: code
Repository: <PROJECT_ROOT>
Scope: <Scope>
Slice: <slice label and list of directories/files to inspect>
Existing records: <path | title | status, one per line, or none>
Output: <TASK_DIR>/discovery/code_<slice slug>.md
```

Prompt for each `history`-mode `gov-archaeologist`:

```
Mine architectural decision rationale, trade-offs, and rejected alternatives from this redacted history digest.

Mode: history
Repository: <PROJECT_ROOT>
Scope: <Scope>
Slice: <TASK_DIR>/history/<digest filename>
Existing records: <path | title | status, one per line, or none>
Output: <TASK_DIR>/discovery/hist_<digest stem>.md
```

After each wave returns, verify every expected `discovery/*.md` file exists on disk and emit the post-wave rollup:

```
Wave complete (archaeology <k>) — <returned>/<N> agents returned
- gov-archaeologist: <STATUS> — <slice> (<c> candidates, <g> givens)
```

Handle failures per Error Handling:

- `NEEDS_CONTEXT` → supply what it names and re-dispatch once.
- `BLOCKED` or missing output file → retry once; if it still fails, record it under `## Discovery Gaps` in `state.md` and ask via AskUserQuestion (`header: "Discover"`) whether to continue with the gap disclosed or abort.

## Step 1.4: Advance

Append `history/*` and every `discovery/*.md` path to `FilesWritten`. Update `state.md`: `Phase: 2`, `PhaseName: discover_complete`, `phase_complete: true` for Phase 1, `what_remains: ["cluster", "Gate 1", "draft_and_critique", "Gate 2", "record"]`. Emit a short discovery summary (code slices scanned, history chunks mined, total raw candidates), then read `<SKILL_DIR>/phases/cluster.md`.
