from __future__ import annotations

import shlex
from pathlib import Path
from typing import cast

import pytest

from tests.mz_orchestrate.test_execution import Execution, Json, Object
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture


def _run_check(execution: Execution, req_name: str, payload: Object, *, code: int = 0) -> Object:
    path = execution.request(req_name, payload)
    return cast(Object, execution.run("check", "--request", path, code=code))


def test_ordinary_cache_hit_persists_reused_true_reuse_count_time_saved_and_cache_decisions(
    execution: Execution,
) -> None:
    counter = execution.root / "runs.txt"
    req: Object = {
        "id": "hermetic-suite",
        "worktree": str(execution.repo),
        "command": f"sleep 0.05; printf 'ran\\n' >> {shlex.quote(str(counter))}",
        "timeout_seconds": 10,
        "cache_context": {
            "complete": True,
            "toolchain": "py312-pytest",
            "extra_inputs": [],
        },
    }

    first = _run_check(execution, "c1", req)
    assert first["reused"] is False
    first_dur = float(cast(float, first["duration_seconds"]))
    assert first_dur >= 0.04

    state1 = execution.state()
    stored1 = cast(dict[str, Object], state1["checks"])["hermetic-suite"]
    assert stored1["reused"] is False
    assert stored1["reuse_count"] == 0
    assert stored1["cache_decision"] == "miss"
    assert stored1["cache_reason"] == "no_prior_receipt"

    decisions1 = [cast(Object, d) for d in cast(list[Json], state1["cache_decisions"])]
    assert len(decisions1) == 1
    assert decisions1[0]["decision"] == "miss"
    assert decisions1[0]["reason"] == "no_prior_receipt"
    assert decisions1[0]["time_saved_seconds"] == 0.0

    # Second run: cache HIT must persist reused=True, reuse_count=1, and time_saved_seconds on disk!
    second = _run_check(execution, "c2", req)
    assert second["reused"] is True
    assert second["reuse_count"] == 1
    assert cast(float, second["time_saved_seconds"]) == pytest.approx(first_dur)

    state2 = execution.state()
    stored2 = cast(dict[str, Object], state2["checks"])["hermetic-suite"]
    assert stored2["reused"] is True
    assert stored2["reuse_count"] == 1
    assert stored2["cache_decision"] == "hit"
    assert stored2["cache_reason"] == "exact_fingerprint_match"
    assert cast(float, stored2["time_saved_seconds"]) == pytest.approx(first_dur)

    # Third run: accumulates reuse_count=2 and 2x time_saved_seconds, still only 1 real execution!
    third = _run_check(execution, "c3", req)
    assert third["reused"] is True
    assert third["reuse_count"] == 2
    assert counter.read_text().splitlines() == ["ran"]

    state3 = execution.state()
    stored3 = cast(dict[str, Object], state3["checks"])["hermetic-suite"]
    assert stored3["reuse_count"] == 2
    assert cast(float, stored3["time_saved_seconds"]) == pytest.approx(first_dur * 2)

    decisions3 = [cast(Object, d) for d in cast(list[Json], state3["cache_decisions"])]
    assert [d["decision"] for d in decisions3] == ["miss", "hit", "hit"]
    assert [d["reason"] for d in decisions3] == [
        "no_prior_receipt",
        "exact_fingerprint_match",
        "exact_fingerprint_match",
    ]
    assert sum(float(cast(float, d["time_saved_seconds"])) for d in decisions3) == pytest.approx(
        first_dur * 2
    )


def test_records_exact_miss_reasons_and_preserves_exact_tree_invalidation(
    execution: Execution,
) -> None:
    # 1. Null cache_context -> no_cache_context
    _run_check(
        execution,
        "null-ctx",
        {
            "id": "chk-null",
            "worktree": str(execution.repo),
            "command": "true",
            "timeout_seconds": 10,
            "cache_context": None,
        },
    )
    # 2. Incomplete cache_context -> incomplete_cache_context
    _run_check(
        execution,
        "inc-ctx",
        {
            "id": "chk-inc",
            "worktree": str(execution.repo),
            "command": "true",
            "timeout_seconds": 10,
            "cache_context": {"complete": False},
        },
    )
    # 3. Prior failed receipt -> prior_failed
    fail_req: Object = {
        "id": "chk-fail",
        "worktree": str(execution.repo),
        "command": "exit 1",
        "timeout_seconds": 10,
        "cache_context": {"complete": True, "toolchain": "v1", "extra_inputs": []},
    }
    _run_check(execution, "fail-1", fail_req, code=1)
    _run_check(execution, "fail-2", fail_req, code=1)

    # 4. Prior input-mutating command -> prior_not_cacheable
    mut_req: Object = {
        "id": "chk-mut",
        "worktree": str(execution.repo),
        "command": "printf 'x' >> mut.txt",
        "timeout_seconds": 10,
        "cache_context": {"complete": True, "toolchain": "v1", "extra_inputs": []},
    }
    _run_check(execution, "mut-1", mut_req)
    _run_check(execution, "mut-2", mut_req)
    (execution.repo / "mut.txt").unlink()

    # 5. Corrupt log -> log_missing_or_corrupt, then tree edit -> fingerprint_changed
    tree_req: Object = {
        "id": "chk-tree",
        "worktree": str(execution.repo),
        "command": "printf 'clean\\n'",
        "timeout_seconds": 10,
        "cache_context": {"complete": True, "toolchain": "v1", "extra_inputs": []},
    }
    r_tree1 = _run_check(execution, "tree-1", tree_req)
    Path(str(r_tree1["log"])).write_text("tampered log\n")
    _run_check(execution, "tree-corrupt", tree_req)

    (execution.repo / "base.txt").write_text("edited exact tree\n")
    r_tree_changed = _run_check(execution, "tree-changed", tree_req)
    assert r_tree_changed["reused"] is False

    decisions = [cast(Object, d) for d in cast(list[Json], execution.state()["cache_decisions"])]
    reasons = [str(d["reason"]) for d in decisions]
    assert reasons == [
        "no_cache_context",
        "incomplete_cache_context",
        "no_prior_receipt",
        "prior_failed",
        "no_prior_receipt",
        "prior_not_cacheable",
        "no_prior_receipt",
        "log_missing_or_corrupt",
        "fingerprint_changed",
    ]
