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
