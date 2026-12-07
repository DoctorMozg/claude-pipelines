from .conftest import DocSet, assert_no_violations, split_tool_list

# Claude Code's Agent tool tells the model to do small work itself; without this override,
# headless runs of these skills dispatched no agents at all.
REQUIRED = (
    "### Agent dispatch\n\nYou are the orchestrator. The Agent tool's general advice, to do "
    "small work yourself and to skip spawning when in doubt, does not apply inside this skill"
)
FOREGROUND = "Dispatch in the foreground (`run_in_background: false`)"
# Unit runners report back as task notifications while a watchdog tracks their deadlines.
BACKGROUND_BY_DESIGN = frozenset({"mz-orchestrate/skills/orchestrate/SKILL.md"})


def test_orchestrator_skills_override_the_agent_tool_advice(skills: DocSet) -> None:
    violations = []
    for item in skills.parsed:
        if "Agent" not in split_tool_list(item.frontmatter.get("allowed-tools")):
            continue
        body, where = item.doc.body, item.doc.relative
        if REQUIRED not in body:
            violations.append(f"{where}: missing the Agent dispatch subsection")
        foreground = FOREGROUND in body
        if foreground == any(where.endswith(path) for path in BACKGROUND_BY_DESIGN):
            violations.append(f"{where}: foreground rule {'present' if foreground else 'missing'}")
    assert_no_violations(violations)
