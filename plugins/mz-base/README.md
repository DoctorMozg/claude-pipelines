<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/hero/mz-base.webp" alt="Mozg Base: everyday dev foundations" width="100%"></p>

# Mozg Base (`mz-base`)

mz-base is the foundation plugin of the mozg-pipelines marketplace. It ships eight agents (a code reviewer, a technical writer, two researchers, a blind adversarial reviewer, an over-engineering lens, and a design questioner and answerer) and two skills. One drafts new skills for a plugin. The other routes a task to the right skill across the `mz-*` plugins. It's for developers who want a reviewer, a researcher or a doc writer on call, and for users of other mozg plugins, whose skills dispatch these agents.

<p align="center"><img src="https://raw.githubusercontent.com/DoctorMozg/claude-pipelines/master/assets/gifs/mz-base.gif" alt="/construct-skill writes a plugin skill test-first: failures logged in red.md, skill written against them, checklist passed, then you approve it" width="100%"></p>

**Works in:** Claude Code and Cowork. claude.ai chat loads skills without their agents: `/using-mozg-pipelines` dispatches none, but `/construct-skill` can dispatch a subagent, and the eight agents aren't available there.

## Installation

```bash
claude plugin marketplace add DoctorMozg/claude-pipelines
claude plugin install mz-base
```

## Skills

```text
/construct-skill <skill name or intent>
/using-mozg-pipelines [task description]
```

### `/construct-skill`: Skill Authoring Helper

Drafts a new skill for a plugin in a marketplace repo, following the repo's skill guidelines. Walks you through the description, anatomy, state, approval gates and the pre-publish checklist in a RED/GREEN/REFACTOR loop. It needs a checkout that has `.claude-plugin/marketplace.json` and a `plugins/` directory. It doesn't write `.claude/skills` skills or review existing ones.

### `/using-mozg-pipelines`: Routing Map

Maps natural-language task phrases to the right skill across all `mz-*` plugins. It runs when you ask "which skill fits", "route this" or "what plugins do I have".

The `/init-rules` skill moved to the separate mz-rules plugin.

## Agents

You can invoke `code-reviewer`, `technical-writer` and `pipeline-web-researcher` directly. `pipeline-web-researcher`, `pipeline-researcher`, `code-lens-over-engineering`, `code-lens-architecture`, `pipeline-design-questioner`, `pipeline-design-answerer` and `pipeline-advisor` live here because skills in several plugins dispatch them.

| Agent                          | Purpose                                                                                                                                                                                                                                                                                        |
| ------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **code-reviewer**              | Reviews code changes for bugs, security vulnerabilities, performance issues, and maintainability                                                                                                                                                                                               |
| **technical-writer**           | Creates and improves technical documentation grounded in actual code                                                                                                                                                                                                                           |
| **pipeline-researcher**        | Pipeline-only. Codebase exploration and domain research for planning and review pipelines such as `/build`, `/debug`, `/audit`, the governance skills `/govern`, `/gov-program` and `/gov-validate`, and the `branch-reviewer` agent                                                           |
| **pipeline-web-researcher**    | Sourced web research on a technical question, such as a version change or a tool comparison. Also dispatched by `/deep-research`, `/combine`, `/ask`, `/naturalize` and the branch and PR reviewers                                                                                            |
| **code-lens-over-engineering** | Pipeline-only. Flags code that should not exist or should be smaller. Dispatched by branch-reviewer and the build, debug, polish and optimize skills                                                                                                                                           |
| **code-lens-architecture**     | Pipeline-only. Flags god classes, mixed layers, tight coupling and SOLID breaks. Dispatched by branch-reviewer and, for structural changes, the build and polish skills                                                                                                                        |
| **pipeline-design-questioner** | Pipeline-only. Asks why a change made its non-obvious choices, then grades the answers as sound, unclear or not optimal. Question review in branch-reviewer, `/audit`, `/build`, `/debug` and `/polish`                                                                                        |
| **pipeline-design-answerer**   | Pipeline-only. Answers the design questions from the code, the coder's `decisions.md`, git history and design docs, citing a source or saying none is recorded                                                                                                                                 |
| **pipeline-blind-reviewer**    | Pipeline-only. Independent adversarial Wave B review from explicit evidence, without author rationale or other reviewers' findings.                                                                                                                                                            |
| **pipeline-advisor**           | Pipeline-only. Answers a planning skill's open questions or gives guidance from a compact context packet, on Fable at high effort, read-only. Consulted by `/build`, `/debug`, `/polish`, `/optimize`, `/orchestrate-plan`, `/govern`, `/gov-program`, `/design-document` and `/deep-research` |

`pipeline-blind-reviewer` is a separate read-only role for the adversarial Wave B in branch review and deep audit. It receives the diff or scoped files without author rationale or the other reviewers' findings. Ordinary `pipeline-researcher` calls retain their normal context.

Independent and source-bound reviewers follow the shared [review isolation contract](shared/review-isolation.md). They start fresh with explicit inputs and no persistent agent memory. Startup omission alone does not prevent nested rules or hook context from loading. The orchestrator must qualify the execution path or report the review unavailable, finish independent reviews, and block any mandatory gate that lacks its review. Codex exports retain these requirements; fresh history does not itself omit ambient instructions.

For local branch review (`/review-branch`) and GitHub PR workflows (`/github-review-pr`, `/github-scan-prs`) plus their lens agents and PR collectors, see [`mz-dev-git`](https://github.com/DoctorMozg/claude-pipelines/tree/master/plugins/mz-dev-git).

## T3 Code

T3 Code is a desktop and web app that runs Claude Code, Codex and other agents and adds tools through a local MCP server. Everything here is optional and happens only when the session runs in T3 Code, including this plugin installed in Codex under T3, and anywhere else nothing changes.

- `/construct-skill` shows its draft at the approval gate through T3's `send_to_user` tool instead of a plain chat message. The Approve/Reject selector is unchanged, and a draft over 4000 characters goes out as the short summary line plus the draft's path.
- `pipeline-advisor` is the advisor agent the planning skills consult (on Fable, effort high, at most 8 turns, read-only). Under T3 the skills ask a model of the other family instead (see `shared/advisor.md`).
- The `shared/` folder holds the T3 rules the other mozg plugins read: how to detect T3, how to pick a reviewer from another model family, and how to render a summary page. Their behavior is described in the READMEs of the plugins that use them.

## Data and network

mz-base has no hooks or MCP servers. Skills call its shared scripts when needed; an isolation fallback may use a separately qualified reviewer process under your normal permissions. Nothing is sent to the author: no telemetry, no analytics, no crash reports.

What gets written, and where:

- `/construct-skill` keeps task state (`state.md`) and a failure log (`red.md`) under `.mz/task/<task_name>/` in the project root, and appends a record of its approval gate to `.mz/journal.md`.
- `/construct-skill` writes the draft skill into `plugins/<plugin>/skills/<name>/` of your checkout before you approve it. Approve keeps the files. Reject moves the draft to `.mz/task/<task_name>/rejected_draft`, or names the directory if the move is refused. It refuses to overwrite an existing skill directory and doesn't create a plugin directory.
- `/construct-skill` runs local checks such as `claude plugin validate`, `pre-commit` and `make test`. The only shell command the skill pre-approves is `claude plugin validate`. The others follow your normal permission settings.
- `technical-writer` creates and edits documentation files in your project as part of the task you give it. It has no approval step of its own, though it asks before writing when the audience, scope or source of truth is unclear. It can run Bash to compile or run the snippets it documents, but only snippets that work offline without credentials. It never reads API keys, tokens or `.env` files.
- `code-lens-over-engineering` writes one findings file, at the path the dispatching skill gives it.
- `pipeline-design-questioner` writes its questions, rubric and grades, and `pipeline-design-answerer` its answers, to the paths the dispatching skill gives them. The answerer runs Bash for read-only `git log`, `git blame` and `git show` only.
- `code-reviewer` reads your code and has Bash access. It has no Write or Edit tool and returns its report in the reply.
- `pipeline-researcher`, `pipeline-web-researcher` and `pipeline-blind-reviewer` are read-only: no Write, Edit or Bash. They return findings in their reply, and the dispatching skill decides what to save.
- `/using-mozg-pipelines` has no write tool. It reads its routing table and asks questions.
- The `shared/` folder is plain markdown reference files that skills read.

What goes over the network:

- `pipeline-web-researcher`, `pipeline-researcher`, `pipeline-blind-reviewer` and `technical-writer` use Claude Code's WebSearch and WebFetch tools. They search the web and fetch the pages Claude picks for your question.
- No other mz-base agent or skill has a web tool.
- As in any Claude Code session, your prompts and the files Claude reads go to the model you use, under your own account. See PRIVACY.md below.

## Support

- Issues: <https://github.com/DoctorMozg/claude-pipelines/issues>
- Email: drmozg@gmail.com
- Privacy: [PRIVACY.md](https://github.com/DoctorMozg/claude-pipelines/blob/master/PRIVACY.md) lists what stays on your machine and what each plugin sends out.

## License

[MIT](https://github.com/DoctorMozg/claude-pipelines/blob/master/LICENSE)
