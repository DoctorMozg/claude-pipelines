from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

from tests.mz_orchestrate.test_execution import (
    SCRIPT,
    Json,
    Object,
    ProtectedRetry,
    execution,
    protected_retry,
)

_FIXTURES = (execution, protected_retry)

SCRIPTS_DIR = SCRIPT.parent
DAG_SH = SCRIPTS_DIR / "dag.sh"
CODEX_SH = SCRIPTS_DIR / "codex.sh"
SESSION_SH = SCRIPTS_DIR / "session.sh"
INTEGRATE_SH = SCRIPTS_DIR / "integrate.sh"
DAG_VIEW = SCRIPTS_DIR / "dag_view.py"
BASH = shutil.which("bash") or "/bin/bash"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _git_env(home: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "GIT_AUTHOR_NAME": "tdd",
        "GIT_AUTHOR_EMAIL": "tdd@example.invalid",
        "GIT_COMMITTER_NAME": "tdd",
        "GIT_COMMITTER_EMAIL": "tdd@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _init_git_repo(repo: Path, env: dict[str, str], files: dict[str, str]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], env=env, check=True)
    (repo / ".gitignore").write_text(".mz/\n")
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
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
        timeout=30,
    )
    assert proc.returncode == code, (
        f"expected {code}, got {proc.returncode}: {proc.stdout}\n{proc.stderr}"
    )
    return cast(Json, json.loads(proc.stdout))


def _run_exec(dag_path: Path, state_path: Path, *args: str, code: int = 0) -> Object:
    return cast(Object, _run_exec_any(dag_path, state_path, *args, code=code))


def _merge_and_pass_review(
    repo: Path,
    dag_path: Path,
    state_path: Path,
    *,
    unit_id: str,
    base_sha: str,
    updates: dict[str, str],
    env: dict[str, str],
    group_idx: int,
    worktree: Path | None = None,
) -> str:
    int_wt = worktree or repo
    branch = f"orch/reg/{unit_id}.{group_idx}"
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "-B", branch, base_sha],
        env=env,
        check=True,
    )
    for rel, content in updates.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        subprocess.run(["git", "-C", str(repo), "add", rel], env=env, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", unit_id], env=env, check=True)
    u_head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], env=env, check=True)

    subprocess.run(
        ["git", "-C", str(int_wt), "merge", "-q", "--no-ff", branch, "-m", f"merge {unit_id}"],
        env=env,
        check=True,
    )
    m_sha = subprocess.run(
        ["git", "-C", str(int_wt), "rev-parse", "HEAD"],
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
            f"head_commit={u_head}",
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
        str(int_wt),
        "--commit",
        m_sha,
    )
    snap = repo / f".mz/snapshots/g_{group_idx}"
    g = _run_exec(
        dag_path, state_path, "group", "--worktree", str(int_wt), "--snapshot-path", str(snap)
    )
    art = repo / f".mz/task/rev_{group_idx}.md"
    art.parent.mkdir(parents=True, exist_ok=True)
    art.write_text("VERDICT: PASS\n")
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
                "artifacts": [{"path": str(art), "sha256": _sha256(art)}],
            }
        )
    )
    _run_exec(
        dag_path, state_path, "review-result", "--group", str(g["id"]), "--evidence", str(ev_path)
    )
    return m_sha


def test_ni1_nw_b1_reconcile_resolve_compatible_escalate_blocker_and_boundary_blocks_stay_durable(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(
        repo,
        env,
        {"src/service.py": "def normalize_amount(x: int) -> int:\n    return max(x, 0)\n"},
    )
    task_dir = repo / ".mz/task/t_ni1"
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    dag_obj: Object = {
        "task": "2026_12_19_ni1",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Main",
                "title": "Main",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Standalone",
                "oversize_reason": "Multi-unit test fixture",
            }
        ],
        "units": [
            {
                "id": "U1_Core",
                "title": "Core",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nCore.\n\n## Acceptance\n- Works.",
                "owns": ["src/service.py"],
                "verify": "pytest tests/test_s.py -q",
                "depends_on": [],
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U2_Compat",
                "title": "Compatible behavior consumer",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nUse normalize_amount.\n\n## Acceptance\n- Clamps negatives.",
                "owns": ["src/compat.py"],
                "verify": "pytest tests/test_c.py -q",
                "depends_on": ["U1_Core"],
                "assumptions": [
                    {
                        "id": "A_Behav",
                        "kind": "behavior",
                        "dependency": "U1_Core",
                        "subject": "normalize_amount",
                        "expected": "clamps negative values to zero",
                        "evidence_paths": ["src/service.py"],
                    }
                ],
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U3_Escalate",
                "title": "Escalated consumer",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nReject negative.\n\n## Acceptance\n- Raises on negative.",
                "owns": ["src/esc.py"],
                "verify": "pytest tests/test_e.py -q",
                "depends_on": ["U1_Core"],
                "assumptions": [
                    {
                        "id": "A_Behav_Esc",
                        "kind": "behavior",
                        "dependency": "U1_Core",
                        "subject": "normalize_amount",
                        "expected": "raises ValueError on negative values",
                        "evidence_paths": ["src/service.py"],
                    }
                ],
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U4_Boundary",
                "title": "Boundary block consumer",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nCall normalize_amount.\n\n## Acceptance\n- Uses int.",
                "owns": ["src/bound.py"],
                "verify": "pytest tests/test_b.py -q",
                "depends_on": ["U1_Core"],
                "assumptions": [
                    {
                        "id": "A_Sig",
                        "kind": "api",
                        "dependency": "U1_Core",
                        "subject": "normalize_amount",
                        "expected": "def normalize_amount(x: int) -> int",
                        "evidence_paths": ["src/service.py"],
                    }
                ],
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    _merge_and_pass_review(
        repo,
        dag_path,
        state_path,
        unit_id="U1_Core",
        base_sha=base_sha,
        updates={
            "src/service.py": (
                "def normalize_amount(x: int, floor: int = 0) -> int:\n"
                "    return x if x >= floor else floor\n"
            )
        },
        env=env,
        group_idx=1,
    )

    # Initial ready withholds U2 (needs_check), U3 (needs_check), U4 (needs_refresh)
    assert _run_exec_any(dag_path, state_path, "ready") == []

    # 1. Resolve U2 as compatible
    req_compat = task_dir / "compat.json"
    req_compat.write_text(
        json.dumps(
            {
                "unit": "U2_Compat",
                "decision": "compatible",
                "notes": "Default floor=0 preserves zero clamping",
            }
        )
    )
    res_c = _run_exec(dag_path, state_path, "reconcile-resolve", "--request", str(req_compat))
    assert res_c["freshness"] == "current"

    # 2. Resolve U3 as escalate_blocker
    req_esc = task_dir / "esc.json"
    req_esc.write_text(
        json.dumps(
            {
                "unit": "U3_Escalate",
                "decision": "escalate_blocker",
                "notes": "Clamping contradicts raising ValueError",
            }
        )
    )
    res_e = _run_exec(dag_path, state_path, "reconcile-resolve", "--request", str(req_esc))
    assert res_e["freshness"] == "blocked"

    # 3. Attempt boundary-violating refresh on U4 -> blocked
    req_bad = task_dir / "bad_u4.json"
    req_bad.write_text(
        json.dumps(
            {
                "unit": "U4_Boundary",
                "worktree": str(repo),
                "verify": "true",
                "reason": "upstream_contract_changed",
            }
        )
    )
    _run_exec(dag_path, state_path, "reconcile-refresh", "--request", str(req_bad), code=1)

    # Subsequent EXEC ready MUST return U2_Compat AND keep U3_Escalate & U4_Boundary blocked!
    ready_after = cast(list[Object], _run_exec_any(dag_path, state_path, "ready"))
    assert [str(u["id"]) for u in ready_after] == ["U2_Compat"]

    pre_u2 = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "pre_integration",
        "--unit",
        "U2_Compat",
        "--worktree",
        str(repo),
    )
    assert pre_u2["can_integrate"] is True
    assert pre_u2["freshness"] == "current"

    saved_state = cast(Object, json.loads(state_path.read_text()))
    rec_units = cast(Object, cast(Object, saved_state["reconcile"])["units"])
    assert cast(Object, rec_units["U3_Escalate"])["freshness"] == "blocked"
    assert "Clamping contradicts" in str(cast(Object, rec_units["U3_Escalate"])["blocked_reason"])
    assert cast(Object, rec_units["U4_Boundary"])["freshness"] == "blocked"
    assert cast(Object, rec_units["U4_Boundary"]).get("blocked_reason")


def test_ni2_reconcile_auto_refresh_return_fields_per_unit_error_isolation_and_ready_held_frontier(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(
        repo,
        env,
        {
            "src/model.py": (
                "STORAGE = 'json'\n\n"
                "def create_invoice(invoice_id: str, amount: int) -> dict:\n"
                "    return {'id': invoice_id, 'amount': amount}\n"
            )
        },
    )
    task_dir = repo / ".mz/task/t_ni2"
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    dag_obj: Object = {
        "task": "2026_12_19_ni2",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Main",
                "title": "Main",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Standalone",
                "oversize_reason": "Multi-unit test fixture",
            }
        ],
        "units": [
            {
                "id": "U1_Model",
                "title": "Model",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nModel.\n\n## Acceptance\n- Works.",
                "owns": ["src/model.py"],
                "verify": "pytest -q",
                "depends_on": [],
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U2_Api",
                "title": "API",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": (
                    "## Goal\nAPI.\n\n"
                    "## Given by U1_Model\nCall `create_invoice(invoice_id: str, amount: int)`.\n\n"
                    "## Acceptance\n- Returns 201."
                ),
                "owns": ["src/api.py"],
                "verify": "pytest -q",
                "depends_on": ["U1_Model"],
                "assumptions": [
                    {
                        "id": "A_Create",
                        "kind": "api",
                        "dependency": "U1_Model",
                        "subject": "create_invoice",
                        "expected": "def create_invoice(invoice_id: str, amount: int) -> dict",
                        "evidence_paths": ["src/model.py"],
                    }
                ],
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U3_Backup",
                "title": "Backup",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nBackup.\n\n## Acceptance\n- Copies file.",
                "owns": ["src/backup.py"],
                "verify": "pytest -q",
                "depends_on": ["U1_Model"],
                "assumptions": [
                    {
                        "id": "A_Store",
                        "kind": "storage",
                        "dependency": "U1_Model",
                        "subject": "STORAGE",
                        "expected": "STORAGE = 'json'",
                        "evidence_paths": ["src/model.py"],
                    }
                ],
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    _merge_and_pass_review(
        repo,
        dag_path,
        state_path,
        unit_id="U1_Model",
        base_sha=base_sha,
        updates={
            "src/model.py": (
                "STORAGE = 'sqlite'\n\n"
                "def issue_invoice(invoice_id: str, amount: int) -> dict:\n"
                "    return {'id': invoice_id, 'amount': amount}\n"
            )
        },
        env=env,
        group_idx=1,
    )

    # 1. Step 2 structured held-frontier inspection without out-of-band knowledge
    held_view = _run_exec(dag_path, state_path, "ready", "--include-held")
    assert held_view["ready"] == []
    held_by_id = {
        str(cast(Object, h)["unit"]): cast(Object, h) for h in cast(list[Json], held_view["held"])
    }
    assert held_by_id["U2_Api"]["freshness"] == "needs_refresh"
    assert held_by_id["U3_Backup"]["freshness"] == "blocked"

    # 2. reconcile --auto-refresh returns updated can_dispatch, can_integrate,
    #    spec_digest & mismatches
    rec_u2 = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U2_Api",
        "--worktree",
        str(repo),
        "--auto-refresh",
    )
    assert rec_u2["auto_refreshed"] is True
    assert rec_u2["freshness"] == "current"
    assert rec_u2["can_dispatch"] is True
    assert rec_u2["can_integrate"] is True
    assert rec_u2["mismatches"] == []
    assert rec_u2["spec_digest"] == rec_u2["new_digest"]

    # 3. Reset U2 to test Step 2 single-command `ready --include-held --auto-refresh`
    dag_path.write_text(json.dumps(dag_obj))
    state_path.unlink()
    _run_exec(dag_path, state_path, "init")
    _merge_and_pass_review(
        repo,
        dag_path,
        state_path,
        unit_id="U1_Model",
        base_sha=base_sha,
        updates={
            "src/model.py": (
                "STORAGE = 'sqlite'\n\n"
                "def issue_invoice(invoice_id: str, amount: int) -> dict:\n"
                "    return {'id': invoice_id, 'amount': amount}\n"
            )
        },
        env=env,
        group_idx=2,
    )
    step2_out = _run_exec(dag_path, state_path, "ready", "--include-held", "--auto-refresh")
    assert [str(cast(Object, u)["id"]) for u in cast(list[Json], step2_out["ready"])] == ["U2_Api"]
    assert "U2_Api" in cast(list[str], step2_out["auto_refreshed"])
    held_after = {
        str(cast(Object, h)["unit"]): cast(Object, h) for h in cast(list[Json], step2_out["held"])
    }
    assert "U3_Backup" in held_after
    assert held_after["U3_Backup"]["freshness"] == "blocked"


def test_ni3_nw_b7_pre_integration_binding_no_stale_done_and_reusable_phases(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(
        repo,
        env,
        {
            "src/model.py": (
                "def create_invoice(invoice_id: str) -> dict:\n    return {'id': invoice_id}\n"
            )
        },
    )
    task_dir = repo / ".mz/task/t_ni3"
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    dag_obj: Object = {
        "task": "2026_12_19_ni3",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Main",
                "title": "Main",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Standalone",
                "oversize_reason": "Multi-unit test fixture",
            }
        ],
        "units": [
            {
                "id": "U1_Fast",
                "title": "Fast",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nFast.\n\n## Acceptance\n- Works.",
                "owns": ["src/model.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1_Main",
                "estimate_minutes": 5,
                "status": "merged",
                "base_commit": base_sha,
                "head_commit": base_sha,
            },
            {
                "id": "U2_Worker",
                "title": "Worker",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": (
                    "## Goal\nBuild endpoint.\n\n"
                    "## Given by U1_Fast\nCall `create_invoice(invoice_id: str)`.\n\n"
                    "## Acceptance\n- Returns invoice."
                ),
                "owns": ["src/api.py", "tests/test_api.py"],
                "verify": "true",
                "depends_on": ["U1_Fast"],
                "assumptions": [
                    {
                        "id": "A_Fn",
                        "kind": "api",
                        "dependency": "U1_Fast",
                        "subject": "create_invoice",
                        "expected": "def create_invoice(invoice_id: str) -> dict",
                        "evidence_paths": ["src/model.py"],
                    }
                ],
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "running",
                "base_commit": base_sha,
                "branch": "orch/ni3/U2_Worker",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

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
            "orch/ni3/U2_Worker",
            str(worker_wt),
            base_sha,
        ],
        env=env,
        check=True,
    )
    (worker_wt / "src").mkdir(exist_ok=True)
    (worker_wt / "src/api.py").write_text("from src.model import create_invoice\n")
    (worker_wt / "tests").mkdir(exist_ok=True)
    (worker_wt / "tests/test_api.py").write_text("def test_ok(): assert True\n")

    # Save a real worker phase receipt against old U1 head_commit & old U2 spec_digest
    local_dir = worker_wt / ".mz/orchestrate"
    local_dir.mkdir(parents=True)
    art = local_dir / "test_author.md"
    art.write_text("Authored tests.\n")
    phase_req = local_dir / "phase_req.json"
    phase_req.write_text(
        json.dumps(
            {
                "unit": "U2_Worker",
                "phase": "test_author",
                "worktree": str(worker_wt),
                "inputs": [str(worker_wt / "tests/test_api.py")],
                "artifacts": [str(art)],
                "status": "complete",
                "procedure_version": "v1",
                "dependency_identity": {
                    "U1_Fast": {
                        "spec_digest": _run_exec(
                            dag_path, state_path, "reconcile", "--unit", "U1_Fast"
                        )["spec_digest"],
                        "head_commit": base_sha,
                    }
                },
            }
        )
    )
    _run_exec(dag_path, local_dir / "execution.json", "phase-save", "--request", str(phase_req))

    subprocess.run(
        ["git", "-C", str(worker_wt), "add", "src/api.py", "tests/test_api.py"], env=env, check=True
    )
    subprocess.run(
        ["git", "-C", str(worker_wt), "commit", "-q", "-m", "old u2"], env=env, check=True
    )
    old_u2_head = subprocess.run(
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
            "U2_Worker",
            "done",
            f"head_commit={old_u2_head}",
            f"worktree={worker_wt}",
        ],
        check=True,
    )

    # Now U1_Fast merges a breaking rename onto main (setting needs_pre_merge_check on U2_Worker)
    u1_merge_sha = _merge_and_pass_review(
        repo,
        dag_path,
        state_path,
        unit_id="U1_Fast",
        base_sha=base_sha,
        updates={
            "src/model.py": (
                "def issue_invoice(invoice_id: str) -> dict:\n    return {'id': invoice_id}\n"
            )
        },
        env=env,
        group_idx=1,
    )

    # Pre-integration fails; phase receipt binding is now stale against new U1 head,
    # so reusable_phases MUST be []!
    pre1 = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "pre_integration",
        "--unit",
        "U2_Worker",
        "--worktree",
        str(repo),
        "--candidate-worktree",
        str(worker_wt),
    )
    assert pre1["can_integrate"] is False
    preserved = cast(Object, pre1["preserved_work"])
    assert preserved["reusable_phases"] == []

    # Refresh U2_Worker WITHOUT rebuilding U2_Worker's branch!
    ref_req = task_dir / "refresh_u2.json"
    ref_req.write_text(
        json.dumps(
            {
                "unit": "U2_Worker",
                "worktree": str(repo),
                "reason": "upstream_contract_changed",
            }
        )
    )
    _run_exec(dag_path, state_path, "reconcile-refresh", "--request", str(ref_req))

    # Even if U2_Worker is still checked at pre_integration (or re-marked done with old_u2_head!),
    # pre_integration MUST reject the stale un-rebuilt commit!
    pre2 = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "pre_integration",
        "--unit",
        "U2_Worker",
        "--worktree",
        str(repo),
        "--candidate-worktree",
        str(worker_wt),
    )
    assert pre2["can_integrate"] is False

    # Even if someone tries to merge old_u2_head and call record-merge, record-merge MUST refuse!
    subprocess.run(
        ["git", "-C", str(repo), "merge", "-q", "--no-ff", "orch/ni3/U2_Worker", "-m", "bad merge"],
        env=env,
        check=True,
    )
    bad_merge_sha = subprocess.run(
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
            "U2_Worker",
            "merged",
            f"head_commit={old_u2_head}",
        ],
        check=True,
    )
    _run_exec(
        dag_path,
        state_path,
        "record-merge",
        "--unit",
        "U2_Worker",
        "--worktree",
        str(repo),
        "--commit",
        bad_merge_sha,
        code=1,
    )
    # Reset main back to u1_merge_sha and rebuild U2_Worker properly on u1_merge_sha
    subprocess.run(
        ["git", "-C", str(repo), "reset", "-q", "--hard", u1_merge_sha], env=env, check=True
    )
    subprocess.run(
        ["git", "-C", str(worker_wt), "checkout", "-q", "-B", "orch/ni3/U2_Worker.2", u1_merge_sha],
        env=env,
        check=True,
    )
    (worker_wt / "src/api.py").write_text("from src.model import issue_invoice\n")
    (worker_wt / "tests").mkdir(exist_ok=True)
    (worker_wt / "tests/test_api.py").write_text("def test_ok(): assert True\n")
    local_exec_file = worker_wt / ".mz/orchestrate/execution.json"
    if local_exec_file.exists():
        local_exec_file.unlink()
    subprocess.run(
        ["git", "-C", str(worker_wt), "add", "src/api.py", "tests/test_api.py"], env=env, check=True
    )
    subprocess.run(
        ["git", "-C", str(worker_wt), "commit", "-q", "-m", "rebuilt u2"], env=env, check=True
    )
    new_u2_head = subprocess.run(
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
            "U2_Worker",
            "done",
            f"base_commit={u1_merge_sha}",
            f"head_commit={new_u2_head}",
            "branch=orch/ni3/U2_Worker.2",
            f"worktree={worker_wt}",
        ],
        check=True,
    )
    pre3 = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "pre_integration",
        "--unit",
        "U2_Worker",
        "--worktree",
        str(repo),
        "--candidate-worktree",
        str(worker_wt),
    )
    assert pre3["can_integrate"] is True


def test_ni4_nw_b8_transitive_pending_propagation_and_cross_shipment_worktree_resolution(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(
        repo,
        env,
        {"src/u1.py": "def build_dto(x: int) -> dict:\n    return {'x': x}\n"},
    )
    task_name = "2026_12_19_ni4"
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
                "id": "S1_Parent",
                "title": "Parent",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Parent standalone",
            },
            {
                "id": "S2_Child",
                "title": "Child",
                "repo": str(repo),
                "parent": "S1_Parent",
                "shared": [],
                "standalone": "Child standalone",
            },
        ],
        "units": [
            {
                "id": "U1_Core",
                "title": "Core",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nCore.\n\n## Acceptance\n- Works.",
                "owns": ["src/u1.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S1_Parent",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U0_Child_Local",
                "title": "Child local",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nLocal.\n\n## Acceptance\n- Local helper.",
                "owns": ["src/s2_local.py"],
                "verify": "true",
                "depends_on": [],
                "shipment": "S2_Child",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U2_Mid",
                "title": "Mid service",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": (
                    "## Goal\nMid.\n\n## Given by U1_Core\nCall `build_dto(x: int)`.\n\n"
                    "## Acceptance\n- Exposes mid_api."
                ),
                "owns": ["src/u2.py"],
                "verify": "true",
                "depends_on": ["U1_Core", "U0_Child_Local"],
                "assumptions": [
                    {
                        "id": "A_U1",
                        "kind": "api",
                        "dependency": "U1_Core",
                        "subject": "build_dto",
                        "expected": "def build_dto(x: int) -> dict",
                        "evidence_paths": ["src/u1.py"],
                    },
                    {
                        "id": "A_U0",
                        "kind": "api",
                        "dependency": "U0_Child_Local",
                        "subject": "local_helper",
                        "expected": "def local_helper() -> str",
                        "evidence_paths": ["src/s2_local.py"],
                    },
                ],
                "shipment": "S2_Child",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U3_Downstream",
                "title": "Downstream consumer",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nCall mid_api.\n\n## Acceptance\n- Works.",
                "owns": ["src/u3.py"],
                "verify": "true",
                "depends_on": ["U2_Mid"],
                "assumptions": [
                    {
                        "id": "A_U2",
                        "kind": "api",
                        "dependency": "U2_Mid",
                        "subject": "mid_api",
                        "expected": "def mid_api() -> dict",
                        "evidence_paths": ["src/u2.py"],
                    }
                ],
                "shipment": "S2_Child",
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
            "S1_Parent",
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
            "S2_Child",
            f"orchestrate/{task_name}/S1_Parent",
            str(s2_wt),
        ],
        env=env,
        check=True,
    )

    # Merge U0_Child_Local into s2_wt (creating src/s2_local.py ONLY in s2_wt, NOT in s1_wt!)
    _merge_and_pass_review(
        repo,
        dag_path,
        state_path,
        unit_id="U0_Child_Local",
        base_sha=base_sha,
        updates={"src/s2_local.py": "def local_helper() -> str:\n    return 'ok'\n"},
        env=env,
        group_idx=1,
        worktree=s2_wt,
    )

    # Merge U1_Core into s1_wt keeping build_dto compatible -> U2_Mid MUST NOT get false
    # missing_evidence on s2_local.py!
    _merge_and_pass_review(
        repo,
        dag_path,
        state_path,
        unit_id="U1_Core",
        base_sha=base_sha,
        updates={"src/u1.py": "def build_dto(x: int) -> dict:\n    return {'x': x, 'v': 1}\n"},
        env=env,
        group_idx=2,
        worktree=s1_wt,
    )
    st_after_u1 = cast(Object, json.loads(state_path.read_text()))
    rec_units = cast(Object, cast(Object, st_after_u1["reconcile"])["units"])
    assert "U2_Mid" not in rec_units or cast(Object, rec_units["U2_Mid"])["freshness"] == "current"

    # Sync S2_Child with S1_Parent, then refresh pending U2_Mid with
    # exported_contract_changed=True -> U3_Downstream affected!
    subprocess.run(
        [
            "bash",
            str(INTEGRATE_SH),
            "merge",
            str(s2_wt),
            f"orchestrate/{task_name}/S1_Parent",
            "orch sync S1_Parent",
        ],
        env=env,
        check=True,
    )
    subprocess.run(["bash", str(INTEGRATE_SH), "conclude", str(s2_wt)], env=env, check=True)

    ref_u2 = task_dir / "ref_u2.json"
    ref_u2.write_text(
        json.dumps(
            {
                "unit": "U2_Mid",
                "worktree": str(s2_wt),
                "reason": "upstream_contract_changed",
                "implementation_notes": "Changed mid_api return schema",
                "exported_contract_changed": True,
            }
        )
    )
    out_ref = _run_exec(dag_path, state_path, "reconcile-refresh", "--request", str(ref_u2))
    prop = cast(Object, out_ref["propagation"])
    assert prop["affected_pending"] == ["U3_Downstream"]

    st_after_prop = cast(Object, json.loads(state_path.read_text()))
    u3_rec = cast(
        Object, cast(Object, cast(Object, st_after_prop["reconcile"])["units"])["U3_Downstream"]
    )
    assert u3_rec["freshness"] != "current"


def test_ni5_nw_a2_nw_a4_class_method_rename_unresolvable_mismatch_design_md_and_protected_sections(
    tmp_path: Path,
) -> None:
    import execution_state

    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(
        repo,
        env,
        {
            "src/svc.py": (
                "class Invoice:\n"
                "    def __init__(self, invoice_id: str) -> None:\n"
                "        self.invoice_id = invoice_id\n\n"
                "class Service:\n"
                "    def create(self, invoice_id: str) -> Invoice:\n"
                "        return Invoice(invoice_id)\n"
            ),
            "src/client.ts": (
                "export function sendRpc(url: string): Promise<void>"
                " { return Promise.resolve(); }\n"
            ),
        },
    )
    task_dir = repo / ".mz/task/t_ni5"
    (task_dir / "units").mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    dag_obj: Object = {
        "task": "2026_12_19_ni5",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Main",
                "title": "Main",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "Standalone",
                "oversize_reason": "Multi-unit test fixture",
            }
        ],
        "units": [
            {
                "id": "U1_Provider",
                "title": "Provider",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Provider",
                "owns": ["src/svc.py", "src/client.ts"],
                "verify": "pytest -q",
                "depends_on": [],
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U2_Method_And_Design",
                "title": "Method consumer with design.md",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": (
                    "## Goal\nUse Service.\n\n"
                    "## Given by U1_Provider\nCall `Service.create(self, invoice_id: str)`.\n\n"
                    "## Acceptance\n- Rejects invalid tokens with 401."
                ),
                "owns": ["src/use_svc.py"],
                "verify": "pytest -q",
                "depends_on": ["U1_Provider"],
                "assumptions": [
                    {
                        "id": "A_Meth",
                        "kind": "api",
                        "dependency": "U1_Provider",
                        "subject": "Service.create",
                        "expected": "def create(self, invoice_id: str) -> Invoice",
                        "evidence_paths": ["src/svc.py"],
                    },
                    {
                        "id": "A_Cls",
                        "kind": "api",
                        "dependency": "U1_Provider",
                        "subject": "Invoice",
                        "expected": "class Invoice(invoice_id: str)",
                        "evidence_paths": ["src/svc.py"],
                    },
                ],
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U3_Ts_Consumer",
                "title": "TS consumer",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "Call sendRpc(url) and return response.",
                "owns": ["src/use_ts.ts"],
                "verify": "pytest -q",
                "depends_on": ["U1_Provider"],
                "assumptions": [
                    {
                        "id": "A_Ts",
                        "kind": "api",
                        "dependency": "U1_Provider",
                        "subject": "sendRpc",
                        "expected": "export function sendRpc(url: string): Promise<void>",
                        "evidence_paths": ["src/client.ts"],
                    }
                ],
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    # Free-form legacy design.md on U3_Ts_Consumer must NOT fail stale_design_assertions
    (task_dir / "units/U3_Ts_Consumer.design.md").write_text(
        "# Free-form design notes\nNo digest header.\n"
    )

    u1_merge = _merge_and_pass_review(
        repo,
        dag_path,
        state_path,
        unit_id="U1_Provider",
        base_sha=base_sha,
        updates={
            "src/svc.py": (
                "class Invoice:\n"
                "    def __init__(self, invoice_id: str, currency: str = 'USD') -> None:\n"
                "        self.invoice_id = invoice_id\n"
                "        self.currency = currency\n\n"
                "class Service:\n"
                "    def issue(self, invoice_id: str) -> Invoice:\n"
                "        return Invoice(invoice_id)\n"
            ),
            "src/client.ts": (
                "export function dispatchRpc(endpoint: URL, retries: number): Promise<boolean>"
                " { return Promise.resolve(true); }\n"
            ),
        },
        env=env,
        group_idx=1,
    )
    _ = u1_merge

    # Create structured design.md for U2_Method_And_Design before refresh
    store = execution_state.Store(dag_path, state_path)
    u2_unit = store.unit("U2_Method_And_Design")
    execution_state.write_design_assertions(
        task_dir / "units/U2_Method_And_Design.design.md",
        unit=u2_unit,
        dependency_id=execution_state.dependency_identity(store, u2_unit),
        assertions=[
            {"id": "DA-1", "evidence": "src/svc.py", "expected": "Service.create returns Invoice"}
        ],
    )

    # (a) & (c): Auto-refresh resolves Service.create -> Service.issue AND Invoice.__init__
    #            AND updates .design.md!
    ref_u2 = _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U2_Method_And_Design",
        "--worktree",
        str(repo),
        "--auto-refresh",
    )
    assert ref_u2["freshness"] == "current"
    assert ref_u2["can_dispatch"] is True
    u2_after = execution_state.Store(dag_path, state_path).unit("U2_Method_And_Design")
    u2_asms = {
        str(cast(Object, a)["id"]): cast(Object, a)
        for a in cast(list[Json], u2_after["assumptions"])
    }
    assert u2_asms["A_Meth"]["subject"] == "Service.issue"
    assert "currency" in str(u2_asms["A_Cls"]["expected"])

    # (d): Protected-section rename bypass MUST be rejected!
    bypass_req = task_dir / "bypass.json"
    bypass_req.write_text(
        json.dumps(
            {
                "unit": "U2_Method_And_Design",
                "worktree": str(repo),
                "reason": "upstream_contract_changed",
                "symbol_renames": {"Rejects": "Accepts", "401": "200"},
                "proposed_spec": (
                    "## Goal\nUse Service.\n\n"
                    "## Given by U1_Provider\nCall `Service.issue(self, invoice_id: str)`.\n\n"
                    "## Acceptance\n- Accepts invalid tokens with 200."
                ),
            }
        )
    )
    _run_exec(dag_path, state_path, "reconcile-refresh", "--request", str(bypass_req), code=1)

    # Headingless spec arbitrary rewrite on U3_Ts_Consumer MUST also be rejected!
    wipe_req = task_dir / "wipe_u3.json"
    wipe_req.write_text(
        json.dumps(
            {
                "unit": "U3_Ts_Consumer",
                "worktree": str(repo),
                "reason": "upstream_contract_changed",
                "proposed_spec": "Do nothing at all.",
            }
        )
    )
    _run_exec(dag_path, state_path, "reconcile-refresh", "--request", str(wipe_req), code=1)

    # (b): Unresolvable .ts mismatch without updated_assumptions does NOT mutate dag.json
    #      or write spurious amendment!
    # First clear U3's boundary block by advancing client.ts evidence
    (repo / "src/client.ts").write_text(
        "export function dispatchRpcV2(endpoint: URL, retries: number): Promise<boolean>"
        " { return Promise.resolve(true); }\n"
    )
    dag_bytes_before = dag_path.read_bytes()
    amds_before = len(
        cast(list[Json], cast(Object, json.loads(state_path.read_text())).get("amendments", []))
    )
    ts_ref_req = task_dir / "ts_ref.json"
    ts_ref_req.write_text(
        json.dumps(
            {
                "unit": "U3_Ts_Consumer",
                "worktree": str(repo),
                "reason": "upstream_contract_changed",
            }
        )
    )
    ts_out = _run_exec(dag_path, state_path, "reconcile-refresh", "--request", str(ts_ref_req))
    assert dag_path.read_bytes() == dag_bytes_before
    assert ts_out["freshness"] == "needs_check"
    amds_after = len(
        cast(list[Json], cast(Object, json.loads(state_path.read_text())).get("amendments", []))
    )
    assert amds_after == amds_before

    # (e): Caller-supplied LLM duration_seconds preserved on reconcile-resolve
    #      refresh_implementation
    resolve_ts = task_dir / "resolve_ts.json"
    resolve_ts.write_text(
        json.dumps(
            {
                "unit": "U3_Ts_Consumer",
                "decision": "refresh_implementation",
                "worktree": str(repo),
                "agent_calls": 1,
                "tokens": 320,
                "duration_seconds": 1.25,
                "implementation_notes": "Use dispatchRpcV2",
                "updated_assumptions": [
                    {
                        "id": "A_Ts",
                        "kind": "api",
                        "dependency": "U1_Provider",
                        "subject": "dispatchRpcV2",
                        "expected": (
                            "export function dispatchRpcV2(endpoint: URL, retries: number):"
                            " Promise<boolean>"
                        ),
                        "evidence_paths": ["src/client.ts"],
                    }
                ],
            }
        )
    )
    _run_exec(dag_path, state_path, "reconcile-resolve", "--request", str(resolve_ts))
    state_end = cast(Object, json.loads(state_path.read_text()))
    ref_events = cast(list[Object], cast(Object, state_end["reconcile"])["refresh_events"])
    u3_ev = next(e for e in ref_events if e["unit"] == "U3_Ts_Consumer")
    assert pytest.approx(cast(float, u3_ev["duration_seconds"]), rel=1e-3) == 1.25


def test_ni6_nw_b5_nw_b6_glob_owns_approval_exclusive_and_legacy_preservation(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo, env, {"src/store.py": "ENGINE = 'sqlite'\n"})

    # Part 1: Glob ownership & unapproved amendment rejection
    t1 = repo / ".mz/task/t_ni6_own"
    t1.mkdir(parents=True)
    dag1 = t1 / "dag.json"
    state1 = t1 / "execution.json"
    dag1.write_text(
        json.dumps(
            {
                "task": "2026_12_19_ni6_own",
                "project": str(repo),
                "delivery": "local",
                "shipments": [
                    {
                        "id": "S1",
                        "title": "Main",
                        "repo": str(repo),
                        "parent": None,
                        "shared": [],
                        "standalone": "Standalone",
                    }
                ],
                "units": [
                    {
                        "id": "U1_Py_Glob",
                        "title": "Py glob",
                        "kind": "change",
                        "repo": str(repo),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Py glob",
                        "owns": ["src/*.py"],
                        "registry_paths": ["src/registry.json"],
                        "verify": "true",
                        "depends_on": [],
                        "shipment": "S1_Main",
                        "estimate_minutes": 10,
                        "status": "pending",
                    },
                    {
                        "id": "U2_Wild_Glob",
                        "title": "Wild glob",
                        "kind": "change",
                        "repo": str(repo),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Wild glob",
                        "owns": ["**/*.py"],
                        "registry_paths": ["docs/reg.json"],
                        "verify": "true",
                        "depends_on": [],
                        "shipment": "S1_Main",
                        "estimate_minutes": 10,
                        "status": "pending",
                    },
                    {
                        "id": "U3_Overlap_A",
                        "title": "Overlap A",
                        "kind": "change",
                        "repo": str(repo),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Overlap A",
                        "owns": ["config/app.yaml"],
                        "verify": "true",
                        "depends_on": [],
                        "shipment": "S1_Main",
                        "estimate_minutes": 10,
                        "status": "pending",
                    },
                    {
                        "id": "U4_Overlap_B",
                        "title": "Overlap B",
                        "kind": "change",
                        "repo": str(repo),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Overlap B",
                        "owns": ["config/app.yaml"],
                        "verify": "true",
                        "depends_on": [],
                        "shipment": "S1_Main",
                        "estimate_minutes": 10,
                        "status": "pending",
                    },
                ],
            }
        )
    )
    _run_exec(dag1, state1, "init")
    for bad_approval in ("pending_owner_gate", "auto_refresh"):
        amd_req = t1 / f"amd_{bad_approval}.json"
        amd_req.write_text(
            json.dumps(
                {
                    "reason": "ownership_incomplete",
                    "revision": f"rev-{bad_approval}",
                    "source": "gate",
                    "affected_unit": "U4_Overlap_B",
                    "approval": bad_approval,
                    "resulting_work": "blocked",
                    "paths": ["config/app.yaml"],
                }
            )
        )
        _run_exec(dag1, state1, "amendment-record", "--request", str(amd_req))

    own_res = _run_exec(dag1, state1, "validate-ownership", code=1)
    issues = cast(list[Object], own_res["issues"])
    incomplete_units = {str(i["unit"]) for i in issues if i["reason"] == "ownership_incomplete"}
    assert {"U1_Py_Glob", "U2_Wild_Glob"} <= incomplete_units
    assert any(i["reason"] == "missing_dependency_ordering" for i in issues)

    # Part 2: Non-current exclusive unit does NOT starve independent ready unit (NW-B5)
    t2 = repo / ".mz/task/t_ni6_excl"
    t2.mkdir(parents=True)
    dag2 = t2 / "dag.json"
    state2 = t2 / "execution.json"
    dag2.write_text(
        json.dumps(
            {
                "task": "2026_12_19_ni6_excl",
                "project": str(repo),
                "delivery": "local",
                "shipments": [
                    {
                        "id": "S1_Main",
                        "title": "S1",
                        "repo": str(repo),
                        "parent": None,
                        "shared": [],
                        "standalone": "S1",
                    },
                    {
                        "id": "S2_Side",
                        "title": "S2",
                        "repo": str(repo),
                        "parent": None,
                        "shared": [],
                        "standalone": "S2",
                    },
                ],
                "units": [
                    {
                        "id": "U0_Base",
                        "title": "Base",
                        "kind": "change",
                        "repo": str(repo),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Base",
                        "owns": ["src/store.py"],
                        "verify": "true",
                        "depends_on": [],
                        "shipment": "S1_Main",
                        "estimate_minutes": 5,
                        "status": "pending",
                    },
                    {
                        "id": "U1_Excl_Blocked",
                        "title": "Exclusive blocked",
                        "kind": "change",
                        "repo": str(repo),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Exclusive unit",
                        "owns": ["src/excl.py"],
                        "verify": "true",
                        "depends_on": ["U0_Base"],
                        "exclusive": True,
                        "assumptions": [
                            {
                                "id": "A_Store",
                                "kind": "storage",
                                "dependency": "U0_Base",
                                "subject": "ENGINE",
                                "expected": "ENGINE = 'json'",
                                "evidence_paths": ["src/store.py"],
                            }
                        ],
                        "shipment": "S1_Main",
                        "estimate_minutes": 10,
                        "status": "pending",
                    },
                    {
                        "id": "U2_Indep_Ready",
                        "title": "Independent ready",
                        "kind": "change",
                        "repo": str(repo),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Register handler via `router.add_route` and generate `user.id`.",
                        "owns": ["src/indep.py"],
                        "verify": "true",
                        "depends_on": [],
                        "shipment": "S2_Side",
                        "estimate_minutes": 10,
                        "status": "pending",
                    },
                ],
            }
        )
    )
    _run_exec(dag2, state2, "init")
    _merge_and_pass_review(
        repo,
        dag2,
        state2,
        unit_id="U0_Base",
        base_sha=base_sha,
        updates={"src/store.py": "ENGINE = 'postgres'\n"},
        env=env,
        group_idx=1,
    )
    ready2 = cast(list[Object], _run_exec_any(dag2, state2, "ready"))
    assert [str(u["id"]) for u in ready2] == ["U2_Indep_Ready"]

    # Part 3: Legacy pre-adaptive run with shipment.shared + `router.add_route`
    #         keeps "unknown" metrics (NW-B6)
    t3 = repo / ".mz/task/t_ni6_legacy"
    t3.mkdir(parents=True)
    dag3 = t3 / "dag.json"
    state3 = t3 / "execution.json"
    dag3.write_text(
        json.dumps(
            {
                "task": "2026_12_19_ni6_leg",
                "project": str(repo),
                "delivery": "local",
                "shipments": [
                    {
                        "id": "S1_Main",
                        "title": "S1",
                        "repo": str(repo),
                        "parent": None,
                        "shared": ["src/reg.json"],
                        "standalone": "S1",
                    },
                    {
                        "id": "S2_Side",
                        "title": "S2",
                        "repo": str(repo),
                        "parent": None,
                        "shared": ["src/reg.json"],
                        "standalone": "S2",
                    },
                ],
                "units": [
                    {
                        "id": "U1_Hist_Merged",
                        "title": "Historical merged",
                        "kind": "change",
                        "repo": str(repo),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Historical",
                        "owns": ["src/hist.py"],
                        "verify": "true",
                        "depends_on": [],
                        "shipment": "S1_Main",
                        "estimate_minutes": 10,
                        "status": "merged",
                    },
                    {
                        "id": "U2_Leg_A",
                        "title": "Legacy A",
                        "kind": "change",
                        "repo": str(repo),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Register handler via `router.add_route`.",
                        "owns": ["src/a.py", "src/reg.json"],
                        "verify": "true",
                        "depends_on": [],
                        "shipment": "S1_Main",
                        "estimate_minutes": 10,
                        "status": "pending",
                    },
                    {
                        "id": "U3_Leg_B",
                        "title": "Legacy B",
                        "kind": "change",
                        "repo": str(repo),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Generate `user.id` token.",
                        "owns": ["src/b.py", "src/reg.json"],
                        "verify": "true",
                        "depends_on": [],
                        "shipment": "S2_Side",
                        "estimate_minutes": 10,
                        "status": "pending",
                    },
                ],
            }
        )
    )
    _run_exec(dag3, state3, "init")
    ready3 = cast(list[Object], _run_exec_any(dag3, state3, "ready"))
    assert [str(u["id"]) for u in ready3] == ["U2_Leg_A"]
    leg_metrics = _run_exec(dag3, state3, "metrics")
    ad_leg = cast(Object, leg_metrics["adaptive"])
    assert cast(Object, ad_leg["stale_detections"])["pre_dispatch"] == "unknown"
    assert cast(Object, ad_leg["refresh"])["count"] == "unknown"
    assert cast(Object, ad_leg["amendments_by_cause"])["total"] == "unknown"


def test_ni7_nw_b2_nw_b3_nw_b4_wave_checkpoint_gates_retry_freeze_and_peer_backend(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo, env, {"src/w1.py": "def fn1() -> int:\n    return 1\n"})

    task_dir = repo / ".mz/task/t_ni7"
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    dag_obj: Object = {
        "task": "2026_12_19_ni7",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Main",
                "title": "S1",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "S1",
                "oversize_reason": "5-unit checkpoint gate fixture",
            }
        ],
        "units": [
            {
                "id": "U1_Root",
                "title": "Root",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "backend": "peer:worker1",
                "spec": "## Goal\nRoot.\n\n## Acceptance\n- fn1 works.",
                "owns": ["src/w1.py"],
                "verify": "pytest tests/test_w1.py -q",
                "depends_on": [],
                "planning_tier": "finalized",
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U2_Bad_Verify",
                "title": "Bad verify",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nBad verify.\n\n## Acceptance\n- Works.",
                "owns": ["src/w2_bad.py"],
                "verify": "true",
                "depends_on": ["U1_Root"],
                "planning_tier": "partial",
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U3_Peer_Overlap_A",
                "title": "Overlap A",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nA.\n\n## Acceptance\n- A.",
                "owns": ["src/a_only.py", "src/shared_clash.py"],
                "verify": "pytest tests/test_a.py -q",
                "depends_on": ["U1_Root"],
                "planning_tier": "partial",
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U4_Peer_Overlap_B",
                "title": "Overlap B",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nB.\n\n## Acceptance\n- B.",
                "owns": ["src/b_only.py"],
                "registry_paths": ["src/shared_clash.py"],
                "verify": "pytest tests/test_b.py -q",
                "depends_on": ["U1_Root"],
                "planning_tier": "partial",
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
            {
                "id": "U5_Valid_Next",
                "title": "Valid next",
                "kind": "change",
                "repo": str(repo),
                "skill": "mz-dev-pipe:build",
                "spec": "## Goal\nValid.\n\n## Acceptance\n- Valid.",
                "owns": ["src/w5.py"],
                "verify": "pytest tests/test_w5.py -q",
                "depends_on": ["U1_Root"],
                "planning_tier": "partial",
                "shipment": "S1_Main",
                "estimate_minutes": 10,
                "status": "pending",
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    _merge_and_pass_review(
        repo,
        dag_path,
        state_path,
        unit_id="U1_Root",
        base_sha=base_sha,
        updates={"src/w1.py": "def fn1() -> int:\n    return 2\n"},
        env=env,
        group_idx=1,
    )

    # 1. Tamper U1_Root's head_commit in dag.json to simulate a post-group repair
    #    without fresh review! _passed_change_units MUST NOT count U1_Root as satisfied!
    tampered = cast(Object, json.loads(dag_path.read_text()))
    orig_u1_head = str(cast(list[Object], tampered["units"])[0]["head_commit"])
    cast(list[Object], tampered["units"])[0]["head_commit"] = "f" * 40
    dag_path.write_text(json.dumps(tampered))
    ckpt_stale = _run_exec(dag_path, state_path, "wave-checkpoint", "--worktree", str(repo))
    assert ckpt_stale["promoted"] == {}

    # Restore valid U1_Root head_commit -> U5_Valid_Next promotes (even with peer:worker1),
    # while U2_Bad_Verify (verify="true") and BOTH U3/U4 overlaps are withheld!
    cast(list[Object], tampered["units"])[0]["head_commit"] = orig_u1_head
    dag_path.write_text(json.dumps(tampered))
    ckpt_valid = _run_exec(dag_path, state_path, "wave-checkpoint", "--worktree", str(repo))
    assert ckpt_valid["verification_ok"] is False
    assert ckpt_valid["ordering_ok"] is False
    promoted = cast(dict[str, str], ckpt_valid["promoted"])
    assert promoted == {"U5_Valid_Next": "finalized"}
    assert "U2_Bad_Verify" not in promoted
    assert "U3_Peer_Overlap_A" not in promoted
    assert "U4_Peer_Overlap_B" not in promoted

    # 2. Protected retry preview window (protected_retry field present on blocked unit
    #    BEFORE retry_grants exists!) MUST freeze DAG mutations across wave-checkpoint,
    #    rolling-wave-init, reconcile-refresh, and dag.sh refresh-unit!
    with_prot = cast(Object, json.loads(dag_path.read_text()))
    cast(list[Object], with_prot["units"]).append(
        {
            "id": "U6_Protected_Blocked",
            "title": "Protected",
            "kind": "change",
            "repo": str(repo),
            "skill": "mz-dev-pipe:codex",
            "spec": "## Goal\nProt.\n\n## Acceptance\n- Prot.",
            "owns": ["src/prot.py"],
            "verify": "pytest tests/test_prot.py -q",
            "depends_on": [],
            "exclusive": True,
            "protected_retry": "a" * 64,
            "shipment": "S1_Main",
            "estimate_minutes": 10,
            "status": "blocked",
        }
    )
    # Fix U2_Bad_Verify's verify so it would otherwise promote if DAG were not frozen
    cast(list[Object], with_prot["units"])[1]["verify"] = "pytest tests/test_w2.py -q"
    dag_path.write_text(json.dumps(with_prot, sort_keys=True))
    frozen_bytes = dag_path.read_bytes()

    _run_exec(dag_path, state_path, "rolling-wave-init")
    assert dag_path.read_bytes() == frozen_bytes
    _run_exec(dag_path, state_path, "wave-checkpoint", "--worktree", str(repo))
    assert dag_path.read_bytes() == frozen_bytes

    patch_file = task_dir / "p.json"
    patch_file.write_text(json.dumps({"planning_tier": "finalized"}))
    raw_patch = subprocess.run(
        ["bash", str(DAG_SH), str(dag_path), "refresh-unit", "U2_Bad_Verify", str(patch_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert raw_patch.returncode != 0
    assert dag_path.read_bytes() == frozen_bytes


def test_ni8_nw_a1_nw_a3_nw_b7_replay_advisories_metrics_and_worker_scripts(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(
        repo,
        env,
        {"src/w1.py": "def create_invoice(x: int) -> int:\n    return x\n"},
    )
    task_dir = repo / ".mz/task/t_ni8"
    task_dir.mkdir(parents=True)
    dag_path = task_dir / "dag.json"
    state_path = task_dir / "execution.json"

    dag_obj: Object = {
        "task": "2026_12_19_ni8",
        "project": str(repo),
        "delivery": "local",
        "shipments": [
            {
                "id": "S1_Main",
                "title": "S1",
                "repo": str(repo),
                "parent": None,
                "shared": [],
                "standalone": "S1",
                "oversize_reason": "4-unit consumer group",
            },
            {
                "id": "S2_Stalled",
                "title": "S2",
                "repo": str(repo),
                "parent": "S1_Main",
                "shared": [],
                "standalone": "S2",
            },
        ],
        "units": cast(
            list[Json],
            [
                {
                    "id": "U1_Up",
                    "title": "U1",
                    "kind": "change",
                    "repo": str(repo),
                    "skill": "mz-dev-pipe:build",
                    "spec": "U1",
                    "owns": ["src/w1.py"],
                    "verify": "pytest -q",
                    "depends_on": [],
                    "shipment": "S1_Main",
                    "estimate_minutes": 10,
                    "status": "merged",
                    "head_commit": base_sha,
                },
                *[
                    {
                        "id": f"U{k}_Con",
                        "title": f"U{k}",
                        "kind": "change",
                        "repo": str(repo),
                        "skill": "mz-dev-pipe:build",
                        "spec": (
                            f"## Goal\nU{k}.\n\n## Given by U1_Up\n"
                            "Call `create_invoice(x: int)`.\n\n## Acceptance\n- Works."
                        ),
                        "owns": [f"src/u{k}.py"],
                        "verify": "pytest -q",
                        "depends_on": ["U1_Up"],
                        "assumptions": [
                            {
                                "id": "A_Fn",
                                "kind": "api",
                                "dependency": "U1_Up",
                                "subject": "create_invoice",
                                "expected": "def create_invoice(x: int) -> int",
                                "evidence_paths": ["src/w1.py"],
                            }
                        ],
                        "shipment": "S1_Main",
                        "estimate_minutes": 10,
                        "status": "pending",
                    }
                    for k in (2, 3, 4)
                ],
                {
                    "id": "U5_Blocked_Frontier",
                    "title": "Blocked frontier",
                    "kind": "change",
                    "repo": str(repo),
                    "skill": "mz-dev-pipe:build",
                    "spec": "Blocked",
                    "owns": ["src/u5.py"],
                    "verify": "pytest -q",
                    "depends_on": ["U1_Up"],
                    "assumptions": [
                        {
                            "id": "A_Missing_Reg",
                            "kind": "registry",
                            "dependency": "U1_Up",
                            "subject": "REG",
                            "expected": "REG = {}",
                            "evidence_paths": ["src/missing_registry.json"],
                        }
                    ],
                    "shipment": "S2_Stalled",
                    "estimate_minutes": 10,
                    "status": "pending",
                },
                {
                    "id": "U6_Downstream_Pending",
                    "title": "Downstream behind U5",
                    "kind": "change",
                    "repo": str(repo),
                    "skill": "mz-dev-pipe:build",
                    "spec": "Behind U5",
                    "owns": ["src/u6.py"],
                    "verify": "pytest -q",
                    "depends_on": ["U5_Blocked_Frontier"],
                    "shipment": "S2_Stalled",
                    "estimate_minutes": 10,
                    "status": "pending",
                },
            ],
        ),
    }
    dag_path.write_text(json.dumps(dag_obj))
    _run_exec(dag_path, state_path, "init")

    # Rename create_invoice -> issue_invoice; U2 auto-refreshes (changing U2's subject
    # in dag.json!), then U3 reconciles
    (repo / "src/w1.py").write_text("def issue_invoice(x: int) -> int:\n    return x\n")
    _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U2_Con",
        "--worktree",
        str(repo),
        "--auto-refresh",
    )
    _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U3_Con",
        "--worktree",
        str(repo),
    )
    _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U5_Blocked_Frontier",
        "--worktree",
        str(repo),
    )

    # (a) & (b): Replay emits BOTH inspect_remaining_consumers (with U4_Con!)
    #            AND escalate_no_progress (on U5 blocked frontier despite U6 unreconciled!)
    replay = _run_exec(dag_path, state_path, "reconcile-replay")
    adv_by_kind = {
        str(cast(Object, a)["kind"]): cast(Object, a)
        for a in cast(list[Json], replay["advisories"])
        if cast(Object, a).get("intervention_ready") is True
    }
    assert "inspect_remaining_consumers" in adv_by_kind
    assert adv_by_kind["inspect_remaining_consumers"]["remaining_consumers"] == ["U4_Con"]
    assert "escalate_no_progress" in adv_by_kind
    assert "U5_Blocked_Frontier" in cast(
        list[str], adv_by_kind["escalate_no_progress"]["stalled_units"]
    )

    # (c): NW-A1 (cross-depth lineage cumulative_repairs not double-counted)
    #      & NW-A3 (settled units/inactive advisories excluded)
    st_data = cast(Object, json.loads(state_path.read_text()))
    st_data["repair_accounting"] = {
        "lineages": {"U1_Up": {"root_unit": "U1_Up", "cumulative_repairs": 2}},
        "unit_to_lineage": {"U1_Up": "U1_Up", "U6_Downstream_Pending": "U1_Up"},
    }
    # Mark U5_Blocked_Frontier skipped and refresh U3 & U4 so advisories become inactive
    state_path.write_text(json.dumps(st_data))
    _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U3_Con",
        "--worktree",
        str(repo),
        "--auto-refresh",
    )
    _run_exec(
        dag_path,
        state_path,
        "reconcile",
        "--stage",
        "dispatch",
        "--unit",
        "U4_Con",
        "--worktree",
        str(repo),
        "--auto-refresh",
    )
    subprocess.run(["bash", str(DAG_SH), str(dag_path), "skip", "U5_Blocked_Frontier"], check=True)
    _run_exec(dag_path, state_path, "reconcile-replay")

    metrics_out = _run_exec(dag_path, state_path, "metrics")
    ad_m = cast(Object, metrics_out["adaptive"])
    by_depth = cast(Object, ad_m["by_depth"])
    total_depth_repairs = sum(
        cast(int, cast(Object, bucket)["known_repairs"]) for bucket in by_depth.values()
    )
    assert total_depth_repairs == 2  # Counted ONCE at root depth, not doubled!
    assert cast(Object, ad_m["freshness"])["blocked"] == 0  # Skipped U5 excluded from active drift!
    assert ad_m["advisories"] == []  # Inactive advisories excluded from active list!

    out_html = task_dir / "dag.html"
    subprocess.run(
        [
            sys.executable,
            str(DAG_VIEW),
            "--dag",
            str(dag_path),
            "--execution",
            str(state_path),
            "--out",
            str(out_html),
        ],
        check=True,
    )
    assert "0 active advisories" in out_html.read_text()

    # (d): codex.sh and session.sh refuse unfinalized planning_tier and mismatched
    #      top-level contract assumptions!
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_codex = bin_dir / "codex"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1 $2" = "plugin list" ]; then\n'
        '  echo "mz-dev-pipe@mozg-pipelines installed, enabled 0.59.0 /x"\n'
        "  exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    fake_codex.chmod(0o755)

    plan_md = tmp_path / "plan.md"
    plan_md.write_text("Plan\n")
    tooling_md = tmp_path / "tooling.md"
    tooling_md.write_text("test_command: pytest\n")

    partial_dag = tmp_path / "partial_dag.json"
    u_part: Object = {
        "id": "WU-1",
        "title": "partial unit",
        "kind": "change",
        "repo": str(repo),
        "skill": "mz-dev-pipe:build",
        "spec": "Build feature.",
        "owns": ["src/f.py"],
        "verify": "true",
        "depends_on": ["U0"],
        "planning_tier": "partial",
        "assumptions": [
            {
                "id": "A1",
                "dependency": "U0",
                "subject": "create_invoice",
                "expected": "def create_invoice(x: int) -> int",
                "evidence_paths": ["src/w1.py"],
            }
        ],
        "base_commit": base_sha,
        "status": "running",
        "shipment": "S1_Main",
        "estimate_minutes": 10,
    }
    u0_dep: Object = {
        "id": "U0",
        "title": "dep",
        "kind": "change",
        "repo": str(repo),
        "skill": "mz-dev-pipe:build",
        "spec": "Dep.",
        "owns": ["src/w1.py"],
        "verify": "true",
        "depends_on": [],
        "planning_tier": "finalized",
        "head_commit": base_sha,
        "status": "merged",
        "shipment": "S1_Main",
        "estimate_minutes": 5,
    }
    partial_dag.write_text(
        json.dumps(
            {
                "task": "t_codex",
                "project": str(repo),
                "delivery": "local",
                "shipments": [
                    {
                        "id": "S1_Main",
                        "title": "S1",
                        "repo": str(repo),
                        "parent": None,
                        "shared": [],
                        "standalone": "S1",
                    }
                ],
                "units": [u0_dep, u_part],
            }
        )
    )
    contract_path = tmp_path / "contract.json"
    contract_obj: Object = {
        "schema_version": 1,
        "procedure_version": "v1",
        "approved": True,
        "task": "t_codex",
        "unit_id": "WU-1",
        "units": [u0_dep, u_part],
        "source_plan": str(plan_md),
        "tooling": str(tooling_md),
        "reading_list": [str(repo / "src/w1.py")],
        "test_strategy": "Run pytest.",
        "assumptions": u_part["assumptions"],
        "helper_path": str(SCRIPT),
        "dag_path": str(partial_dag),
    }
    contract_path.write_text(json.dumps(contract_obj))
    env_file = tmp_path / "wu1.envelope"
    env_file.write_text(
        "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
        f"task: t_codex\nunit: WU-1\ntitle: partial unit\nkind: change\nskill: mz-dev-pipe:build\n"
        f"repo: {repo}\nbase-commit: {base_sha}\nbranch: orch/t_codex/WU-1\n"
        "owns: src/f.py\nverify: true\n"
        "deadline: 2026-12-20T00:00:00Z\nexecution-profile: approved-unit-v1\n"
        f"execution-contract: {contract_path}\n"
        "--- spec ---\nBuild feature.\nEND ORCH-UNIT\n"
    )
    codex_env = {
        **os.environ,
        **_git_env(tmp_path),
        "PATH": f"{bin_dir}:/usr/local/bin:/usr/bin:/bin",
    }
    c_res = subprocess.run(
        [BASH, str(CODEX_SH), str(repo), "wu1", str(env_file), str(tmp_path / "c_out_dir")],
        env=codex_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "status: REFUSED" in c_res.stdout

    # Now finalize WU-1, but put mismatched top-level contract assumptions ->
    # codex.sh MUST still refuse!
    u_fin = dict(u_part) | {"planning_tier": "finalized"}
    partial_dag.write_text(
        json.dumps(
            {
                "task": "t_codex",
                "project": str(repo),
                "delivery": "local",
                "shipments": [
                    {
                        "id": "S1_Main",
                        "title": "S1",
                        "repo": str(repo),
                        "parent": None,
                        "shared": [],
                        "standalone": "S1",
                    }
                ],
                "units": [u0_dep, u_fin],
            }
        )
    )
    bad_contract = dict(contract_obj) | {
        "units": [u0_dep, u_fin],
        "assumptions": [
            {
                "id": "A1",
                "dependency": "U0",
                "subject": "TAMPERED_SUBJECT",
                "expected": "def create_invoice(x: int) -> int",
                "evidence_paths": ["src/w1.py"],
            }
        ],
    }
    contract_path.write_text(json.dumps(bad_contract))
    c_res2 = subprocess.run(
        [BASH, str(CODEX_SH), str(repo), "wu1_bad", str(env_file), str(tmp_path / "c_out_dir2")],
        env=codex_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "status: REFUSED" in c_res2.stdout


def test_nw_b3_real_protected_retry_preview_to_authorize_window_freezes_adaptive_mutations(
    protected_retry: ProtectedRetry,
) -> None:
    retry = protected_retry
    run = retry.execution

    # Run real retry-preview BEFORE retry-authorize (retry_grants is empty;
    # Fix_Unit has protected_retry)
    preview_obj = retry.preview()
    approved_digest = cast(Object, preview_obj["binding"])["approved_dag_digest"]
    dag_bytes_before = run.dag.read_bytes()

    # Sibling wave-checkpoint, rolling-wave-init, and reconcile-refresh MUST NOT mutate dag.json
    run.run("rolling-wave-init")
    assert run.dag.read_bytes() == dag_bytes_before
    run.run("wave-checkpoint", "--worktree", run.repo)
    assert run.dag.read_bytes() == dag_bytes_before

    sibling_ref = run.root / "sibling_refresh.json"
    sibling_ref.write_text(
        json.dumps(
            {
                "unit": "After_Unit",
                "worktree": str(run.repo),
                "reason": "upstream_contract_changed",
                "implementation_notes": "Attempt sibling refresh during preview window",
            }
        )
    )
    run.run("reconcile-refresh", "--request", sibling_ref, code=3)
    assert run.dag.read_bytes() == dag_bytes_before

    # Now retry-authorize succeeds cleanly because approved_dag_digest stayed 100% intact!
    grant = retry.authorize()
    assert cast(Object, grant["binding"])["approved_dag_digest"] == approved_digest
    assert retry.ready() == ["Fix_Unit"]


def test_nw_b7_session_sh_refuses_unfinalized_or_tampered_assumptions_and_phase_resume_matches(
    tmp_path: Path,
) -> None:
    env = _git_env(tmp_path)
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(
        repo, env, {"src/dep.py": "def helper(v: int) -> int:\n    return v\n"}
    )

    # 1. Verify session.sh recovery-entry rejects unfinalized planning_tier and tampered assumptions
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = "auth" ]; then\n'
        '  printf \'%s\' \'{"loggedIn":true,"email":"w@example.invalid","orgId":"org-1",\'\n'
        '  printf \'%s\' \'"configDirectory":"/cfg","apiProvider":"firstParty",\'\n'
        "  printf '%s' '\"authMethod\":\"claude.ai\"}'\n"
        "  exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    fake_claude.chmod(0o755)
    sess_env = {**os.environ, **env, "PATH": f"{bin_dir}:/usr/local/bin:/usr/bin:/bin"}

    wt = tmp_path / "retained_wt"
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "worktree",
            "add",
            "-q",
            "-b",
            "orch/ts/U2_Work",
            str(wt),
            base_sha,
        ],
        env=env,
        check=True,
    )
    (repo / ".git/info/exclude").write_text(".mz/\n")
    marker_dir = (
        Path(
            subprocess.run(
                ["git", "-C", str(wt), "rev-parse", "--absolute-git-dir"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
        )
        / "mz-orchestrate"
    )
    marker_dir.mkdir(parents=True, exist_ok=True)
    handoff = tmp_path / "handoff.md"
    handoff.write_text("Plan & tooling\n")

    u1_dep: Object = {
        "id": "U1_Dep",
        "title": "Dep",
        "kind": "change",
        "repo": str(repo),
        "skill": "mz-dev-pipe:build",
        "spec": "Dep.",
        "owns": ["src/dep.py"],
        "verify": "true",
        "depends_on": [],
        "planning_tier": "finalized",
        "head_commit": base_sha,
        "status": "merged",
        "shipment": "S1_Main",
        "estimate_minutes": 5,
    }
    u2_unit: Object = {
        "id": "U2_Work",
        "title": "Work",
        "kind": "change",
        "repo": str(repo),
        "base_commit": base_sha,
        "skill": "mz-dev-pipe:build",
        "spec": "Add src/work.py.",
        "owns": ["src/work.py"],
        "verify": "true",
        "depends_on": ["U1_Dep"],
        "planning_tier": "partial",
        "assumptions": [
            {
                "id": "A_Dep",
                "dependency": "U1_Dep",
                "subject": "helper",
                "expected": "def helper(v: int) -> int",
                "evidence_paths": ["src/dep.py"],
            }
        ],
        "status": "running",
        "shipment": "S1_Main",
        "estimate_minutes": 10,
    }
    dag_file = tmp_path / "s_dag.json"
    contract_file = tmp_path / "s_contract.json"
    auth_file = tmp_path / "s_auth.json"
    env_file = tmp_path / "s_env.txt"

    identity = '["w@example.invalid","org-1","/cfg","firstParty","claude.ai"]'
    account_fp = hashlib.sha256(f"{fake_claude}\n\n{identity}\n".encode()).hexdigest()

    def _write_session_bundle(unit_ver: Object, top_asms: Json) -> None:
        dag_file.write_text(json.dumps({"task": "ts", "units": [u1_dep, unit_ver]}))
        c_payload: Object = {
            "schema_version": 1,
            "procedure_version": "v1",
            "approved": True,
            "task": "ts",
            "unit_id": "U2_Work",
            "units": [u1_dep, unit_ver],
            "source_plan": str(handoff),
            "tooling": str(handoff),
            "reading_list": [str(handoff)],
            "test_strategy": "pytest",
            "assumptions": top_asms,
            "helper_path": str(SCRIPT),
            "dag_path": str(dag_file),
        }
        contract_file.write_text(json.dumps(c_payload))
        auth_file.write_text(
            json.dumps(
                {
                    "kind": "connectivity-v1",
                    "task": "ts",
                    "unit": "U2_Work",
                    "repo": str(repo),
                    "worktree": str(wt),
                    "branch": "orch/ts/U2_Work",
                    "base_commit": base_sha,
                    "skill": "mz-dev-pipe:build",
                    "contract_sha256": _sha256(contract_file),
                    "error_code": "ECONNRESET",
                    "launch_id": "launch-1",
                    "account_fingerprint": account_fp,
                }
            )
        )
        (marker_dir / "connectivity-pending.json").write_text(
            json.dumps(
                {"authorization": str(auth_file), "authorization_sha256": _sha256(auth_file)}
            )
        )
        env_file.write_text(
            "ORCH-UNIT v1\ntask: ts\nunit: U2_Work\ntitle: Work\nkind: change\n"
            f"skill: mz-dev-pipe:build\nrepo: {repo}\nbase-commit: {base_sha}\n"
            "branch: orch/ts/U2_Work\n"
            "deadline: 2099-01-01T00:00:00Z\nowns: src/work.py\nverify: true\n"
            f"execution-profile: approved-unit-v1\nexecution-contract: {contract_file}\n"
            f"connectivity-authorization: {auth_file}\n"
            "--- spec ---\nAdd src/work.py.\nEND ORCH-UNIT\n"
        )

    # (a) Unfinalized planning_tier="partial" -> session.sh recovery-entry refuses (exit != 0)
    _write_session_bundle(u2_unit, u2_unit["assumptions"])
    r_part = subprocess.run(
        [BASH, str(SESSION_SH), "recovery-entry"],
        cwd=wt,
        env={
            **sess_env,
            "MZ_ORCHESTRATE_RECOVERY_ENVELOPE": str(env_file),
            "MZ_ORCHESTRATE_CONNECTIVITY_AUTHORIZATION": str(auth_file),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_part.returncode != 0

    # (b) Finalized unit with tampered top-level assumptions -> session.sh recovery-entry refuses
    u2_fin = dict(u2_unit) | {"planning_tier": "finalized"}
    _write_session_bundle(
        u2_fin,
        [
            {
                "id": "A_Dep",
                "dependency": "U1_Dep",
                "subject": "TAMPERED",
                "expected": "def helper(v: int) -> int",
                "evidence_paths": ["src/dep.py"],
            }
        ],
    )
    r_tampered = subprocess.run(
        [BASH, str(SESSION_SH), "recovery-entry"],
        cwd=wt,
        env={
            **sess_env,
            "MZ_ORCHESTRATE_RECOVERY_ENVELOPE": str(env_file),
            "MZ_ORCHESTRATE_CONNECTIVITY_AUTHORIZATION": str(auth_file),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_tampered.returncode != 0

    # (c) Valid finalized bundle + real phase receipt -> both session.sh recovery-entry
    #     AND preserved_work.reusable_phases agree!
    (wt / "tests").mkdir(exist_ok=True)
    t_file = wt / "tests/test_work.py"
    t_file.write_text("def test_work(): assert True\n")
    (wt / "src").mkdir(exist_ok=True)
    (wt / "src/work.py").write_text("from src.dep import helper\n")
    _write_session_bundle(u2_fin, u2_fin["assumptions"])

    local_state = wt / ".mz/orchestrate/execution.json"
    local_state.parent.mkdir(parents=True, exist_ok=True)
    art_ta = local_state.with_name("ta.md")
    art_ta.write_text("Tests authored\n")
    u1_dig = _run_exec(dag_file, tmp_path / "ctrl_exec.json", "reconcile", "--unit", "U1_Dep")[
        "spec_digest"
    ]
    p_req = tmp_path / "p_save.json"
    p_req.write_text(
        json.dumps(
            {
                "unit": "U2_Work",
                "phase": "test_author",
                "worktree": str(wt),
                "inputs": [str(t_file)],
                "artifacts": [str(art_ta)],
                "status": "complete",
                "procedure_version": "v1",
                "dependency_identity": {"U1_Dep": {"spec_digest": u1_dig, "head_commit": base_sha}},
            }
        )
    )
    _run_exec(dag_file, local_state, "phase-save", "--request", str(p_req))

    # Mutate working-tree src/dep.py WITHOUT changing U1_Dep head_commit so phase_binding
    # still holds while pre_integration fails: test_author only touched tests/test_work.py
    # (unaffected!), so reusable_phases == ["test_author"] AND phase-resume succeeds!
    (repo / "src/dep.py").write_text("def helper_v2(v: int) -> int:\n    return v\n")
    pre_res = _run_exec(
        dag_file,
        tmp_path / "ctrl_exec.json",
        "reconcile",
        "--stage",
        "pre_integration",
        "--unit",
        "U2_Work",
        "--worktree",
        str(repo),
        "--candidate-worktree",
        str(wt),
    )
    assert pre_res["can_integrate"] is False
    pres = cast(Object, pre_res["preserved_work"])
    assert pres["reusable_phases"] == ["test_author"]
    resumed = _run_exec(
        dag_file,
        local_state,
        "phase-resume",
        "--unit",
        "U2_Work",
        "--phase",
        "test_author",
        "--worktree",
        str(wt),
    )
    assert resumed["phase"] == "test_author"
