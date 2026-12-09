import hashlib
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import cast

import pytest

from tests.mz_orchestrate.test_execution import SCRIPT, Execution, Object, ready_ids
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture


def test_durable_check_survives_controller_death_without_duplicate_execution(
    execution: Execution,
) -> None:
    started = execution.root / "started"
    release = execution.root / "release"
    request = check_request(execution, cacheable=False)
    request["command"] = (
        f"{request['command']}; touch {shlex.quote(str(started))}; "
        f"while [ ! -e {shlex.quote(str(release))} ]; do sleep 0.03; done"
    )
    path = execution.request("durable", request)
    assert (
        cast(Object, execution.run("check-status", "--request", path, code=4))["status"]
        == "unknown"
    )
    command = [
        sys.executable,
        str(SCRIPT),
        "--dag",
        str(execution.dag),
        "--state",
        str(execution.sidecar),
        "check-start",
        "--request",
        str(path),
    ]
    controller_code = (
        "import subprocess, sys, time\nsubprocess.run(sys.argv[1:], check=True)\ntime.sleep(30)\n"
    )
    controller = subprocess.Popen(
        [sys.executable, "-c", controller_code, *command],
        env=execution.env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 5
        while not started.exists() and controller.poll() is None and time.monotonic() < deadline:
            time.sleep(0.03)
        assert started.exists()
        controller.kill()
        controller.communicate(timeout=5)
        execution.env["CLAUDE_CODE_SESSION_ID"] = "replacement-controller"
        current = cast(Object, execution.run("check-start", "--request", path))
        assert current["status"] == "running"
    finally:
        if controller.poll() is None:
            controller.kill()
        controller.communicate(timeout=5)
        release.touch()
    deadline = time.monotonic() + 5
    while True:
        result = cast(Object, execution.run("check-status", "--request", path, "--compact"))
        if result["status"] == "complete":
            break
        assert time.monotonic() < deadline
        time.sleep(0.03)
    assert result["exit_code"] == 0
    assert "tail" not in result
    assert cast(Object, execution.state()["checks"])["test-check"] is not None
    assert cast(Object, execution.run("check-start", "--request", path))["status"] == "complete"
    assert (execution.root / "executions").read_text().splitlines() == ["run"]
    (execution.repo / "base.txt").write_text("Changed inputs\n")
    assert (
        cast(Object, execution.run("check-status", "--request", path, code=3))["status"] == "stale"
    )


@pytest.mark.parametrize("fallback", ["", "artifact", "sync", "risk", "impact", "unrecorded"])
def test_final_review_delta_requires_current_full_review_and_bounded_impact(
    execution: Execution, fallback: str
) -> None:
    start = execution.git("rev-parse", "HEAD")
    execution.git("branch", "start")
    execution.merge("Original_Unit")
    base = execution.git("rev-parse", "HEAD")
    plan = execution.root / "plan.md"
    report = execution.root / "review.md"
    plan.write_text("Approved behavior\n")
    report.write_text("Full review completed\n")
    prior: Object = {
        "mode": "full",
        "complete": True,
        "worktree": str(execution.repo),
        "start_commit": start,
        "head": base,
        "plan_sha256": hashlib.sha256(plan.read_bytes()).hexdigest(),
        "report": str(report),
        "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
    }
    execution.merge(
        "Fix_Unit",
        "auth/session.py" if fallback == "risk" else None,
        record=fallback != "unrecorded",
    )
    if fallback == "artifact":
        report.write_text("Changed review\n")
    if fallback == "sync":
        execution.git("branch", "-f", "start", base)
    request = execution.request(
        "final-scope",
        {
            "worktree": str(execution.repo),
            "start_ref": "start",
            "plan": str(plan),
            "prior": prior,
            "impact_complete": fallback != "impact",
            "high_risk_impact": False,
            "affected_paths": ["src/Original_Unit/value.txt"],
        },
    )
    result = cast(Object, execution.run("final-review-scope", "--request", request))
    assert result["mode"] == ("full" if fallback else "delta")
    if not fallback:
        assert result["base"] == base
        assert result["paths"] == ["src/Fix_Unit/value.txt", "src/Original_Unit/value.txt"]


def check_request(execution: Execution, *, cacheable: bool = True) -> Object:
    return {
        "id": "test-check",
        "worktree": str(execution.repo),
        "command": f"printf 'run\\n' >> {shlex.quote(str(execution.root / 'executions'))}; "
        "printf 'checked\\n'",
        "timeout_seconds": 10,
        "cache_context": {"complete": True, "toolchain": "fixture-v1", "extra_inputs": []}
        if cacheable
        else None,
    }


def run_check(execution: Execution, request: Object, *, code: int = 0) -> Object:
    path = execution.request("check", request)
    return cast(Object, execution.run("check", "--request", path, code=code))


@pytest.mark.parametrize("exit_code", [0, 1])
def test_compact_check_retains_full_log_and_repository_timing(
    execution: Execution, exit_code: int
) -> None:
    execution.unit("Unit")
    linked = execution.root / "linked"
    execution.git("worktree", "add", "--detach", str(linked))
    request = check_request(execution, cacheable=False) | {
        "worktree": str(linked),
        "command": f"for i in {{1..30}}; do printf '%01000d\\n' \"$i\"; done; "
        f"printf 'last diagnostic\\n'; exit {exit_code}",
    }
    path = execution.request("compact-check", request)
    result = cast(Object, execution.run("check", "--request", path, "--compact", code=exit_code))
    assert result["exit_code"] == exit_code
    assert result["worktree"] == str(linked)
    assert result["repo"] == str(execution.repo)
    duration = result["duration_seconds"]
    finished_at = result["finished_at"]
    assert isinstance(duration, float)
    assert duration >= 0
    assert isinstance(finished_at, float)
    assert finished_at > 0
    assert Path(str(result["log"])).stat().st_size > 30000
    receipt = cast(Object, cast(Object, execution.state()["checks"])["test-check"])
    assert len(cast(list[str], receipt["tail"])) == 20
    if exit_code:
        assert "last diagnostic" in str(result["tail"])
        assert sum(map(len, cast(list[str], result["tail"]))) <= 1600
    else:
        assert "tail" not in result


def test_exact_cacheable_check_reuses_passing_receipt(execution: Execution) -> None:
    request = check_request(execution)
    first = run_check(execution, request)
    second = run_check(execution, request)
    assert first["reused"] is False
    assert second["reused"] is True
    assert second["exit_code"] == 0
    assert "checked" in Path(str(first["log"])).read_text()
    assert (execution.root / "executions").read_text().splitlines() == ["run"]


def test_unknown_cache_context_always_executes(execution: Execution) -> None:
    request = check_request(execution, cacheable=False)
    run_check(execution, request)
    assert run_check(execution, request)["reused"] is False
    assert (execution.root / "executions").read_text().splitlines() == ["run", "run"]


@pytest.mark.parametrize("context", [{}, {"complete": False}, {"complete": True, "toolchain": ""}])
def test_incomplete_cache_context_cannot_reuse(execution: Execution, context: Object) -> None:
    request = check_request(execution) | {"cache_context": context}
    # An uncertain context is an instruction to execute, never an inferred cache hit.
    run_check(execution, request)
    assert run_check(execution, request)["reused"] is False
    assert (execution.root / "executions").read_text().splitlines() == ["run", "run"]


@pytest.mark.parametrize(
    "mutation",
    [
        "tracked",
        "untracked",
        "mode",
        "index",
        "environment",
        "toolchain",
        "extra",
        "command",
        "head",
    ],
)
def test_changed_check_input_forces_execution(execution: Execution, mutation: str) -> None:
    extra = execution.root / "external.txt"
    extra.write_text("external")
    request = check_request(execution)
    request["cache_context"] = {
        "complete": True,
        "toolchain": "fixture-v1",
        "extra_inputs": [str(extra)],
    }
    run_check(execution, request)
    if mutation == "tracked":
        (execution.repo / "base.txt").write_text("edited")
    elif mutation == "untracked":
        (execution.repo / "new.txt").write_text("new")
    elif mutation == "mode":
        (execution.repo / "base.txt").chmod(0o755)
    elif mutation == "index":
        execution.git("update-index", "--chmod=+x", "base.txt")
    elif mutation == "environment":
        execution.env["EXECUTION_TEST_INPUT"] = "changed"
    elif mutation == "toolchain":
        request["cache_context"] = {
            "complete": True,
            "toolchain": "fixture-v2",
            "extra_inputs": [str(extra)],
        }
    elif mutation == "extra":
        extra.write_text("changed")
    elif mutation == "command":
        request["command"] = str(request["command"]) + "; printf different"
    else:
        execution.git("commit", "--allow-empty", "-q", "-m", "new head")
    assert run_check(execution, request)["reused"] is False
    assert (execution.root / "executions").read_text().splitlines() == ["run", "run"]


def test_worktree_identity_prevents_cross_worktree_reuse(execution: Execution) -> None:
    request = check_request(execution)
    run_check(execution, request)
    other = execution.root / "other"
    execution.git("worktree", "add", "-q", "--detach", str(other), "HEAD")
    request["worktree"] = str(other)
    assert run_check(execution, request)["reused"] is False


def test_failing_checks_are_never_reused(execution: Execution) -> None:
    request = check_request(execution) | {"command": "printf 'failure\\n'; exit 7"}
    first = run_check(execution, request, code=1)
    second = run_check(execution, request, code=1)
    assert first["exit_code"] == 7
    assert second["reused"] is False


def test_commands_that_change_inputs_are_not_cached(execution: Execution) -> None:
    request = check_request(execution) | {"command": "printf 'changed\\n' >> base.txt"}
    run_check(execution, request)
    assert run_check(execution, request)["reused"] is False
    assert (execution.repo / "base.txt").read_text().count("changed") == 2


def test_timeout_is_failure_and_retains_log(execution: Execution) -> None:
    escaped_marker = shlex.quote(str(execution.root / "child-survived"))
    request = check_request(execution) | {
        "command": f"printf 'started\\n'; (sleep 1; touch {escaped_marker}) & wait",
        "timeout_seconds": 0.1,
    }
    started = time.monotonic()
    result = run_check(execution, request, code=1)
    assert time.monotonic() - started < 2, "timeout must stop promptly, not wait out command"
    assert result["reused"] is False
    assert result["exit_code"] != 0
    assert "started" in Path(str(result["log"])).read_text()
    time.sleep(1.1)
    assert not (execution.root / "child-survived").exists()


def test_environment_values_are_not_disclosed_in_receipt(execution: Execution) -> None:
    secret = "fixture-secret-must-not-be-written"
    execution.env["EXECUTION_TEST_SECRET"] = secret
    result = run_check(execution, check_request(execution))
    assert secret not in json.dumps(result)
    assert secret not in execution.sidecar.read_text()


def phase_request(execution: Execution, phase: str = "implementation") -> Object:
    if not execution.units:
        execution.unit("A_Unit")
    artifact = execution.root / "phase.md"
    artifact.write_text("completed phase evidence\n")
    return {
        "unit": "A_Unit",
        "phase": phase,
        "worktree": str(execution.repo),
        "inputs": [str(execution.repo / "base.txt")],
        "artifacts": [str(artifact)],
        "status": "complete",
        "procedure_version": "v1",
        "dependency_identity": {},
    }


def save_phase(execution: Execution, request: Object) -> None:
    execution.run("phase-save", "--request", execution.request("phase", request))


def resume_phase(execution: Execution, *, phase: str = "implementation", code: int = 0) -> Object:
    return cast(
        Object,
        execution.run(
            "phase-resume",
            "--unit",
            "A_Unit",
            "--phase",
            phase,
            "--worktree",
            execution.repo,
            code=code,
        ),
    )


def test_phase_recovers_only_validated_artifact(execution: Execution) -> None:
    save_phase(execution, phase_request(execution))
    result = resume_phase(execution)
    assert result["phase"] == "implementation"
    assert result["status"] == "complete"


@pytest.mark.parametrize("mutation", ["input", "artifact", "missing", "spec", "base"])
def test_changed_phase_identity_is_stale(execution: Execution, mutation: str) -> None:
    request = phase_request(execution)
    save_phase(execution, request)
    if mutation == "input":
        (execution.repo / "base.txt").write_text("changed")
    elif mutation == "artifact":
        (execution.root / "phase.md").write_text("changed")
    elif mutation == "missing":
        (execution.root / "phase.md").unlink()
    elif mutation == "spec":
        execution.units[0]["spec"] = "different contract"
        execution.write_dag()
    else:
        execution.units[0]["base_commit"] = "0" * 40
        execution.write_dag()
    resume_phase(execution, code=3)


def test_unknown_phase_cannot_be_saved_as_completed(execution: Execution) -> None:
    request = phase_request(execution, "resume_reviewer_session")
    execution.run("phase-save", "--request", execution.request("phase", request), code=2)


def test_stale_phase_invalidates_successor_receipts(execution: Execution) -> None:
    save_phase(execution, phase_request(execution, "implementation"))
    save_phase(execution, phase_request(execution, "verification"))
    (execution.repo / "base.txt").write_text("changed")
    resume_phase(execution, code=3)
    (execution.repo / "base.txt").write_text("base\n")
    resume_phase(execution, phase="verification", code=3)


@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_missing_or_changed_cached_log_forces_real_execution(
    execution: Execution,
    damage: str,
) -> None:
    request = check_request(execution)
    first = run_check(execution, request)
    log = Path(str(first["log"]))
    if damage == "missing":
        log.unlink()
    else:
        log.write_text("altered log")
    assert run_check(execution, request)["reused"] is False
    assert (execution.root / "executions").read_text().splitlines() == ["run", "run"]


def test_symlink_target_content_invalidates_cache(execution: Execution) -> None:
    target = execution.root / "link-target"
    target.write_text("one")
    (execution.repo / "linked-input").symlink_to(target)
    request = check_request(execution)
    run_check(execution, request)
    target.write_text("two")
    assert run_check(execution, request)["reused"] is False
    assert (execution.root / "executions").read_text().splitlines() == ["run", "run"]


def test_full_output_is_saved_without_unbounded_response(execution: Execution) -> None:
    result = run_check(
        execution,
        check_request(execution)
        | {
            "command": "for n in {1..100}; do printf 'row-%s\\n' \"$n\"; done",
        },
    )
    assert len(Path(str(result["log"])).read_text().splitlines()) == 100
    assert json.dumps(result).count("row-") <= 20


@pytest.mark.parametrize("field", ["inputs", "artifacts"])
def test_phase_without_evidence_is_rejected(execution: Execution, field: str) -> None:
    request = phase_request(execution) | {field: []}
    execution.run("phase-save", "--request", execution.request("phase", request), code=2)


def test_unknown_procedure_cannot_create_recovery_receipt(execution: Execution) -> None:
    request = phase_request(execution) | {"procedure_version": "v999"}
    execution.run("phase-save", "--request", execution.request("phase", request), code=2)


def test_phase_cannot_resume_in_another_worktree(execution: Execution) -> None:
    save_phase(execution, phase_request(execution))
    other = execution.root / "other"
    execution.git("worktree", "add", "-q", "--detach", str(other), "HEAD")
    execution.run(
        "phase-resume", "--unit", "A_Unit", "--phase", "implementation", "--worktree", other, code=3
    )


@pytest.mark.parametrize("mutation", ["spec", "head"])
def test_changed_dependency_contract_invalidates_phase(
    execution: Execution,
    mutation: str,
) -> None:
    upstream = execution.unit("D_Unit")
    execution.unit("A_Unit", "D_Unit")
    fields = [
        "id",
        "kind",
        "repo",
        "skill",
        "spec",
        "owns",
        "verify",
        "depends_on",
        "risk",
        "shipment",
    ]
    upstream_values = cast(Object, json.loads(json.dumps(upstream)))
    upstream_values["risk"] = upstream_values.get("risk")
    digest = hashlib.sha256(
        json.dumps(
            {name: upstream_values[name] for name in fields},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    request = phase_request(execution) | {
        "dependency_identity": {
            "D_Unit": {"spec_digest": digest, "head_commit": upstream["head_commit"]},
        }
    }
    save_phase(execution, request)
    if mutation == "spec":
        upstream["spec"] = "new dependency interface"
    else:
        upstream["head_commit"] = execution.git("rev-parse", "HEAD")
    execution.write_dag()
    resume_phase(execution, code=3)


def test_phase_cannot_claim_a_nonexistent_input(execution: Execution) -> None:
    request = phase_request(execution) | {
        "inputs": [str(execution.repo / "missing-input.txt")],
    }
    execution.run("phase-save", "--request", execution.request("phase", request), code=2)


def test_removed_phase_input_invalidates_recovery(execution: Execution) -> None:
    save_phase(execution, phase_request(execution))
    (execution.repo / "base.txt").unlink()
    resume_phase(execution, code=3)


def test_explicit_risk_change_invalidates_existing_group_review(execution: Execution) -> None:
    execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    execution.review(execution.group())
    assert ready_ids(execution) == ["B_Unit"]
    dag = cast(Object, json.loads(execution.dag.read_text()))
    units = cast(list[Object], dag["units"])
    units[0]["risk"] = "authentication boundary"
    execution.dag.write_text(json.dumps(dag))
    assert ready_ids(execution) == []


def test_replacing_earlier_phase_receipt_invalidates_saved_successor(
    execution: Execution,
) -> None:
    save_phase(execution, phase_request(execution, "implementation"))
    save_phase(execution, phase_request(execution, "verification"))
    additional = execution.root / "new-implementation-input.txt"
    additional.write_text("new required input")
    revised = phase_request(execution, "implementation") | {
        "inputs": [str(execution.repo / "base.txt"), str(additional)],
    }
    save_phase(execution, revised)
    resume_phase(execution, phase="verification", code=3)


def test_post_command_fingerprint_failure_retains_actual_result_and_log(
    execution: Execution,
) -> None:
    request = check_request(execution, cacheable=False) | {
        "command": "printf 'command completed\\n'; mv .git .git.saved",
    }
    try:
        result = run_check(execution, request, code=4)
    finally:
        saved_git = execution.repo / ".git.saved"
        if saved_git.exists():
            saved_git.rename(execution.repo / ".git")
    assert result["exit_code"] == 0
    assert result["cacheable"] is False
    assert result["fingerprint_error"]
    assert "command completed" in Path(str(result["log"])).read_text()
    checks = cast(dict[str, Object], execution.state()["checks"])
    assert checks["test-check"]["exit_code"] == 0
    assert checks["test-check"]["log"] == result["log"]


def test_giant_log_keeps_full_artifact_but_bounds_tail_lines_and_width(
    execution: Execution,
) -> None:
    result = run_check(
        execution,
        check_request(execution, cacheable=False)
        | {
            "command": "for n in {1..100}; do printf '%05000d\\n' \"$n\"; done",
        },
    )
    lines = Path(str(result["log"])).read_text().splitlines()
    assert len(lines) == 100
    assert all(len(line) == 5000 for line in lines)
    tail = cast(list[str], result["tail"])
    assert len(tail) <= 20
    assert all(len(line) <= 1000 for line in tail)


@pytest.mark.parametrize("stale", ["spec", "artifact", "history", "repair"])
def test_stale_review_blocks_only_dependents_and_allows_repair_or_independent_work(
    execution: Execution,
    stale: str,
) -> None:
    original = execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    execution.unit("C_Unit")
    group = execution.group()
    execution.review(group)
    if stale == "spec":
        original["spec"] = "changed approved contract"
        execution.write_dag()
    elif stale == "artifact":
        (execution.root / f"{group['id']}-review.md").write_text("altered evidence")
    elif stale == "history":
        execution.git("reset", "--hard", str(group["base"]))
    else:
        execution.review(group, code=1, verdict="FAIL")
        original["status"] = "pending"
        execution.write_dag()
    ready = ready_ids(execution)
    assert "C_Unit" in ready
    assert "B_Unit" not in ready
    if stale == "repair":
        assert "A_Unit" in ready


def test_multicommit_direct_unit_reviews_full_base_to_head_including_earlier_risk(
    execution: Execution,
) -> None:
    unit = execution.unit("A_Unit")
    original_base = unit["base_commit"]
    auth = execution.repo / "auth/session.py"
    auth.parent.mkdir()
    auth.write_text("".join(f"auth line {number}\n" for number in range(500)))
    execution.git("add", "auth/session.py")
    execution.git("commit", "-q", "-m", "authentication change")
    (execution.repo / "last.txt").write_text("last change\n")
    execution.git("add", "last.txt")
    execution.git("commit", "-q", "-m", "last change")
    unit["head_commit"] = execution.git("rev-parse", "HEAD")
    unit["status"] = "merged"
    execution.write_dag()
    execution.run(
        "record-merge",
        "--unit",
        "A_Unit",
        "--worktree",
        execution.repo,
        "--commit",
        unit["head_commit"],
    )
    records = cast(dict[str, Object], execution.state()["merges"])
    assert records["A_Unit"]["changed_lines"] == 501
    assert records["A_Unit"]["risky"] is True
    assert set(cast(list[str], records["A_Unit"]["paths"])) == {"auth/session.py", "last.txt"}
    group = execution.group()
    assert group["base"] == original_base
    assert group["changed_lines"] == 501
    assert set(cast(list[str], group["paths"])) == {"auth/session.py", "last.txt"}
