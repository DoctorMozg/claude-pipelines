from pathlib import Path

import pytest
import yaml

from mozg_pipelines.antigravity_rendering import (
    AntigravityPackageSpec,
    render_antigravity_package,
)
from mozg_pipelines.inventory import (
    build_antigravity_package_spec,
    discover_packages,
    load_migration_plan,
)
from mozg_pipelines.models import (
    ArgumentBinding,
    Catalog,
    ModelEffortPolicy,
    ProgressBackend,
    Provider,
    ProviderPolicy,
    ReasoningEffort,
    RoleSpec,
    SkillSpec,
)
from mozg_pipelines.render_common import RenderError, RenderFailure
from tests.mz_base.test_question_review import assert_review_inputs

REPO_ROOT = Path(__file__).resolve().parents[2]
PLAN_PATH = REPO_ROOT / "data/antigravity_migration.toml"


def _parse_frontmatter(path: Path) -> tuple[dict[str, object], str]:
    raw = path.read_text(encoding="utf-8")
    assert raw.startswith("---\n")
    end = raw.index("\n---\n", 4)
    header = yaml.safe_load(raw[4:end])
    assert isinstance(header, dict)
    return header, raw[end + 5 :]


def test_question_review_inputs(tmp_path: Path) -> None:
    plan = load_migration_plan(PLAN_PATH)
    package = next(
        item for item in discover_packages(plan, REPO_ROOT) if item.plan.name == "mz-base"
    )
    target = tmp_path / "mz-base"
    render_antigravity_package(build_antigravity_package_spec(package, REPO_ROOT, target))
    assert_review_inputs(target, target / "agents", "${PLUGIN_ROOT}")


def test_agent_frontmatter_mapping_isolation_mcp_and_subagent_targets(tmp_path: Path) -> None:
    plan = load_migration_plan(PLAN_PATH)
    by_name = {pkg.plan.name: pkg for pkg in discover_packages(plan, REPO_ROOT)}

    dev_pipe = tmp_path / "mz-dev-pipe"
    render_antigravity_package(
        build_antigravity_package_spec(by_name["mz-dev-pipe"], REPO_ROOT, dev_pipe)
    )
    rev_fm, rev_body = _parse_frontmatter(dev_pipe / "agents/pipeline-code-reviewer.md")
    assert rev_fm["model"] == "pro"
    assert rev_fm["mainAgent"] is False
    assert rev_fm["subagent"] is True
    assert rev_fm["inheritCustomizations"] is False
    assert rev_fm["inheritMcp"] is False
    assert rev_fm["commandExecutionPolicy"] == "sandbox"
    assert rev_fm["tools"] == ["read_file", "run_command", "manage_task"]
    assert "## Required review isolation" in rev_body

    coder_fm, coder_body = _parse_frontmatter(dev_pipe / "agents/pipeline-coder.md")
    assert coder_fm["commandExecutionPolicy"] == "auto"
    assert coder_fm["inheritCustomizations"] is True
    assert ".mz/agent-memory" in coder_body
    assert ".claude/agent-memory" not in coder_body

    dev_git = tmp_path / "mz-dev-git"
    render_antigravity_package(
        build_antigravity_package_spec(by_name["mz-dev-git"], REPO_ROOT, dev_git)
    )
    pr_fm, pr_body = _parse_frontmatter(dev_git / "agents/github-pr-reviewer.md")
    assert pr_fm["inheritMcp"] is True
    assert pr_fm["mainAgent"] is True
    tools = pr_fm["tools"]
    assert isinstance(tools, list)
    assert "call_mcp_tool" in tools
    assert "invoke_subagent" in tools
    assert "send_message" in tools
    assert "## Allowed subagent targets" in pr_body
    assert "branch-reviewer" in pr_body
    assert "pipeline-web-researcher" in pr_body

    base = tmp_path / "mz-base"
    render_antigravity_package(build_antigravity_package_spec(by_name["mz-base"], REPO_ROOT, base))
    adv_fm, _ = _parse_frontmatter(base / "agents/pipeline-advisor.md")
    assert adv_fm["model"] == "pro"  # fable -> pro
    assert adv_fm["commandExecutionPolicy"] == "off"


def test_optimize_skill_maps_worktree_isolation_to_branch_workspace(tmp_path: Path) -> None:
    plan = load_migration_plan(PLAN_PATH)
    by_name = {pkg.plan.name: pkg for pkg in discover_packages(plan, REPO_ROOT)}
    dev_pipe = tmp_path / "mz-dev-pipe"
    render_antigravity_package(
        build_antigravity_package_spec(by_name["mz-dev-pipe"], REPO_ROOT, dev_pipe)
    )
    loop = (dev_pipe / "skills/optimize/phases/candidate_loop.md").read_text(encoding="utf-8")
    assert 'Workspace: "branch"' in loop
    assert 'isolation: "worktree"' not in loop


def _synthetic_spec(tmp_path: Path, agent_markdown: str) -> AntigravityPackageSpec:
    source = tmp_path / "src"
    skill_dir = source / "skills/demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo skill.\n---\nUse AskUserQuestion.\n",
        encoding="utf-8",
    )
    agent_path = source / "agents/demo-agent.md"
    agent_path.parent.mkdir(parents=True)
    agent_path.write_text(agent_markdown, encoding="utf-8")

    catalog = Catalog(
        schema_version=1,
        suite_name="mz-demo",
        skills=(
            SkillSpec(name="demo", plugin="mz-demo", source="skills/demo", roles=("demo-agent",)),
        ),
        roles=(
            RoleSpec(
                name="demo-agent",
                source="agents/demo-agent.md",
                reasoning_effort=ReasoningEffort.HIGH,
            ),
        ),
    )
    policy = ProviderPolicy(
        provider=Provider.ANTIGRAVITY,
        plugin_name="mz-demo",
        progress_backend=ProgressBackend.STATE_FILE,
        argument_binding=ArgumentBinding.USER_REQUEST,
        model_efforts=ModelEffortPolicy(
            fast=ReasoningEffort.LOW,
            standard=ReasoningEffort.MEDIUM,
            critical=ReasoningEffort.HIGH,
        ),
        forbidden_tokens=("AskUserQuestion",),
    )
    return AntigravityPackageSpec(
        catalog=catalog,
        policy=policy,
        source_root=source,
        package_root=tmp_path / "out/mz-demo",
        version="1.0.0",
        description="Synthetic demo package.",
        author_name="Tester",
    )


def test_unmapped_tool_in_agent_fails_closed(tmp_path: Path) -> None:
    spec = _synthetic_spec(
        tmp_path,
        "---\nname: demo-agent\ndescription: Demo.\n"
        "tools: Read, MadeUpTool\nmodel: sonnet\n---\nBody.\n",
    )
    with pytest.raises(RenderError) as exc_info:
        render_antigravity_package(spec)
    assert exc_info.value.kind is RenderFailure.INVALID_FRONTMATTER
    assert "MadeUpTool" in str(exc_info.value)


def test_duplicate_review_policy_key_rejected(tmp_path: Path) -> None:
    spec = _synthetic_spec(
        tmp_path,
        "---\nname: demo-agent\ndescription: Demo.\ntools: Read\nmodel: opus\n"
        "omitClaudeMd: true\nomitClaudeMd: false\n---\nBody.\n",
    )
    with pytest.raises(RenderError) as exc_info:
        render_antigravity_package(spec)
    assert exc_info.value.kind is RenderFailure.INVALID_FRONTMATTER
    assert "duplicate review policy field" in str(exc_info.value)


def test_isolated_role_cannot_have_memory(tmp_path: Path) -> None:
    spec = _synthetic_spec(
        tmp_path,
        "---\nname: demo-agent\ndescription: Demo.\ntools: Read\nmodel: opus\n"
        "omitClaudeMd: true\nmemory: project\n---\nBody.\n",
    )
    with pytest.raises(RenderError) as exc_info:
        render_antigravity_package(spec)
    assert exc_info.value.kind is RenderFailure.INVALID_FRONTMATTER
