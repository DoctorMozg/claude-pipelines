import hashlib
import json
from pathlib import Path
from typing import cast

import pytest

from tests.mz_orchestrate.test_execution import Execution, Json, Object
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture
CODE_ROLES = [
    "bugs",
    "security",
    "architecture",
    "performance",
    "maintainability",
    "over-engineering",
]


def evidence(path: Path) -> Object:
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


@pytest.mark.parametrize("new_head", [False, True])
def test_resume_reviews_missing_dimensions_and_rechecks_affected_paths(
    execution: Execution, new_head: bool
) -> None:
    request = partial_review(execution)
    previous = execution.git("rev-parse", "HEAD")
    if new_head:
        execution.merge("Fix")
    result = scope(execution, request)
    assert result["mode"] == "resume"
    assert result["base"] == execution.git("rev-parse", "start")
    assert result["head"] == execution.git("rev-parse", "HEAD")
    assert result["delta_base"] == previous
    assert result["prior_report"] == evidence(execution.root / "review.md")
    coverage = cast(dict[str, Object], result["coverage"])
    assert coverage["code_lenses"]["mode"] == ("delta" if new_head else "reuse")
    assert coverage["blind_lenses"] == {"mode": "full"}
    assert coverage["design_review"] == {"mode": "full"}
    assert result["paths"] == (["src/Fix/value.txt", "src/Original/value.txt"] if new_head else [])


@pytest.mark.parametrize(
    "invalid",
    [
        "changed",
        "malformed",
        "isolation",
        "snapshot",
        "policy",
        "incomplete",
        "roles",
        "dirty",
        "impact",
        "risk",
        "unrecorded",
        "ref",
    ],
)
def test_unusable_coverage_falls_back_to_full(execution: Execution, invalid: str) -> None:
    request = partial_review(execution, invalid=invalid)
    if invalid in {"impact", "risk", "unrecorded"}:
        execution.merge(
            "Fix",
            "auth/session.py" if invalid == "risk" else None,
            record=invalid != "unrecorded",
        )
    if invalid == "dirty":
        (execution.repo / "dirty.txt").touch()
    if invalid == "ref":
        execution.git("branch", "-f", "start", "HEAD")
    assert scope(execution, request)["mode"] == "full"


@pytest.mark.parametrize("variant", ["no-questions", "graded", "missing-answers"])
def test_design_coverage_requires_complete_isolated_exchange(
    execution: Execution, variant: str
) -> None:
    contents = {"questions.md": "No questions.\n"}
    roles = ["ask"]
    if variant != "no-questions":
        roles.extend(("answer", "grade"))
        contents = {"questions.md": "Question 1\n", "grades.md": "Grade 1\n"}
        if variant == "graded":
            contents["answers.md"] = "Answer 1\n"
    request = partial_review(
        execution,
        dimensions={"design_review": dimension(roles, contents, qualification="qualified")},
    )
    result = scope(execution, request)
    if variant == "missing-answers":
        assert result["mode"] == "full"
    else:
        assert result["mode"] == "resume"
        assert cast(dict[str, Object], result["coverage"])["design_review"] == {"mode": "reuse"}


def dimension(roles: list[str], contents: dict[str, str], *, qualification: str) -> Object:
    artifacts: list[Json] = [
        {"name": name, "sha256": hashlib.sha256(value.encode()).hexdigest(), "text": value}
        for name, value in contents.items()
    ]
    return {
        "complete": True,
        "isolation": qualification,
        "roles": cast(list[Json], roles),
        "artifacts": artifacts,
    }


def partial_review(
    execution: Execution, *, invalid: str = "", dimensions: Object | None = None
) -> Object:
    start = execution.git("rev-parse", "HEAD")
    execution.git("branch", "start")
    execution.merge("Original")
    plan = execution.root / "plan.md"
    plan.write_text("Approved behavior\n")
    report = execution.root / "review.md"
    head = execution.git("rev-parse", "HEAD")
    plan_hash = evidence(plan)["sha256"]
    coverage: Object = {
        "required": ["code_lenses", "design_review"]
        if invalid == "policy"
        else ["code_lenses", "blind_lenses", "design_review"],
        "start_commit": start,
        "head": start if invalid == "snapshot" else head,
        "plan_sha256": plan_hash,
        "dimensions": dimensions if dimensions is not None else lens_dimensions(invalid),
    }
    payload = "not JSON" if invalid == "malformed" else json.dumps(coverage)
    report.write_text(f"Review incomplete.\n<final-coverage>\n{payload}\n</final-coverage>\n")
    return {
        "worktree": str(execution.repo),
        "start_ref": "start",
        "plan": str(plan),
        "prior": {
            "mode": "full",
            "complete": False,
            "worktree": str(execution.repo),
            "start_commit": start,
            "head": head,
            "plan_sha256": plan_hash,
            "report": str(report),
            "report_sha256": evidence(report)["sha256"],
        },
        "impact_complete": invalid != "impact",
        "high_risk_impact": False,
        "affected_paths": ["src/Original/value.txt"],
    }


def lens_dimensions(invalid: str) -> Object:
    if invalid == "isolation":
        roles = ["blinded_production", "blinded_security", "blinded_ops"]
        contents = {f"phase3_{role}.md": "Completed findings.\n" for role in roles}
        return {"blind_lenses": dimension(roles, contents, qualification="unqualified")}
    roles = CODE_ROLES[1:] if invalid == "roles" else CODE_ROLES
    code = dimension(
        roles, {"phase3_wave_a.md": "Completed findings.\n"}, qualification="not-required"
    )
    if invalid == "incomplete":
        code["complete"] = False
    if invalid == "changed":
        cast(list[Object], code["artifacts"])[0]["text"] = "Changed findings.\n"
    return {"code_lenses": code}


def scope(execution: Execution, request: Object) -> Object:
    path = execution.request("final-scope", request)
    return cast(Object, execution.run("final-review-scope", "--request", path))


def test_final_review_resume_is_wired_to_controller_and_reviewer() -> None:
    plugins = Path(__file__).resolve().parents[2] / "plugins"
    final = (plugins / "mz-orchestrate/skills/orchestrate/phases/final.md").read_text()
    reviewer = (plugins / "mz-dev-git/agents/branch-reviewer.md").read_text()
    blind = (plugins / "mz-dev-git/references/branch_review_wave_b.md").read_text()
    assert "original start commit as `Base branch:`, even at the same head" in final
    assert "carry it forward by ID" in final
    assert "incomplete required final coverage are the **open items**" in final
    assert "Never give their content or location to fresh reviewers." in reviewer
    assert "skips the fresh Wave A dispatch and Phase 3.5" in reviewer
    assert "original start commit" in blind
    assert "`delta_base`" in blind
    assert "completion status for consolidation and skip these dispatches" in blind
