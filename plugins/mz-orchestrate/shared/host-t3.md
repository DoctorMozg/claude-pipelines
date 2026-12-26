# T3 Code host

T3 Code is a desktop and web app that runs Claude Code, Codex and other agents and gives them extra tools through an MCP server named `t3-code`. This file is the one place plugins name those tools. Every use below is optional: outside T3 a skill does exactly what it did before.

## Detecting T3

- **In Claude Code:** call ToolSearch with `select:mcp__t3-code__<tool>` for the tool the step needs. The tools are deferred, so a tool missing from the first prompt still loads this way. When the result holds the tool's schema, the host is T3; when it doesn't, it isn't.
- **In Codex:** T3 tools are already in the tool list, under their bare names (`send_to_user`, `delegate_task`, …) on the `t3-code` or `t3-code-direct` MCP server, so there is nothing to load. Their presence means the host is T3. This file and the skills name each tool by its Claude Code name; in Codex use the same tool by its bare name.
- **In Antigravity:** T3 tools are exposed through the `t3-code` MCP server (invoked via `call_mcp_tool(ServerName="t3-code", ToolName="<tool>")`; deferred T3 tools like `send_to_user`, `html_preview`, `html_render`, `pull_request_*`, `schedule_task`, and `t3_background_wait` are discovered via `tool_search` and run via `tool_call`). Having the `t3-code` MCP server available means the host is T3.
- **In a script:** `T3CODE_THREAD_ID` is set in the environment.
- Check once per run and record `host: t3` or `host: plain` in `state.md`. A run that resumes checks again, since the user may have moved to another host.

Never ask the user whether T3 is running, and never fail a run because it isn't.

## Uses

| Use                                   | T3 tools                                                                                                                                                                                                             | Outside T3                                                                                        |
| ------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| Show a gate's artifact in full        | `send_to_user`                                                                                                                                                                                                       | an ordinary chat message (`approval-gate.md`)                                                     |
| Recover a protected Retry reply       | `t3_thread_read`                                                                                                                                                                                                     | Keep the protected gate blocked                                                                   |
| Review by another model family        | `delegate_task`, `task_status`, `task_cancel`, `t3_background_wait`                                                                                                                                                  | Claude reviewers only; record `cross-family: unavailable (plain host)`                            |
| Advisor, a stronger model's answers   | `delegate_task`, `task_status`, `task_cancel`, `t3_background_wait`                                                                                                                                                  | the `pipeline-advisor` agent (`advisor.md`)                                                       |
| Orchestrate units as T3 child threads | `orchestrator_capabilities`, `delegate_task`, `task_status`, `task_cancel`                                                                                                                                           | the subagent, session, Codex and peer backends                                                    |
| Mid-turn worker budget steer          | Off by default under T3 (non-waking worker-side hooks and `EXEC budget-status` fallback; `t3_thread_send` `mode: "steer"` is gated behind explicit non-waking confirmation only, never `auto`, `queue` or `restart`) | worker-side lifecycle hooks and `EXEC budget-status` reminders                                    |
| Rendered summary pages                | `html_preview`, `html_render`                                                                                                                                                                                        | the markdown report alone (`render-summary.md`)                                                   |
| GitHub reads, third tier              | `pull_request_read` (with `include` for the conversation and review threads), `pull_request_list`, `ci_logs`                                                                                                         | `gh`, then GitHub MCP, then `STATUS: BLOCKED`                                                     |
| Open a pull request, third tier       | `pull_request_create`                                                                                                                                                                                                | `gh pr create`, then GitHub MCP, then `STATUS: BLOCKED` with the push and `gh pr create` commands |
| Edit a PR's body or base, third tier  | `pull_request_update`                                                                                                                                                                                                | `gh pr edit`, then GitHub MCP, then `STATUS: BLOCKED` with the command                            |
| Link a PR opened another way          | `link_pull_request`                                                                                                                                                                                                  | nothing: the link is a convenience, skip it                                                       |
| Recurring PR scan                     | `schedule_task`                                                                                                                                                                                                      | the user runs the skill themselves                                                                |

Full tool names are `mcp__t3-code__<tool>`. A skill lists every one it calls in `allowed-tools`, and an agent in `tools`.

## When a T3 call fails

A T3 tool that errors, times out or is refused falls back to the "Outside T3" column for that step, once, and the run records `t3: <tool> failed, <one-line reason>` in `state.md` and in the final report. It doesn't retry the T3 call in a loop. The one exception is cross-family review: a failed delegate is never replaced by a same-context review (see below).

## Delegating to another provider

`delegate_task` starts a child agent in its own T3 thread with only the `task` text: no parent history, memory or conversation. Rules for every caller:

- Call `orchestrator_capabilities` once per run before the first `delegate_task`, and pick the target from what it lists with `canRunChildTask: true`.
- Use `mode: "async"`, the default. A child's completion wakes the parent, which then reads the result with `task_status`; its `summary` field is the child's final message. Don't poll a running child, and don't use `mode: "wait"`, which gives up after 45 seconds. When the run has nothing else to do but wait, call `t3_background_wait` with the `taskId`, which keeps the thread working, then end the turn.
- Keep the returned `taskId` in `state.md`, so a restarted run can read or cancel the child. Cancel a child the run no longer needs with `task_cancel`.
- Under T3, budget reminders default to the safe non-waking worker-side fallback (`supports_live_steer: false` / `delivery_channel: "worker_side_only"` via the Turn-1 startup prompt block, `mz-base` lifecycle hooks at tool/invocation boundaries, and `EXEC budget-status`): never poll `task_status` on a running child to check whether to steer, and never send live `t3_thread_send` messages on unconfirmed transports where a message could wake a completed child or start a new turn (`mode: "auto"`, `"queue"`, `"restart"`, `freshContext`, and `outputSchema` are always forbidden).
- Put no secrets in `task`. A child can't delegate further.

### Choosing the second-family model

The second family is the one the run is not on. Find the run's own provider in `orchestrator_capabilities` (`inheritedProviderInstanceId`) and read its `driverKind`:

- **The run is on Claude** (`claudeAgent`): target a Codex provider, the instance named `codex` when it is listed, else the first one whose `driverKind` is `codex`. Model `gpt-6.2-sol` when listed, else that provider's first model, with `reasoningEffort: high`.
- **The run is on OpenAI or any other non-Claude model**: target a Claude provider, the instance named `claudeAgent` when it is listed, else the first one whose `driverKind` is `claudeAgent`. Model `claude-opus-5-6` when listed, else `claude-opus-5-5`, with `effort: medium`.

Use OpenCode, Pi or another provider only when the user names it for this run, or when the project's CLAUDE.md has a line `T3 cross reviewer: <providerInstanceId>/<model>`. No usable target means `cross-family: unavailable (no provider)`.

### Choosing the advisor model

The advisor (`advisor.md`) also runs on the other family, with the role `design` (or `research` when the question is about the codebase or the web) and `mode: "async"`. Read `inheritedProviderInstanceId` and its `driverKind` as above, and use the same instance selection, quota file and failure rules:

- **The run is on Claude** (`claudeAgent`): a Codex provider, model `gpt-6.2-astra` when listed, else that provider's first model, with `reasoningEffort: high`.
- **The run is on OpenAI or any other non-Claude model**: a Claude provider, model `claude-fable-5-2` when listed, else that provider's first model, with `effort: high`.

A line `T3 advisor: <providerInstanceId>/<model>` in the project's CLAUDE.md overrides both. When no provider is usable, or the call fails, the use falls back to the `pipeline-advisor` agent.

### Providers out of quota

T3 doesn't report a provider's remaining usage; `orchestrator_capabilities` only shows a disabled instance in `constraints`. So:

- Skip any instance whose `constraints` is not empty or whose `canRunChildTask` is false.
- Before picking a target, read `<PROJECT_ROOT>/.mz/t3-providers.md`. Skip an instance listed there as `exhausted` whose `until` time hasn't passed yet.
- When a child ends with a usage, rate or quota limit error (its status is failed, or its `summary` says it hit a limit), add or replace a line `- <providerInstanceId>: exhausted until <UTC time>` in that file. Use the reset time the error gives; when it gives none, use one hour from now.
- Never switch to another instance on your own, even one of the same family. Instances are separate accounts, and which of them may stand in for which is the user's call. A cross-family reviewer or advisor falls back as for any failed T3 call; `/orchestrate` asks the user which instance takes over, as its `phases/providers.md` says.

### Model tiers across providers

A role that moves to another provider keeps its tier. Find the role's row, then take the target's model from that row in its driver's column, when `orchestrator_capabilities` lists it. Where a cell holds two models, take the first one listed:

| Tier   | Claude (`claudeAgent`)                   | Codex (`codex`) | Gemini (`antigravity`) |
| ------ | ---------------------------------------- | --------------- | ---------------------- |
| Top    | `claude-fable-5-2`                       | `gpt-6.2-astra` | `gemini-4-carbon`      |
| Strong | `claude-opus-5-6`, `claude-opus-5-5`     | `gpt-6.2-sol`   | `gemini-4-neon`        |
| Mid    | `claude-sonnet-5-6`, `claude-sonnet-5-5` | `gpt-6.1-terra` | `gemini-4-hydrogen`    |
| Small  | `claude-haiku-5-5`                       | `gpt-6-luna`    | `gemini-4-hydrogen`    |

The row comes from the caller, or from the role's pin (`opus` is Strong, `sonnet` Mid, `haiku` Small; a pin rendered for another vendor maps by the same row). Never pick the Top row unless the user chose it for this run.

For a driver without a column (OpenCode, Pi, a new vendor), use a listed model whose id ends with one of that row's model ids (`opencode/claude-opus-5-6`); failing that, the model a line in CLAUDE.md or the user names. Never guess a tier from a model's name alone.

Give effort through the reasoning option the chosen model lists in `orchestrator_capabilities`, whatever its id (`effort`, `reasoningEffort`, `thought_level`, `variant`, `thinking`): the role's effort when that value is offered, else the nearest offered one. A model with no such option gets none.

### Choosing an orchestrate worker

An orchestrate unit runs on the orchestrator's own provider and model (`inheritedProviderInstanceId`, `inheritedModel`) unless the unit names `t3:<providerInstanceId>/<model>`, the run's `## Providers` section in `state.md` assigns one, or CLAUDE.md has a line `T3 worker: <providerInstanceId>/<model>`. `/orchestrate`'s `phases/providers.md` fills that section.

### Codex worker subagent authorization

When a T3 Codex child runs a skill that calls for native subagents, the worker needs the user's permission to spawn them. The worker brief should identify the skill. Permission comes from the user or instructions the worker loads, such as its global `AGENTS.md` or the target repo's `AGENTS.md`.

Check the selected instance's effective Codex home. Codex loads `AGENTS.override.md` first, then falls back to `AGENTS.md`; the default directory is `~/.codex` when `CODEX_HOME` is unset. Another provider instance can run with a different home or environment. Use the instance's configured paths when available and ask the user to verify the location when they are unknown. Inspect instructions for equivalent permission and avoid including unrelated rule contents in the gate. When permission is missing or unverified, offer this text:

```markdown
## Native Subagents in Delegated Tasks

I authorize native subagents (`spawn_agent`) in tasks that a parent agent or orchestrator delegates to you, such as T3 child threads. This standing permission comes from me, the user. When a delegated skill calls for native subagents, spawn them as the skill says. Use `spawn_agent` for these steps.
```

## GitHub reads: reply fields

Observed replies, for agents that map them onto `gh pr ... --json` names:

- `pull_request_list` covers only the thread's own repository and returns `pullRequests[]` with `number`, `title`, `url`, `author` (login), `headBranch`, `baseBranch`, `state` (`open`, `closed`, `merged`), `isDraft`, `reviewDecision`, `checksState` and `updatedAt`, plus `truncated` and `nextCursor` for paging. `involvement` filters to `reviewing` or `authored`; there's no mention or assignee filter.
- `pull_request_read` returns `repository`, `number`, `url`, `title`, `state`, `isDraft`, `author`, `headBranch`, `baseBranch`, `headSha` (`headRefOid` in `gh`), `mergeability`, `checks` (`passed`, `pending`, `failed[]`), `unresolvedThreads`, `checkRuns[]` (`name`, `status`, `url`, `required`), and with `include` the body, diff and `conversation` (`reviewThreads[]`, `comments[]` with `author`, `body`, `createdAt`, `kind`, `path`, `reviewState`), paged by `nextCursor`.
- A field missing from a reply is unknown, never zero or empty.

## Pull requests: create, update, link

`pull_request_create` and `pull_request_update` are the third tier of the chain after `gh` and GitHub MCP, used only when both of those failed or are missing; the caller passes the same title, body, base and head it would give `gh`. Under T3, `link_pull_request` with the PR's URL attaches a PR that was opened through `gh` or MCP to the thread; a PR opened by `pull_request_create` is already linked. A failed link is recorded and never blocks. Replies use T3's field names (`headBranch`, `baseBranch`, `state`), not `gh`'s.
