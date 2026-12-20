from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import cast

from tests.mz_orchestrate.test_execution import SCRIPT, Execution, Object
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture

REQUIRED_FINDING_KEYS = {
    "id",
    "class_id",
    "invariant_id",
    "location",
    "trigger",
    "impact",
    "frequency",
    "evidence",
    "source",
    "reason",
    "actor",
    "recurrence",
    "rounds",
    "lifecycle",
}


def test_triage_immediately_persists_structured_findings_and_dedupes_across_rounds_and_shipments(
    execution: Execution,
) -> None:
    req1 = execution.request(
        "triage-r1",
        {
            "mode": "manual",
            "stage": "grouped",
            "round": "review-0001",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/warn.py:invalid-utf8-path",
                    "class_id": "invalid-utf8-path",
                    "invariant_id": "INV-warn-path",
                    "location": "src/warn.py:14",
                    "summary": "Warning path garbled on invalid UTF-8 filename",
                    "trigger": "non-UTF-8 byte sequence in path",
                    "impact": "moderate",
                    "frequency": "exceptional",
                    "evidence": "src/warn.py:14 decode(errors='replace')",
                    "source": "code:codex",
                    "reason": "diagnostic path only",
                }
            ],
        },
    )
    execution.run("triage", "--request", req1)

    findings = cast(dict[str, Object], execution.state()["findings"])
    assert len(findings) == 1
    fid, record = next(iter(findings.items()))
    assert set(record) >= REQUIRED_FINDING_KEYS
    assert record["class_id"] == "invalid-utf8-path"
    assert record["invariant_id"] == "INV-warn-path"
    assert record["actor"] == "triage"
    assert record["lifecycle"] == "auto_deferred"
    assert record["recurrence"] == 1
    assert record["rounds"] == ["review-0001"]
    assert record["shipments"] == ["S1_Main"]

    # Same defect class at a shifted line in a child shipment final review deduplicates cleanly
    req2 = execution.request(
        "triage-r2",
        {
            "mode": "auto",
            "stage": "shipment",
            "round": "S2_Child:final-1",
            "shipment": "S2_Child",
            "units": ["B_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/warn.py:invalid-utf8-path",
                    "location": "src/warn.py:22",
                    "summary": "Same UTF-8 warning location quirk",
                    "trigger": "non-UTF-8 byte sequence in path",
                    "impact": "moderate",
                    "frequency": "exceptional",
                    "evidence": "src/warn.py:22",
                    "source": "final:claude",
                    "reason": "same class",
                }
            ],
        },
    )
    execution.run("triage", "--request", req2)

    findings_after = cast(dict[str, Object], execution.state()["findings"])
    assert list(findings_after) == [fid]
    merged = findings_after[fid]
    assert merged["recurrence"] == 2
    assert merged["rounds"] == ["review-0001", "S2_Child:final-1"]
    assert merged["shipments"] == ["S1_Main", "S2_Child"]
    assert merged["lifecycle"] == "auto_deferred"


def test_user_defer_decision_is_preserved_across_rounds_until_risk_increases(
    execution: Execution,
) -> None:
    execution.merge("A_Unit")
    group = execution.group()
    # Round 1: blocking moderate/routine finding fails group
    r1 = execution.request(
        "triage-block",
        {
            "mode": "manual",
            "stage": "grouped",
            "round": str(group["id"]),
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/A_Unit/value.txt:cache-ttl-skew",
                    "class_id": "cache-ttl-skew",
                    "invariant_id": "A_Unit/review-0001/1",
                    "location": "src/A_Unit/value.txt:1",
                    "summary": "Stale cache entry lasts 5s longer on clock skew",
                    "trigger": "NTP step backward",
                    "impact": "moderate",
                    "frequency": "routine",
                    "evidence": "monotonic not used",
                    "source": "code",
                    "reason": "routine skew",
                }
            ],
        },
    )
    out1 = cast(Object, execution.run("triage", "--request", r1))
    assert out1["disposition"] == "repair_required"
    execution.review(group, code=1, verdict="FAIL")

    # User explicitly defers at out-of-plan gate via review-defer
    defer_req = execution.request(
        "user-defer",
        {
            "deferred": [
                {
                    "key": "src/A_Unit/value.txt:cache-ttl-skew",
                    "reason": "owner accepted 5s skew for v1",
                }
            ]
        },
    )
    execution.run("review-defer", "--group", str(group["id"]), "--deferred", defer_req)

    findings = cast(dict[str, Object], execution.state()["findings"])
    record = findings["src/A_Unit/value.txt:cache-ttl-skew"]
    assert record["actor"] == "user"
    assert record["lifecycle"] == "owner_deferred"
    assert record["reason"] == "owner accepted 5s skew for v1"

    # Round 2 (shipment final review): re-raised at SAME moderate/routine risk -> preserved!
    r2 = execution.request(
        "triage-same-risk",
        {
            "mode": "manual",
            "stage": "shipment",
            "round": "S1_Main:final-1",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/A_Unit/value.txt:cache-ttl-skew",
                    "location": "src/A_Unit/value.txt:3",
                    "summary": "Stale cache entry lasts 5s longer on clock skew",
                    "trigger": "NTP step backward",
                    "impact": "moderate",
                    "frequency": "routine",
                    "evidence": "same check",
                    "source": "final",
                    "reason": "reviewer re-raised",
                }
            ],
        },
    )
    out2 = cast(Object, execution.run("triage", "--request", r2))
    assert out2["verdict"] == "PASS"
    assert out2["disposition"] == "accepted_with_deferrals"
    preserved = cast(dict[str, Object], execution.state()["findings"])[
        "src/A_Unit/value.txt:cache-ttl-skew"
    ]
    assert preserved["actor"] == "user"
    assert preserved["lifecycle"] == "owner_deferred"
    assert preserved["recurrence"] == 2

    # Round 3: new evidence reveals data_loss mandatory override -> MUST reopen!
    r3 = execution.request(
        "triage-increased-risk",
        {
            "mode": "manual",
            "stage": "shipment",
            "round": "S1_Main:final-2",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/A_Unit/value.txt:cache-ttl-skew",
                    "location": "src/A_Unit/value.txt:3",
                    "summary": "Clock skew overwrites newer committed record",
                    "trigger": "NTP step backward during write",
                    "impact": "high",
                    "frequency": "routine",
                    "overrides": ["data_loss"],
                    "evidence": "corrupts newer row",
                    "source": "final",
                    "reason": "causes silent data loss",
                }
            ],
        },
    )
    out3 = cast(Object, execution.run("triage", "--request", r3))
    assert out3["verdict"] == "FAIL"
    assert out3["disposition"] == "repair_required"
    reopened = cast(dict[str, Object], execution.state()["findings"])[
        "src/A_Unit/value.txt:cache-ttl-skew"
    ]
    assert reopened["lifecycle"] == "reopened"
    assert reopened["previous_lifecycle"] == "owner_deferred"
    assert reopened["recurrence"] == 3


def test_renders_task_deferred_report_deferred_repo_deferred_and_aligns_settled_ledger(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    (project / ".mz").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(project)], check=True)
    (project / ".gitignore").write_text(".mz/\n")
    subprocess.run(["git", "-C", str(project), "config", "user.name", "t"], check=True)
    subprocess.run(
        ["git", "-C", str(project), "config", "user.email", "t@example.invalid"], check=True
    )
    subprocess.run(["git", "-C", str(project), "add", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(project), "commit", "-q", "-m", "init"], check=True)

    # Pre-populate repository-wide .mz/reports/deferred.md with an earlier task's entry
    reports_dir = project / ".mz/reports"
    reports_dir.mkdir(parents=True)
    repo_deferred = reports_dir / "deferred.md"
    repo_deferred.write_text(
        "# Repository Deferred Findings\n\n"
        "<!-- BEGIN TASK 2026_12_01_orchestrate_prev -->\n"
        "## Task `2026_12_01_orchestrate_prev`\n\n"
        "- id: src/old.py:legacy-quirk | class: legacy-quirk | "
        "location: src/old.py:9 | by: triage\n"
        "<!-- END TASK 2026_12_01_orchestrate_prev -->\n"
    )

    task_name = "2026_12_19_orchestrate_focus"
    task_dir = project / ".mz/task" / task_name
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    sidecar_path = task_dir / "execution.json"
    dag_path.write_text(
        json.dumps(
            {
                "task": task_name,
                "project": str(project),
                "delivery": "local",
                "shipments": [
                    {
                        "id": "S1_Main",
                        "title": "Main",
                        "repo": str(project),
                        "parent": None,
                        "shared": [],
                        "standalone": "works",
                    }
                ],
                "units": [
                    {
                        "id": "A_Unit",
                        "title": "Unit A",
                        "kind": "change",
                        "repo": str(project),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Do A",
                        "owns": ["src/*"],
                        "verify": "true",
                        "depends_on": [],
                        "shipment": "S1_Main",
                        "estimate_minutes": 10,
                        "status": "merged",
                    }
                ],
            }
        )
    )
    # Pre-existing defended entry in settled.md must never be overwritten
    settled_path = task_dir / "settled.md"
    settled_path.write_text(
        "- key: src/other.py:false-positive\n"
        "  finding: Reviewer misread guard\n"
        "  outcome: defended\n"
        "  reason: Guard at line 8 already checks None.\n"
        "  round: review-0001\n"
    )

    triage_req = task_dir / "triage.json"
    triage_req.write_text(
        json.dumps(
            {
                "mode": "auto",
                "stage": "grouped",
                "round": "review-0002",
                "shipment": "S1_Main",
                "units": ["A_Unit"],
                "raw_verdict": "FAIL",
                "findings": [
                    {
                        "key": "src/parser.py:escaped-quote-prose",
                        "class_id": "escaped-quote-prose",
                        "invariant_id": "none",
                        "location": "src/parser.py:88",
                        "summary": "Escaped quote inside prose note trims trailing space",
                        "trigger": "nested backslash quote in comment",
                        "impact": "low",
                        "frequency": "rare",
                        "evidence": "src/parser.py:88",
                        "source": "code",
                        "reason": "cosmetic prose edge case",
                    }
                ],
            }
        )
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--dag",
            str(dag_path),
            "--state",
            str(sidecar_path),
            "triage",
            "--request",
            str(triage_req),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(proc.stdout)["disposition"] == "accepted_with_deferrals"

    task_deferred = (task_dir / "deferred.md").read_text()
    report_deferred = (reports_dir / f"{task_name}_deferred.md").read_text()
    repo_wide = repo_deferred.read_text()
    settled_text = settled_path.read_text()

    assert "class: escaped-quote-prose" in task_deferred
    assert "location: src/parser.py:88" in task_deferred
    assert "by: triage" in task_deferred

    assert f"# Deferred findings: {task_name}" in report_deferred
    assert "escaped-quote-prose" in report_deferred

    # Repository-wide deferred.md retains prior task AND includes current task
    assert "2026_12_01_orchestrate_prev" in repo_wide
    assert "legacy-quirk" in repo_wide
    assert task_name in repo_wide
    assert "escaped-quote-prose" in repo_wide

    # settled.md keeps prior defended entry verbatim and appends downgraded alignment entry
    assert "key: src/other.py:false-positive" in settled_text
    assert "outcome: defended" in settled_text
    assert "key: src/parser.py:escaped-quote-prose" in settled_text
    assert "outcome: downgraded" in settled_text
    assert "severity: Minor" in settled_text

    # Reopening removes it from active deferred reports and appends reopened to settled.md
    reopen_req = task_dir / "reopen.json"
    reopen_req.write_text(
        json.dumps(
            {
                "mode": "auto",
                "stage": "shipment",
                "round": "S1_Main:final-1",
                "shipment": "S1_Main",
                "units": ["A_Unit"],
                "raw_verdict": "FAIL",
                "findings": [
                    {
                        "key": "src/parser.py:escaped-quote-prose",
                        "class_id": "escaped-quote-prose",
                        "location": "src/parser.py:88",
                        "summary": "Escaped quote drops following statement",
                        "trigger": "escaped quote in config",
                        "impact": "high",
                        "frequency": "routine",
                        "overrides": ["broken_core_workflow"],
                        "evidence": "truncates AST",
                        "source": "final",
                        "reason": "breaks core config parsing",
                    }
                ],
            }
        )
    )
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--dag",
            str(dag_path),
            "--state",
            str(sidecar_path),
            "triage",
            "--request",
            str(reopen_req),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "None." in (task_dir / "deferred.md").read_text()
    assert "None." in (reports_dir / f"{task_name}_deferred.md").read_text()
    assert "outcome: reopened" in settled_path.read_text()


def test_fixed_finding_recurring_reopens_as_regression_and_findings_sync_renders_artifacts(
    execution: Execution,
    tmp_path: Path,
) -> None:
    req1 = execution.request(
        "triage-open",
        {
            "mode": "manual",
            "stage": "grouped",
            "round": "review-0001",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/auth.py:null-session",
                    "class_id": "null-session",
                    "invariant_id": "INV-session-nonnull",
                    "location": "src/auth.py:42",
                    "summary": "Null session bypasses role check",
                    "trigger": "expired cookie header",
                    "impact": "high",
                    "frequency": "occasional",
                    "evidence": "src/auth.py:42",
                    "source": "code",
                    "reason": "blocks login boundary",
                }
            ],
        },
    )
    out1 = cast(Object, execution.run("triage", "--request", req1))
    assert out1["disposition"] == "repair_required"
    assert (
        cast(dict[str, Object], execution.state()["findings"])["src/auth.py:null-session"][
            "lifecycle"
        ]
        == "open"
    )

    # Mark finding fixed via findings-upsert after repair
    upsert_req = execution.request(
        "upsert-fixed",
        {
            "round": "repair-1",
            "shipment": "S1_Main",
            "findings": [
                {
                    "key": "src/auth.py:null-session",
                    "lifecycle": "fixed",
                    "actor": "controller",
                    "reason": "guarded null session in repair-1",
                },
                {
                    "key": "src/log.py:banner-spacing",
                    "class_id": "banner-spacing",
                    "location": "src/log.py:8",
                    "summary": "Extra space in startup banner",
                    "trigger": "verbose startup",
                    "impact": "cosmetic",
                    "frequency": "rare",
                    "lifecycle": "auto_deferred",
                    "actor": "triage",
                    "reason": "cosmetic spacing",
                },
            ],
        },
    )
    execution.run("findings-upsert", "--request", upsert_req)
    assert (
        cast(dict[str, Object], execution.state()["findings"])["src/auth.py:null-session"][
            "lifecycle"
        ]
        == "fixed"
    )

    # If fixed finding recurs in final review even at low severity, it reopens as a regression
    req2 = execution.request(
        "triage-recur",
        {
            "mode": "auto",
            "stage": "shipment",
            "round": "S1_Main:final-1",
            "shipment": "S1_Main",
            "units": ["A_Unit"],
            "raw_verdict": "FAIL",
            "findings": [
                {
                    "key": "src/auth.py:null-session",
                    "location": "src/auth.py:45",
                    "summary": "Null session guard bypassed via empty string",
                    "trigger": "empty cookie header",
                    "impact": "low",
                    "frequency": "rare",
                    "evidence": "src/auth.py:45",
                    "source": "final",
                    "reason": "regression",
                }
            ],
        },
    )
    out2 = cast(Object, execution.run("triage", "--request", req2))
    assert out2["verdict"] == "FAIL"
    assert out2["disposition"] == "repair_required"
    reopened = cast(dict[str, Object], execution.state()["findings"])["src/auth.py:null-session"]
    assert reopened["lifecycle"] == "reopened"
    assert reopened["previous_lifecycle"] == "fixed"
    assert reopened["reopened_count"] == 1

    # Explicit EXEC findings-sync renders all three deferred markdown files and settled.md
    sync_task_dir = tmp_path / "sync_task"
    sync_proj_dir = tmp_path / "sync_proj"
    sync_out = cast(
        Object,
        execution.run(
            "findings-sync",
            "--task-dir",
            str(sync_task_dir),
            "--project-root",
            str(sync_proj_dir),
        ),
    )
    assert sync_out["deferred_count"] == 1
    assert "banner-spacing" in (sync_task_dir / "deferred.md").read_text()
    assert "banner-spacing" in Path(str(sync_out["report_deferred"])).read_text()
    assert "banner-spacing" in (sync_proj_dir / ".mz/reports/deferred.md").read_text()
    assert "key: src/log.py:banner-spacing" in (sync_task_dir / "settled.md").read_text()
