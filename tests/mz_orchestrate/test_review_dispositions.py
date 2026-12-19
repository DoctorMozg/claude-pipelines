from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from tests.mz_orchestrate.test_execution import SCRIPT, Execution, Object, ready_ids
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture
SCRIPTS_DIR = SCRIPT.parent
DAG_VIEW_PY = SCRIPTS_DIR / "dag_view.py"


def test_clean_pass_records_accepted_disposition_and_raw_verdict(execution: Execution) -> None:
    execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    group = execution.group()

    execution.review(group)

    record = cast(dict[str, Object], execution.state()["groups"])[str(group["id"])]
    assert record["status"] == "passed"
    assert record["outcome"] == "passed"
    assert record["raw_verdict"] == "PASS"
    assert record["disposition"] == "accepted"
    assert ready_ids(execution) == ["B_Unit"]


def test_triage_deferred_pass_separates_raw_fail_from_accepted_with_deferrals(
    execution: Execution,
) -> None:
    execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    group = execution.group()

    execution.review(
        group,
        verdict="PASS",
        raw_verdict="FAIL",
        deferred=[{"key": "src/A_Unit/value.txt:cosmetic-log", "reason": "low impact auto-defer"}],
        deferred_by="triage",
    )

    record = cast(dict[str, Object], execution.state()["groups"])[str(group["id"])]
    assert record["status"] == "passed"
    assert record["outcome"] == "passed"
    assert record["raw_verdict"] == "FAIL"
    assert record["disposition"] == "accepted_with_deferrals"
    assert ready_ids(execution) == ["B_Unit"]


def test_failed_and_unavailable_reviews_distinguish_repair_required_and_blocked(
    execution: Execution,
) -> None:
    execution.merge("A_Unit")
    g1 = execution.group("snap-1")
    execution.review(g1, code=4, roles=["code"])
    unavailable = cast(dict[str, Object], execution.state()["groups"])[str(g1["id"])]
    assert unavailable["status"] == "unavailable"
    assert unavailable["outcome"] == "invalid_evidence"
    assert unavailable["disposition"] == "blocked"
    assert unavailable["raw_verdict"] == "INCOMPLETE"

    # Retrying unavailable group with a real FAIL preserves the unavailable attempt in history
    execution.review(g1, code=1, verdict="FAIL")
    failed = cast(dict[str, Object], execution.state()["groups"])[str(g1["id"])]
    assert failed["status"] == "failed"
    assert failed["outcome"] == "failed"
    assert failed["disposition"] == "repair_required"
    assert failed["raw_verdict"] == "FAIL"
    history = cast(list[Object], failed["evidence_history"])
    assert len(history) == 1
    assert history[0]["disposition"] == "blocked"
    assert history[0]["outcome"] == "invalid_evidence"


def test_review_defer_updates_outcome_disposition_raw_verdict_and_preserves_failed_history(
    execution: Execution,
) -> None:
    execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    group = execution.group()
    execution.review(group, code=1, verdict="FAIL")

    deferred_req = execution.request(
        "defer",
        {"deferred": [{"key": "src/A_Unit/value.txt:edge-case", "reason": "owner accepted"}]},
    )
    execution.run("review-defer", "--group", str(group["id"]), "--deferred", deferred_req)

    record = cast(dict[str, Object], execution.state()["groups"])[str(group["id"])]
    assert record["status"] == "passed"
    assert record["outcome"] == "passed"
    assert record["raw_verdict"] == "FAIL"
    assert record["disposition"] == "accepted_with_deferrals"
    assert "failed_evidence" not in record
    history = cast(list[Object], record["evidence_history"])
    assert len(history) == 1
    assert history[0]["disposition"] == "repair_required"
    assert cast(Object, history[0]["evidence"])["verdict"] == "FAIL"
    assert ready_ids(execution) == ["B_Unit"]


def test_superseding_a_passed_group_preserves_superseded_evidence_and_prior_disposition(
    execution: Execution,
) -> None:
    unit = execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    first = execution.group("first-snap")
    execution.review(
        first,
        verdict="PASS",
        raw_verdict="FAIL",
        deferred=[{"key": "src/A_Unit/value.txt:minor", "reason": "auto"}],
        deferred_by="triage",
    )

    execution.repair(unit)

    superseded = cast(dict[str, Object], execution.state()["groups"])[str(first["id"])]
    assert superseded["status"] == "failed"
    assert superseded["outcome"] == "superseded"
    assert superseded["previous_outcome"] == "passed"
    assert superseded["previous_disposition"] == "accepted_with_deferrals"
    assert superseded["previous_raw_verdict"] == "FAIL"
    assert superseded["evidence"] is None
    saved_ev = cast(Object, superseded["superseded_evidence"])
    assert saved_ev["verdict"] == "PASS"
    assert saved_ev["raw_verdict"] == "FAIL"
    assert ready_ids(execution) == []


def test_historical_unknown_and_legacy_review_defer_records_classify_safely(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS_DIR))
    reviews_mod = importlib.import_module("execution_reviews")

    # Legacy review-defer had status=passed, outcome=failed, deferred_by=user, no disposition
    legacy_defer: dict[str, Any] = {
        "id": "review-0001",
        "units": ["A_Unit"],
        "status": "passed",
        "outcome": "failed",
        "evidence": {
            "verdict": "PASS",
            "deferred": [{"key": "a.py:nit", "reason": "ok"}],
            "deferred_by": "user",
        },
    }
    classified_defer = cast(dict[str, Any], reviews_mod.classify_group_record(legacy_defer))
    assert classified_defer["disposition"] == "accepted_with_deferrals"
    assert classified_defer["raw_verdict"] == "FAIL"
    assert classified_defer["effective_outcome"] == "passed"

    # Legacy sparse group without outcome/evidence/failure preserves unknown instead of fabricating
    legacy_unknown: dict[str, Any] = {
        "id": "review-0002",
        "units": ["A_Unit"],
        "status": "failed",
        "evidence": None,
    }
    classified_unknown = cast(dict[str, Any], reviews_mod.classify_group_record(legacy_unknown))
    assert classified_unknown["disposition"] == "unknown"
    assert classified_unknown["raw_verdict"] == "unknown"

    # Also verify dag_view renders both legacy records cleanly with their classified dispositions
    dag_path = tmp_path / "dag.json"
    dag_path.write_text(
        json.dumps(
            {
                "task": "t_hist",
                "project": str(tmp_path),
                "delivery": "local",
                "shipments": [
                    {
                        "id": "S1_Main",
                        "title": "Main",
                        "repo": str(tmp_path),
                        "parent": None,
                        "shared": [],
                        "standalone": "works",
                    }
                ],
                "units": [
                    {
                        "id": "A_Unit",
                        "title": "A",
                        "kind": "change",
                        "repo": str(tmp_path),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Do A",
                        "owns": ["a.py"],
                        "verify": "true",
                        "depends_on": [],
                        "shipment": "S1_Main",
                        "estimate_minutes": 5,
                        "status": "merged",
                    }
                ],
            }
        )
    )
    exec_path = tmp_path / "execution.json"
    exec_path.write_text(
        json.dumps(
            {
                "merges": {},
                "groups": {"review-0001": legacy_defer, "review-0002": legacy_unknown},
                "checks": {},
            }
        )
    )
    out_html = tmp_path / "dag.html"
    proc = subprocess.run(
        [
            sys.executable,
            str(DAG_VIEW_PY),
            "--dag",
            str(dag_path),
            "--execution",
            str(exec_path),
            "--out",
            str(out_html),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    html_text = out_html.read_text()
    assert '"disposition":"accepted_with_deferrals"' in html_text
    assert '"disposition":"unknown"' in html_text
