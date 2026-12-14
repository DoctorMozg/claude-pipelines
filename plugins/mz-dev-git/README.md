<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/hero/mz-dev-git.webp" alt="Mozg Git Review: multi-lens code review" width="100%"></p>

# Mozg Git Review (`mz-dev-git`)

mz-dev-git adds three skills to Claude Code: a deep review of your local branch, a deep review of a GitHub pull request, and a ranked triage of the PRs that need your attention. Each review fans out to six parallel lenses (bugs, security, architecture, performance, maintainability, over-engineering) plus a blind adversarial pass, and ends in a severity-labeled report with a pass/fail verdict. It's for developers who want a thorough read before they push, and for reviewers who juggle PRs across several repositories.

<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/gifs/review-branch.gif" alt="/review-branch fans six lens agents out from the diff, then three blindfolded reviewers see only the raw diff, and one report ends with a verdict" width="100%"></p>

**Works in:** Claude Code and Cowork. The skills dispatch agents, and claude.ai chat loads skills without their agents, so the pipelines don't run there.

## Installation

```bash
claude plugin marketplace add DoctorMozg/claude-pipelines
claude plugin install mz-dev-git
```

Installing `mz-dev-git` also installs [mz-base](https://github.com/DoctorMozg/claude-pipelines/tree/master/plugins/mz-base), its dependency. Disabling `mz-base` disables `mz-dev-git`.

## Requirements

- `git` for the two review skills.
- For the GitHub skills, either the `gh` CLI signed in or a GitHub MCP server in the session. The agents try them in that order.
- `/github-review-pr` must run inside a clone of the PR's repository, meaning one with a remote that names `owner/repo`. Otherwise the agent stops and asks you to run it from one.

## Skills

Plugin skills are also available under their namespaced names, such as `/mz-dev-git:review-branch`.

### `/review-branch`: branch review

Reviews every change on the current branch against a base branch (default `main`). It stops if you're on `main` or `master`, since there is nothing to diff.

```text
/review-branch              # compare against main
/review-branch develop      # compare against develop
```

`branch-reviewer` walks each changed file and runs six lenses in parallel with full repo context. It then runs a blind audit: three `pipeline-blind-reviewer` instances (production reliability, security, ops/SRE) receive only the raw diff and surface "Blind Spots" the first wave missed. Alongside them, a question review asks up to eight questions about the branch's non-obvious choices ("why a hand-rolled retry loop instead of the existing helper?"), another agent answers them from the code, git history and design records, and the questioner grades each answer as sound, unclear or not optimal. A branch in an unfamiliar domain also gets a web research pass. The report is saved to `.mz/reviews/`.

**Pipeline**: branch-info-collector gathers git metadata and prior review reports. Optional web research comes next, then 6 code-lens agents in parallel, then 3 blinded researchers and the design questioner, the answer and grade passes, and finally the consolidated report.

### `/github-review-pr`: pull request review

Reviews a GitHub PR given as a URL or `owner/repo#number`. It reads the metadata, diff, review threads and comments, checks the code out in a temporary worktree, and runs the same analysis as `/review-branch` there.

```text
/github-review-pr https://github.com/owner/repo/pull/123
/github-review-pr owner/repo#123
```

Findings are cross-referenced with what reviewers and bots such as Copilot and CodeQL already said. Each one lands under New Issues or Previously Reported (Still Open, Addressed With Reply, Resolved Silently, Outdated). Threads marked resolved without a reply are re-checked against the code.

The review is skipped, with the reason written to the report, when the PR is closed, merged, a draft, empty, authored by you (unless you ask explicitly), or already approved by you.

**Pipeline**: github-pr-reviewer gathers the PR data, builds the map of existing concerns and sets up the worktree. branch-reviewer then fans out on the worktree, the findings are cross-referenced, and the report carries the verdict, the Critical-finding count, and the Blind Spots and Design Questions sections from branch-reviewer.

### `/github-scan-prs`: PR triage

Scans GitHub repositories for PRs that need your attention: review requested, mentioned, assigned, or your own PRs with changes requested. It scores every PR it finds and ranks them into three tiers. Tier 1 is directly asked and unanswered, Tier 2 is review or action requested, Tier 3 is informational. Within a tier, complexity and age set the order.

```text
/github-scan-prs                              # current repo only
/github-scan-prs owner/repo1, owner/repo2     # explicit list
```

The scan reads metadata and counts, never diff content, and doesn't review code. For any PR in the report, run `/github-review-pr` separately.

**Pipeline**: github-pr-scanner dispatches github-pr-data-fetcher (multi-repo PR list, dedup, zero-result smoke tests), then one github-pr-info-scorer per PR (haiku, parallel waves of up to 6), and writes the tier-ranked report to `.mz/reviews/`.

## Reading the report

Every finding carries one label: `Critical:`, `Nit:`, `Optional:` or `FYI:`. A new finding becomes `Critical:` only when its confidence is 80 or higher and two independent signals agree, either two lenses or a lens plus a matching blind-audit finding. Findings that only the blind audit raised are capped at `Optional:` or `FYI:` and listed under Blind Spots. Question review is the one exception to the two-signal rule: a choice graded *not optimal* is `Critical:` on its own when the grader names a better alternative, what the current choice costs and a `file:line`. An answer that only lacks a recorded reason stays at `Optional:`. Both are listed under Design Questions.

The verdict line is `VERDICT: PASS` when there are no `Critical:` findings and every required isolated review completed in a qualified runtime, `VERDICT: FAIL` when there are critical findings. An unavailable mandatory review leaves the gate blocked.

The blind and question-review passes use new instances and explicitly allowed inputs under the [review isolation contract](shared/review-isolation.md). Startup instruction omission alone does not exclude later rules or hook context, so the runtime must be qualified. Independent reviews finish before isolation failures are reported, and a report with an unavailable mandatory review is marked incomplete.

## Agents

The skills dispatch these agents. Claude can also pick up the three orchestrators directly, since their descriptions say when to use them. The rest are pipeline-only and never user-triggered.

| Agent                         | Model  | Role                                                                                             |
| ----------------------------- | ------ | ------------------------------------------------------------------------------------------------ |
| **branch-reviewer**           | opus   | Top-level orchestrator. Walks each changed file, fans out 6 code-lens agents, merges findings    |
| **branch-info-collector**     | haiku  | Pipeline collector: runs git metadata commands and scans for prior review reports                |
| **github-pr-reviewer**        | opus   | Top-level PR orchestrator. Sets up a temp PR worktree, dispatches branch-reviewer, writes report |
| **github-pr-scanner**         | sonnet | Multi-repo PR triage orchestrator. Fans out github-pr-info-scorer per PR, produces tier ranking  |
| **github-pr-data-fetcher**    | haiku  | Pipeline collector: bulk PR list, dedup and zero-result smoke tests across multiple repos        |
| **github-pr-info-scorer**     | haiku  | Per-PR scorer: lightweight metadata, complexity and answered/unanswered classification           |
| **code-lens-bugs**            | sonnet | Pipeline lens: logic errors, off-by-one, null access, races, resource leaks                      |
| **code-lens-security**        | sonnet | Pipeline lens: injection, auth bypass, secret exposure, SSRF, IDOR, weak crypto                  |
| **code-lens-architecture**    | sonnet | Pipeline lens: SOLID violations, coupling, layering, pattern drift, god classes                  |
| **code-lens-performance**     | sonnet | Pipeline lens: N+1, blocking I/O in async, missing indexes, O(n²) hot paths                      |
| **code-lens-maintainability** | sonnet | Pipeline lens: unclear naming, complexity, magic values, dead code, duplication                  |

## Cross-plugin dispatch

`branch-reviewer` dispatches `pipeline-web-researcher`, `pipeline-blind-reviewer`, `code-lens-over-engineering`, `pipeline-design-questioner` and `pipeline-design-answerer`. `github-pr-reviewer` dispatches `pipeline-web-researcher`. Those five agents live in `mz-base` because skills in other plugins dispatch them too. Claude Code resolves agent names across all loaded plugins, and the manifest declares `mz-base` as a dependency, so it installs with `mz-dev-git`.

## T3 Code

Everything here is optional and happens only when the session runs in T3 Code, including this plugin installed in Codex under T3, and anywhere else nothing changes.

- `/review-branch` adds one reviewer from the other model family, Codex when the run is on Claude and Claude Opus when it is on OpenAI. The reviewer runs next to `branch-reviewer`, reads the same diff through the three blinded roles, and changes no file. Its findings go in a `## Cross-family review` section of the report. They corroborate a matching row or count as `Optional:` at most, and they never change the verdict. When it fails, the section says so and the run goes on. Passing `reviewer-family:claude` skips it. For a different reviewer, add `T3 cross reviewer: <provider>/<model>` to your project's `CLAUDE.md`. Once a provider hits its usage limit, it is skipped until its reset time, recorded in `.mz/t3-providers.md`.
- `/review-branch`, `/github-review-pr` and `/github-scan-prs` render a one-screen summary page of the report in the thread, while the markdown report stays the source of truth.
- The four GitHub agents (`github-pr-scanner`, `github-pr-data-fetcher`, `github-pr-info-scorer`, `github-pr-reviewer`) get a third read-only tier. When `gh` and a GitHub MCP server both fail, they read PRs through T3's `pull_request_read` and `pull_request_list`, and only then report `STATUS: BLOCKED`. T3's listing covers only the repository of the T3 thread and has no mention or assignee filter, so the scan lists what it could not cover.
- After a finished scan, `/github-scan-prs` offers to run it on weekdays at a time you pick, as a T3 scheduled task. It creates the schedule only on an explicit yes, and never in an unattended run.

## Data and network

The plugin runs inside your Claude session and has no server of its own. As in any session, the code and PR text Claude reads goes to the model you use there. Beyond that:

- **`/review-branch` works on local git only.** It reads branch metadata, the diff against the base and the changed files. It makes no GitHub calls and never fetches or pushes. Its only outside access is the web research below.
- **`/github-review-pr` fetches the PR head and the base branch from your git remote** and checks the PR out into a temporary worktree at `<project>/.claude/worktrees/pr-<number>-<random>`, inside your project. The checkout is detached, so no local branch is created or moved. `github-pr-reviewer` removes the worktree (`git worktree remove --force`, then `git worktree prune`) before it returns, including when it stops with an error. After the agent returns, the skill removes any `pr-<number>-*` worktree left behind by a crash or turn limit. Reports are never written into the worktree.
- **GitHub access.** `/github-scan-prs`, `/github-review-pr` and their agents query GitHub with `gh`. If a `gh` call fails, they try a GitHub MCP server in your session. No skill or agent reads a token itself.
  - The scan reads your login, the PRs in the repos you name that match review-requested, assigned, mentioned or authored by you, and per PR the title, author, labels, dates, draft flag, review decision, file paths, line counts, reviews and comment text. It does not read diff content.
  - The review reads your login, the PR title, description, labels and state, the full diff, reviews, inline and issue comments, review-thread resolution state, and the title and state of issues the PR links with `Fixes #N` or `Closes #N`.
- **No agent writes to GitHub.** Nothing in the agent or skill files posts a comment, submits a review, applies a label or changes a PR. The one GraphQL call is a read query, and results go only to local reports. The agents' MCP access is a `mcp__github__*` wildcard, so the allowlist doesn't itself block a write tool. No prompt calls one.
- **Web research uses Claude Code's WebSearch and WebFetch.** `branch-reviewer` and `github-pr-reviewer` have both tools. They use them, directly or through mz-base's `pipeline-web-researcher`, when the change touches an unfamiliar domain. The three blinded reviewers (mz-base's `pipeline-blind-reviewer`, dispatched on every review) have the same tools. Claude picks the queries and pages. The prompts steer agents toward official docs and away from Stack Overflow, forums and undated blogs, which is guidance rather than a network filter. The scan agents, the collector and the five code-lens agents have no web tools.
- **Reports and state stay in your project.** Reports go to `.mz/reviews/`, task state and working files to `.mz/task/<task_name>/`. The working files include a copy of the branch diff. The plugin ships no hooks and no telemetry, and nothing is sent to the author.
- **Under T3 Code, `/review-branch` can send your diff to another provider.** The extra reviewer receives the branch diff (or, for a large one, the command and SHAs to read it from your checkout) and runs under another installed agent's own account and provider (OpenAI for Codex). `reviewer-family:claude` turns it off. T3's PR tools only read, and the T3 tools are a local MCP server. The summary pages are written as `summary.html` in `.mz/task/<task_name>/`.

## Support

- Issues: https://github.com/DoctorMozg/claude-pipelines/issues
- Email: drmozg@gmail.com
- Privacy: [PRIVACY.md](https://github.com/DoctorMozg/claude-pipelines/blob/master/PRIVACY.md)

## License

[MIT](https://github.com/DoctorMozg/claude-pipelines/blob/master/LICENSE)
