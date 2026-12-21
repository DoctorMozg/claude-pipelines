from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

from tests.mz_orchestrate.test_execution import SCRIPT, Json, Object

SCRIPTS_DIR = SCRIPT.parent
DAG_SH = SCRIPTS_DIR / "dag.sh"
INTEGRATE_SH = SCRIPTS_DIR / "integrate.sh"


def _git_env(home: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }


def _init_repo(repo: Path, env: dict[str, str]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], env=env, check=True)
    (repo / ".gitignore").write_text(".mz/\n")
    (repo / "src/invoices").mkdir(parents=True)
    (repo / "src/invoices/model.py").write_text(
        "class Invoice:\n"
        "    def __init__(self, invoice_id: str, amount_cents: int) -> None:\n"
        "        self.invoice_id = invoice_id\n"
        "        self.amount_cents = amount_cents\n\n"
        "def create_invoice(invoice_id: str, amount_cents: int) -> Invoice:\n"
        "    return Invoice(invoice_id, amount_cents)\n\n"
        "class InvoiceStatus:\n"
        "    OPEN = 'open'\n"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], env=env, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], env=env, check=True)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _run_exec_any(dag_path: Path, state_path: Path, *args: str, code: int = 0) -> Json:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--dag", str(dag_path), "--state", str(state_path), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == code, (
        f"expected {code}, got {proc.returncode}: {proc.stdout}\n{proc.stderr}"
    )
    return cast(Json, json.loads(proc.stdout))


def _run_exec(dag_path: Path, state_path: Path, *args: str, code: int = 0) -> Object:
    return cast(Object, _run_exec_any(dag_path, state_path, *args, code=code))


def _pass_unit_merge_and_review(
    repo: Path,
    dag_path: Path,
    state_path: Path,
    *,
    unit_id: str,
    branch: str,
    base_sha: str,
    file_updates: dict[str, str],
    env: dict[str, str],
    group_idx: int,
) -> str:
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "-B", branch, base_sha],
        env=env,
        check=True,
    )
    for rel, content in file_updates.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        subprocess.run(["git", "-C", str(repo), "add", rel], env=env, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", unit_id], env=env, check=True)
    unit_head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], env=env, check=True)
    subprocess.run(
        ["git", "-C", str(repo), "merge", "-q", "--no-ff", branch, "-m", f"merge {unit_id}"],
        env=env,
        check=True,
    )
    merge_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(
        [
            "bash",
            str(DAG_SH),
            str(dag_path),
            "mark",
            unit_id,
            "merged",
            f"base_commit={base_sha}",
            f"head_commit={unit_head}",
            f"branch={branch}",
        ],
        check=True,
    )
    _run_exec(
        dag_path,
        state_path,
        "record-merge",
        "--unit",
        unit_id,
        "--worktree",
        str(repo),
        "--commit",
        merge_sha,
    )
    snap = repo / f".mz/snapshots/g{group_idx}"
    g = _run_exec(
        dag_path,
        state_path,
        "group",
        "--worktree",
        str(repo),
        "--snapshot-path",
        str(snap),
    )
    art = repo / f".mz/task/review_{group_idx}.md"
    art.parent.mkdir(parents=True, exist_ok=True)
    art.write_text("VERDICT: PASS\n")
    import hashlib

    art_sha = hashlib.sha256(art.read_bytes()).hexdigest()
    ev_path = repo / f".mz/task/ev_{group_idx}.json"
    ev_path.write_text(
        json.dumps(
            {
                "group": g["id"],
                "base": g["base"],
                "head": g["head"],
                "units": g["units"],
                "coverage": g["units"],
                "raw_verdict": "PASS",
                "verdict": "PASS",
                "disposition": "accepted",
                "isolation": "qualified",
                "roles": ["code", "design"],
                "artifacts": [{"path": str(art), "sha256": art_sha}],
            }
        )
    )
    _run_exec(
        dag_path,
        state_path,
        "review-result",
        "--group",
        str(g["id"]),
        "--evidence",
        str(ev_path),
    )
    return merge_sha


def test_m2_and_m3_reconcile_caches_evidence_ignores_unrelated_edits_and_propagates_selectively(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_repo(repo, env)

    task_dir = repo / ".mz/task/t1"
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    dag_obj: Object = {
        "task": "2026_12_19_stage_b",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Billing",
                "title": "Billing",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Billing works standalone",
            }
        ],
        "units": [
            {
                "id": "U1_Model",
                "title": "Model",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Update model",
                "owns": ["src/invoices/model.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1_Billing",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U2_Create_Endpoint",
                "title": "Create endpoint",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": (
                    "## Goal\nExpose POST /invoices.\n\n"
                    "## Given by U1_Model\n"
                    "Call `create_invoice(invoice_id: str, amount_cents: int) -> Invoice`.\n\n"
                    "## Acceptance\n- POST /invoices returns 201 with invoice_id."
                ),
                "owns": ["src/invoices/api.py"],
                "verify": "true",
                "depends_on": ["U1_Model"],
                "assumptions": [
                    {
                        "id": "A_Create_Fn",
                        "kind": "api",
                        "dependency": "U1_Model",
                        "subject": "create_invoice",
                        "expected": (
                            "def create_invoice(invoice_id: str, amount_cents: int) -> Invoice"
                        ),
                        "evidence_paths": ["src/invoices/model.py"],
                    }
                ],
                "shipment": "S1_Billing",
                "estimate_minutes": 15,
                "status": "pending",
            },
            {
                "id": "U3_Status_Badge",
                "title": "Status badge",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nRender InvoiceStatus.OPEN.\n\n## Acceptance\n- Shows open badge.",
                "owns": ["src/invoices/badge.py"],
                "verify": "true",
                "depends_on": ["U1_Model"],
                "assumptions": [
                    {
                        "id": "A_Status_Const",
                        "kind": "symbol",
                        "dependency": "U1_Model",
                        "subject": "InvoiceStatus",
                        "expected": "OPEN = 'open'",
                        "evidence_paths": ["src/invoices/model.py"],
                    }
                ],
                "shipment": "S1_Billing",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U4_Cli_Client",
                "title": "CLI client",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": (
                    "## Goal\nCLI calls post_invoice.\n\n## Acceptance\n- CLI prints created id."
                ),
                "owns": ["src/invoices/cli.py"],
                "verify": "true",
                "depends_on": ["U2_Create_Endpoint"],
                "assumptions": [
                    {
                        "id": "A_Post_Api",
                        "kind": "api",
                        "dependency": "U2_Create_Endpoint",
                        "subject": "post_invoice",
                        "expected": "def post_invoice(payload: dict) -> dict",
                        "evidence_paths": ["src/invoices/api.py"],
                    }
                ],
                "shipment": "S1_Billing",
                "estimate_minutes": 10,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    # Scenario 1: U1 merges an UNRELATED helper refactor + renames create_invoice -> issue_invoice,
    # while leaving InvoiceStatus.OPEN untouched!
    _pass_unit_merge_and_review(
        repo,
        dag_path,
        state_path,
        unit_id="U1_Model",
        branch="orch/t1/U1_Model",
        base_sha=base_sha,
        file_updates={
            "src/invoices/model.py": (
                "# Refactored internal docstring and helper\n"
                "def _normalize_id(raw: str) -> str:\n"
                "    return raw.strip()\n\n"
                "class Invoice:\n"
                "    def __init__(self, invoice_id: str, amount_cents: int) -> None:\n"
                "        self.invoice_id = _normalize_id(invoice_id)\n"
                "        self.amount_cents = amount_cents\n\n"
                "def issue_invoice(invoice_id: str, amount_cents: int) -> Invoice:\n"
                "    return Invoice(invoice_id, amount_cents)\n\n"
                "class InvoiceStatus:\n"
                "    OPEN = 'open'\n"
            )
        },
        env=env,
        group_idx=1,
    )

    # Ready check reconciles against actual integration tree:
    # - U3_Status_Badge is unaffected ("current") despite model.py changing (zero LLM cost).
    # - U2_Create_Endpoint is "needs_refresh" and withheld from ready dispatch,
    #   while its DAG status remains "pending" (freshness recorded separately from status).
    # - U4_Cli_Client stays unaffected because U2's exported contract post_invoice did not change.
    ready_list = cast(list[Object], _run_exec_any(dag_path, state_path, "ready"))
    ready_ids = [str(u["id"]) for u in ready_list]
    assert ready_ids == ["U3_Status_Badge"]

    dag_after_ready = cast(Object, json.loads(dag_path.read_text()))
    u2_dag = next(
        cast(Object, u)
        for u in cast(list[Json], dag_after_ready["units"])
        if cast(Object, u)["id"] == "U2_Create_Endpoint"
    )
    assert u2_dag["status"] == "pending"

    saved_state = cast(Object, json.loads(state_path.read_text()))
    rec_units = cast(Object, cast(Object, saved_state["reconcile"])["units"])
    assert cast(Object, rec_units["U3_Status_Badge"])["freshness"] == "current"
    assert cast(Object, rec_units["U2_Create_Endpoint"])["freshness"] == "needs_refresh"
    assert (
        "U4_Cli_Client" not in rec_units
        or cast(Object, rec_units["U4_Cli_Client"])["freshness"] == "current"
    )

    # Re-running reconcile on unchanged tree hits evidence cache with 0 LLM calls
    rec_dispatch = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U3_Status_Badge",
        "--worktree",
        str(repo),
    )
    assert rec_dispatch["freshness"] == "current"
    assert rec_dispatch["cache_hit"] is True
    assert rec_dispatch["agent_calls"] == 0


def test_m6_controlled_refresh_preserves_original_spec_and_blocks_requirement_or_verify_weakening(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_repo(repo, env)

    task_dir = repo / ".mz/task/t2"
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    original_u2_spec = (
        "## Goal\nExpose POST /invoices.\n\n"
        "## Given by U1_Model\n"
        "Call `create_invoice(invoice_id: str, amount_cents: int) -> Invoice`.\n\n"
        "## Acceptance\n"
        "- POST /invoices returns 201 with invoice_id.\n"
        "- Rejects negative amount_cents with 422.\n\n"
        "## Out of scope\nPDF export."
    )
    dag_obj: Object = {
        "task": "2026_12_19_m6",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Billing",
                "title": "Billing",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Billing works standalone",
            }
        ],
        "units": [
            {
                "id": "U1_Model",
                "title": "Model",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Update model",
                "owns": ["src/invoices/model.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1_Billing",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U2_Create_Endpoint",
                "title": "Create endpoint",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": original_u2_spec,
                "owns": ["src/invoices/api.py"],
                "verify": "pytest tests/test_api.py -q",
                "depends_on": ["U1_Model"],
                "risk": "high",
                "invariants": [
                    {
                        "id": "INV-non-negative",
                        "category": "contract",
                        "invariant": "Negative amounts never persist",
                        "adjacent_case": "amount_cents == -1",
                        "control": "amount_cents == 100 succeeds",
                    }
                ],
                "assumptions": [
                    {
                        "id": "A_Create_Fn",
                        "kind": "api",
                        "dependency": "U1_Model",
                        "subject": "create_invoice",
                        "expected": (
                            "def create_invoice(invoice_id: str, amount_cents: int) -> Invoice"
                        ),
                        "evidence_paths": ["src/invoices/model.py"],
                    }
                ],
                "shipment": "S1_Billing",
                "estimate_minutes": 15,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    merge_sha = _pass_unit_merge_and_review(
        repo,
        dag_path,
        state_path,
        unit_id="U1_Model",
        branch="orch/t2/U1_Model",
        base_sha=base_sha,
        file_updates={
            "src/invoices/model.py": (
                "class Invoice:\n"
                "    def __init__(self, invoice_id: str, amount_cents: int) -> None:\n"
                "        self.invoice_id = invoice_id\n"
                "        self.amount_cents = amount_cents\n\n"
                "def issue_invoice(invoice_id: str, amount_cents: int) -> Invoice:\n"
                "    return Invoice(invoice_id, amount_cents)\n"
            )
        },
        env=env,
        group_idx=1,
    )

    # 1. Attempt to weaken verify or drop an acceptance bullet MUST be refused and mark blocked
    bad_req = task_dir / "bad_refresh.json"
    bad_req.write_text(
        json.dumps(
            {
                "unit": "U2_Create_Endpoint",
                "worktree": str(repo),
                "trigger": "upstream_merge:U1_Model",
                "reason": "upstream_contract_changed",
                "verify": "true",
            }
        )
    )
    _run_exec(dag_path, state_path, "reconcile-refresh", "--request", str(bad_req), code=1)

    bad_spec_req = task_dir / "bad_spec_refresh.json"
    bad_spec_req.write_text(
        json.dumps(
            {
                "unit": "U2_Create_Endpoint",
                "worktree": str(repo),
                "trigger": "upstream_merge:U1_Model",
                "reason": "upstream_contract_changed",
                "proposed_spec": (
                    "## Goal\nExpose POST /invoices.\n\n"
                    "## Given by U1_Model\nCall `issue_invoice`.\n\n"
                    "## Acceptance\n- POST /invoices returns 201 with invoice_id.\n\n"
                    "## Out of scope\nPDF export."
                ),
            }
        )
    )
    _run_exec(dag_path, state_path, "reconcile-refresh", "--request", str(bad_spec_req), code=1)

    # 2. Controlled automatic refresh updates implementation details ONLY, preserves original_spec,
    #    records old/new digest, trigger, evidence, reason, and releases U2 to ready!
    good_req = task_dir / "good_refresh.json"
    good_req.write_text(
        json.dumps(
            {
                "unit": "U2_Create_Endpoint",
                "worktree": str(repo),
                "trigger": f"upstream_merge:U1_Model@{merge_sha[:8]}",
                "reason": "upstream_contract_changed",
                "symbol_renames": {"create_invoice": "issue_invoice"},
                "updated_assumptions": [
                    {
                        "id": "A_Create_Fn",
                        "kind": "api",
                        "dependency": "U1_Model",
                        "subject": "issue_invoice",
                        "expected": (
                            "def issue_invoice(invoice_id: str, amount_cents: int) -> Invoice"
                        ),
                        "evidence_paths": ["src/invoices/model.py"],
                    }
                ],
            }
        )
    )
    ref_out = _run_exec(dag_path, state_path, "reconcile-refresh", "--request", str(good_req))
    assert ref_out["status"] == "refreshed"
    assert ref_out["old_digest"] != ref_out["new_digest"]

    state_after = cast(Object, json.loads(state_path.read_text()))
    history = cast(
        Object,
        cast(Object, cast(Object, state_after["reconcile"])["spec_history"])["U2_Create_Endpoint"],
    )
    assert history["original_spec"] == original_u2_spec
    assert history["original_spec_digest"] == ref_out["old_digest"]
    revisions = cast(list[Object], history["revisions"])
    assert len(revisions) == 1
    assert revisions[0]["old_digest"] == ref_out["old_digest"]
    assert revisions[0]["new_digest"] == ref_out["new_digest"]
    assert revisions[0]["reason"] == "upstream_contract_changed"
    assert len(cast(list[Json], revisions[0]["evidence"])) >= 1

    # Ready now releases U2_Create_Endpoint!
    ready_after = cast(list[Object], _run_exec_any(dag_path, state_path, "ready"))
    assert [str(u["id"]) for u in ready_after] == ["U2_Create_Endpoint"]


def test_m2_m3_pre_integration_rechecks_running_worker_before_merge_and_preserves_usable_work(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_repo(repo, env)

    task_dir = repo / ".mz/task/t3"
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    dag_obj: Object = {
        "task": "2026_12_19_pre_merge",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Billing",
                "title": "Billing",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Billing works standalone",
            }
        ],
        "units": [
            {
                "id": "U1_Fast_Hotfix",
                "title": "Hotfix model signature",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Hotfix model",
                "owns": ["src/invoices/model.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1_Billing",
                "estimate_minutes": 5,
                "status": "pending",
            },
            {
                "id": "U2_Running_Worker",
                "title": "Concurrent endpoint worker",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Build endpoint using create_invoice",
                "owns": ["src/invoices/api.py", "tests/test_api.py"],
                "verify": "true",
                "depends_on": [],
                "assumptions": [],
                "shipment": "S1_Billing",
                "estimate_minutes": 15,
                "status": "running",
                "base_commit": base_sha,
                "branch": "orch/t3/U2_Running_Worker",
                "started_at": 1000,
                "ended_at": 1240,
            },
        ],
    }
    # Give U2 a base assumption on U1 with evidence_paths pointing to src/invoices/model.py
    cast(list[Object], dag_obj["units"])[1]["depends_on"] = ["U1_Fast_Hotfix"]
    cast(list[Object], dag_obj["units"])[1]["assumptions"] = [
        {
            "id": "A_Model_Sig",
            "kind": "api",
            "dependency": "U1_Fast_Hotfix",
            "subject": "create_invoice",
            "expected": "def create_invoice(invoice_id: str, amount_cents: int) -> Invoice",
            "evidence_paths": ["src/invoices/model.py"],
        }
    ]
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    # Create U2's worker worktree & committed work started at base_sha
    worker_wt = tmp_path / "worker_u2"
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "worktree",
            "add",
            "-q",
            "-b",
            "orch/t3/U2_Running_Worker",
            str(worker_wt),
            base_sha,
        ],
        env=env,
        check=True,
    )
    (worker_wt / "src/invoices/api.py").write_text(
        "from src.invoices.model import create_invoice\n"
    )
    (worker_wt / "tests").mkdir(exist_ok=True)
    (worker_wt / "tests/test_api.py").write_text("def test_schema_validation(): assert True\n")
    subprocess.run(["git", "-C", str(worker_wt), "add", "."], env=env, check=True)
    subprocess.run(
        ["git", "-C", str(worker_wt), "commit", "-q", "-m", "orch U2"],
        env=env,
        check=True,
    )
    u2_head = subprocess.run(
        ["git", "-C", str(worker_wt), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(
        [
            "bash",
            str(DAG_SH),
            str(dag_path),
            "mark",
            "U2_Running_Worker",
            "done",
            f"head_commit={u2_head}",
            f"worktree={worker_wt}",
        ],
        check=True,
    )

    # Meanwhile U1_Fast_Hotfix merged a breaking rename onto main (integration tree)!
    _pass_unit_merge_and_review(
        repo,
        dag_path,
        state_path,
        unit_id="U1_Fast_Hotfix",
        branch="orch/t3/U1_Fast_Hotfix",
        base_sha=base_sha,
        file_updates={
            "src/invoices/model.py": (
                "class Invoice:\n    pass\n\n"
                "def issue_invoice_v2("
                "invoice_id: str, amount_cents: int, currency: str) -> Invoice:\n"
                "    return Invoice()\n"
            )
        },
        env=env,
        group_idx=1,
    )

    # BEFORE integrate.sh merge, controller calls reconcile --stage pre_integration
    pre_merge = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "pre_integration",
        "--unit",
        "U2_Running_Worker",
        "--worktree",
        str(repo),
        "--candidate-worktree",
        str(worker_wt),
    )
    assert pre_merge["can_integrate"] is False
    assert pre_merge["freshness"] in {"needs_refresh", "blocked"}
    preserved = cast(Object, pre_merge["preserved_work"])
    assert preserved["keep_checkout"] is True
    assert preserved["head_commit"] == u2_head
    assert "tests/test_api.py" in cast(list[str], preserved["usable_files"])
    assert "src/invoices/api.py" in cast(list[str], preserved["affected_files"])
    assert worker_wt.is_dir()


def test_m7_validates_ownership_generated_paths_running_conflicts_and_serializes_overlaps(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    _init_repo(repo, env)

    task_dir = repo / ".mz/task/t4"
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    # Two sibling shipments S1 and S2 authorize shared literal registry path "src/registry.json",
    # while U3_Incomplete references writing a generated registry file missing from owns!
    dag_obj: Object = {
        "task": "2026_12_19_m7",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Auth",
                "title": "Auth",
                "repo": str(repo),
                "parent": None,
                "shared": ["src/registry.json"],
                "standalone": "Auth works standalone",
            },
            {
                "id": "S2_Billing",
                "title": "Billing",
                "repo": str(repo),
                "parent": None,
                "shared": ["src/registry.json"],
                "standalone": "Billing works standalone",
            },
        ],
        "units": [
            {
                "id": "U1_Auth_Reg",
                "title": "Auth registry",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Register auth in src/registry.json",
                "owns": ["src/auth/*", "src/registry.json"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1_Auth",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U2_Bill_Reg",
                "title": "Billing registry",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Register billing in src/registry.json",
                "owns": ["src/billing/*", "src/registry.json"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S2_Billing",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U3_Independent",
                "title": "Docs",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-creative:document",
                "spec": "Write docs",
                "owns": ["docs/guide.md"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S2_Billing",
                "estimate_minutes": 5,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    # 1. Ownership check honors existing sibling shipment.shared authorization (authorized == True),
    #    while EXEC ready serializes concurrent dispatch so U1 and U2 do NOT run simultaneously!
    own_report = _run_exec(dag_path, state_path, "validate-ownership")
    assert own_report["ok"] is True
    assert len(cast(list[Json], own_report["authorized_overlaps"])) == 1

    ready_wave_1 = cast(list[Object], _run_exec_any(dag_path, state_path, "ready"))
    wave_1_ids = [str(u["id"]) for u in ready_wave_1]
    assert "U1_Auth_Reg" in wave_1_ids
    assert "U3_Independent" in wave_1_ids
    assert "U2_Bill_Reg" not in wave_1_ids  # Serialized behind U1_Auth_Reg!

    # 2. While U1_Auth_Reg is running, U2_Bill_Reg stays serialized due to active unit conflict
    subprocess.run(
        ["bash", str(DAG_SH), str(dag_path), "mark", "U1_Auth_Reg", "running"],
        check=True,
    )
    ready_while_running = cast(list[Object], _run_exec_any(dag_path, state_path, "ready"))
    assert "U2_Bill_Reg" not in [str(u["id"]) for u in ready_while_running]

    # 3. Incomplete ownership on generated/registry path is caught deterministically
    cast(list[Object], dag_obj["units"])[2]["generated_paths"] = ["src/generated/routes.gen.py"]
    cast(list[Object], dag_obj["units"])[0]["status"] = "pending"
    dag_path.write_text(json.dumps(dag_obj))
    own_bad = _run_exec(dag_path, state_path, "validate-ownership", code=1)
    assert own_bad["ok"] is False
    issues = cast(list[Object], own_bad["issues"])
    assert any(
        i["unit"] == "U3_Independent" and i["reason"] == "ownership_incomplete" for i in issues
    )


def test_m2_m3_stacked_shipment_parent_sync_dispatch_auto_refresh_and_transitive_propagation(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_repo(repo, env)

    task_name = "2026_12_19_stacked_sync"
    task_dir = repo / ".mz/task" / task_name
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    dag_obj: Object = {
        "task": task_name,
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Core_Model",
                "title": "Core model",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Core model works standalone",
            },
            {
                "id": "S2_Stacked_Api",
                "title": "Stacked API",
                "repo": str(repo),
                "parent": "S1_Core_Model",
                "shared": [],
                "standalone": "API works on top of S1_Core_Model",
            },
        ],
        "units": [
            {
                "id": "U1_Core",
                "title": "Core model",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Update core model",
                "owns": ["src/invoices/model.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1_Core_Model",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U2_Api",
                "title": "Stacked API",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": (
                    "## Goal\nBuild stacked API.\n\n"
                    "## Given by U1_Core\n"
                    "Use `create_invoice(invoice_id: str, amount_cents: int) -> Invoice`.\n\n"
                    "## Acceptance\n- Returns created invoice JSON."
                ),
                "owns": ["src/invoices/api.py"],
                "verify": "true",
                "depends_on": ["U1_Core"],
                "assumptions": [
                    {
                        "id": "A_Core_Fn",
                        "kind": "api",
                        "dependency": "U1_Core",
                        "subject": "create_invoice",
                        "expected": (
                            "def create_invoice(invoice_id: str, amount_cents: int) -> Invoice"
                        ),
                        "evidence_paths": ["src/invoices/model.py"],
                    }
                ],
                "shipment": "S2_Stacked_Api",
                "estimate_minutes": 15,
                "status": "pending",
            },
            {
                "id": "U3_Sdk",
                "title": "SDK consumer",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nSDK calls post_invoice.\n\n## Acceptance\n- SDK returns dict.",
                "owns": ["src/invoices/sdk.py"],
                "verify": "true",
                "depends_on": ["U2_Api"],
                "assumptions": [
                    {
                        "id": "A_Api_Fn",
                        "kind": "api",
                        "dependency": "U2_Api",
                        "subject": "post_invoice",
                        "expected": "def post_invoice(data: dict) -> dict",
                        "evidence_paths": ["src/invoices/api.py"],
                    }
                ],
                "shipment": "S2_Stacked_Api",
                "estimate_minutes": 10,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    s1_wt = tmp_path / "wt_s1"
    s2_wt = tmp_path / "wt_s2"
    subprocess.run(
        [
            "bash",
            str(INTEGRATE_SH),
            "init",
            str(repo),
            task_name,
            "S1_Core_Model",
            base_sha,
            str(s1_wt),
        ],
        env=env,
        check=True,
    )
    subprocess.run(
        [
            "bash",
            str(INTEGRATE_SH),
            "init",
            str(repo),
            task_name,
            "S2_Stacked_Api",
            f"orchestrate/{task_name}/S1_Core_Model",
            str(s2_wt),
        ],
        env=env,
        check=True,
    )

    # Merge U1_Core into S1_Core_Model worktree with renamed issue_invoice
    u1_branch = f"orch/{task_name}/U1_Core"
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "-B", u1_branch, base_sha],
        env=env,
        check=True,
    )
    (repo / "src/invoices/model.py").write_text(
        "class Invoice:\n"
        "    def __init__(self, invoice_id: str, amount_cents: int) -> None:\n"
        "        self.invoice_id = invoice_id\n"
        "        self.amount_cents = amount_cents\n\n"
        "def issue_invoice(invoice_id: str, amount_cents: int) -> Invoice:\n"
        "    return Invoice(invoice_id, amount_cents)\n"
    )
    subprocess.run(["git", "-C", str(repo), "add", "src/invoices/model.py"], env=env, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "U1_Core"], env=env, check=True)
    u1_head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], env=env, check=True)

    subprocess.run(
        ["bash", str(INTEGRATE_SH), "merge", str(s1_wt), u1_branch, "orch merge U1_Core"],
        env=env,
        check=True,
    )
    conclude_out = subprocess.run(
        ["bash", str(INTEGRATE_SH), "conclude", str(s1_wt)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    s1_tip = conclude_out.strip().split("=", 1)[1]
    subprocess.run(
        [
            "bash",
            str(DAG_SH),
            str(dag_path),
            "mark",
            "U1_Core",
            "merged",
            f"base_commit={base_sha}",
            f"head_commit={u1_head}",
            f"branch={u1_branch}",
        ],
        check=True,
    )
    _run_exec(
        dag_path,
        state_path,
        "record-merge",
        "--unit",
        "U1_Core",
        "--worktree",
        str(s1_wt),
        "--commit",
        s1_tip,
    )
    g1 = _run_exec(
        dag_path,
        state_path,
        "group",
        "--worktree",
        str(s1_wt),
        "--snapshot-path",
        str(tmp_path / "snap_s1"),
    )
    art = task_dir / "g1.md"
    art.write_text("VERDICT: PASS\n")
    import hashlib

    ev = task_dir / "ev1.json"
    ev.write_text(
        json.dumps(
            {
                "group": g1["id"],
                "base": g1["base"],
                "head": g1["head"],
                "units": g1["units"],
                "coverage": g1["units"],
                "raw_verdict": "PASS",
                "verdict": "PASS",
                "disposition": "accepted",
                "isolation": "qualified",
                "roles": ["code", "design"],
                "artifacts": [
                    {"path": str(art), "sha256": hashlib.sha256(art.read_bytes()).hexdigest()}
                ],
            }
        )
    )
    _run_exec(
        dag_path, state_path, "review-result", "--group", str(g1["id"]), "--evidence", str(ev)
    )

    # Sync S2_Stacked_Api with S1_Core_Model parent branch, then run pre-dispatch auto-refresh!
    subprocess.run(
        [
            "bash",
            str(INTEGRATE_SH),
            "merge",
            str(s2_wt),
            f"orchestrate/{task_name}/S1_Core_Model",
            "orch sync S1_Core_Model",
        ],
        env=env,
        check=True,
    )
    subprocess.run(["bash", str(INTEGRATE_SH), "conclude", str(s2_wt)], env=env, check=True)

    disp_res = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U2_Api",
        "--worktree",
        str(s2_wt),
        "--auto-refresh",
    )
    assert disp_res["auto_refreshed"] is True
    assert disp_res["freshness"] == "current"

    # Now U2_Api is ready in S2_Stacked_Api, and U3_Sdk was NOT transitively marked stale!
    ready_now = cast(list[Object], _run_exec_any(dag_path, state_path, "ready"))
    assert [str(u["id"]) for u in ready_now] == ["U2_Api"]


def _config_assumption(expected: str, evidence: str) -> Object:
    return {
        "id": "A1",
        "dependency": "U1",
        "subject": "retries",
        "expected": expected,
        "kind": "config",
        "evidence_paths": [evidence],
    }


@pytest.fixture
def config_worktree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.syspath_prepend(str(SCRIPTS_DIR))
    (tmp_path / "app.yaml").write_text("name: demo\nretries: 3  # per call\n")
    return tmp_path


@pytest.mark.parametrize(
    ("expected", "freshness", "code"),
    [
        ("retries = 3", "current", ""),
        ("retries: 5", "needs_check", "config_value_changed"),
        ("timeout: 9", "needs_check", "config_manual_confirm"),
        ("retries should stay small", "needs_check", "config_manual_confirm"),
    ],
)
def test_config_assumption_compares_declared_value_or_asks_for_confirmation(
    config_worktree: Path, expected: str, freshness: str, code: str
) -> None:
    from execution_reconcile import _evaluate_single_assumption

    result = _evaluate_single_assumption(
        {"id": "U2"}, _config_assumption(expected, "app.yaml"), config_worktree
    )

    assert (result["freshness"], result["mismatch_code"]) == (freshness, code)
    if code == "config_manual_confirm":
        assert result["reason"] == "manual_confirm"
