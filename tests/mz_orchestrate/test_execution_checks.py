import hashlib
import importlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import cast

import pytest

from tests.mz_orchestrate.test_execution import SCRIPT, Execution, Json, Object, ready_ids
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture


def test_osv_snapshot_uses_raw_blobs_without_checkout_conversion(
    execution: Execution, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    checks = importlib.import_module("execution_checks")
    (execution.repo / ".gitattributes").write_text("package-lock.json text eol=crlf\n")
    contents = b'{\n  "name": "staged-fixture"\n}\n'
    (execution.repo / "package-lock.json").write_bytes(contents)
    execution.git("add", "--", ".gitattributes", "package-lock.json")
    scratch = execution.root / "osv-scratch"
    scratch.mkdir()

    source = cast(
        Path, checks.prepare_osv_tree(execution.repo, scratch, execution.git("write-tree"))
    )

    assert (source / "package-lock.json").read_bytes() == contents


def test_osv_snapshot_rejects_extra_files_before_scan(
    execution: Execution, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    checks = importlib.import_module("execution_checks")
    original_git = checks.git

    def inject_source_file(path: Path, *args: str) -> str:
        result = cast(str, original_git(path, *args))
        if args[0] == "read-tree":
            (path / ".git/info").mkdir(exist_ok=True)
            (path / ".git/info/exclude").write_text("package-lock.json\n")
            (path / "package-lock.json").write_text("{}\n")
        return result

    monkeypatch.setattr(checks, "git", inject_source_file)
    scratch = execution.root / "osv-scratch"
    scratch.mkdir()
    with pytest.raises(checks.ExecutionError, match="OSV snapshot does not match"):
        checks.prepare_osv_tree(execution.repo, scratch, execution.git("write-tree"))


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


@pytest.mark.parametrize("caller_umask", [0o002, 0o077])
def test_check_runs_under_fixed_umask_whatever_the_caller_has(
    execution: Execution, caller_umask: int
) -> None:
    request = check_request(execution, cacheable=False)
    request["command"] = 'test "$(umask)" = 0022'
    previous = os.umask(caller_umask)
    try:
        result = run_check(execution, request)
    finally:
        os.umask(previous)

    assert result["exit_code"] == 0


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
        execution.env["EXECUTION_TEST_VERSION"] = "changed"
    elif mutation == "toolchain":
        request["cache_context"] = {
            "complete": True,
            "toolchain": "fixture-v2",
            "extra_inputs": [str(extra)],
        }
    elif mutation == "extra":
        extra.write_text("changed")
    else:
        request["command"] = str(request["command"]) + "; printf different"
    assert run_check(execution, request)["reused"] is False
    assert (execution.root / "executions").read_text().splitlines() == ["run", "run"]


def add_worktree(execution: Execution, name: str = "other") -> Path:
    other = execution.root / name
    execution.git("worktree", "add", "-q", "--detach", str(other), "HEAD")
    return other


def executions(execution: Execution) -> list[str]:
    return (execution.root / "executions").read_text().splitlines()


def test_identical_content_in_another_worktree_reuses_receipt(execution: Execution) -> None:
    request = check_request(execution)
    run_check(execution, request)
    request["worktree"] = str(add_worktree(execution))
    assert run_check(execution, request)["reused"] is True
    assert executions(execution) == ["run"]


def test_changed_content_in_another_worktree_forces_execution(execution: Execution) -> None:
    request = check_request(execution)
    run_check(execution, request)
    other = add_worktree(execution)
    (other / "base.txt").write_text("edited")
    request["worktree"] = str(other)
    assert run_check(execution, request)["reused"] is False


def test_other_check_id_reuses_passing_receipt_with_same_content(execution: Execution) -> None:
    candidate = check_request(execution) | {"id": "candidate-verify"}
    first = run_check(execution, candidate)
    staged = candidate | {"id": "staged-verify", "worktree": str(add_worktree(execution))}
    second = run_check(execution, staged)
    assert second["reused"] is True
    assert second["id"] == "staged-verify"
    assert second["log"] == first["log"]
    assert executions(execution) == ["run"]
    decision = cast(list[Object], execution.state()["cache_decisions"])[-1]
    assert (decision["id"], decision["decision"]) == ("staged-verify", "hit")
    assert decision["reason"] == "content_fingerprint_match"


def test_failed_receipt_of_another_id_is_not_reused(execution: Execution) -> None:
    failing = check_request(execution) | {"id": "first", "command": "exit 7"}
    run_check(execution, failing, code=1)
    assert run_check(execution, failing | {"id": "second"}, code=1)["reused"] is False


def test_new_commit_with_identical_tree_reuses_receipt(execution: Execution) -> None:
    request = check_request(execution)
    run_check(execution, request)
    execution.git("commit", "--allow-empty", "-q", "-m", "same tree")
    assert run_check(execution, request)["reused"] is True


def test_undeclared_environment_does_not_invalidate_receipt(execution: Execution) -> None:
    request = check_request(execution)
    run_check(execution, request)
    execution.env["EXECUTION_TEST_NOISE"] = "changed"
    assert run_check(execution, request)["reused"] is True


def test_declared_environment_invalidates_receipt(execution: Execution) -> None:
    request = check_request(execution)
    request["cache_context"] = cast(Object, request["cache_context"]) | {"env": ["DECLARED_FLAG"]}
    execution.env["DECLARED_FLAG"] = "one"
    run_check(execution, request)
    assert run_check(execution, request)["reused"] is True
    execution.env["DECLARED_FLAG"] = "two"
    assert run_check(execution, request)["reused"] is False


def test_malformed_declared_environment_cannot_reuse(execution: Execution) -> None:
    request = check_request(execution)
    request["cache_context"] = cast(Object, request["cache_context"]) | {"env": "FLAG"}
    run_check(execution, request)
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


def failing_request(execution: Execution, retry_failed: Object | None) -> Object:
    request = check_request(execution, cacheable=False) | {
        "command": f"printf 'run\\n' >> {shlex.quote(str(execution.root / 'executions'))}; "
        "printf 'FAILED test_a\\n'; exit 3"
    }
    if retry_failed is not None:
        request["retry_failed"] = retry_failed
    return request


def reruns(execution: Execution) -> list[str]:
    path = execution.root / "reruns"
    return path.read_text().splitlines() if path.exists() else []


def rerun_command(execution: Execution, exit_code: int) -> str:
    return f"printf 'rerun\\n' >> {shlex.quote(str(execution.root / 'reruns'))}; exit {exit_code}"


def test_red_check_that_passes_on_failed_rerun_is_flaky(execution: Execution) -> None:
    request = failing_request(execution, {"command": rerun_command(execution, 0)})
    result = run_check(execution, request)
    assert result["exit_code"] == 0
    assert result["flaky"] is True
    assert result["first_exit_code"] == 3
    assert result["cacheable"] is False
    assert reruns(execution) == ["rerun"]
    log = Path(str(result["log"])).read_text()
    assert "FAILED test_a" in log
    assert "rerunning failed tests" in log
    stored = cast(Object, cast(Object, execution.state()["checks"])["test-check"])
    assert stored["flaky"] is True


def test_red_check_stays_red_when_failed_rerun_also_fails(execution: Execution) -> None:
    request = failing_request(execution, {"command": rerun_command(execution, 5)})
    result = run_check(execution, request, code=1)
    assert result["exit_code"] == 5
    assert result["first_exit_code"] == 3
    assert "flaky" not in result
    assert reruns(execution) == ["rerun"]


def test_passing_check_never_runs_failed_rerun(execution: Execution) -> None:
    request = check_request(execution, cacheable=False) | {
        "retry_failed": {"command": rerun_command(execution, 0)}
    }
    result = run_check(execution, request)
    assert "flaky" not in result
    assert reruns(execution) == []


def test_red_check_without_retry_failed_runs_once(execution: Execution) -> None:
    result = run_check(execution, failing_request(execution, None), code=1)
    assert result["exit_code"] == 3
    assert executions(execution) == ["run"]


def test_timed_out_check_is_not_rerun(execution: Execution) -> None:
    request = failing_request(execution, {"command": rerun_command(execution, 0)}) | {
        "command": "sleep 5",
        "timeout_seconds": 0.2,
    }
    result = run_check(execution, request, code=1)
    assert result["timed_out"] is True
    assert reruns(execution) == []


@pytest.mark.parametrize("value", ["pytest --lf", {}, {"command": ""}, {"command": 3}])
def test_malformed_retry_failed_is_rejected(execution: Execution, value: Json) -> None:
    request = check_request(execution, cacheable=False) | {"retry_failed": value}
    run_check(execution, request, code=2)
    assert not (execution.root / "executions").exists()


def test_flaky_check_counts_in_metrics(execution: Execution) -> None:
    run_check(execution, failing_request(execution, {"command": rerun_command(execution, 0)}))
    verification = cast(Object, cast(Object, execution.run("metrics"))["verification"])
    assert verification["checks_flaky"] == 1
    assert verification["checks_passed"] == 1


def test_changed_retry_failed_command_forces_execution(execution: Execution) -> None:
    request = check_request(execution) | {"retry_failed": {"command": "true"}}
    run_check(execution, request)
    assert run_check(execution, request)["reused"] is True
    request["retry_failed"] = {"command": "true; true"}
    assert run_check(execution, request)["reused"] is False


def long_request(execution: Execution, **extra: Json) -> Object:
    return check_request(execution, cacheable=False) | {"timeout_seconds": 600} | extra


def test_long_check_fails_fast_when_disk_is_below_floor(execution: Execution) -> None:
    request = long_request(execution, min_free_gib=10**9)
    result = run_check(execution, request, code=4)
    assert result["status"] == "preflight_failed"
    assert "free" in str(result["message"])
    assert not (execution.root / "executions").exists()
    assert "test-check" not in cast(Object, execution.state()["checks"])


def test_short_check_skips_preflight(execution: Execution) -> None:
    request = long_request(execution, min_free_gib=10**9) | {"timeout_seconds": 10}
    assert run_check(execution, request)["exit_code"] == 0


def test_long_flag_forces_preflight_on_short_timeout(execution: Execution) -> None:
    request = long_request(execution, min_free_gib=10**9, long=True) | {"timeout_seconds": 10}
    assert run_check(execution, request, code=4)["status"] == "preflight_failed"


def test_long_check_with_enough_disk_runs(execution: Execution) -> None:
    assert run_check(execution, long_request(execution, min_free_gib=0.000001))["exit_code"] == 0


def fake_docker(execution: Execution, exit_code: int) -> None:
    bin_dir = execution.root / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text(f"#!/bin/sh\nexit {exit_code}\n")
    docker.chmod(0o755)
    execution.env["PATH"] = f"{bin_dir}:{execution.env['PATH']}"


def test_long_docker_check_fails_fast_when_daemon_is_down(execution: Execution) -> None:
    fake_docker(execution, 1)
    request = long_request(execution) | {"command": "docker compose run tests"}
    result = run_check(execution, request, code=4)
    assert result["status"] == "preflight_failed"
    assert "docker info" in str(result["message"])


def test_long_docker_check_runs_when_daemon_answers(execution: Execution) -> None:
    fake_docker(execution, 0)
    request = long_request(execution) | {"command": "printf 'docker compose\\n'"}
    assert run_check(execution, request)["exit_code"] == 0


def test_durable_job_records_preflight_failure(execution: Execution) -> None:
    path = execution.request("durable", long_request(execution, min_free_gib=10**9))
    execution.run("check-start", "--request", path)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = cast(Object, cast(Object, execution.state().get("check_jobs", {})).get("test-check"))
        if job and job["status"] == "complete":
            break
        time.sleep(0.1)
    status = cast(Object, execution.run("check-status", "--request", path, code=4))
    assert status["status"] == "preflight_failed"
    assert not (execution.root / "executions").exists()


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


def test_cli_persists_matching_check_and_phase_identities_on_python311_and312(
    execution: Execution,
) -> None:
    interpreters = {name: shutil.which(name) for name in ("python3.12", "python3.11")}
    assert all(interpreters.values()), f"Both versioned interpreters are required: {interpreters}"
    check_path = execution.request("check", check_request(execution))
    phase_path = execution.request("phase", phase_request(execution))
    identities: dict[str, Object] = {}

    def invoke(interpreter: str, *args: str) -> Object:
        command = [
            interpreter,
            str(SCRIPT),
            "--dag",
            str(execution.dag),
            "--state",
            str(execution.sidecar),
            *args,
        ]
        result = subprocess.run(
            command, env=execution.env, capture_output=True, text=True, timeout=30
        )
        assert result.returncode == 0, f"{interpreter} {args}:\n{result.stdout}{result.stderr}"
        return cast(Object, json.loads(result.stdout))

    for name, launcher in interpreters.items():
        assert launcher is not None
        # A version-manager shim can alter the environment that the helper fingerprints.
        executable = subprocess.check_output(
            [launcher, "-c", "import sys; print(sys.executable)"],
            env=execution.env,
            text=True,
            timeout=10,
        ).rstrip("\n")
        interpreter = str(Path(executable).resolve(strict=True))
        version = subprocess.check_output(
            [interpreter, "--version"], env=execution.env, text=True, timeout=10
        )
        assert version.startswith(f"Python {name.removeprefix('python')}.")
        # Use the same absolute paths for both fresh states so path identity stays fixed.
        execution.sidecar.unlink()
        assert invoke(interpreter, "init")["state"] == str(execution.sidecar)
        assert invoke(interpreter, "check", "--request", str(check_path))["exit_code"] == 0
        saved = invoke(interpreter, "phase-save", "--request", str(phase_path))
        recovered = invoke(
            interpreter,
            "phase-resume",
            "--unit",
            "A_Unit",
            "--phase",
            "implementation",
            "--worktree",
            str(execution.repo),
        )
        state = execution.state()
        check = cast(dict[str, Object], state["checks"])["test-check"]
        phase = cast(dict[str, Object], state["phases"])["A_Unit:implementation"]
        assert recovered == saved == phase
        assert check["fingerprint"]
        assert check["fingerprint"] == check["after_fingerprint"]
        assert cast(Object, phase["binding"])["unit_digest"]
        identities[name] = {
            "check": check["fingerprint"],
            "check_output": check["log_sha256"],
            "phase": phase["binding"],
        }

    assert identities["python3.11"] == identities["python3.12"]
    assert (execution.root / "executions").read_text().splitlines() == ["run", "run"]


@pytest.mark.parametrize("shell_name", ["bash", "zsh"])
def test_documented_local_receipt_commands_replay_with_spaced_paths(
    execution: Execution,
    shell_name: str,
) -> None:
    docs = SCRIPT.parents[2] / "mz-dev-pipe/skills/build/phases/approved_unit.md"
    recipes = re.findall(r"^python3 .+$", docs.read_text(), re.MULTILINE)
    assert len(recipes) == 4
    assert all(
        recipe.startswith('python3 "<helper_path>" --dag "<dag_path>" --state "<state_path>" ')
        for recipe in recipes
    ), "Expand the documented local helper prefix with each path separately quoted"
    shell = shutil.which(shell_name)
    if shell_name == "zsh" and shell is None:
        pytest.skip("zsh is unavailable for the shell replay")
    assert shell is not None, f"{shell_name} is required for the shell replay"
    shell_flags = ["--noprofile", "--norc"] if shell_name == "bash" else ["-f"]

    script_dir = execution.root / "helper scripts"
    shutil.copytree(SCRIPT.parent, script_dir, ignore=shutil.ignore_patterns("__pycache__"))
    worktree = execution.root / "unit worktree"
    execution.git("worktree", "add", "-q", "--detach", str(worktree))
    with (execution.repo / ".git/info/exclude").open("a") as ignored:
        ignored.write("\n/local state/\n")
    phase = phase_request(execution) | {"worktree": str(worktree)}
    check = check_request(execution) | {"worktree": str(worktree)}
    dag = execution.root / "controller dag.json"
    dag.write_bytes(execution.dag.read_bytes())
    state = worktree / "local state" / "execution.json"
    placeholders = {
        "helper_path": script_dir / SCRIPT.name,
        "dag_path": dag,
        "state_path": state,
        "check_request_path": execution.request("check request", check),
        "phase_request_path": execution.request("phase request", phase),
        "unit_id": "A_Unit",
        "phase": "implementation",
        "worktree": worktree,
    }
    env = execution.env | {"PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"}

    def replay(recipe: str, code: int = 0) -> Object:
        command = re.sub(r"<([^<>]+)>", lambda match: str(placeholders[match[1]]), recipe)
        result = subprocess.run(
            [shell, *shell_flags, "-c", command],
            cwd=worktree,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == code, f"{command}\n{result.stdout}{result.stderr}"
        return cast(Object, json.loads(result.stdout))

    init, check_command, save, resume = recipes
    assert "--worktree" not in resume
    assert replay(init)["state"] == str(state)
    assert replay(check_command)["exit_code"] == 0
    saved = replay(save)
    assert replay(resume) == saved
    persisted = cast(Object, json.loads(state.read_text()))
    assert persisted["dag_path"] == str(dag)
    assert cast(dict[str, Object], persisted["checks"])["test-check"]["worktree"] == str(worktree)
    assert (execution.root / "executions").read_text().splitlines() == ["run"]
    placeholders["worktree"] = execution.repo
    mismatched = replay(f'{resume} --worktree "<worktree>"', code=3)
    assert "stale or absent" in str(mismatched["error"])


def test_phase_recovers_only_validated_artifact(execution: Execution) -> None:
    save_phase(execution, phase_request(execution))
    result = resume_phase(execution)
    assert result["phase"] == "implementation"
    assert result["status"] == "complete"


REGION_START = "// reviewed tests begin"
REGION_END = "// reviewed tests end"
TEST_REGION = (
    f"{REGION_START}\r\n"
    "#[cfg(test)]\r\n"
    "mod tests {\r\n"
    "    #[test]\r\n"
    "    fn expected_value() { assert_eq!(super::value(), 42); }\r\n"
    "}\r\n"
    f"{REGION_END}\r\n"
).encode()


@pytest.fixture
def shared_source(execution: Execution) -> Path:
    source = execution.repo / "lib.rs"
    source.write_bytes(b"fn value() -> u32 { 0 }\r\n" + TEST_REGION)
    return source


def region_phase_request(execution: Execution, phase: str, source: Path) -> Object:
    return phase_request(execution, phase) | {
        "inputs": [str(source), str(execution.repo / "base.txt")],
        "test_regions": {str(source): {"start": REGION_START, "end": REGION_END}},
    }


def test_production_edits_keep_reviewed_in_module_evidence(
    execution: Execution, shared_source: Path
) -> None:
    test_phases = ("test_author", "test_review", "red")
    for phase in test_phases:
        save_phase(execution, region_phase_request(execution, phase, shared_source))

    shared_source.write_bytes(
        b"// Production implementation\r\nfn value() -> u32 { 42 }\r\n" + TEST_REGION
    )
    save_phase(execution, phase_request(execution) | {"inputs": [str(shared_source)]})
    for phase in test_phases:
        assert resume_phase(execution, phase=phase)["status"] == "complete"
    assert resume_phase(execution)["status"] == "complete"

    shared_source.write_bytes(b"fn value() -> u32 { 43 }\r\n" + TEST_REGION)
    for phase in test_phases:
        assert resume_phase(execution, phase=phase)["status"] == "complete"
    resume_phase(execution, code=3)

    (execution.repo / "base.txt").write_text("another phase input changed\n")
    resume_phase(execution, phase="test_author", code=3)


@pytest.mark.parametrize("edit", ["body", "newlines", "missing marker", "duplicate marker"])
def test_in_module_test_changes_invalidate_review_and_successors(
    execution: Execution, shared_source: Path, edit: str
) -> None:
    original = shared_source.read_bytes()
    for phase in ("test_author", "test_review", "red"):
        save_phase(execution, region_phase_request(execution, phase, shared_source))
    save_phase(execution, phase_request(execution))

    changed_region = {
        "body": TEST_REGION.replace(b"42", b"43"),
        "newlines": TEST_REGION.replace(b"\r\n", b"\n"),
        "missing marker": TEST_REGION.replace(REGION_END.encode(), b"// different line"),
        "duplicate marker": TEST_REGION + REGION_START.encode(),
    }[edit]
    shared_source.write_bytes(original.replace(TEST_REGION, changed_region))
    resume_phase(execution, phase="test_review", code=3)
    shared_source.write_bytes(original)
    resume_phase(execution, phase="red", code=3)
    resume_phase(execution, code=3)


@pytest.mark.parametrize(
    "invalid", ["markers", "unlisted path", "symlink", "outside", "late phase"]
)
def test_phase_rejects_unsafe_test_region_bindings(
    execution: Execution, shared_source: Path, invalid: str
) -> None:
    source = shared_source
    if invalid == "symlink":
        source = execution.repo / "linked.rs"
        source.symlink_to(shared_source)
    elif invalid == "outside":
        source = execution.root / "outside.rs"
        source.write_bytes(shared_source.read_bytes())
    phase = "implementation" if invalid == "late phase" else "test_review"
    request = region_phase_request(execution, phase, source)
    if invalid == "markers":
        request["test_regions"] = {str(source): {"start": REGION_END, "end": REGION_START}}
    elif invalid == "unlisted path":
        request["inputs"] = [str(execution.repo / "base.txt")]
    execution.run("phase-save", "--request", execution.request("phase", request), code=2)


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
