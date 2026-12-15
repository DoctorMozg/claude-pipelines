import re
from pathlib import Path

import pytest
import yaml

BASE = Path(__file__).resolve().parents[2] / "plugins/mz-base"
SHARED = BASE / "shared/question_review.md"
QUESTIONER = BASE / "agents/pipeline-design-questioner.md"


@pytest.mark.parametrize(("role", "effort"), [("questioner", "high"), ("answerer", "medium")])
def test_agent_pins(role: str, effort: str) -> None:
    source = BASE / f"agents/pipeline-design-{role}.md"
    _, header, _ = source.read_text().split("---\n", 2)
    metadata = yaml.safe_load(header)
    assert (metadata["model"], metadata["effort"]) == ("sonnet", effort)


@pytest.mark.parametrize("source", [QUESTIONER, SHARED], ids=["questioner", "shared"])
def test_prose_omits_model_names(source: Path) -> None:
    text = source.read_text()
    body = text.split("---\n", 2)[2] if source == QUESTIONER else text
    assert not re.findall(r"\b(?:opus|sonnet|haiku)\b", body, re.IGNORECASE), source


def test_dispatch_uses_agent_frontmatter() -> None:
    guidance = SHARED.read_text().split("## Dispatch invariants")[1].split("\n## ")[0]
    assert "Models come from the frontmatter" in guidance
    assert "Consumers don't override either" in guidance


def assert_review_inputs(root: Path, agents: Path, variable: str) -> None:
    shared = root / "shared"
    for role in ("questioner", "answerer"):
        path = agents / f"pipeline-design-{role}.md"
        agent = path.read_text()
        assert "question_review.md" not in agent, path
        for name in ("review-isolation.md", "question_review_roles.md"):
            assert f"`{variable}/shared/{name}`" in agent, path

        assert "Grouped review isolation: optional" in agent
        assert "no recorded reason" in agent
        if role == "questioner":
            assert "Ask blind" in agent
            context = agent.split("- `NEEDS_CONTEXT`:", 1)[1].splitlines()[0]
            assert "ask mode has neither a diff nor an audit scope" in context
            ask = agent.split("### Ask mode", 1)[1].split("### Grade mode", 1)[0]
            assert "For an audit without a diff, prioritize candidate files" in ask
            assert "read each changed file in full" in ask.lower()
            assert (
                "If the turn budget prevents completing the selected review, "
                "report `BLOCKED` with incomplete coverage." in ask
            )
            grade = agent.split("### Grade mode")[1].split("\n## ")[0]
            assert "source" in grade
            assert "check" in grade
        else:
            assert "code evidence" in agent
            assert "git blame" in agent

    assert "## Inputs and lifecycle" in (shared / "review-isolation.md").read_text()
    controller = (shared / "question_review.md").read_text()
    assert f"`{variable}/shared/question_review_roles.md`" in controller
    roles = (shared / "question_review_roles.md").read_text()
    assert "question_review.md" not in roles
    assert "questions anchor on changed lines" in roles
    assert "In an audit without a diff, the anchor is any line in the audit's scope" in roles
    assert "Severity rule" in controller
    for heading in ("File contracts", "Grade definitions"):
        assert heading in controller
        assert f"## {heading}\n" not in controller
        assert f"## {heading}\n" in roles
    assert "corroborated_by: question_review" in controller
    assert "severity-lattice.md" in controller

    contracts = roles.split("## File contracts\n")[1].split("\n## Grade definitions")[0]
    fields = {
        "questions": ["Anchor", "Category", "Question"],
        "rubric": ["Sound answer covers", "Not optimal if", "Alternative in mind"],
        "answers": ["Answer", "Source", "Inferred"],
        "grades": [
            "Grade",
            "Why",
            "Severity proposal",
            "Location",
            "TL;DR",
            "Description",
            "Better alternative",
            "Cost of current choice",
            "Suggested fix",
        ],
    }
    for name, labels in fields.items():
        example = contracts.split(f"`{name}.md`", 1)[1].split("```")[1]
        assert "## Q1" in example
        assert re.findall(r"^- ([^:\n]+):", example, re.MULTILINE) == labels
    assert "no recorded reason" in contracts
    assert "No questions." in contracts
    assert "### Finding" in contracts
    assert "questions: N, sound: N, unclear: N, not_optimal: N" in contracts


def test_question_review_inputs() -> None:
    assert_review_inputs(BASE, BASE / "agents", "${CLAUDE_PLUGIN_ROOT}")


def test_grades_and_severity_proposals() -> None:
    roles = SHARED.with_name("question_review_roles.md").read_text()
    definitions = roles.split("## Grade definitions\n")[1].split("\n## ")[0]
    for grade in ("sound", "unclear", "not optimal"):
        assert f"**{grade}**" in definitions
    assert "no recorded reason" in definitions
    severity = roles.split("## Severity rule\n")[1].split("\n## ")[0]
    proposal = next(line for line in severity.splitlines() if "**not optimal**" in line)
    for term in ("Critical:", "alternative", "cost", "file:line", "Optional:"):
        assert term in proposal
    assert any("**unclear**" in line and "Optional:" in line for line in severity.splitlines())
