import re
from collections.abc import Mapping
from math import inf
from pathlib import Path

import pytest

from mozg_pipelines.antigravity_rendering import render_antigravity_package
from mozg_pipelines.inventory import (
    build_antigravity_package_spec,
    build_codex_package_spec,
    discover_packages,
    load_migration_plan,
)
from mozg_pipelines.rendering import render_codex_package

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", params=["source", "codex", "antigravity"])
def build(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Path:
    provider = request.param
    target = ROOT / "plugins/mz-dev-pipe"
    if provider != "source":
        plan = load_migration_plan(ROOT / f"data/{provider}_migration.toml")
        package = next(p for p in discover_packages(plan, ROOT) if p.plan.name == "mz-dev-pipe")
        target = tmp_path_factory.mktemp(provider) / "mz-dev-pipe"
        if provider == "codex":
            render_codex_package(build_codex_package_spec(package, ROOT, target))
        else:
            render_antigravity_package(build_antigravity_package_spec(package, ROOT, target))
    return target / "skills/build"


@pytest.fixture(scope="module")
def review(build: Path) -> str:
    phase = (build / "phases/implementation_and_review.md").read_text(encoding="utf-8")
    return phase.split("### 7.1 Review code", 1)[1].split("**If PASS", 1)[0].replace("`", "")


@pytest.fixture(scope="module")
def rules(review: str) -> dict[str, str]:
    before_dispatch = review.split("Dispatching code review", 1)[0]
    rows = re.findall(r"^\|\s*([^|\n]+?)\s*\|\s*([^|\n]+?)\s*\|$", before_dispatch, re.M)
    return dict(rows)


def ready(rule: str, events: Mapping[str, float]) -> float:
    # The table uses conjunctions of alternatives. An absent event never completes.
    return max(
        min(events.get(event, inf) for event in group.strip("()").split(" or "))
        for group in rule.split(" and ")
    )


@pytest.mark.parametrize(
    ("host", "c_duration", "expected_a", "expected_g", "expected_join"),
    [
        ("Independent", 10, 2, 6, 10),
        ("Independent", 3, 2, 6, 6),
        ("Independent", 1, 2, 6, 6),
        ("blocking", 10, 10, 14, 14),
        ("unknown", 10, 10, 14, 14),
    ],
)
def test_first_review(
    rules: dict[str, str],
    host: str,
    c_duration: int,
    expected_a: int,
    expected_g: int,
    expected_join: int,
) -> None:
    events: dict[str, float] = {host: 0}
    assert ready(rules["C and Q"], events) == inf
    events["Snapshot"] = 0
    start = ready(rules["C and Q"], events)
    assert start == 0
    assert ready(rules["A"], events) == inf
    events.update(C=start + c_duration, Questions=start + 2)
    events["Pair"] = max(events["C"], events["Questions"])
    a = ready(rules["A"], events)
    assert a == expected_a
    assert ready(rules["G"], events) == inf
    events["A"] = a + 3
    events["G"] = ready(rules["G"], events) + 1
    assert events["G"] == expected_g
    assert ready(rules["Join"], events) == expected_join


def test_zero_skips_answer_and_grade(rules: dict[str, str]) -> None:
    events: dict[str, float] = {"Independent": 0, "C": 10, "Pair": 10}
    assert ready(rules["Zero"], events) == inf
    events["No questions"] = 2
    events["Zero"] = ready(rules["Zero"], events)
    assert events["Zero"] == 2
    assert ready(rules["A"], events) == ready(rules["G"], events) == inf
    assert ready(rules["Join"], events) == 10


def test_valid_c_fail_waits_for_grades(rules: dict[str, str], review: str) -> None:
    assert re.search(r"\bvalid C FAIL waits for Join\b", review, re.I)
    events = {"C": 1, "Questions": 2, "A": 5}
    assert ready(rules["Join"], events) == inf
    assert ready(rules["Block"], {**events, "Failure": 6}) == 6
    assert ready(rules["Join"], {**events, "G": 6}) == 6


@pytest.mark.parametrize(
    ("outcome", "completed", "failed_at", "blocked"),
    [
        ("C unavailable", {"Questions": 2, "A": 5, "G": 6}, 10, []),
        ("Q unavailable", {"C": 1, "Pair": 2}, 2, ["A", "G", "Zero"]),
        ("A unanswered", {"C": 1, "Pair": 2, "Questions": 2}, 5, ["G"]),
        ("G ungraded", {"C": 1, "Pair": 2, "Questions": 2, "A": 5}, 6, []),
    ],
)
def test_role_failure(
    rules: dict[str, str],
    review: str,
    outcome: str,
    completed: dict[str, int],
    failed_at: int,
    blocked: list[str],
) -> None:
    assert re.search(r"\bFailure\b.*" + outcome, review, re.I)
    events = {"Independent": 0, **completed, "Failure": failed_at}
    assert ready(rules["Block"], events) == failed_at
    for action in [*blocked, "Join"]:
        assert ready(rules[action], events) == inf


def test_drift_overrides_join(rules: dict[str, str], review: str) -> None:
    events = {"C": 1, "G": 6}
    assert ready(rules["Block"], events) == inf
    events["Drift"] = 6
    assert ready(rules["Join"], events) == ready(rules["Block"], events) == 6
    for guard in (
        "block overrides join",
        "drain",
        "retain",
        "no consolidation, fixes or advancement",
    ):
        assert guard in review.lower()


def test_foreground_and_join_guards(build: Path, review: str) -> None:
    skill = (build / "SKILL.md").read_text(encoding="utf-8").lower()
    assert "foreground" in skill
    assert "wait for each result" not in skill
    assert "one foreground message" in review.lower()
    assert re.search(r"individual completion.*dispatch", review, re.I)
    assert re.search(r"blocking.*unknown.*Pair", review, re.I)
    assert "after the pair returns" not in review.lower()
    assert "Wave complete (code review)" in review
    assert "NO RETURN BLOCK" in review
    before_merge, verdict = review.lower().split("**merge**")
    assert "only after join" in before_merge
    assert "only after join" in verdict.split("### 7.2 handle verdict")[1]
    assert "proceed to phase 8" not in before_merge
    assert "spawn pipeline-coder" not in before_merge


def test_evidence_guards(review: str) -> None:
    for guard in (
        "successful terminal status",
        "verified isolation",
        "this attempt",
        "git diff head",
        "git diff --no-index",
    ):
        assert guard in review.lower()
    assert re.search(r"C requires.*structured.*report.*verdict", review, re.I)
    assert re.search(r"missing.*malformed.*stale.*evidence.*any role.*Failure", review, re.I)
    assert re.search(r"missing.*invalid C.*Failure", review, re.I)
    assert re.search(r"No questions\..*without.*rubric", review)
    assert re.search(r"match.*question.*rubric.*answer.*grade.*IDs", review, re.I)
    assert re.search(r"recheck.*snapshot.*evidence bytes.*launch.*Join", review, re.I)


def test_snapshot_before_dispatch(review: str) -> None:
    before = review.split("Dispatching code review", 1)[0]
    assert re.search(r"snapshot.*HEAD.*exact diff.*new files", before, re.I)
    assert re.search(r"source.*test.*paths.*contents", before, re.I)
    assert re.search(r"plan.*task.*tests.*implementation.*decisions", before, re.I)
    assert re.search(r"exclude.*state.*outputs", before, re.I)
