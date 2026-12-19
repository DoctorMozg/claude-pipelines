from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import cast

from tests.mz_orchestrate.test_execution import SCRIPT, Json, Object

DAG_SH = SCRIPT.parent / "dag.sh"
DAG_VIEW = SCRIPT.parent / "dag_view.py"


def _build_representative_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    now = int(time.time())
    dag_path = tmp_path / "dag.json"
    exec_path = tmp_path / "execution.json"
    state_path = tmp_path / "state.md"

    # Two finished units with distinct measured durations (10m and 30m) + 2 pending units (2 waves)
    dag_data: Object = {
        "task": "2026_12_19_metrics_demo",
        "project": str(tmp_path),
        "delivery": "pr",
        "shipments": [
            {
                "id": "S1_Main",
                "title": "Main shipment",
                "repo": str(tmp_path),
                "parent": None,
                "shared": [],
                "standalone": "Works standalone",
                "status": "running",
            }
        ],
        "units": [
            {
                "id": "U1_Fast",
                "title": "Fast unit",
                "kind": "change",
                "repo": str(tmp_path),
                "skill": "mz-dev-pipe:build",
                "spec": "Fast",
                "owns": ["src/u1/*"],
                "verify": "pytest tests/u1",
                "depends_on": [],
                "shipment": "S1_Main",
                "estimate_minutes": 15,
                "status": "merged",
                "started_at": now - 2400,
                "ended_at": now - 1800,  # 600s = 10m
            },
            {
                "id": "U2_Slow",
                "title": "Slow unit",
                "kind": "change",
                "repo": str(tmp_path),
                "skill": "mz-dev-pipe:build",
                "spec": "Slow",
                "owns": ["src/u2/*"],
                "verify": "pytest tests/u2",
                "depends_on": [],
                "shipment": "S1_Main",
                "estimate_minutes": 25,
                "status": "merged",
                "started_at": now - 2000,
                "ended_at": now - 200,  # 1800s = 30m
            },
            {
                "id": "U3_Next",
                "title": "Next wave 1",
                "kind": "change",
                "repo": str(tmp_path),
                "skill": "mz-dev-pipe:build",
                "spec": "Next",
                "owns": ["src/u3/*"],
                "verify": "pytest tests/u3",
                "depends_on": ["U1_Fast"],
                "shipment": "S1_Main",
                "estimate_minutes": 20,
                "status": "pending",
            },
            {
                "id": "U4_Final",
                "title": "Next wave 2",
                "kind": "change",
                "repo": str(tmp_path),
                "skill": "mz-dev-pipe:build",
                "spec": "Final",
                "owns": ["src/u4/*"],
                "verify": "pytest tests/u4",
                "depends_on": ["U3_Next"],
                "shipment": "S1_Main",
                "estimate_minutes": 20,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_data))

    exec_data: Object = {
        "schema_version": 1,
        "dag_path": str(dag_path.resolve()),
        "task": "2026_12_19_metrics_demo",
        "merges": {
            "U1_Fast": {
                "unit": "U1_Fast",
                "shipment": "S1_Main",
                "changed_lines": 40,
                "review_attempts": ["sha1"],
                "review_group": "review-0001",
            },
            "U2_Slow": {
                "unit": "U2_Slow",
                "shipment": "S1_Main",
                "changed_lines": 120,
                "review_attempts": ["sha2a", "sha2b"],
                "review_group": "review-0003",
                "repair_scope": {"paths": ["src/u2/a.py"]},
            },
        },
        "groups": {
            "review-0001": {
                "id": "review-0001",
                "shipment": "S1_Main",
                "units": ["U1_Fast"],
                "status": "passed",
                "outcome": "passed",
                "disposition": "accepted",
                "raw_verdict": "PASS",
                "evidence": {"verdict": "PASS"},
            },
            "review-0002": {
                "id": "review-0002",
                "shipment": "S1_Main",
                "units": ["U2_Slow"],
                "status": "failed",
                "outcome": "superseded",
                "superseded": True,
                "previous_outcome": "failed",
                "previous_disposition": "repair_required",
                "previous_raw_verdict": "FAIL",
                "evidence": None,
            },
            "review-0003": {
                "id": "review-0003",
                "shipment": "S1_Main",
                "units": ["U2_Slow"],
                "status": "passed",
                "outcome": "passed",
                "disposition": "accepted_with_deferrals",
                "raw_verdict": "FAIL",
                "repair_scope": {"paths": ["src/u2/a.py"]},
                "evidence": {
                    "verdict": "PASS",
                    "disposition": "accepted_with_deferrals",
                    "deferred": [{"key": "src/u2/a.py:rare-utf8", "reason": "auto"}],
                },
            },
        },
        "findings": {
            "src/u2/a.py:rare-utf8": {
                "id": "src/u2/a.py:rare-utf8",
                "class_id": "rare-utf8",
                "invariant_id": "none",
                "lifecycle": "auto_deferred",
                "actor": "triage",
                "reopened_count": 0,
                "rounds": ["review-0003"],
            },
            "src/u2/a.py:clock-skew": {
                "id": "src/u2/a.py:clock-skew",
                "class_id": "clock-skew",
                "invariant_id": "INV-1",
                "lifecycle": "owner_deferred",
                "actor": "user",
                "reopened_count": 0,
                "rounds": ["review-0003"],
            },
            "src/u3/b.py:data-corrupt": {
                "id": "src/u3/b.py:data-corrupt",
                "class_id": "data-corrupt",
                "invariant_id": "INV-2",
                "lifecycle": "reopened",
                "actor": "triage",
                "reopened_count": 1,
                "rounds": ["review-0002", "S1_Main:final-1"],
            },
        },
        "checks": {
            "merge-U1": {
                "id": "merge-U1",
                "exit_code": 0,
                "timed_out": False,
                "duration_seconds": 42.0,
                "reused": True,
                "reuse_count": 1,
                "time_saved_seconds": 42.0,
            },
            "merge-U2": {
                "id": "merge-U2",
                "exit_code": 1,
                "timed_out": False,
                "duration_seconds": 18.0,
                "reused": False,
                "reuse_count": 0,
                "time_saved_seconds": 0.0,
            },
        },
        "cache_decisions": [
            {
                "id": "merge-U1",
                "decision": "miss",
                "reason": "no_prior_receipt",
                "time_saved_seconds": 0.0,
            },
            {
                "id": "merge-U1",
                "decision": "hit",
                "reason": "exact_fingerprint_match",
                "time_saved_seconds": 42.0,
            },
            {
                "id": "merge-U2",
                "decision": "miss",
                "reason": "no_cache_context",
                "time_saved_seconds": 0.0,
            },
        ],
        "phases": {},
    }
    exec_path.write_text(json.dumps(exec_data))

    state_path.write_text(
        "schema_version: 2\n"
        "Status: running\n"
        "Phase: run\n"
        "what_remains:\n"
        "  - awaiting approval: out-of-plan gate U3_Next\n"
        "  - quota: codex until 2026-12-19T20:00:00Z\n"
    )
    return dag_path, exec_path, state_path


def test_exec_metrics_and_dag_sh_summary_report_full_shipment_focus_telemetry_and_eta_range(
    tmp_path: Path,
) -> None:
    dag_path, exec_path, state_path = _build_representative_fixture(tmp_path)

    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--dag",
            str(dag_path),
            "--state",
            str(exec_path),
            "metrics",
            "--deadline",
            "45",
            "--workers",
            "3",
            "--state-md",
            str(state_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    metrics = cast(Object, json.loads(proc.stdout))

    assert metrics["accepted_clean"] == 1
    assert metrics["accepted_deferred"] == 1
    assert cast(int, metrics["review_rounds"]) >= 3
    assert metrics["first_pass"] == 1
    assert cast(int, metrics["repeats"]) >= 1
    assert cast(int, metrics["open_blockers"]) >= 1
    assert metrics["auto_deferrals"] == 1
    assert metrics["owner_deferrals"] == 1
    assert metrics["reopened"] == 1

    verify = cast(Object, metrics["verification"])
    assert verify["checks_total"] == 2
    assert verify["checks_passed"] == 1
    assert verify["checks_failed"] == 1
    assert verify["cache_hits"] == 1
    assert verify["time_saved_seconds"] == 42.0

    waiting = cast(Object, metrics["waiting"])
    assert waiting["units_waiting"] == 2
    assert len(cast(list[Json], waiting["awaiting_gates"])) == 1
    assert len(cast(list[Json], waiting["quota_waits"])) == 1

    eta = cast(Object, metrics["eta"])
    assert eta["range_available"] is True
    assert cast(int, eta["low_seconds"]) < cast(int, eta["high_seconds"])
    assert "20m" in str(eta["label"])
    assert "1h00m" in str(eta["label"])

    # dag.sh summary with execution.json and state.md emits ETA range and shipment-focus rollup
    sum_proc = subprocess.run(
        [
            "bash",
            str(DAG_SH),
            str(dag_path),
            "summary",
            "45",
            "3",
            str(exec_path),
            str(state_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    line = sum_proc.stdout.strip()
    assert "20m-1h00m to go" in line
    assert "Focus:" in line
    assert "accepted 1 clean/1 deferred" in line
    assert "deferrals 1 auto/1 owner" in line
    assert "reopened 1" in line
    assert "saved 42s" in line


def test_dag_view_renders_shipment_focus_dashboard_metrics_and_eta_range_safely(
    tmp_path: Path,
) -> None:
    dag_path, exec_path, state_path = _build_representative_fixture(tmp_path)
    out_html = tmp_path / "dag.html"

    subprocess.run(
        [
            sys.executable,
            str(DAG_VIEW),
            "--dag",
            str(dag_path),
            "--execution",
            str(exec_path),
            "--state",
            str(state_path),
            "--out",
            str(out_html),
            "--unit-deadline",
            "45",
            "--workers",
            "3",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    html = out_html.read_text(encoding="utf-8")
    assert html.count("<script") == 4
    assert "<b>about 20m-1h00m</b>" in html
    assert "Shipment focus" in html
    assert "1 clean · 1 deferred" in html

    marker = '<script type="application/json" id="dag-data">'
    start = html.index(marker) + len(marker)
    end = html.index("</script>", start)
    panel = cast(Object, json.loads(html[start:end]))
    m = cast(Object, panel["metrics"])
    assert m["accepted_clean"] == 1
    assert m["accepted_deferred"] == 1
    assert m["first_pass"] == 1
    assert m["auto_deferrals"] == 1
    assert m["owner_deferrals"] == 1
    assert m["reopened"] == 1
