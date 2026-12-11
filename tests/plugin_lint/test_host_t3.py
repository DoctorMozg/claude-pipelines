import re
from collections.abc import Callable

from .conftest import (
    PLUGINS_DIR,
    DocSet,
    ParsedDoc,
    PluginDoc,
    assert_no_violations,
    split_tool_list,
)

HOST_T3 = PLUGINS_DIR / "mz-base/shared/host-t3.md"
T3_TOOL = re.compile(r"mcp__t3-code__(?P<name>[a-z0-9_]+)")


def _catalog() -> set[str]:
    """Tool names host-t3.md lists in backticks, the only place plugins may take them from."""
    return set(re.findall(r"`([a-z0-9_]+)`", HOST_T3.read_text("utf-8")))


def _skill_text(doc: ParsedDoc) -> str:
    """SKILL.md plus every markdown file under the skill's folder."""
    folder = doc.doc.path.parent
    return "\n".join(path.read_text("utf-8") for path in sorted(folder.rglob("*.md")))


def _grants(tools: list[str], name: str) -> bool:
    full = f"mcp__t3-code__{name}"
    return full in tools or "mcp__t3-code__*" in tools


def _violations(
    parsed: tuple[ParsedDoc, ...], key: str, text_of: Callable[[ParsedDoc], str]
) -> list[str]:
    catalog = _catalog()
    found: list[str] = []
    for item in parsed:
        text = text_of(item)
        names = sorted(set(T3_TOOL.findall(text)))
        if not names:
            continue
        tools = split_tool_list(item.frontmatter.get(key))
        for name in names:
            if name not in catalog:
                found.append(
                    f"{item.doc.relative}: mcp__t3-code__{name} is not listed in host-t3.md"
                )
            if not _grants(tools, name):
                found.append(f"{item.doc.relative}: names mcp__t3-code__{name} but {key} lacks it")
        if "host-t3.md" not in text:
            found.append(f"{item.doc.relative}: uses T3 tools without pointing to host-t3.md")
    return found


class TestHostT3:
    def test_catalog_lists_the_tools_plugins_rely_on(self) -> None:
        # Guards the catalog parse: an empty set would let every name through as missing.
        assert {"send_to_user", "delegate_task", "html_render"} <= _catalog()

    def test_skills_grant_and_document_the_t3_tools_they_name(self, skills: DocSet) -> None:
        assert_no_violations(_violations(skills.parsed, "allowed-tools", _skill_text))

    def test_agents_grant_and_document_the_t3_tools_they_name(self, agents: DocSet) -> None:
        assert_no_violations(_violations(agents.parsed, "tools", lambda item: item.doc.body))

    def test_t3_stays_optional_in_the_shared_contract(self) -> None:
        text = HOST_T3.read_text("utf-8")
        assert "Outside T3" in text
        assert "never fail a run" in text

    def test_orchestrate_surfaces_codex_subagent_authorization_at_the_gate(self) -> None:
        host = HOST_T3.read_text("utf-8")
        providers = (
            PLUGINS_DIR / "mz-orchestrate/skills/orchestrate/phases/providers.md"
        ).read_text("utf-8")
        assert "## Native Subagents in Delegated Tasks" in host
        assert "I authorize native subagents (`spawn_agent`)" in host
        assert 'host-t3.md, "Codex worker subagent authorization"' in providers
        assert "AGENTS.md" in providers
        assert "gate.md" in providers


def test_detects_a_skill_missing_its_grant() -> None:
    body = "Call `mcp__t3-code__send_to_user` (see shared/host-t3.md).\n"
    path = PLUGINS_DIR / "mz-example/skills/example/SKILL.md"
    doc = PluginDoc(path=path, plugin="mz-example", frontmatter_text="", body=body)
    item = ParsedDoc(doc=doc, frontmatter={"allowed-tools": "Read"})
    found = _violations((item,), "allowed-tools", lambda parsed: parsed.doc.body)
    assert found == [
        "plugins/mz-example/skills/example/SKILL.md: "
        "names mcp__t3-code__send_to_user but allowed-tools lacks it"
    ]
