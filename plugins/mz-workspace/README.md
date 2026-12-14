<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/hero/mz-workspace.webp" alt="Mozg Workspace dependency graph with four connected repository folders" width="100%"></p>

# Mozg Workspace (`mz-workspace`)

Find out which repositories a change may affect before opening a patch. Mozg Workspace builds a dependency graph for independent Git checkouts in a shared directory. Ask what a repo depends on, who uses it, or how two repos connect. Each edge points to the files that support it, so you can verify a result before using it to plan work.

<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/gifs/mz-workspace.gif" alt="/workspace-init finds four checkouts, /workspace-scan draws package, api and kafka edges with the files that prove each one, and /workspace-query path traces web to billing-api" width="100%"></p>

## Install

```bash
claude plugin marketplace add DoctorMozg/claude-pipelines
claude plugin install mz-workspace
```

Run the skills in Claude Code or use the rendered Codex plugin. The local scripts require Python 3.11 or newer and Git on Linux or macOS.

## Quick start

Open your agent in the directory containing your checkouts. The workspace directory can be a plain folder.

1. Run `/mz-workspace:workspace-init` to discover repositories and add workspace guidance to the root `AGENTS.md` and `CLAUDE.md`. Review the generated `.mz/workspace.json`. Edit it to add repos, choose checkouts, or declare relationships.
1. Run `/mz-workspace:workspace-scan` to build the first graph.
1. Run `/mz-workspace:workspace-query consumers billing-api --transitive --require-fresh` before changing an API. Read the evidence for the callers you plan to update.

| Skill             | What it does                                                                                                                           |
| ----------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `workspace-init`  | Discovers independent checkouts and installs root agent guidance. Reruns preserve your inventory and refresh the managed instructions. |
| `workspace-scan`  | Refreshes the graph and uses read-only Haiku or Luna subagents to check each checkout for missing connections.                         |
| `workspace-query` | Finds dependencies, downstream consumers, and shortest paths, with evidence for each relationship.                                     |

## Example

Suppose `web` declares `billing-sdk` in its root `pyproject.toml`. The SDK uses `settings.BILLING_SERVICE_URL` in `src/billing_sdk/client.py`, and the `billing-api` checkout defines the `billing-api` service in `compose.yaml`. With all three checkouts in `.mz/workspace.json`, the scanner discovers both dependencies automatically.

```json
{
  "version": 1,
  "repositories": {
    "web": "apps/web",
    "billing-sdk": "packages/billing-sdk",
    "billing-api": "services/billing-api"
  },
  "relationships": []
}
```

Scan, then run `/mz-workspace:workspace-query path web billing-api --require-fresh`. The result follows `web → billing-sdk → billing-api` and reports the manifests for the package edge and the SDK source and Compose file for the API edge.

## What the graph covers

- **npm.** Root `package.json` names and regular, development, peer, and optional dependencies.
- **Python.** Root `pyproject.toml` names and static PEP 621 dependencies, including optional dependencies. Legacy Poetry dependencies and groups are also supported.
- **Git submodules.** A URL in `.gitmodules` creates a package edge when its repository slug uniquely matches an inventoried repo ID or checkout directory name.
- **HTTP.** Python references such as `settings.BILLING_SERVICE_URL` or `settings.BILLING_API_URL` can resolve to a unique repo or Compose service name. The scanner also matches internal URL literals, including Kubernetes service DNS names and Compose hostnames.
- **gRPC.** Python calls that instantiate a generated stub can match server-side registration of the same service. The scanner reads callable usage in application source and can use `.proto` declarations to resolve service identity.
- **Messaging and infrastructure.** Connection records capture supported publish and subscribe wiring, broker and cache connections, and logical database access. Each record names its protocol, resource, scope, and role. The snapshot keeps observations with one side and flows inside a single repo.
- **API contracts.** Supported OpenAPI and AsyncAPI files identify contract providers. Explicit spec references and supported checked-in client generation inputs link users to the spec repo.
- **Declared edges.** For dynamic or unsupported dependencies, add an `api`, `deployment`, or `package` relationship to the inventory. Give each declaration an evidence path relative to its source checkout.

Inventory paths are relative to the workspace root, with one checkout selected per repo. Edges point from the consumer to the provider. Check the consumer's dependency resolution when the runtime package version or source matters.

## CLI

Replace `<plugin>` with the installed plugin directory. Put `--root` before the command to select a workspace explicitly. Once initialized, the CLI also finds the nearest workspace inventory from a child checkout.

```sh
python3 "<plugin>/scripts/workspace.py" --root "/path/to/workspace" init
python3 "<plugin>/scripts/workspace.py" scan
python3 "<plugin>/scripts/workspace.py" query deps web
python3 "<plugin>/scripts/workspace.py" query consumers billing-api --transitive --require-fresh
python3 "<plugin>/scripts/workspace.py" query path web billing-api --json
python3 "<plugin>/scripts/workspace.py" query connections billing-api --direction incoming
python3 "<plugin>/scripts/workspace.py" query resource KAFKA_ACCOUNT_CREATED_TOPIC --protocol kafka
```

`deps` follows outgoing edges and `consumers` follows incoming edges. Both accept `--transitive`. `path` returns a shortest path by edge count. `--kind package`, `--kind api`, and `--kind deployment` filter the graph before traversal.

`connections REPO` lists detected roles for a repo, with evidence and matching peers. `resource NAME` lists all observations with that exact resource name. Use `--protocol`, `--scope`, or `--direction incoming|outgoing` to narrow either query. For messaging, publishes are outgoing and subscriptions are incoming. Repo dependency edges follow consumers to providers.

### Freshness and exit codes

Default queries read the saved graph without calling Git. They report freshness as `unchecked` and can return partial results with `status: incomplete`. Add `--require-fresh` to compare the inventory, current checkout revisions, and file fingerprints against the snapshot. The check catches additions, edits, and deletions of candidate files in the working tree. Strict queries return only diagnostics when the data is stale or incomplete.

Freshness describes the scanned inputs. Review conditional observations, missing peers, and unsupported client or deployment patterns in source before treating the result as a complete inventory.

| Code | Meaning                                                                                                                                                          |
| ---- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `0`  | Command completed. Check the status and issues in query output before relying on a result.                                                                       |
| `2`  | Invalid command or unusable inputs.                                                                                                                              |
| `3`  | A strict query found stale or incomplete data. A scan also uses this code for a coverage gap, a concurrent scan, or an input change detected before publication. |

A scan publishes the whole snapshot atomically. If it stops before publication, queries can still read the previous snapshot.
Run `scan` once after upgrading from snapshot format 1. The repository inventory still uses format 1.

## T3 Code

`/workspace-init`, `/workspace-query` and `/workspace-scan` work unchanged under T3 Code.

## Data and network

| Path                        | Role                                                                                                     |
| --------------------------- | -------------------------------------------------------------------------------------------------------- |
| `.mz/workspace.json`        | Editable repo inventory and declared edges. Commit it if your team shares the workspace setup.           |
| `.mz/workspace-graph.json`  | Generated local snapshot with revisions, input fingerprints, edges, evidence paths, and coverage issues. |
| `.mz/workspace-graph.lock`  | Local lock that serializes scan writers.                                                                 |
| `AGENTS.md` and `CLAUDE.md` | Workspace guidance that init adds to the root instruction files.                                         |

The scripts run locally without network calls. The agent hosting the skill may include command output in the conversation sent to its configured model provider.

## Support and license

Report bugs in [GitHub Issues](https://github.com/DoctorMozg/claude-pipelines/issues). [MIT](https://github.com/DoctorMozg/claude-pipelines/blob/master/LICENSE).
