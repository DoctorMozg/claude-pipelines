# Providers: Who Runs Workers, Reviews and Merges

Read by `phases/plan.md` Step 5 before it builds `gate.md`, and by `backends.md`, `review_groups.md`, `run.md` and `restack.md` when a child runs out of quota. Only under `host: t3`; on a plain host skip this file and write no `## Providers` section. It moves the run's heavy work off the orchestrator's own provider, so a run doesn't spend one account's quota on everything. Model choice, quota records and delegation rules come from `<PLUGIN_ROOT>/shared/host-t3.md`.

## Roles

| Role      | What it runs                                                                                                                           | Tier   | Effort   |
| --------- | -------------------------------------------------------------------------------------------------------------------------------------- | ------ | -------- |
| `workers` | every change unit's worker; `workers.<skill>` overrides it for one skill                                                               | Strong | `medium` |
| `reviews` | the grouped code review in `review_groups.md` and every `kind: review` unit (final review); accepts one target or a multi-vendor panel | Strong | `high`   |
| `merge`   | the merge-conflict resolver in `run.md` Step 4 and `restack.md`                                                                        | Strong | `medium` |

`<skill>` is `build`, `debug`, `polish` or `other` (any other skill of a change unit). A target is `<providerInstanceId>/<model>`; the model is the role's tier on that provider and the effort goes in that model's reasoning option, both as host-t3.md, "Model tiers across providers", says. Nothing here depends on which vendor the orchestrator runs on: "own family" below means the `driverKind` of `inheritedProviderInstanceId`. A unit's own `backend: t3:<providerInstanceId>/<model>` still wins over these roles.

## Step 1: Saved answers

When `state.md` already has a `## Providers` section with `workers`, `reviews` and `merge` lines (a resumed run, or the gate shown again after feedback), use it and skip to Step 5.

## Step 2: Usable providers

Call `orchestrator_capabilities` (once per run; backends.md reuses the result). A provider instance is usable when `canRunChildTask` is true, `constraints` is empty and `<PROJECT_ROOT>/.mz/t3-providers.md` doesn't hold it as exhausted. Group the usable instances into families by `driverKind` and name each family by its instance's `displayName`. A family is offered in the questionnaire when its role model resolves to a tier model (a column of the tier table, or a listed model whose id ends with a tier model's id, as OpenCode lists them); any other family is reachable through a CLAUDE.md line or a typed answer.

For each family, its candidate instance is `inheritedProviderInstanceId` when it is the own family, else the instance whose id equals its `driverKind`, else the first listed. Instances are separate accounts; offer other instances only through the typed answer.

## Step 3: Defaults

- `workers`: the CLAUDE.md line `T3 worker: <providerInstanceId>/<model>`, else the orchestrator's own instance and the Strong model of its family.
- `workers.<skill>`: the CLAUDE.md line `T3 worker <skill>: <providerInstanceId>/<model>`; without one there is no override.
- `reviews`: the CLAUDE.md line `T3 reviewer: <target>[, <target> ...]` (one target or a comma-separated multi-vendor list of `<providerInstanceId>/<model>` targets, deduplicated), else a family other than the `workers` family. Prefer one that isn't the own family either, so the orchestrator's account is spent last; take the own family only when no other is usable. Among equals, keep the order `orchestrator_capabilities` lists them in.
- `merge`: the CLAUDE.md line `T3 merger: <providerInstanceId>/<model>`, else the same target as `workers`.

A target from CLAUDE.md that isn't usable is dropped with a note in `state.md`, and the next default applies.

## Step 4: Ask

In automatic mode, use the saved authorized targets or the defaults and skip the selector. Unattended, a refused question or no answer also keeps the defaults. Record `- asked: no (defaults)` when defaults are kept and go to Step 5.

Otherwise ask the user three questions at once (AskUserQuestion). Each option label is `<family> · <model>`, the default comes first with ` (default)` appended, and only offered families appear. With more families than fit (four options, three when **Per skill** is shown), keep the default, then other families before the own family, in listing order:

- **Workers** (header `Workers`): the families, plus **Per skill** — choose a provider for each skill — when the DAG's change units use at least two skills.
- **Reviews** (header `Reviews`, `multiSelect: true`): the families; selecting two or more combines multiple agent vendors into a parallel review panel.
- **Merges** (header `Merges`): the families; the default reads `Same as workers` when it is.

A typed answer names a family or a `<providerInstanceId>/<model>`; for **Reviews** it may list multiple families or `<providerInstanceId>/<model>` targets separated by commas or `+` (such as `codex, antigravity` or `claude + gemini`) to combine vendors. Check each named target against Step 2's listing and ask again once when any isn't usable. **Per skill** opens a second call with one question per skill the change units use (at most 4), the families as options and the workers answer as default. Record `- asked: yes`.

## Step 5: Record and show

Write the section in `state.md`, one line per role, with the effort:

```markdown
## Providers
- workers: codex/gpt-6.2-sol (reasoningEffort medium)
- workers.debug: antigravity/gemini-4-neon (thought_level medium)
- reviews: codex/gpt-6.2-sol (reasoningEffort high), antigravity/gemini-4-neon (thought_level high)
- merge: codex/gpt-6.2-sol (reasoningEffort medium)
- asked: yes
```

A single-vendor review lists one target on `- reviews:`; a multi-vendor review panel lists two or more targets separated by `, `.

`gate.md` gets a line under `Delivery:`: `Providers: workers <target> · reviews <target(s)> · merge <target>` (plus each override), then `Reply "<role> <family or instance/model>", such as "reviews claude, gemini" or "workers.debug gemini", to change one.` DAG_VIEW shows the same lines in the page header.

For skill-backed T3 change units that require native subagents, resolve each unit's effective worker target, including its explicit backend and any per-skill override. Check each selected Codex instance once per target repository as described in host-t3.md, "Codex worker subagent authorization". Look for equivalent permission in the instance's effective global instructions and the repository's `AGENTS.md` instructions at the planned checkout revision. Count repository instructions only if they will be present in the child's worktree. If permission is missing or the instance's instructions cannot be verified, name the affected instance and repository in `gate.md` and include the suggested text from that section once. This is an advisory note. Leave instruction files to the user and keep the normal gate options.

## Quota fallback

When a worker, review or merge child ends on a usage, rate or quota limit, record the instance in `.mz/t3-providers.md` as host-t3.md says, then find who takes its work (for a multi-vendor `reviews` panel, only the exhausted vendor's review slot enters quota fallback; the remaining vendors in the panel continue running independently):

1. Query persisted scoped authorizations first via `EXEC provider-fallback-resolve --request <path>` (`from_provider`, `role`, `review_id`, `unit_id`, `shipment_id`, optional `primary_available`), and check any saved `- fallback: <instance> -> <target>` line in `## Providers`. Supported scopes are `review` (single review round/unit), `unit` (single unit), `shipment` (all work in one shipment), `until_available` (active while the primary provider remains unavailable and `now < expires_at`, retiring automatically once `primary_available: true` or expired) and `run` (run-wide until `expires_at` or run completion), resolved in specificity order (`review > unit > shipment > until_available > run`). Expired authorizations never match.
1. In automatic mode, if no non-expired authorized fallback matches, take the Wait path without asking and continue independent work. In an interactive run without a matching fallback, ask the user (AskUserQuestion; consolidating with any other pending operational gate at the same shipment revision via `EXEC gate-consolidate` while preserving distinct required approvals): "`<instance>` is out of quota until <time>. What should take its work, and for what scope (`review`, `unit`, `shipment`, `until_available` or `run`)?" Options: up to three usable instances, each as `<instance> · <tier-mapped model>`, and **Wait** — hold its units until <time>. Persist the user's authorization and its `expires_at` (the quota reset time when known) in `execution.json` via `EXEC provider-fallback-authorize --request <path>` and mirror a `- fallback: <instance> -> <target> (scope=<scope>, expires=<ISO time or none>)` line under `## Providers`.
1. **Wait**, unattended, or no answer: the units bound for that instance stay `pending` until the time passes and are skipped at dispatch until then; others keep running. When nothing else can run, set `Status: blocked` with `quota: <instance> until <time>` and stop. A merge can't wait: `integrate.sh abort` the integration worktree and go to run.md Step 5 with reason `merge conflict, merger out of quota`.
