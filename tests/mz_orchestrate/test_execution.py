import hashlib
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict, cast

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "plugins/mz-orchestrate/scripts/execution.py"
type Json = str | int | float | bool | list[Json] | dict[str, Json] | None
type Object = dict[str, Json]


class Unit(TypedDict):
    id: str
    title: str
    kind: str
    repo: str
    skill: str
    spec: str
    owns: list[str]
    verify: str
    depends_on: list[str]
    status: str
    base_commit: str
    head_commit: str
    exclusive: bool
    shipment: str
    estimate_minutes: int


@dataclass
class Execution:
    root: Path
    repo: Path
    dag: Path
    sidecar: Path
    env: dict[str, str]
    units: list[Unit]
    extra_shipments: list[Object] = field(default_factory=list)
    stderr: str = ""

    def git(self, *args: str, cwd: Path | None = None) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd or self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return result.stdout.strip()

    def write_dag(self) -> None:
        shipment: Object = {
            "id": "S1_Main",
            "title": "Main",
            "repo": str(self.repo),
            "parent": None,
            "shared": [],
            "standalone": "works merged alone",
        }
        self.dag.write_text(
            json.dumps(
                {
                    "task": "t",
                    "project": str(self.repo),
                    "delivery": "pr",
                    "shipments": [shipment, *self.extra_shipments],
                    "units": self.units,
                }
            )
        )

    def shipment(self, name: str, parent: str | None = None) -> Path:
        """Add a shipment with its own integration worktree on branch orchestrate/t/<name>."""
        self.extra_shipments.append(
            {
                "id": name,
                "title": name,
                "repo": str(self.repo),
                "parent": parent,
                "shared": [],
                "standalone": "works merged alone",
            }
        )
        base = f"orchestrate/t/{parent}" if parent else "main"
        path = self.root / f"integration-{name}"
        self.git("worktree", "add", "-q", "-b", f"orchestrate/t/{name}", str(path), base)
        self.write_dag()
        return path

    def unit(
        self, name: str, *depends: str, kind: str = "change", shipment: str = "S1_Main"
    ) -> Unit:
        value: Unit = {
            "id": name,
            "title": name,
            "kind": kind,
            "repo": str(self.repo),
            "skill": "mz-dev-pipe:build",
            "spec": f"Implement behavior {name}",
            "owns": [f"src/{name}/*"] if kind == "change" else [],
            "verify": "true",
            "depends_on": list(depends),
            "status": "pending",
            "base_commit": self.git("rev-parse", "HEAD"),
            "head_commit": "",
            "exclusive": False,
            "shipment": shipment,
            "estimate_minutes": 10,
        }
        self.units.append(value)
        self.write_dag()
        return value

    def run(self, *args: str | Path, code: int = 0) -> Json:
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--dag",
                str(self.dag),
                "--state",
                str(self.sidecar),
                *map(str, args),
            ],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == code, result.stdout + result.stderr
        self.stderr = result.stderr
        return cast(Json, json.loads(result.stdout))

    def request(self, name: str, data: Object) -> Path:
        path = self.root / f"{name}.json"
        path.write_text(json.dumps(data))
        return path

    def state(self) -> Object:
        return cast(Object, json.loads(self.sidecar.read_text()))

    def merge(
        self,
        name: str,
        path: str | None = None,
        lines: int = 1,
        *,
        record: bool = True,
        worktree: Path | None = None,
        shipment: str = "S1_Main",
    ) -> Unit:
        where = worktree or self.repo
        value = next((item for item in self.units if item["id"] == name), None)
        if value is None:
            value = self.unit(name, shipment=shipment)
        integration = self.git("branch", "--show-current", cwd=where)
        base = self.git("rev-parse", "HEAD", cwd=where)
        self.git("checkout", "-q", "-b", name, cwd=where)
        target = where / (path or f"src/{name}/value.txt")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("".join(f"line {number}\n" for number in range(lines)))
        self.git("add", "--", str(target.relative_to(where)), cwd=where)
        self.git("commit", "-q", "-m", name, cwd=where)
        value["base_commit"] = base
        value["head_commit"] = self.git("rev-parse", "HEAD", cwd=where)
        self.git("checkout", "-q", integration, cwd=where)
        self.git("merge", "-q", "--no-ff", name, "-m", f"merge {name}", cwd=where)
        value["status"] = "merged"
        self.write_dag()
        if record:
            self.run(
                "record-merge",
                "--unit",
                name,
                "--worktree",
                where,
                "--commit",
                self.git("rev-parse", "HEAD", cwd=where),
            )
        return value

    def group(self, name: str = "snapshot", worktree: Path | None = None) -> Object:
        scope = ("--worktree", worktree) if worktree else ("--repo", self.repo)
        return cast(Object, self.run("group", *scope, "--snapshot-path", self.root / name))

    def artifact(self, name: str, body: str) -> Object:
        path = self.root / name
        path.write_text(body)
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def evidence(self, group: Object, **overrides: Json) -> Path:
        # size_reviewed=True attaches an over-engineering report for each flagged member.
        size_reviewed = overrides.pop("size_reviewed", False) is True
        artifacts: list[Json] = [
            self.artifact(
                f"{group['id']}-review.md",
                "Code and design reviewed at immutable snapshot. PASS.\n",
            )
        ]
        data: Object = {
            "group": group["id"],
            "base": group["base"],
            "head": group["head"],
            "units": group["units"],
            "verdict": "PASS",
            "isolation": "qualified",
            "artifacts": artifacts,
            "roles": ["code", "design"],
            "coverage": group["units"],
        }
        if size_reviewed:
            size_review: Object = {}
            for unit in cast(dict[str, Json], group.get("size_alerts", {})):
                size = self.artifact(f"{group['id']}-{unit}-size.md", "Growth is needed.\n")
                artifacts.append(size)
                size_review[unit] = size["path"]
            data["size_review"] = size_review
        if "repair_scope" in group:
            data["repair_scope"] = group["repair_scope"]
        return self.request(f"{group['id']}-evidence", data | overrides)

    def review(self, group: Object, code: int = 0, **overrides: Json) -> Json:
        return self.run(
            "review-result",
            "--group",
            str(group["id"]),
            "--evidence",
            self.evidence(group, **overrides),
            code=code,
        )

    def repair(self, unit: Unit, lines: int = 1, *, approved: bool = False, code: int = 0) -> Json:
        """Commit a repair to the unit's files, merge it, and record the repaired merge."""
        base = self.git("rev-parse", "HEAD")
        branch = f"{unit['id']}-repair-{base[:8]}"
        self.git("checkout", "-q", "-b", branch)
        target = self.repo / f"src/{unit['id']}/fix.txt"
        target.write_text("".join(f"fix {base} {number}\n" for number in range(lines)))
        self.git("add", "--", str(target.relative_to(self.repo)))
        self.git("commit", "-q", "-m", "repair")
        unit["base_commit"] = base
        unit["head_commit"] = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", branch, "-m", f"merge {branch}")
        self.write_dag()
        flags = ("--approved-repair",) if approved else ()
        return self.run(
            "record-merge",
            "--unit",
            unit["id"],
            "--worktree",
            self.repo,
            "--commit",
            self.git("rev-parse", "HEAD"),
            *flags,
            code=code,
        )


@pytest.fixture
def execution(tmp_path: Path) -> Execution:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = os.environ | {
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    env.pop("MZ_ORCHESTRATE_GROUP_REVIEW_ISOLATION", None)
    harness = Execution(tmp_path, repo, tmp_path / "dag.json", tmp_path / "execution.json", env, [])
    harness.git("init", "-q", "-b", "main")
    (repo / "base.txt").write_text("base\n")
    harness.git("add", "base.txt")
    harness.git("commit", "-q", "-m", "base")
    harness.write_dag()
    harness.run("init")
    return harness


def ready_ids(execution: Execution) -> list[str]:
    return [str(item["id"]) for item in cast(list[Object], execution.run("ready"))]


def test_initialization_preserves_dag_and_is_idempotent(execution: Execution) -> None:
    before = execution.dag.read_bytes()
    execution.run("init")
    assert execution.state()["schema_version"] == 1
    assert execution.dag.read_bytes() == before


def test_unknown_schema_is_rejected_without_overwriting_evidence(execution: Execution) -> None:
    state = execution.state() | {"schema_version": 999}
    execution.sidecar.write_text(json.dumps(state))
    before = execution.sidecar.read_bytes()
    execution.run("init", code=2)
    assert execution.sidecar.read_bytes() == before


def test_ready_preserves_context_and_exclusive_rules(execution: Execution) -> None:
    context = execution.unit("C_Context", kind="context")
    execution.unit("A_Unit", "C_Context")
    exclusive = execution.unit("X_Unit")
    exclusive["exclusive"] = True
    execution.write_dag()
    assert ready_ids(execution) == ["X_Unit"]
    exclusive["status"] = "running"
    execution.write_dag()
    assert ready_ids(execution) == []
    exclusive["status"] = "failed"
    context["status"] = "done"
    execution.write_dag()
    assert ready_ids(execution) == ["A_Unit"]


def test_merged_dependency_waits_for_qualified_review(execution: Execution) -> None:
    execution.env["MZ_ORCHESTRATE_GROUP_REVIEW_ISOLATION"] = "required"
    execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    assert ready_ids(execution) == []
    group = execution.group()
    execution.review(group)
    assert ready_ids(execution) == ["B_Unit"]


@pytest.mark.parametrize("configured_policy", [None, "optional"])
def test_optional_isolation_releases_only_reviewed_dependencies(
    execution: Execution, configured_policy: str | None
) -> None:
    execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    group = execution.group()

    policy = "MZ_ORCHESTRATE_GROUP_REVIEW_ISOLATION"
    execution.env[policy] = "required"
    execution.review(group, code=4, isolation="unqualified")

    if configured_policy is None:
        execution.env.pop(policy)
    else:
        execution.env[policy] = configured_policy
    init = cast(Object, execution.run("init"))
    assert init["group_review_isolation"] == "optional"
    assert ready_ids(execution) == []
    receipt = cast(Object, execution.review(group, isolation="unqualified"))
    assert cast(Object, receipt["evidence"])["isolation"] == "unqualified"
    assert ready_ids(execution) == ["B_Unit"]

    execution.env[policy] = "required"
    assert ready_ids(execution) == []
    execution.env[policy] = "optional"
    (execution.root / f"{group['id']}-review.md").write_text("changed")
    assert ready_ids(execution) == []


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"isolation": "unavailable"}, 4),
        ({"verdict": "FAIL"}, 1),
        ({"coverage": []}, 4),
        ({"roles": ["code"]}, 4),
        ({"artifacts": []}, 4),
        ({"head": "0" * 40}, 3),
    ],
)
def test_optional_isolation_still_requires_valid_review(
    execution: Execution, overrides: Object, code: int
) -> None:
    execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    execution.review(execution.group(), code=code, **({"isolation": "unqualified"} | overrides))
    assert ready_ids(execution) == []


class TestRejectedEvidence:
    def recorded(self, execution: Execution, group: Object) -> Object:
        return cast(dict[str, Object], execution.state()["groups"])[str(group["id"])]

    def test_failed_review_keeps_its_submission_and_reason(self, execution: Execution) -> None:
        execution.merge("A_Unit")
        group = execution.group()

        execution.review(group, code=1, verdict="FAIL")

        record = self.recorded(execution, group)
        assert record["status"] == "failed"
        assert record["evidence"] is None
        assert cast(Object, record["failed_evidence"])["verdict"] == "FAIL"
        assert record["failure"] == "review failed"

    def test_passing_retry_clears_the_rejected_submission(self, execution: Execution) -> None:
        execution.merge("A_Unit")
        execution.unit("B_Unit", "A_Unit")
        group = execution.group()
        execution.review(group, code=4, roles=["code"])
        unavailable = self.recorded(execution, group)
        assert unavailable["status"] == "unavailable"
        assert "roles or per-unit coverage" in str(unavailable["failure"])

        execution.review(group)

        record = self.recorded(execution, group)
        assert record["status"] == "passed"
        assert cast(Object, record["evidence"])["verdict"] == "PASS"
        assert "failed_evidence" not in record
        assert "failure" not in record
        assert ready_ids(execution) == ["B_Unit"]


@pytest.mark.parametrize("field", ["spec", "verify", "owns"])
def test_changed_unit_contract_invalidates_earlier_review(execution: Execution, field: str) -> None:
    merged = execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    execution.review(execution.group())
    if field == "owns":
        merged["owns"] = ["different/*"]
    elif field == "spec":
        merged["spec"] = "different acceptance"
    else:
        merged["verify"] = "false"
    execution.write_dag()
    assert ready_ids(execution) == []


def test_t3_dispatch_fields_do_not_invalidate_earlier_review(execution: Execution) -> None:
    merged = execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    execution.review(execution.group())
    extra = {"backend_used": "t3", "task_id": "tsk-1", "thread_id": "thr-1", "env": "env-1"}
    cast(Object, merged).update(extra)
    execution.write_dag()
    assert ready_ids(execution) == ["B_Unit"]


def test_group_is_bounded_to_three_units_and_freezes_snapshot(execution: Execution) -> None:
    for name in ["A_Unit", "B_Unit", "C_Unit", "D_Unit"]:
        execution.merge(name)
    group = execution.group()
    assert group["units"] == ["A_Unit", "B_Unit", "C_Unit"]
    snapshot = Path(str(group["snapshot_path"]))
    assert execution.git("rev-parse", "HEAD", cwd=snapshot) == group["head"]
    assert execution.git("branch", "--show-current", cwd=snapshot) == ""
    execution.merge("E_Unit")
    assert execution.git("rev-parse", "HEAD", cwd=snapshot) == group["head"]


def test_group_stops_before_400_line_budget_is_exceeded(execution: Execution) -> None:
    execution.merge("A_Unit", lines=250)
    execution.merge("B_Unit", lines=200)
    assert execution.group()["units"] == ["A_Unit"]


@pytest.mark.parametrize(
    "path", ["auth/token.py", "schemas/user.json", "api/user.py", "db/change.sql"]
)
def test_risky_unit_is_reviewed_alone(execution: Execution, path: str) -> None:
    execution.merge("A_Unit")
    execution.merge("B_Unit", path)
    execution.merge("C_Unit")
    first = execution.group("first")
    assert first["units"] == ["A_Unit"]
    execution.review(first)
    second = execution.group("second")
    assert second["units"] == ["B_Unit"]


def test_oversized_unit_is_not_dropped(execution: Execution) -> None:
    execution.merge("A_Unit", lines=450)
    assert execution.group()["units"] == ["A_Unit"]


def test_existing_snapshot_is_never_forcibly_reused(execution: Execution) -> None:
    execution.merge("A_Unit")
    snapshot = execution.root / "snapshot"
    snapshot.mkdir()
    marker = snapshot / "keep.txt"
    marker.write_text("keep")
    execution.run("group", "--repo", execution.repo, "--snapshot-path", snapshot, code=2)
    assert marker.read_text() == "keep"


@pytest.mark.parametrize("with_questions", [False, True])
def test_batched_design_review_requires_distinct_artifacts_for_each_unit(
    execution: Execution, with_questions: bool
) -> None:
    execution.merge("A_Unit")
    execution.merge("B_Unit")
    execution.unit("C_Unit", "B_Unit")
    group = execution.group()
    batch: Object = {}
    artifacts: list[Json] = []
    for name in ("A_Unit", "B_Unit", "code"):
        path = execution.root / f"{name}.md"
        path.write_text("No questions.\n" if name != "code" else "PASS\n")
        artifacts.append(
            {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        )
        if name != "code":
            batch[name] = {"questions": str(path)}
    if with_questions:
        questions = execution.root / "B_Unit.md"
        questions.write_text("## Q1\nWhy this design?\n")
        artifacts[1] = {
            "path": str(questions),
            "sha256": hashlib.sha256(questions.read_bytes()).hexdigest(),
        }
        execution.review(group, code=4, design_batch=batch, artifacts=artifacts)
        member = cast(Object, batch["B_Unit"])
        for role in ("answers", "grades"):
            path = execution.root / f"B_Unit_{role}.md"
            path.write_text("## Q1\nSound.\n")
            member[role] = str(path)
            artifacts.append(
                {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            )
    execution.review(group, code=4, design_batch={"A_Unit": batch["A_Unit"]}, artifacts=artifacts)
    execution.review(
        group, code=4, design_batch=batch | {"B_Unit": batch["A_Unit"]}, artifacts=artifacts
    )
    assert ready_ids(execution) == []
    execution.review(group, design_batch=batch, artifacts=artifacts)
    assert ready_ids(execution) == ["C_Unit"]


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"isolation": "unavailable"}, 4),
        ({"verdict": "FAIL"}, 1),
        ({"coverage": []}, 4),
        ({"roles": ["code"]}, 4),
        ({"head": "0" * 40}, 3),
    ],
)
def test_incomplete_or_stale_review_cannot_release_dependency(
    execution: Execution,
    overrides: Object,
    code: int,
) -> None:
    execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    execution.review(execution.group(), code=code, **overrides)
    assert ready_ids(execution) == []


def test_modified_review_artifact_invalidates_passing_evidence(execution: Execution) -> None:
    execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    group = execution.group()
    execution.review(group)
    (execution.root / f"{group['id']}-review.md").write_text("changed")
    assert ready_ids(execution) == []


def test_unrelated_descendant_merge_preserves_review(execution: Execution) -> None:
    execution.merge("A_Unit")
    group = execution.group()
    execution.merge("B_Unit")
    execution.review(group)
    execution.unit("C_Unit", "A_Unit")
    assert "C_Unit" in ready_ids(execution)


def test_overlapping_unreviewed_merge_does_not_release_dependent(execution: Execution) -> None:
    execution.merge("A_Unit")
    execution.review(execution.group())
    execution.merge("B_Unit", "src/A_Unit/value.txt", lines=2)
    execution.unit("C_Unit", "A_Unit")
    assert ready_ids(execution) == []


def test_history_rewrite_invalidates_group(execution: Execution) -> None:
    execution.merge("A_Unit")
    group = execution.group()
    execution.git("reset", "--hard", str(group["base"]))
    execution.review(group, code=3)


@pytest.mark.parametrize("mismatch", ["head", "base", "repo", "first_parent", "status"])
def test_merge_provenance_must_match_actual_unit(execution: Execution, mismatch: str) -> None:
    unit = execution.merge("A_Unit", record=False)
    merge = execution.git("rev-parse", "HEAD")
    if mismatch == "head":
        unit["head_commit"] = unit["base_commit"]
    elif mismatch == "base":
        unit["base_commit"] = unit["head_commit"]
    elif mismatch == "repo":
        other = execution.root / "unrelated"
        other.mkdir()
        execution.git("init", "-q", str(other))
        unit["repo"] = str(other)
    elif mismatch == "first_parent":
        merge = unit["head_commit"]
    else:
        unit["status"] = "pending"
    execution.write_dag()
    execution.run(
        "record-merge",
        "--unit",
        "A_Unit",
        "--worktree",
        execution.repo,
        "--commit",
        merge,
        code=2 if mismatch == "status" else 3,
    )
    assert execution.state()["merges"] == {}


def test_legacy_merged_unit_without_receipt_blocks_dependents(execution: Execution) -> None:
    execution.merge("A_Unit", record=False)
    execution.unit("B_Unit", "A_Unit")
    assert ready_ids(execution) == []


def test_parallel_check_receipts_do_not_lose_updates_or_hold_command_lock(
    execution: Execution,
) -> None:
    import shlex

    started = execution.root / "started"
    release = execution.root / "release"
    slow = execution.request(
        "slow",
        {
            "id": "slow",
            "worktree": str(execution.repo),
            "timeout_seconds": 10,
            "command": f"touch {shlex.quote(str(started))}; "
            f"while [ ! -e {shlex.quote(str(release))} ]; do sleep 0.01; done",
            "cache_context": None,
        },
    )
    fast = execution.request(
        "fast",
        {
            "id": "fast",
            "worktree": str(execution.repo),
            "timeout_seconds": 10,
            "command": "printf fast",
            "cache_context": None,
        },
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        waiting = pool.submit(execution.run, "check", "--request", slow)
        try:
            deadline = time.monotonic() + 5
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert started.exists(), "check never reached synchronization barrier"
            independent = pool.submit(execution.run, "check", "--request", fast)
            independent.result(timeout=3)
        finally:
            release.touch()
        waiting.result(timeout=5)
    assert set(cast(dict[str, Json], execution.state()["checks"])) == {"fast", "slow"}


@pytest.mark.parametrize("overlapping", [False, True])
def test_failed_group_repair_replaces_receipt_and_reviews_original_plus_fix(
    execution: Execution, overlapping: bool
) -> None:
    unit = execution.merge("A_Unit")
    execution.unit("B_Unit", "A_Unit")
    failed = execution.group("failed-snapshot")
    execution.review(failed, code=1, verdict="FAIL")
    records = cast(dict[str, Object], execution.state()["merges"])
    assert records["A_Unit"]["review_group"] is None
    assert ready_ids(execution) == []

    execution.merge("Unrelated_Unit", "auth/unrelated.py", lines=450)
    affected: list[Object] = []
    if overlapping:
        execution.merge("Overlapping_Unit", "src/A_Unit/value.txt", lines=2)
        affected = [
            {"commit": execution.git("rev-parse", "HEAD"), "paths": ["src/A_Unit/value.txt"]}
        ]

    base = execution.git("rev-parse", "HEAD")
    execution.git("checkout", "-q", "-b", "A-repair")
    (execution.repo / "src/A_Unit/fix.txt").write_text("repair\n")
    execution.git("add", "src/A_Unit/fix.txt")
    execution.git("commit", "-q", "-m", "repair")
    unit["base_commit"] = base
    unit["head_commit"] = execution.git("rev-parse", "HEAD")
    execution.git("checkout", "-q", "main")
    execution.git("merge", "-q", "--no-ff", "A-repair", "-m", "merge repair")
    execution.write_dag()
    repaired_head = execution.git("rev-parse", "HEAD")
    execution.run(
        "record-merge", "--unit", "A_Unit", "--worktree", execution.repo, "--commit", repaired_head
    )
    unrelated = execution.group("unrelated-snapshot")
    assert unrelated["units"] == ["Unrelated_Unit"]
    execution.review(unrelated, size_reviewed=True)
    if overlapping:
        intervening = execution.group("overlapping-snapshot")
        assert intervening["units"] == ["Overlapping_Unit"]
        execution.review(intervening)
    repaired = execution.group("repair-snapshot")
    assert repaired["units"] == ["A_Unit"]
    assert repaired["base"] == failed["base"]
    assert repaired["head"] == repaired_head
    assert set(cast(list[str], repaired["paths"])) == {
        "src/A_Unit/value.txt",
        "src/A_Unit/fix.txt",
    }
    assert repaired["changed_lines"] == (3 if overlapping else 2)
    assert repaired["repair_scope"] == {
        "paths": ["src/A_Unit/fix.txt", "src/A_Unit/value.txt"],
        "intervening_merges": affected,
    }
    execution.review(repaired, code=3, repair_scope=None)
    assert ready_ids(execution) == []
    execution.review(repaired)
    assert ready_ids(execution) == ["B_Unit"]


def test_integration_head_as_unit_head_cannot_hide_risky_merge_diff(
    execution: Execution,
) -> None:
    unit = execution.merge("A_Unit", "auth/session.py", lines=500, record=False)
    unit["head_commit"] = execution.git("rev-parse", "HEAD")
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
    execution.merge("B_Unit")
    group = execution.group()
    assert group["units"] == ["A_Unit"]
    assert group["changed_lines"] == 500
    assert group["paths"] == ["auth/session.py"]
    records = cast(dict[str, Object], execution.state()["merges"])
    assert records["A_Unit"]["risky"] is True


def test_shipments_in_one_repo_form_separate_groups(execution: Execution) -> None:
    first = execution.shipment("S2_First")
    second = execution.shipment("S3_Second")
    execution.merge("A_Unit", worktree=first, shipment="S2_First")
    execution.merge("B_Unit", worktree=second, shipment="S3_Second")
    one = execution.group("one", worktree=first)
    two = execution.group("two", worktree=second)
    assert (one["units"], one["shipment"]) == (["A_Unit"], "S2_First")
    assert (two["units"], two["shipment"]) == (["B_Unit"], "S3_Second")
    execution.run("group", "--worktree", first, "--snapshot-path", execution.root / "x", code=4)


def test_group_by_repo_never_mixes_shipments(execution: Execution) -> None:
    first = execution.shipment("S2_First")
    second = execution.shipment("S3_Second")
    execution.merge("A_Unit", worktree=first, shipment="S2_First")
    execution.merge("B_Unit", worktree=second, shipment="S3_Second")
    assert execution.group("one")["units"] == ["A_Unit"]
    assert execution.group("two")["units"] == ["B_Unit"]


def test_group_requires_exactly_one_scope(execution: Execution) -> None:
    for scope in ([], ["--repo", str(execution.repo), "--worktree", str(execution.repo)]):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--dag",
                str(execution.dag),
                "--state",
                str(execution.sidecar),
                "group",
                *scope,
                "--snapshot-path",
                str(execution.root / "none"),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 2


def test_record_merge_rejects_worktree_reuse_by_another_shipment(execution: Execution) -> None:
    first = execution.shipment("S2_First")
    execution.merge("A_Unit", worktree=first, shipment="S2_First")
    execution.unit("B_Unit", shipment="S3_Second")
    execution.shipment("S3_Second")
    execution.merge("B_Unit", worktree=first, record=False)
    execution.run(
        "record-merge",
        "--unit",
        "B_Unit",
        "--worktree",
        first,
        "--commit",
        execution.git("rev-parse", "HEAD", cwd=first),
        code=3,
    )
    assert list(cast(Object, execution.state()["merges"])) == ["A_Unit"]


def test_stacked_dependent_waits_for_parent_merge_in_its_worktree(execution: Execution) -> None:
    parent = execution.shipment("S2_Parent")
    child = execution.shipment("S3_Child", parent="S2_Parent")
    execution.merge("A_Unit", worktree=parent, shipment="S2_Parent")
    execution.review(execution.group(worktree=parent))
    execution.unit("B_Unit", "A_Unit", shipment="S3_Child")
    assert ready_ids(execution) == []
    assert "parent shipment S2_Parent not merged into orchestrate/t/S3_Child" in execution.stderr
    execution.git("merge", "-q", "--no-edit", "orchestrate/t/S2_Parent", cwd=child)
    assert ready_ids(execution) == ["B_Unit"]


def test_unreviewed_parent_overlap_is_tracked_per_worktree(execution: Execution) -> None:
    parent = execution.shipment("S2_Parent")
    sibling = execution.shipment("S3_Sibling")
    execution.merge("A_Unit", worktree=parent, shipment="S2_Parent")
    execution.review(execution.group(worktree=parent))
    execution.merge("B_Unit", "src/A_Unit/value.txt", worktree=sibling, shipment="S3_Sibling")
    execution.unit("C_Unit", "A_Unit", shipment="S2_Parent")
    assert ready_ids(execution) == ["C_Unit"]


def test_moving_a_unit_to_another_shipment_changes_its_digest(execution: Execution) -> None:
    execution.shipment("S2_Other")
    execution.merge("A_Unit")
    group = execution.group()
    execution.units[0]["shipment"] = "S2_Other"
    execution.write_dag()
    execution.review(group, code=3)


def test_estimate_minutes_does_not_change_the_digest(execution: Execution) -> None:
    execution.merge("A_Unit")
    group = execution.group()
    execution.units[0]["estimate_minutes"] = 99
    execution.write_dag()
    execution.review(group)


def fail_review(execution: Execution, name: str) -> str:
    group = execution.group(name)
    evidence = execution.evidence(group, verdict="FAIL")
    result = cast(
        Object,
        execution.run("review-result", "--group", str(group["id"]), "--evidence", evidence, code=1),
    )
    return str(result["error"])


class TestRepairBudget:
    def test_failed_review_reports_repairs_left(self, execution: Execution) -> None:
        unit = execution.merge("A_Unit")
        assert "repairs left: A_Unit=2" in fail_review(execution, "first")
        execution.repair(unit)
        assert "repairs left: A_Unit=1" in fail_review(execution, "second")
        execution.repair(unit)
        assert "repairs left: A_Unit=0" in fail_review(execution, "third")

    def test_third_repair_needs_user_approval(self, execution: Execution) -> None:
        unit = execution.merge("A_Unit")
        for name in ("first", "second"):
            fail_review(execution, name)
            execution.repair(unit)
        fail_review(execution, "third")
        refused = cast(Object, execution.repair(unit, code=1))
        assert "out-of-plan gate" in str(refused["error"])
        records = cast(dict[str, Object], execution.state()["merges"])
        assert len(cast(list[str], records["A_Unit"]["review_attempts"])) == 3

        approved = cast(Object, execution.repair(unit, approved=True))
        assert approved["approved_repairs"] == 1
        assert len(cast(list[str], approved["review_attempts"])) == 4


class TestSizeControl:
    def size_alerts(self, execution: Execution, unit: str) -> list[str]:
        records = cast(dict[str, Object], execution.state()["merges"])
        return cast(list[str], records[unit]["size_alerts"])

    def test_small_unit_needs_no_size_review(self, execution: Execution) -> None:
        execution.merge("A_Unit", lines=300)
        assert self.size_alerts(execution, "A_Unit") == []
        execution.review(execution.group())

    def test_large_new_file_needs_size_review_to_pass(self, execution: Execution) -> None:
        execution.merge("A_Unit", lines=350)
        assert self.size_alerts(execution, "A_Unit") == [
            "src/A_Unit/value.txt grew from 0 to 350 lines"
        ]
        group = execution.group()
        assert group["size_alerts"] == {"A_Unit": self.size_alerts(execution, "A_Unit")}
        execution.review(group, code=4)
        assert ready_ids(execution) == []
        execution.review(group, size_reviewed=True)

    def test_unit_over_line_budget_is_flagged(self, execution: Execution) -> None:
        unit = execution.merge("A_Unit", lines=250)
        fail_review(execution, "failed")
        execution.repair(unit, lines=200)
        alerts = self.size_alerts(execution, "A_Unit")
        assert "unit changed 450 lines (limit 400)" in alerts

    def test_repair_doubling_the_unit_is_flagged(self, execution: Execution) -> None:
        unit = execution.merge("A_Unit", lines=100)
        fail_review(execution, "failed")
        execution.repair(unit, lines=90)
        assert self.size_alerts(execution, "A_Unit") == []
        fail_review(execution, "again")
        execution.repair(unit, lines=150)
        assert self.size_alerts(execution, "A_Unit") == [
            "repairs grew the unit from 100 to 250 changed lines"
        ]

    def test_growth_of_existing_file_is_measured_from_unit_base(self, execution: Execution) -> None:
        execution.merge("A_Unit", "src/shared.txt", lines=200)
        execution.review(execution.group("first"))
        execution.merge("B_Unit", "src/shared.txt", lines=390)
        assert self.size_alerts(execution, "B_Unit") == []
        execution.merge("C_Unit", "src/shared.txt", lines=900)
        assert self.size_alerts(execution, "C_Unit")[0] == (
            "src/shared.txt grew from 390 to 900 lines"
        )
