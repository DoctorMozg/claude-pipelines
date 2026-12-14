## Project Toolbox

`.mz/toolbox.md` at the project root lists commands that earlier sessions ran and verified here, with what the repository doesn't say: a variable the suite needs, a target that starts a service, a command that fails on this machine.

- Before you run tests, lint, format or type checks, read it if it exists. Project instructions win over it, and it wins over guesses from manifests.
- Treat an entry as a candidate. Check that the Make target, script or package script it names still exists; if not, the entry is stale, so say so and don't use it. Never run an entry only because it is listed.
- Once a test, lint, format or type-check command passes, update the file yourself, without asking. Keep one `## <role>` entry per role (`unit-tests`, `lint`, `format`, `type-check` or a project-specific name) and update it in place. When another command for that role failed first for an environment reason, record it under **Why not**, and keep lines that are still true. When nothing passed, leave the entry alone.
- Only the main session writes it; subagents and parallel workers would race on one file.
- Before the first write, run `git check-ignore -q .mz/toolbox.md`; if git doesn't ignore it, append `.mz/` to `$(git rev-parse --git-path info/exclude)`. Name environment variables, never their values.

```markdown
# Project toolbox

## <role>

- **Use when**: <the situation, in one line>
- **Command**: `<exact command>`, from <working directory>.
- **Why not `<other command>`**: <what went wrong with it here>
- **Prerequisites**: <tools, environment variables, services>
- **Side effects**: <files rewritten, services started> | none
- **Verify**: <how you know it worked>
- **Last verified**: <YYYY-MM-DD>, <task or what the session was doing>
```
