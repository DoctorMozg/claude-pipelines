import re

import pytest

from .conftest import PLUGINS_DIR, DocSet, ParsedDoc, split_tool_list

ISOLATED_ROLES = {
    "mz-base": (
        "code-reviewer",
        "pipeline-design-answerer",
        "pipeline-design-questioner",
        "pipeline-blind-reviewer",
    ),
    "mz-dev-pipe": (
        "pipeline-code-reviewer",
        "pipeline-plan-reviewer",
        "pipeline-test-reviewer",
    ),
    "mz-orchestrate": ("orchestrate-dag-reviewer",),
    "mz-creative": ("expert-round-synthesizer",),
    "mz-design": (
        "accessibility-specialist",
        "art-designer",
        "ui-designer",
        "ux-designer",
    ),
    "mz-gov": (
        "gov-audit-reviewer",
        "gov-coverage-answerer",
        "gov-coverage-auditor",
        "gov-coverage-prober",
        "gov-critic-alternatives",
        "gov-critic-assumptions",
        "gov-critic-blast-radius",
        "gov-critic-consistency",
        "gov-critic-quick",
        "gov-critic-reversibility",
        "gov-thread-finder",
    ),
    "mz-knowledge": ("vault-query-answerer",),
    "mz-research-pipe": ("pipeline-back-translator",),
}
ROLE_CASES = tuple((plugin, role) for plugin, roles in ISOLATED_ROLES.items() for role in roles)
POLICY_REFERENCE = "${CLAUDE_PLUGIN_ROOT}/shared/review-isolation.md"
ISOLATION_REQUIREMENTS = (
    "Dispatch each reviewer as a new instance with only its explicitly allowed inputs.",
    "Startup instruction omission does not prevent nested instructions "
    "or hook context from loading.",
    "Finish all independent reviews before reporting isolation failures.",
    "Never issue VERDICT: PASS when a mandatory review has isolation: unavailable.",
    "Do not replace an unavailable review with a same-context review.",
)


@pytest.fixture(scope="session")
def roles_by_name(agents: DocSet) -> dict[tuple[str, str], ParsedDoc]:
    return {(item.doc.plugin, item.doc.stem): item for item in agents.parsed}


@pytest.mark.parametrize(("plugin", "role"), ROLE_CASES)
def test_independent_roles_omit_inherited_instructions_and_agent_memory(
    roles_by_name: dict[tuple[str, str], ParsedDoc], plugin: str, role: str
) -> None:
    assert (plugin, role) in roles_by_name, f"missing isolated role: {plugin}/{role}"
    item = roles_by_name[plugin, role]
    assert item.frontmatter.get("omitClaudeMd") is True, item.doc.relative
    assert not item.frontmatter.get("memory"), item.doc.relative
    assert not item.frontmatter.get("skills"), item.doc.relative
    assert POLICY_REFERENCE in item.doc.body, item.doc.relative


def test_isolation_policy_is_shipped_with_every_consumer() -> None:
    canonical = PLUGINS_DIR / "mz-base/shared/review-isolation.md"
    assert canonical.is_file(), "missing shared review isolation contract"
    for plugin in ISOLATED_ROLES:
        copy = PLUGINS_DIR / plugin / "shared/review-isolation.md"
        assert copy.is_file(), f"{plugin} does not ship its isolation contract"
        assert copy.read_bytes() == canonical.read_bytes(), f"stale policy copy: {plugin}"


@pytest.mark.parametrize(
    ("plugin", "role", "allowed"),
    [
        (
            "mz-base",
            "pipeline-blind-reviewer",
            {"Read", "Grep", "Glob", "WebFetch", "WebSearch"},
        ),
        (
            "mz-research-pipe",
            "pipeline-back-translator",
            {"Read"},
        ),
    ],
)
def test_dedicated_blind_roles_expose_only_evidence_tools(
    roles_by_name: dict[tuple[str, str], ParsedDoc],
    plugin: str,
    role: str,
    allowed: set[str],
) -> None:
    assert (plugin, role) in roles_by_name, f"missing isolated role: {plugin}/{role}"
    tools = split_tool_list(roles_by_name[plugin, role].frontmatter.get("tools"))
    assert tools, f"missing explicit tool allowlist: {plugin}/{role}"
    assert set(tools) <= allowed


def test_ordinary_research_and_translation_keep_their_context(
    roles_by_name: dict[tuple[str, str], ParsedDoc],
) -> None:
    researcher = roles_by_name["mz-base", "pipeline-researcher"]
    translator = roles_by_name["mz-research-pipe", "pipeline-translator"]
    assert researcher.frontmatter.get("omitClaudeMd") is not True
    assert translator.frontmatter.get("omitClaudeMd") is not True
    assert translator.frontmatter.get("memory") == "project"


def test_wave_b_uses_a_dedicated_blind_role() -> None:
    policy = (PLUGINS_DIR / "mz-base/shared/blinded_lenses.md").read_text(encoding="utf-8")
    invariants = policy.split("## Blinded Dispatch Invariants", 1)[1].split("## Roles", 1)[0]
    assert "`pipeline-blind-reviewer`" in invariants
    assert "`pipeline-researcher`" not in invariants


@pytest.mark.parametrize(
    ("relative", "start", "end"),
    [
        (
            "mz-dev-git/agents/branch-reviewer.md",
            "### Phase 3.6 — Blind Audit (Wave B)",
            "### Phase 3.7",
        ),
        (
            "mz-dev-git/references/branch_review_wave_b.md",
            "## Phase 3.6 — Blind Audit (Wave B)",
            "### 3.6.5",
        ),
        (
            "mz-dev-pipe/skills/audit/phases/research_deep.md",
            "## Wave B — Blinded Adversarial Lenses",
            "### Wave B Design Questioner Prompt",
        ),
    ],
)
def test_every_wave_b_dispatcher_selects_the_isolated_role(
    relative: str, start: str, end: str
) -> None:
    text = (PLUGINS_DIR / relative).read_text(encoding="utf-8")
    section = text.split(start, 1)[1].split(end, 1)[0]
    assert "pipeline-blind-reviewer" in section, relative
    assert "pipeline-researcher" not in section, relative


def test_shared_policy_cannot_treat_startup_omission_as_complete_isolation() -> None:
    path = PLUGINS_DIR / "mz-base/shared/review-isolation.md"
    assert path.is_file(), "missing shared review isolation contract"
    text = path.read_text(encoding="utf-8")
    for requirement in ISOLATION_REQUIREMENTS:
        assert requirement in text


@pytest.mark.parametrize(
    "relative",
    [
        "mz-base/shared/blinded_lenses.md",
        "mz-base/shared/question_review.md",
        "mz-base/shared/agent-status-protocol.md",
        "mz-dev-git/agents/branch-reviewer.md",
        "mz-dev-git/references/branch_review_wave_b.md",
    ],
)
def test_review_aggregation_applies_the_shared_unavailable_contract(relative: str) -> None:
    text = (PLUGINS_DIR / relative).read_text(encoding="utf-8")
    assert "shared/review-isolation.md" in text, relative


def test_back_translation_dispatch_cannot_select_memory_bearing_translator() -> None:
    phase = (
        PLUGINS_DIR / "mz-research-pipe/skills/translate/phases/translation_and_verification.md"
    ).read_text(encoding="utf-8")
    section = phase.split("### 5.3 Back-Translation", 1)[1].split("### ", 1)[0]
    dispatches = re.findall(r"Dispatch `([^`]+)`", section)
    assert dispatches == ["pipeline-back-translator"]
    assert "- pipeline-translator — back-translate" not in section


def test_question_grading_stays_fresh_and_separate_from_answering() -> None:
    policy = (PLUGINS_DIR / "mz-base/shared/question_review.md").read_text(encoding="utf-8")
    assert "Grading is a fresh dispatch" in policy
    assert "rubric.md" in policy
    assert "grades.md" in policy


def test_directional_coverage_keeps_answer_key_private() -> None:
    reference = (
        PLUGINS_DIR / "mz-gov/skills/gov-design-sync/references/coverage-check.md"
    ).read_text(encoding="utf-8")
    answers = reference.split("## Wave 2: blind answers", 1)[1].split("## Wave 3", 1)[0]
    assert "gov-coverage-answerer" in answers
    assert "answer_key.md" not in answers
    assert "Sources (read only these)" in answers
    assert "the draft as its only source" in answers
