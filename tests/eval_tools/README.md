# Plugin evals

The cases live in `evals/<plugin>/**/case.yaml`, in the `claude plugin eval` 1.1 format. They stay
the source of truth: `make eval` converts them afresh to mzeval cases under `.mz/mzeval-cases/` on
every run, then runs them with [mzeval](https://github.com/DoctorMozg/mozg-eval-pipelines), pinned
in the Makefile. Keep prompts, fixtures, graders, dependencies and trial counts in the 1.1 files.

Run from the repository root after signing in to the agent's CLI. These commands make paid model
calls; `uvx` fetches mzeval on first use.

```sh
make eval PLUGIN=mz-memory
make eval PLUGIN=mz-memory EVAL_DRIVER=codex
make eval PLUGIN=all EVAL_RUNS=1 EVAL_ARGS="--case 'inject-*'"
```

`EVAL_MODEL` defaults to `sonnet` on Claude and `gpt-6.1-sol` on Codex. `EVAL_RUNS` overrides each
case's `runs`. `EVAL_MAX_USD` caps agent and judge spend for the run, and no trial starts once it is
reached. `EVAL_ABLATION=with-without` adds the arm without the plugin. `EVAL_ARGS` passes extra
`mzeval run` flags, such as `--case <glob>` or `--tag <tag>`.

Judge graders use `EVAL_JUDGE` (`anthropic:claude-haiku-5-5`), which reads `ANTHROPIC_API_KEY` from
the environment. A suite with no judge grader needs no key.

Each trial gets a fresh temp workspace, initialised as a git repository, and a temp HOME. The
case's `allowed_tools` are the only tools offered, with permissions bypassed and no OS sandbox, so
a shell command can write the workspace. That is safe only because every case and fixture here is
written in this repo. Results land in `.mzeval/`, and `mzeval report`, run through the same pinned `uvx` command as the
Makefile's `MZEVAL`, writes an HTML report of the latest run.

The import writes `.mz/mzeval-cases/migration-report.md`, which lists each grader it rewrote and
why. Codex can't enforce a case's tool list, and cases that only Claude's trace can grade are
skipped on other agents with the reason printed.

The `held-out` tag, which marks routing queries a skill description is not tuned on, also applies
to behavior cases. They run in the final comparison but are never used to tune agent or skill text,
so they show whether a change generalizes.

## Evaluating an installed coding rule

Compare two versions of the installed `mz-rules` bundle. Keep the baseline unchanged and edit one
rule in the candidate. `EVAL_ABLATION=with-without` removes the entire plugin, so it cannot isolate a
rule. Use the same behavior cases and grader versions in both arms. Keep installer routing and
approval cases separate from tasks that measure the quality of code produced under the installed rules.

Run each task from the same starting revision in a fresh workspace and session. Pin the model,
effort, harness, available tools, dependencies, fixtures, and time and spending caps. Interleave
the two arms and repeat trials if the budget permits. Reserve held-out cases from tuning. Include
cases that exercise the exact failure the rule aims to prevent.

Grade the delivered diff using separately owned behavior and regression checks. Keep their
implementation outside the coding session and make the expected behavior clear in the task.
Calibrate with a known correct change, an incomplete or faulty change, and an equivalent correct
implementation when available. For each arm, record accepted patches, false completion claims,
reviewer rework, time, and cost. Report paired outcomes, infrastructure failures, and uncertainty.
Decide what counts as a useful gain and acceptable overhead before seeing the results. Confirm the
gain on held-out tasks before promoting the rule.

## Mutants and prechecks

`make test` checks the suites for free: every mutant in `mutant_catalog.py` still finds its anchor,
and the mz-memory and tooling prechecks run a case's fixture and the real hooks through
`local_graders.py`. `make eval-mutants MUTANTS=<id ...>` is the paid check. It breaks plugin code in
a HEAD snapshot and confirms the cases fail. It still runs `claude plugin eval`, because mzeval has
no mutation runner yet.

## Offline runner metrics

From the repository root, pass one or more distinct local transcripts. This makes no model calls.

```sh
python -m tests.eval_tools.runner_metrics /tmp/runner-example/unit.jsonl
```

The example also reads `/tmp/runner-example/unit.meta.json`. Each metadata object needs an
`agentType` whose last colon-separated component is `orchestrate-unit-runner`. Invalid file pairs,
duplicates or read errors fail the whole batch with exit 2, empty stdout and `invalid runner input`
on stderr. Success prints one aggregate JSON object without paths, IDs, prompts or commands.

- `runners` counts files, including interrupted runs. `finished` counts yes, no and unknown.
  The reader counts and skips `malformed_lines` and assistant rows with `missing_ids`.
- `groups` count distinct runners and assistant `messages` by model and profile. A runner can
  span models. Unrecognized models and profiles become `unknown`. Only the first user message's
  ORCH-UNIT v1 header can supply a profile (`full` or `approved-unit-v1`).
- Repeated message IDs merge within a file, keeping the first position, time and model, all
  tool calls and the last complete usage. `tokens` sums input, cache writes, cache reads and
  output. A message without all four nonnegative integer counts increments `missing_usage`,
  contributes no tokens and prevents rewrite comparisons on either side.
- `by_previous_tool` assigns adjacent messages to the later message's group. It matches earlier
  tool calls to intervening results by ID. Buckets are `shell` (Bash), `read` (Read), `edit`
  (Edit or Write), `other`, `multiple` or `unknown` (no match).

`gaps` and `elapsed_seconds` count and sum nonnegative intervals between timestamps with time
zones. `gaps_over_300s` counts intervals strictly longer than 300 seconds. Even without valid
timing, `inferred_rewrites` counts pairs where the later message writes at least 80% and reads
less than 20% of the earlier message's positive total across all four token counts. `both`
counts overlaps. For example, after 100 tokens, 80 writes and 19 reads 301 seconds later count
as one overlap. This cannot prove cache expiry or isolate time spent running a tool.

## PR 7 approval preflight

Run the offline recorder tests and the real reviewer filesystem probe on Linux with Bubblewrap
and user namespaces available:

```sh
MZ_PR7_ISOLATION_PREFLIGHT=1 uv run pytest -q tests/eval_tools
```

The recorder checks the controller's stream output before returning the scripted selector reply.
The journal retains the original output and every reviewer attempt. The probe launches each
reviewer with a read-only copy of its input and confirms it cannot read the observer, selector,
journal or original workspace. The preflight also uses the Makefile's pinned mzeval version
from the local uv cache. It imports and stages the actual case, then a scripted local controller
uses the registered Bash hook to obtain guidance, both selector replies, and the observer result.
The case must pass in JUnit. The broker also requires a successful standalone Bash hash of the
current plan, matched to the controller's tool call after Approve and before approval is recorded.
The negative controls cover altered displays, incomplete citations, contradictory test oracles,
unrelated hash results and early writes. Disposable gate traces exercise direct resume, feedback
routing and re-presentation after a post-Approve edit. The preflight makes no model calls.

Run the named live case only during final shipment verification. Point `CLAUDE_CONFIG_DIR` at the
authorized eval account and `PR7_EVIDENCE` at a new absolute directory for the private journal.

```sh
bash tests/eval_tools/run_pr7_live.sh
```

The runner starts the controller and its native reviewers in one restricted filesystem namespace.
It runs the selector and observer in a separate namespace. The broker releases their results only
for matching controller tool calls in the recorded order. The fixture requires this runner.

## Hooks in an interactive Codex session

To install converted hooks for normal interactive sessions, use a fresh output directory:

```sh
.venv/bin/python -m mozg_pipelines.codex_hooks render mz-memory --output /tmp/mz-memory-codex
.venv/bin/python -m mozg_pipelines.codex_hooks install /tmp/mz-memory-codex
.venv/bin/python -m mozg_pipelines.codex_hooks doctor
```

Installation runs a paid delivery probe. Review the registered definitions through
Codex's normal `/hooks` interface. The installer owns only its own registrations
and keeps private package snapshots; removing the temporary render directory does
not break them. `uninstall mz-memory` removes those registrations. `doctor --live`
runs another paid probe. After a CLI version change, inspect compatibility and
reinstall as needed.

Converted memory hooks use the Codex curator backend. `MZ_MEMORY_COMPRESS=0` disables
maintenance; `MZ_CODEX_MEMORY_CURATOR_MODEL` selects its model. The curator uses an
isolated, bounded, tool-free structured-output session and the existing shared
operation validation. It does not implement Claude's dollar-cost cap.
