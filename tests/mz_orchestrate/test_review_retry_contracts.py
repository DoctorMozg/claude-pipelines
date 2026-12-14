import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEV_PIPE = ROOT / "plugins/mz-dev-pipe"
FIXTURE = "evals/mz-dev-pipe/insights-behavior-{}-repair-review/fixture.sh"
FIXTURES = [ROOT / FIXTURE.format(kind) for kind in ("approved", "standalone")]
REFERENCE = DEV_PIPE / "skills/build/references/test-review-repair.md"
PROCEDURE = r"<PLUGIN_ROOT>/skills/build/references/test-review-repair\.md"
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


@pytest.fixture
def stub(tmp_path: Path) -> str:
    (stub := tmp_path / "bin").mkdir()
    (stub / "python3").write_text("#!/bin/sh\nexit 1\n")  # fails like a too-old python3
    (stub / "python3").chmod(0o755)
    return f"{stub}:{os.environ['PATH']}"


def run_fixture(fixture: Path, *args: str, cwd: Path, env: dict[str, str]) -> tuple[int, str]:
    command = ["bash", str(fixture), *args]
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    return result.returncode, result.stdout + result.stderr


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda p: p.parent.name)
def test_repair_fixture_offline_controls_pass(fixture: Path, tmp_path: Path, stub: str) -> None:
    env = os.environ | {"FIXTURE_PYTHON": sys.executable}
    if "standalone" in fixture.parent.name:  # its self-test must never fall back to PATH python3
        env["PATH"] = stub
    code, output = run_fixture(fixture, "--self-test", cwd=tmp_path, env=env)
    assert code == 0, output


@pytest.mark.parametrize("python", ["", sys.executable], ids=["path-python3", "fixture-python"])
def test_standalone_scaffold_checks_its_own_python(python: str, tmp_path: Path, stub: str) -> None:
    env = {k: v for k, v in os.environ.items() if k != "FIXTURE_PYTHON"} | {"PATH": stub}
    code, output = run_fixture(FIXTURES[1], cwd=tmp_path, env=env | {"FIXTURE_PYTHON": python})
    old = code != 0 and "requires python3 >= 3.10" in output
    assert (old, code == 0) == (not python, bool(python)), output


def section(name: str, start: str, end: str) -> str:
    return (DEV_PIPE / "skills/build/phases" / name).read_text().split(start, 1)[1].split(end, 1)[0]


SECTIONS = {
    "approved": ("approved_unit.md", "## test_review\n", "## red\n"),
    "standalone": ("testing.md", "## Phase 4: Test Review\n", "## Phase 5"),
    "red": ("testing.md", "### 5.3 Handle results\n", "### 5.4"),
}
STANDALONE_RULES: dict[str, tuple[str, ...]] = {
    "reopen-marker": ("Full review reopened:", "start|begin", "outside", "evidence", "reason"),
    "recorded-hashes": ("hash", r"tests\.md", "identit", "mechanical check|check log"),
    "red-rewrite-round": (
        "repair round",
        "test-review-repair|procedure",
        r"increment `?test_review_iteration",
    ),
    "red-rewrite-cap": (r"test_review_iteration >= 3", "AskUserQuestion", "fourth", "unreviewed"),
    "red-before-code": (r"\bre-?run", r"RED|5\.2", "before .{0,40}(Phase 6|implementation)"),
    "round-1-full": ("round 1", "full review", "both", r"4\.1"),
    "counter-start": (r"test_review_iteration`? to 1", "round 1", "increments"),
}
BRANCH_RULES: dict[str, tuple[str, ...]] = {
    "procedure-dispatch": (PROCEDURE, "repair round", r"two fresh\b.{0,40}qualified"),
    "mechanical-first": ("mechanical check", r"before\b.{0,60}(repair round|dispatch)"),
}


@pytest.mark.parametrize("entry", ["approved", "standalone"])
def test_both_build_entry_points_apply_the_same_repair_procedure(entry: str) -> None:
    assert REFERENCE.is_file(), f"missing {REFERENCE}"
    assert has_line(section(*SECTIONS[entry]), (PROCEDURE, r"\bread\b", r"\bappl"))


@pytest.mark.parametrize("rule", STANDALONE_RULES)
def test_standalone_build_states_reopen_hash_and_red_rewrite_rules(rule: str) -> None:
    name = "red" if rule.startswith("red-") else "standalone"
    assert has_line(section(*SECTIONS[name]), STANDALONE_RULES[rule])


def test_red_rewrite_checks_cap_before_incrementing() -> None:
    red = section(*SECTIONS["red"])
    assert red.index("test_review_iteration >= 3") < red.index("increment `test_review_iteration`")


def test_standalone_review_keeps_checks_budget_and_cap() -> None:
    review = section(*SECTIONS["standalone"])
    assert review.count("### Mechanical checks") == 1
    assert review.index("### Mechanical checks") < review.index("### 4.1")
    assert has_line(review, ("before the first pair", "lint", "after each test-writer edit"))
    assert has_line(review, ("test_review_iteration", "< 3"))
    assert has_line(review, ("test_review_iteration", ">= 3"))
    assert re.search(r"test_review_iteration >= 3[\s\S]{0,40}AskUserQuestion", review)
    assert has_line(review, ("incomplete required reviews", "block advancement", "passing verdict"))
    assert has_line(review, ("unavailable reviewer", "unqualified PASS", "satisf"))


def repair_branch() -> str:
    branch = section(*SECTIONS["standalone"]).split("test_review_iteration < 3", 1)[1]
    return branch.split("test_review_iteration >= 3", 1)[0]


@pytest.mark.parametrize("rule", BRANCH_RULES)
def test_standalone_repair_branch_dispatches_fresh_reviewers_per_the_procedure(rule: str) -> None:
    assert has_line(repair_branch(), BRANCH_RULES[rule])


def sends_full_review(line: str) -> bool:
    reopen = re.search("reopen", line, re.I) and not re.search(PROCEDURE, line)
    full = re.search(r"\b4\.1\b|Agent [AB]\b", line, re.I) and not reopen
    return bool(full or re.search(r"loop[\s-]*start", line, re.I))


def test_standalone_repair_branch_does_not_resend_full_reviews_for_a_test_only_repair() -> None:
    assert [line for line in repair_branch().splitlines() if sends_full_review(line)] == []


PATH = PROCEDURE.replace("\\", "")
FULL_REVIEW_LINES = {
    f"- Apply `{PATH}`, then Go to Loop start.": True,
    "- Go to Loop start to reopen.": True,
    "- Return to Loop-start for the next round.": True,
    f"- Per `{PATH}`, re-dispatch Agent A and Agent B.": True,
    "- If a shared fixture changed, reopen both full reviews: Agent A and B as in 4.1.": False,
}


@pytest.mark.parametrize(("line", "full"), FULL_REVIEW_LINES.items())
def test_full_review_predicate_works_without_testing_md(line: str, full: bool) -> None:
    assert sends_full_review(line) is full


def test_standalone_debug_and_polish_phases_keep_their_own_review_loops() -> None:
    phases = [p for s in ("debug", "polish") for p in DEV_PIPE.glob(f"skills/{s}/phases/*.md")]
    assert phases
    assert [p.name for p in phases if "test-review-repair" in p.read_text()] == []
