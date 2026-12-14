import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEV_PIPE = ROOT / "plugins/mz-dev-pipe"
FIXTURE = ROOT / "evals/mz-dev-pipe/insights-behavior-approved-repair-review/fixture.sh"
REFERENCE = DEV_PIPE / "skills/build/references/test-review-repair.md"
LENS = {
    "pipeline-test-reviewer": "behavior coverage",
    "pipeline-code-reviewer": "test craftsmanship",
}
# Each group lists case-insensitive regexes that one line (paragraph or bullet) must all match.
REPAIR_RULES: dict[str, tuple[str, ...]] = {
    "round-1": ("round 1", "full review"),
    "fresh-roles": ("two fresh", "qualified", "Mode: test-review-repair"),
    "dispatch": ("finding id", "acceptance criteri", "delta", "coverage map"),
    "isolation": ("exclude", "reviewer report", "verdict", "author reasoning"),
    "affected-scope": ("affected scope", "block", "unchanged line"),
    "reopen": ("shared fixture", "config", "dependency", "plan", "full review"),
    "reopen-unbounded": ("stale", "test_author", "check log", "cannot be bounded", "full review"),
    "round-cap": ("reopen", "counts against", "three"),
    "gate": ("missing", "incomplete", "unqualified", "stale", "blocked"),
    "receipt-red": ("`test_review` receipt", "current qualified coverage", "verify RED"),
    "bounded-coverage": (
        "bounded",
        "covers only",
        "affected scope",
        "latest full qualified coverage",
        "unchanged since",
        "round mode",
    ),
    "mechanical": ("mechanical check", "repair round", "test writer", "counter"),
    "post-cap": ("finding-specific confirmation", "does not widen"),
    "post-cap-bounded": ("bounded round three", "unavailable", "ordinary blocker", "earlier full"),
}
AGENT_RULES = [
    ("Mode: test-review-repair",),
    ("review-isolation.md",),
    ("earlier", "report", "verdict", "author notes"),
    ("block", "affected", "unchanged line"),
    ("verdict covers only", "repair round"),
    ("cannot be bounded", "STATUS: BLOCKED", "full review", r"\b(no|never|not)\b.{0,40}PASS"),
]


def has_line(text: str, group: tuple[str, ...]) -> bool:
    return any(all(re.search(p, line, re.IGNORECASE) for p in group) for line in text.splitlines())


def test_approved_unit_does_not_promote_a_repair_to_review_pass() -> None:
    build = (DEV_PIPE / "skills/build/phases/approved_unit.md").read_text()
    review = build.split("## test_review\n", 1)[1].split("## red\n", 1)[0]

    assert "retry: test-review-findings" in review
    assert "test_review_followup.json" in review
    assert "existing unit retry budget" in review
    assert "reviewed and repaired" in review
    assert "fresh qualified" in review
    assert "reopen both full reviews" in review
    assert "both roles have current qualified coverage" in review
    assert "Save `test_review` receipt only after both pass" in review
    red = build.split("## red\n", 1)[1].split("## implementation\n", 1)[0]
    assert "Every test of new or corrected behavior must fail for its expected reason" in red
    assert "Report expected preservation passes separately" in red
    assert "zero unexpected outcomes and no infrastructure failures" in red


def test_scoped_followup_is_explicit_and_keeps_both_reviewer_lenses() -> None:
    for role, lens in [
        ("pipeline-test-reviewer", "behavior coverage"),
        ("pipeline-code-reviewer", "test craftsmanship"),
    ]:
        agent = (DEV_PIPE / "agents" / f"{role}.md").read_text()
        followup = agent.split("## Approved-unit finding follow-up\n", 1)[1]
        followup = followup.split("\n## ", 1)[0]

        assert "Mode: test-review-finding-followup" in followup
        assert "Skip the full inventory in this mode" in followup
        assert lens in followup
        assert "review-isolation.md" in agent
        assert "original reviewer report" in followup
        assert "cannot be bounded" in followup
        assert "STATUS: BLOCKED" in followup


def test_test_review_applies_the_bounded_repair_reference() -> None:
    debug = (DEV_PIPE / "skills/debug/phases/approved_unit.md").read_text()
    assert re.search(r'build/phases/approved_unit\.md` completely.*"test_review"', debug)
    build = (DEV_PIPE / "skills/build/phases/approved_unit.md").read_text()
    review = build.split("## test_review\n", 1)[1].split("## red\n", 1)[0]
    path = r"<PLUGIN_ROOT>/skills/build/references/test-review-repair\.md"
    assert has_line(review, (path, r"\bread\b", r"\bappl"))


@pytest.mark.parametrize("rule", REPAIR_RULES)
def test_repair_reference_states_the_round_rules(rule: str) -> None:
    assert REFERENCE.is_file(), f"missing {REFERENCE}"
    assert has_line(REFERENCE.read_text(), REPAIR_RULES[rule])


@pytest.mark.parametrize("role", LENS)
def test_bounded_repair_mode_keeps_lens_and_blocks_unbounded_impact(role: str) -> None:
    agent = (DEV_PIPE / "agents" / f"{role}.md").read_text()
    repair = agent.partition("\n## Bounded repair review\n")[2].split("\n## ", 1)[0]

    assert [group for group in [*AGENT_RULES, (LENS[role],)] if not has_line(repair, group)] == []


def test_repair_fixture_offline_controls_pass(tmp_path: Path) -> None:
    command = ["bash", str(FIXTURE), "--self-test"]
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
