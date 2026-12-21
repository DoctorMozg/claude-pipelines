import hashlib
import importlib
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
            "branch": "main",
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

    def run(self, *args: str | Path, code: int = 0, elapsed: int = 0) -> Json:
        command = [str(SCRIPT)]
        if elapsed:
            command = [
                "-c",
                "import sys, time; sys.path.insert(0, sys.argv.pop(1)); "
                "import execution, execution_jobs; "
                "now = time.time() + int(sys.argv.pop(1)); execution_jobs.time = lambda: now; "
                "raise SystemExit(execution.main())",
                str(SCRIPT.parent),
                str(elapsed),
            ]
        result = subprocess.run(
            [
                sys.executable,
                *command,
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
            data["roles"] = ["code"]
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


def ready_ids(execution: Execution, retry_unit: str | None = None) -> list[str]:
    options = ("--retry-unit", retry_unit) if retry_unit is not None else ()
    return [str(item["id"]) for item in cast(list[Object], execution.run("ready", *options))]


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
        assert record["outcome"] == "failed"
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
        assert unavailable["outcome"] == "invalid_evidence"
        assert "roles or per-unit coverage" in str(unavailable["failure"])

        execution.review(group)

        record = self.recorded(execution, group)
        assert record["status"] == "passed"
        assert record["outcome"] == "passed"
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
    prior = cast(dict[str, Object], execution.state()["groups"])[str(failed["id"])]
    assert prior["outcome"] == "superseded"
    assert prior["previous_outcome"] == "failed"
    assert repaired["repair_scope"] == {
        "repair_base": base,
        "repair_paths": ["src/A_Unit/fix.txt"],
        "paths": ["src/A_Unit/fix.txt", "src/A_Unit/value.txt"],
        "intervening_merges": affected,
    }
    execution.review(repaired, code=3, repair_scope={"paths": ["elsewhere.py"]})
    assert ready_ids(execution) == []
    execution.review(repaired, roles=["code"])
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


DEFERRED: Object = {"deferred": [{"key": "src/A_Unit/value.txt:nul-in-path", "reason": "rare"}]}


class TestUserDeferral:
    def defer(self, execution: Execution, group: Object, request: Object, code: int = 0) -> Json:
        path = execution.request(f"{group['id']}-deferred", request)
        return execution.run(
            "review-defer", "--group", str(group["id"]), "--deferred", path, code=code
        )

    def failed_group(self, execution: Execution) -> Object:
        execution.merge("A_Unit")
        execution.unit("B_Unit", "A_Unit")
        group = execution.group()
        execution.review(group, code=1, verdict="FAIL")
        return group

    def test_deferral_passes_the_failed_group_and_releases_dependents(
        self, execution: Execution
    ) -> None:
        group = self.failed_group(execution)

        self.defer(execution, group, DEFERRED)

        record = cast(dict[str, Object], execution.state()["groups"])[str(group["id"])]
        evidence = cast(Object, record["evidence"])
        assert record["status"] == "passed"
        assert evidence["deferred_by"] == "user"
        assert evidence["deferred"] == DEFERRED["deferred"]
        assert ready_ids(execution) == ["B_Unit"]
        merges = cast(dict[str, Object], execution.state()["merges"])
        assert merges["A_Unit"]["review_group"] == group["id"]
        assert len(cast(list[str], merges["A_Unit"]["review_attempts"])) == 1

    @pytest.mark.parametrize(
        "request_body",
        [
            {},
            {"deferred": []},
            {"deferred": [{"key": "x"}]},
            {"deferred": [{"key": " ", "reason": "r"}]},
        ],
    )
    def test_deferral_needs_named_findings_with_reasons(
        self, execution: Execution, request_body: Object
    ) -> None:
        group = self.failed_group(execution)
        self.defer(execution, group, request_body, code=2)
        assert ready_ids(execution) == []

    def test_unavailable_review_cannot_be_deferred(self, execution: Execution) -> None:
        execution.merge("A_Unit")
        group = execution.group()
        execution.review(group, code=4, roles=["code"])
        self.defer(execution, group, DEFERRED, code=3)

    def test_passed_group_cannot_be_deferred(self, execution: Execution) -> None:
        execution.merge("A_Unit")
        group = execution.group()
        execution.review(group)
        self.defer(execution, group, DEFERRED, code=3)

    def test_repaired_unit_cannot_be_deferred_on_its_old_review(self, execution: Execution) -> None:
        unit = execution.merge("A_Unit")
        group = execution.group()
        execution.review(group, code=1, verdict="FAIL")
        execution.repair(unit)
        self.defer(execution, group, DEFERRED, code=3)

    def test_regrouped_unit_cannot_be_deferred_on_its_old_review(
        self, execution: Execution
    ) -> None:
        group = self.failed_group(execution)
        execution.group("regrouped")
        self.defer(execution, group, DEFERRED, code=3)


class TestRepairReviewRoles:
    def repaired_group(self, execution: Execution) -> Object:
        unit = execution.merge("A_Unit")
        execution.unit("B_Unit", "A_Unit")
        execution.review(execution.group("failed"), code=1, verdict="FAIL")
        execution.repair(unit)
        return execution.group("repaired")

    def test_repair_without_interface_change_needs_only_code_review(
        self, execution: Execution
    ) -> None:
        group = self.repaired_group(execution)
        execution.review(group, roles=["code"], design_skipped="repair changed no interface")
        assert ready_ids(execution) == ["B_Unit"]

    def test_repair_default_roles_are_code_only(self, execution: Execution) -> None:
        group = self.repaired_group(execution)
        execution.review(group, roles=["code"])
        assert ready_ids(execution) == ["B_Unit"]

    def test_repair_refuses_design_role_without_a_change_reason(self, execution: Execution) -> None:
        group = self.repaired_group(execution)
        execution.review(group, code=4, roles=["code", "design"])
        assert ready_ids(execution) == []

    def test_repair_with_interface_change_requires_design_and_reason(
        self, execution: Execution
    ) -> None:
        group = self.repaired_group(execution)
        execution.review(group, code=4, roles=["code"], interface_changed=True)
        execution.review(
            group, code=4, roles=["code"], design_changed=True, design_reason="two\nlines"
        )
        execution.review(
            group, roles=["code", "design"], interface_changed=True, design_reason="new arg"
        )
        assert ready_ids(execution) == ["B_Unit"]

    def test_repair_evidence_without_repair_scope_takes_the_groups(
        self, execution: Execution
    ) -> None:
        group = self.repaired_group(execution)
        path = execution.evidence(group, roles=["code"])
        data = json.loads(path.read_text())
        del data["repair_scope"]
        path.write_text(json.dumps(data))
        execution.run("review-result", "--group", str(group["id"]), "--evidence", path)
        assert ready_ids(execution) == ["B_Unit"]

    def test_repair_review_refuses_paths_beyond_the_repair(self, execution: Execution) -> None:
        group = self.repaired_group(execution)
        out = cast(
            Object,
            execution.review(
                group,
                code=4,
                roles=["code"],
                reviewed_paths=["src/A_Unit/fix.txt", "src/B_Unit/other.py"],
            ),
        )
        assert "src/B_Unit/other.py" in str(out["error"])
        execution.review(
            group,
            roles=["code"],
            reviewed_paths=["src/A_Unit/fix.txt", "src/B_Unit/other.py"],
            affected_callers=["src/B_Unit/other.py"],
        )
        assert ready_ids(execution) == ["B_Unit"]

    def test_first_review_cannot_skip_design(self, execution: Execution) -> None:
        execution.merge("A_Unit")
        execution.unit("B_Unit", "A_Unit")
        group = execution.group()
        execution.review(group, code=4, roles=["code"], design_skipped="no interface")
        assert ready_ids(execution) == []


@dataclass
class ProtectedRetry:
    execution: Execution
    unit: Unit
    group: Object
    candidate: Path
    candidate_sha256: str

    def ready(self) -> list[str]:
        return ready_ids(self.execution, self.unit["id"])

    def preview(self, *, code: int = 0) -> Object:
        baseline = self.execution.root / f"{self.unit['id']}-retry-baseline.json"
        return cast(
            Object,
            self.execution.run(
                "retry-preview",
                "--unit",
                self.unit["id"],
                "--group",
                str(self.group["id"]),
                "--candidate",
                self.candidate,
                "--sha256",
                self.candidate_sha256,
                "--baseline",
                baseline,
                "--baseline-sha256",
                hashlib.sha256(baseline.read_bytes()).hexdigest(),
                code=code,
            ),
        )

    def authorize(
        self,
        *,
        code: int = 0,
        host_fields: Object | None = None,
        message: str = "owner-message-195",
        **overrides: Json,
    ) -> Object:
        guidance = "Address the regression with the revised contract."
        thread = self.execution.env["T3CODE_THREAD_ID"]
        decision = f"t3:{thread}:{message}"
        request = self.preview() | {"decision_ref": decision, "guidance": guidance}
        owner_file = self.execution.sidecar.with_name("retry-owner-decisions.json")
        decisions = json.loads(owner_file.read_text()) if owner_file.exists() else {}
        decisions[decision] = {
            "itemId": "owner-item-195",
            "messageId": message,
            "sourceThreadId": thread,
            "type": "user_message",
            "createdBy": "user",
            "creationSource": "web",
            "visibility": "local",
            "status": "completed",
            "textTruncated": False,
            "text": f"Retry {request['binding_digest']}\n\n{guidance}",
        } | (host_fields or {})
        owner_file.write_text(json.dumps(decisions))
        owner_file.chmod(0o600)
        return cast(
            Object,
            self.execution.run(
                "retry-authorize",
                "--request",
                self.execution.request("owner-retry", request | overrides),
                code=code,
            ),
        )

    def dag_command(self, *args: str) -> str:
        return subprocess.check_output(
            ["bash", str(SCRIPT.with_name("dag.sh")), str(self.execution.dag), *args],
            text=True,
            env=self.execution.env,
            timeout=30,
        ).strip()

    def claim(self, *, code: int = 0, deadline: str = "2100-01-01T00:00:00Z") -> Object:
        return cast(
            Object,
            self.execution.run(
                "retry-claim",
                "--run-task",
                "orchestrate_example",
                "--unit",
                self.unit["id"],
                "--branch",
                "retry-worker",
                "--deadline",
                deadline,
                code=code,
            ),
        )

    def integrate(self, *args: str) -> str:
        return subprocess.check_output(
            [
                "bash",
                str(SCRIPT.with_name("integrate.sh")),
                args[0],
                str(self.execution.repo),
                *args[1:],
            ],
            text=True,
            env=self.execution.env,
            timeout=30,
        ).strip()

    def check_request(self, launch: str, stage: str, command: str | None = None) -> Path:
        run = self.execution
        if command is None:
            command = OSV_COMMAND if stage == "osv" else self.unit["verify"]
        return run.request(
            f"{stage}-check",
            {
                "id": f"{stage}-check",
                "worktree": str(run.repo),
                "command": command,
                "cache_context": None,
                "retry_unit": self.unit["id"],
                "retry_launch": launch,
                "retry_stage": stage,
            },
        )

    def check(self, launch: str, stage: str, *, command: str | None = None, code: int = 0) -> None:
        self.execution.run(
            "check", "--request", self.check_request(launch, stage, command), code=code
        )

    def candidate_command(self, launch: str, backend: str) -> list[str]:
        run = self.execution
        wrapper = str(SCRIPT.with_name("codex.sh"))
        route = run.root / "worker"
        base = run.git("rev-parse", "main")
        if backend == "finish-retry":
            run.run(
                "retry-worker",
                "--unit",
                self.unit["id"],
                "--launch",
                launch,
                "--worktree",
                route,
                "--start",
            )
            run.git("worktree", "add", "-q", "-b", "retry-worker", str(route), base)
            path = route / "src/Fix_Unit/fix.txt"
            path.write_text("verified repair\n")
        profile = ""
        if self.unit["skill"] != "direct":
            launch_dag = run.root / "worker-dag.json"
            launch_dag.write_bytes(run.dag.read_bytes())
            selected = next(
                item
                for item in json.loads(launch_dag.read_text())["units"]
                if item["id"] == "Fix_Unit"
            )
            tooling = run.root / "tooling.md"
            tooling.write_text("Test tooling.\n")
            contract = run.request(
                "worker-contract",
                {
                    "schema_version": 1,
                    "procedure_version": "v1",
                    "approved": True,
                    "task": "orchestrate_example",
                    "unit_id": "Fix_Unit",
                    "units": [selected],
                    "tooling": str(tooling),
                    "source_plan": str(tooling),
                    "reading_list": [],
                    "test_strategy": "Check the scoped repair.",
                    "helper_path": str(SCRIPT),
                    "dag_path": str(launch_dag),
                },
            )
            profile = f"execution-profile: approved-unit-v1\nexecution-contract: {contract}\n"
            receipts = run.root / "mock-worker-phases.py"
            receipts.write_text(
                "import sys\n"
                "from pathlib import Path\n"
                "worktree, dag, scripts = map(Path, sys.argv[1:])\n"
                "sys.path.insert(0, str(scripts))\n"
                "from execution_state import Store, dependency_identity, phase_save\n"
                "local = worktree / '.mz/orchestrate'\n"
                "store = Store(dag, local / 'execution.json')\n"
                "unit = store.unit('Fix_Unit')\n"
                "proof = local / 'local-checks.md'\n"
                "proof.write_text('Fixture local checks passed.')\n"
                "phases = ('test_author', 'test_review', 'red', "
                "'implementation', 'local_verification')\n"
                "for phase in phases:\n"
                "    phase_save(store, {'unit': 'Fix_Unit', 'phase': phase,\n"
                "        'worktree': str(worktree),\n"
                "        'status': 'complete', 'procedure_version': 'v1',\n"
                "        'dependency_identity': dependency_identity(store, unit),\n"
                "        'inputs': [str(local / 'unit.md')], 'artifacts': [str(proof)]})\n"
            )
            run.env.update(
                TEST_WORKER_RECEIPTS=str(receipts),
                TEST_WORKER_DAG=str(launch_dag),
                TEST_SCRIPT_DIR=str(SCRIPT.parent),
            )
        message = run.root / "retry.envelope"
        message.write_text(
            "ORCH-UNIT v1\n"
            "task: orchestrate_example\nunit: Fix_Unit\ntitle: Fix_Unit\n"
            f"kind: change\nskill: {self.unit['skill']}\n"
            f"repo: {run.repo}\nbase-commit: {base}\nbranch: retry-worker\n"
            f"owns: {', '.join(self.unit['owns'])}\n"
            f"verify-json: {json.dumps(self.unit['verify'])}\n"
            f"retry-launch: {launch}\n{profile}--- spec ---\n{self.unit['spec']}\nEND ORCH-UNIT\n"
        )
        if backend == "finish-retry":
            last = run.root / "last-message.txt"
            last.write_text("STATUS: DONE\n")
            args = [str(route), str(message), str(run.root / "wrapper-output"), str(last)]
        else:
            args = [str(run.repo), "protected", str(message), str(run.root / "wrapper-output")]
            fake = run.root / "bin" / "codex"
            fake.write_text(
                "#!/bin/bash\nset -e\n"
                'if [[ $1 == plugin ]]; then echo "mz-dev-pipe@test installed, enabled"; exit; fi\n'
                "if [[ $1 == exec && $2 == -C ]]; then\n"
                '  test ! -e "$RETRY_PRIVATE_DAG" || exit 52\n'
                "  if [[ -n ${TEST_WORKER_RELEASE:-} ]]; then\n"
                '    touch "$TEST_WORKER_STARTED"\n'
                '    while [[ ! -e "$TEST_WORKER_RELEASE" ]]; do sleep 0.02; done\n'
                "  fi\n"
                '  printf "verified repair\\n" > "$3/src/Fix_Unit/fix.txt"\n'
                "  if [[ -n ${TEST_WORKER_RECEIPTS:-} ]]; then\n"
                '    python3 "$TEST_WORKER_RECEIPTS" "$3" "$TEST_WORKER_DAG" "$TEST_SCRIPT_DIR"\n'
                "  fi\n"
                '  printf "STATUS: DONE\\n" > "$8"\n'
                "fi\n"
            )
            fake.chmod(0o755)
        return ["bash", wrapper, backend, *args, str(run.dag), str(run.sidecar)]

    def run_candidate(self, launch: str, *, backend: str = "finish-retry") -> dict[str, str]:
        out = subprocess.run(
            self.candidate_command(launch, backend),
            env=self.execution.env,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        lines = out.stdout.split("\n--- notes ---\n", 1)[0].splitlines()[1:]
        return dict(line.split(": ", 1) for line in lines)

    def record_candidate(self, launch: str, backend: str) -> None:
        result = self.run_candidate(launch, backend=backend)
        assert (result["status"], result["verify"]) == ("DONE", "pass"), result
        self.dag_command(
            "mark",
            self.unit["id"],
            "done",
            f"head_commit={result['head-commit']}",
            f"worktree={result['worktree']}",
            "result=verified",
        )

    def stage(self, launch: str, *, backend: str = "finish-retry", checks: bool = True) -> None:
        self.record_candidate(launch, backend)
        assert self.integrate("merge", "retry-worker", "protected repair") == "state=staged"
        if checks:
            self.check(launch, "staged")
            self.check(launch, "osv")

    def seal(self, launch: str, *, code: int = 0) -> None:
        self.execution.run(
            "retry-seal",
            "--unit",
            self.unit["id"],
            "--launch",
            launch,
            "--candidate-check",
            f"retry-{launch}-candidate",
            "--check",
            "staged-check",
            "--osv-check",
            "osv-check",
            code=code,
        )

    def receipt_args(self, launch: str, commit: str, *, approved: bool = True) -> tuple[str, ...]:
        return (
            "record-merge",
            "--unit",
            self.unit["id"],
            "--worktree",
            str(self.execution.repo),
            "--commit",
            commit,
            "--retry-launch",
            launch,
            *(("--approved-repair",) if approved else ()),
        )


OSV_COMMAND = (
    'test -z "${SKIP:-}" && uv run --locked pre-commit run osv-scanner'
    " --hook-stage pre-push --all-files"
)
PROTECTED_VERIFY = (
    "set -e\n"
    'test ! -e "$RETRY_PRIVATE_DAG"\n'
    'test -z "$(git diff --name-only)"\n'
    'test -z "$(git ls-files --others --exclude-standard)"\n'
    'test "$(cat src/Fix_Unit/fix.txt)" = "verified repair"\n'
    "if git rev-parse --verify -q MERGE_HEAD >/dev/null; then mode=staged; "
    'else test "$(git show HEAD:src/Fix_Unit/fix.txt)" = "verified repair"; mode=candidate; fi\n'
    'printf "%s later line\\n" "$mode"\n'
    'if [ "$mode" = "${TEST_HOLD_STAGE:-}" ]; then\n'
    '  printf "%s\\n" "$mode" >> "$TEST_CHECK_STARTED"\n'
    '  while [ ! -e "$TEST_CHECK_RELEASE" ]; do sleep 0.02; done\n'
    "fi\n"
    'test -z "${TEST_VERIFY_FAILURE:-}"\n\n'
)


@pytest.fixture
def protected_retry(execution: Execution, request: pytest.FixtureRequest) -> ProtectedRetry:
    private = execution.root / "coordinator"
    private.mkdir(mode=0o700)
    execution.dag = private / "dag.json"
    execution.dag.touch(mode=0o600)
    (private / "state.md").touch(mode=0o600)
    execution.sidecar = private / "execution.json"
    execution.env.update(
        T3CODE_THREAD_ID="coordinator-thread",
        RETRY_PRIVATE_DAG=str(execution.dag),
        GIT_OPTIONAL_LOCKS="0",
    )
    bin_dir = execution.root / "bin"
    bin_dir.mkdir()
    execution.env["PATH"] = f"{bin_dir}{os.pathsep}{execution.env['PATH']}"
    uv = bin_dir / "uv"
    uv.write_text(
        "#!/bin/bash\nset -e\n"
        'test ! -e "$RETRY_PRIVATE_DAG" || exit 52\n'
        'test "$*" = "run --locked pre-commit run osv-scanner '
        '--hook-stage pre-push --all-files" || exit 31\n'
        "if [[ -n ${TEST_OSV_TREE:-} ]]; then\n"
        '  test "$(git write-tree)" = "$TEST_OSV_TREE"\n'
        '  test "$PWD" != "$TEST_OSV_ORIGINAL"\n'
        "  test -d .git\n"
        '  test -z "$(git ls-files --others)"\n'
        '  test "$(cat src/Fix_Unit/fix.txt)" = "verified repair"\n'
        '  mkdir -p "$UV_PROJECT_ENVIRONMENT"\n'
        '  printf "%s\\n" "$PWD" > "$TEST_OSV_TRACE"\n'
        "fi\n"
        'case "${TEST_OSV_MODE:-}" in\n'
        '  no-sources) echo "No package sources found"; exit 128 ;;\n'
        '  wrong-hook) echo "Some Other Hook........................Passed"; exit 0 ;;\n'
        '  lockfile) echo "untracked" > package-lock.json ;;\n'
        "  ignored) mkdir -p .git/info; echo package-lock.json >> .git/info/exclude; "
        'echo "ignored" > package-lock.json ;;\n'
        '  changed) echo "changed" > src/Fix_Unit/fix.txt ;;\n'
        "  changed-index) git update-index --force-remove src/Fix_Unit/fix.txt ;;\n"
        "esac\n"
        'printf "osv-scanner........................%s\\n" "${TEST_OSV_RESULT:-Passed}"\n'
    )
    uv.chmod(0o755)
    common = Path(execution.git("rev-parse", "--path-format=absolute", "--git-common-dir"))
    (common / "info/exclude").write_text(".mz/\n.claude/worktrees/\n")
    execution.write_dag()
    execution.run("init")
    path = "src/Fix_Unit/value.txt"
    execution.merge("Prereq_Unit", path)
    execution.review(execution.group("prereq-review"))
    overlap = getattr(request, "param", None)
    if isinstance(overlap, bool):
        execution.merge("Other_Unit", path if overlap else "unrelated.txt", lines=3)
        execution.group("unpassed-other-review")
    unit = execution.unit("Fix_Unit", "Prereq_Unit")
    execution.merge("Fix_Unit", path, lines=2)
    for snapshot in ("repair-1-review", "repair-2-review"):
        fail_review(execution, snapshot)
        execution.repair(unit)
    failed = execution.group("retained-review")
    execution.review(failed, code=1, verdict="FAIL")
    execution.unit("After_Unit", "Fix_Unit")
    unit["status"] = "blocked"
    unit["exclusive"] = True
    unit["estimate_minutes"] = 330
    cast(Object, unit).update(attempts=3, note="Historical blocker", task_id="old-host-task")
    execution.write_dag()
    (execution.root / "Fix_Unit-retry-baseline.json").write_bytes(execution.dag.read_bytes())
    unit["spec"] = "Repair under the revised contract\n"
    unit["skill"] = "mz-dev-pipe:debug" if overlap == "approved" else "direct"
    unit["verify"] = PROTECTED_VERIFY
    retained = cast(dict[str, Object], execution.state()["merges"])["Fix_Unit"]
    cast(Object, unit)["backend"] = "codex"
    cast(Object, unit)["protected_retry"] = hashlib.sha256(
        json.dumps(retained, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    execution.write_dag()
    candidate = execution.root / "reviewed-dag.json"
    candidate.write_bytes(execution.dag.read_bytes())
    retry = ProtectedRetry(
        execution, unit, failed, candidate, hashlib.sha256(candidate.read_bytes()).hexdigest()
    )
    baseline = execution.root / "Fix_Unit-retry-baseline.json"
    execution.dag.write_bytes(baseline.read_bytes())
    editable = execution.root / "editable.json"
    editable.write_text(json.dumps([unit["id"]]))
    retry.dag_command(
        "apply-replan", str(candidate), retry.candidate_sha256, str(baseline), str(editable)
    )
    return retry


def test_protected_retry_real_owner_handoff_is_read_only_at_ready(
    protected_retry: ProtectedRetry,
) -> None:
    retry = protected_retry
    run = retry.execution
    assert ready_ids(run) == []
    retry.authorize()
    assert retry.dag_command("ready") == "Fix_Unit"
    live = json.loads(run.dag.read_text())
    assert live["units"][1]["note"] == "Address the regression with the revised contract."
    before = run.dag.read_bytes(), run.sidecar.read_bytes()
    assert ready_ids(run) == []
    assert retry.ready() == ["Fix_Unit"]
    assert before == (run.dag.read_bytes(), run.sidecar.read_bytes())


@pytest.mark.parametrize("protected_retry", ["approved"], indirect=True)
def test_protected_retry_concludes_once_and_requires_a_fresh_review(
    protected_retry: ProtectedRetry,
) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    launch = str(retry.claim()["launch"])
    retry.claim(code=3)
    assert ready_ids(run) == []
    retry.stage(launch, backend="run-retry")
    run.run(
        "retry-worker",
        "--unit",
        "Fix_Unit",
        "--launch",
        launch,
        "--worktree",
        run.root / "another-worker",
        "--start",
        code=3,
    )
    receipts = cast(dict[str, Object], run.state()["checks"])
    for mode, check_id in [("candidate", f"retry-{launch}-candidate"), ("staged", "staged-check")]:
        checked = receipts[check_id]
        assert checked["command"] == PROTECTED_VERIFY
        assert f"{mode} later line" in Path(str(checked["log"])).read_text()
    assert (
        receipts[f"retry-{launch}-candidate"]["retry_identity"]
        == receipts["osv-check"]["retry_identity"]
    )
    retry.seal("different-launch", code=3)
    retry.seal(launch)
    retained = cast(dict[str, Object], run.state()["merges"])["Fix_Unit"]
    failed = cast(dict[str, Object], run.state()["groups"])[str(retry.group["id"])]
    commit = retry.integrate("conclude").removeprefix("tip=")
    run.run(*retry.receipt_args(launch, commit, approved=False), code=3)
    run.run(*retry.receipt_args("different-launch", commit), code=3)
    receipt = cast(Object, run.run(*retry.receipt_args(launch, commit)))
    assert receipt["parent_commit"] == retained["parent_commit"]
    assert receipt["review_attempts"] == [*cast(list[str], retained["review_attempts"]), commit]
    assert receipt["approved_repairs"] == 1
    assert cast(dict[str, Object], run.state()["groups"])[str(retry.group["id"])] == failed
    assert ready_ids(run) == []
    before = run.dag.read_bytes(), run.sidecar.read_bytes()
    assert run.run(*retry.receipt_args(launch, commit)) == receipt
    assert before == (run.dag.read_bytes(), run.sidecar.read_bytes())
    assert run.run(*retry.receipt_args(launch, commit)[:-3]) == receipt
    current = run.group("verified-descendant-review")
    assert current["id"] != failed["id"]
    run.review(current)
    assert ready_ids(run) == ["After_Unit"]
    assert (
        cast(Object, run.run(*retry.receipt_args(launch, commit)[:-3]))["review_group"]
        == current["id"]
    )
    assert (
        cast(Object, run.run(*retry.receipt_args(launch, commit)))["review_group"] == current["id"]
    )


@pytest.mark.parametrize(
    "protected_retry", [True, False], indirect=True, ids=["overlap", "disjoint"]
)
def test_protected_retry_preserves_other_later_merge_gates(protected_retry: ProtectedRetry) -> None:
    retry = protected_retry
    retry.authorize()
    overlaps = (retry.execution.repo / "unrelated.txt").exists() is False
    assert retry.ready() == ([] if overlaps else ["Fix_Unit"])


@pytest.mark.parametrize(
    "drift",
    [
        "note",
        "attempts",
        "contract",
        "candidate",
        "historical",
        "artifact",
        "decision-mode",
        "run-state-mode",
        "missing-hash",
        "receipt",
        "reflog-tip",
        "prereq",
        "frozen-tree",
        "foreign-unit",
        "repo",
        "shipment",
    ],
)
def test_protected_retry_refuses_drift(protected_retry: ProtectedRetry, drift: str) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    state = run.state()
    groups = cast(dict[str, Object], state["groups"])
    failed = groups[str(retry.group["id"])]
    artifact = cast(list[Object], cast(Object, failed["failed_evidence"])["artifacts"])[0]
    dag = cast(Object, json.loads(run.dag.read_text()))
    unit = cast(list[Object], dag["units"])[1]
    if drift in {"note", "attempts"}:
        unit[drift] = "changed guidance" if drift == "note" else 4
    elif drift == "contract":
        unit["verify"] = "false"
    elif drift == "candidate":
        retry.candidate.write_text(retry.candidate.read_text() + "\n")
    elif drift == "historical":
        (run.root / "Fix_Unit-retry-baseline.json").write_text("{}")
    elif drift == "artifact":
        Path(str(artifact["path"])).write_text("different review")
    elif drift == "decision-mode":
        run.sidecar.with_name("retry-owner-decisions.json").chmod(0o660)
    elif drift == "run-state-mode":
        run.sidecar.with_name("state.md").chmod(0o660)
    elif drift == "missing-hash":
        artifact.pop("sha256")
    elif drift == "receipt":
        cast(dict[str, Object], state["merges"])["Fix_Unit"]["unit"] = "Other_Unit"
    elif drift == "reflog-tip":
        run.git("reset", "--hard", str(failed["base"]))
    elif drift == "prereq":
        groups["review-0001"]["status"] = "failed"
    elif drift == "frozen-tree":
        failed["snapshot_tree"] = run.git("rev-parse", f"{failed['base']}^{{tree}}")
    elif drift == "foreign-unit":
        unit["status"] = "blocked"
        cast(list[Object], dag["units"])[2]["depends_on"] = ["Prereq_Unit"]
    else:
        unit[drift] = str(run.root / "another-repo") if drift == "repo" else "S2_Other"
    run.dag.write_text(json.dumps(dag))
    run.sidecar.write_text(json.dumps(state))
    before = run.dag.read_bytes(), run.sidecar.read_bytes()
    retry.claim(code=3)
    assert retry.ready() == []
    assert before == (run.dag.read_bytes(), run.sidecar.read_bytes())


def test_protected_retry_requires_the_pending_owner_decision(
    protected_retry: ProtectedRetry,
) -> None:
    retry = protected_retry
    run = retry.execution
    retry.preview()
    retry.dag_command("mark", "Fix_Unit", "pending", "note=ordinary pending")
    assert retry.dag_command("ready") == "Fix_Unit"
    assert retry.ready() == []
    retry.claim(code=3)
    retry.dag_command("mark", "Fix_Unit", "blocked", "note=Historical blocker")
    recorded = retry.preview() | {"decision_ref": "claimed-owner-reply", "guidance": ""}
    run.run("retry-authorize", "--request", run.request("caller-grant", recorded), code=3)
    retry.authorize(code=2, decision_ref="")
    retry.authorize(code=3, decision_ref="invented-reference")
    retry.authorize(code=3, guidance="guidance from a different reply")
    retry.authorize()
    run.run(
        "retry-revoke",
        "--unit",
        "Fix_Unit",
        "--decision-ref",
        "t3:coordinator-thread:owner-message-195",
    )
    assert retry.ready() == []
    retry.claim(code=3)


def test_protected_retry_rejects_a_replacement_descendant_with_the_same_tree(
    protected_retry: ProtectedRetry,
) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    launch = str(retry.claim()["launch"])
    retry.stage(launch)
    retry.seal(launch)
    original = retry.integrate("conclude").removeprefix("tip=")
    run.git("commit", "--amend", "-q", "-m", "replacement commit")
    replacement = run.git("rev-parse", "HEAD")
    assert replacement != original
    assert run.git("rev-parse", "HEAD^{tree}") == run.git("rev-parse", f"{original}^{{tree}}")
    before = run.dag.read_bytes(), run.sidecar.read_bytes()
    run.run(*retry.receipt_args(launch, replacement), code=3)
    assert before == (run.dag.read_bytes(), run.sidecar.read_bytes())


class TestInterruptedProtectedRetry:
    def interrupt_sidecar_write(
        self, retry: ProtectedRetry, args: tuple[str, ...], status: str
    ) -> None:
        controller = """
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv.pop(1)).parent))
from execution import main
import execution_state

replace = execution_state.os.replace
status = sys.argv.pop(1)
sidecar = Path(sys.argv[sys.argv.index("--state") + 1])

def interrupt(temporary, destination):
    if Path(destination) == sidecar:
        state = json.loads(Path(temporary).read_text())
        if state["retry_grants"]["Fix_Unit"][-1]["status"] == status:
            raise OSError("injected sidecar write failure")
    replace(temporary, destination)

execution_state.os.replace = interrupt
sys.exit(main())
"""
        run = retry.execution
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                controller,
                str(SCRIPT),
                status,
                "--dag",
                str(run.dag),
                "--state",
                str(run.sidecar),
                *args,
            ],
            env=run.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 2
        assert "injected sidecar write failure" in result.stderr

    def test_partial_claim_cannot_start_a_second_launch(
        self, protected_retry: ProtectedRetry
    ) -> None:
        retry = protected_retry
        run = retry.execution
        retry.authorize()
        self.interrupt_sidecar_write(
            retry,
            (
                "retry-claim",
                "--run-task",
                "orchestrate_example",
                "--unit",
                "Fix_Unit",
                "--branch",
                "retry-worker",
                "--deadline",
                "2100-01-01T00:00:00Z",
            ),
            "claimed",
        )
        dag = cast(Object, json.loads(run.dag.read_text()))
        unit = cast(list[Object], dag["units"])[1]
        assert (unit["status"], unit["attempts"]) == ("running", 4)
        grant = cast(dict[str, list[Object]], run.state()["retry_grants"])["Fix_Unit"][-1]
        assert grant["status"] == "claiming"
        assert grant["launch"] == unit["launch_id"]
        retry.claim(code=3)
        retry.dag_command("mark", "Fix_Unit", "pending")
        assert ready_ids(run) == []
        retry.claim(code=3)

    def test_concluded_merge_recovers_after_sidecar_write_fails(
        self,
        protected_retry: ProtectedRetry,
    ) -> None:
        retry = protected_retry
        run = retry.execution
        retry.authorize()
        launch = str(retry.claim()["launch"])
        retry.stage(launch)
        retry.seal(launch)
        commit = retry.integrate("conclude").removeprefix("tip=")
        before = run.sidecar.read_bytes()
        args = retry.receipt_args(launch, commit)
        self.interrupt_sidecar_write(retry, args, "complete")
        assert retry.dag_command("list", "merged").splitlines() == ["Prereq_Unit", "Fix_Unit"]
        assert run.sidecar.read_bytes() == before
        assert ready_ids(run) == []
        receipt = cast(Object, run.run(*args))
        assert receipt["approved_repairs"] == 1
        assert run.run(*args) == receipt


def test_bare_approval_flag_cannot_write_a_protected_retry_receipt(
    protected_retry: ProtectedRetry,
) -> None:
    run = protected_retry.execution
    protected_retry.unit["status"] = "merged"
    before = run.sidecar.read_bytes()
    refused = cast(Object, run.repair(protected_retry.unit, approved=True, code=3))
    assert "consumed retry grant" in str(refused["error"])
    assert run.sidecar.read_bytes() == before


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


def test_retained_review_replay_does_not_invalidate_retry(protected_retry: ProtectedRetry) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    before = run.sidecar.read_bytes()
    run.review(retry.group, code=3, verdict="FAIL")
    assert run.sidecar.read_bytes() == before
    assert retry.ready() == ["Fix_Unit"]


@pytest.mark.parametrize("cohort", [False, True])
def test_ordinary_spent_budget_replan_remains_ready(execution: Execution, cohort: bool) -> None:
    unit = execution.merge("Ordinary_Unit")
    for name in ("ordinary-first", "ordinary-second"):
        fail_review(execution, name)
        execution.repair(unit)
    if cohort:
        execution.merge("Other_Unit")
        unit["exclusive"] = True
        execution.write_dag()
    fail_review(execution, "ordinary-retained")
    unit["spec"] = "Ordinary revised contract"
    unit["status"] = "pending"
    execution.write_dag()
    assert ready_ids(execution) == ["Ordinary_Unit"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("creationSource", "server"),
        ("sourceThreadId", "worker-thread"),
        ("createdBy", "agent"),
        ("textTruncated", True),
        ("text", "Retry some other binding"),
    ],
)
def test_protected_retry_rejects_unverified_host_items(
    protected_retry: ProtectedRetry, field: str, value: Json
) -> None:
    run = protected_retry.execution
    before = run.dag.read_bytes(), run.sidecar.read_bytes()
    protected_retry.authorize(code=3, host_fields={field: value})
    assert before == (run.dag.read_bytes(), run.sidecar.read_bytes())


def test_protected_retry_rejects_writable_controller_directory(
    protected_retry: ProtectedRetry,
) -> None:
    retry = protected_retry
    retry.authorize()
    retry.execution.sidecar.parent.chmod(0o775)
    assert retry.ready() == []
    retry.claim(code=3)


def test_failed_later_line_on_committed_candidate_blocks_integration(
    protected_retry: ProtectedRetry,
) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    launch = str(retry.claim()["launch"])
    frozen = run.git("rev-parse", "HEAD")
    run.env["TEST_VERIFY_FAILURE"] = "1"
    result = retry.run_candidate(launch)
    assert (result["status"], result["verify"], result["head-commit"]) == ("FAILED", "fail", "none")
    assert run.git("rev-parse", "retry-worker^1") == frozen
    assert run.git("rev-parse", "HEAD") == frozen
    candidate = cast(dict[str, Object], run.state()["checks"])[f"retry-{launch}-candidate"]
    assert candidate["exit_code"] == 1
    assert "candidate later line" in Path(str(candidate["log"])).read_text()
    retry.dag_command(
        "mark", "Fix_Unit", "done", "head_commit=" + run.git("rev-parse", "retry-worker")
    )
    assert retry.integrate("merge", "retry-worker", "negative control") == "state=staged"
    retry.check(launch, "staged", code=3)
    retry.seal(launch, code=3)
    retry.integrate("abort")
    assert run.git("rev-parse", "HEAD") == frozen


def await_protected_check(run: Execution, request: Path) -> Object:
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        observed = cast(Object, run.run("check-status", "--request", request))
        if observed["status"] == "complete":
            return observed
        time.sleep(0.02)
    pytest.fail("protected check did not finish")


def await_path(path: Path) -> None:
    deadline = time.monotonic() + 6
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert path.exists(), path


def hold_protected_check(run: Execution, stage: str) -> tuple[Path, Path]:
    started, release = run.root / "check-started", run.root / "check-release"
    run.env.update(
        TEST_HOLD_STAGE=stage, TEST_CHECK_STARTED=str(started), TEST_CHECK_RELEASE=str(release)
    )
    return started, release


def test_protected_envelope_rejects_plan_name_in_place_of_run(
    protected_retry: ProtectedRetry,
) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    launch = str(retry.claim()["launch"])
    command = retry.candidate_command(launch, "run-retry")
    envelope = run.root / "retry.envelope"
    plan = json.loads(run.dag.read_text())["task"]
    envelope.write_text(envelope.read_text().replace("task: orchestrate_example", f"task: {plan}"))
    result = subprocess.run(
        command, env=run.env, capture_output=True, text=True, check=True, timeout=30
    )
    assert "status: REFUSED" in result.stdout
    assert "protected retry envelope differs" in result.stdout
    assert (
        "worker_worktree"
        not in cast(dict[str, list[Object]], run.state()["retry_grants"])["Fix_Unit"][-1]
    )


@pytest.mark.parametrize("protected_retry", ["approved"], indirect=True)
def test_protected_run_resumes_after_result_before_staging(protected_retry: ProtectedRetry) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    frozen = run.git("rev-parse", "HEAD")
    launch = str(retry.claim()["launch"])
    retry.record_candidate(launch, "run-retry")
    candidate = f"retry-{launch}-candidate"
    receipt = cast(dict[str, Object], run.state()["checks"])[candidate]
    assert run.git("rev-parse", "HEAD") == frozen
    assert not (run.repo / ".git/MERGE_HEAD").exists()
    assert run.git("status", "--porcelain") == ""

    # A new controller resumes the recorded branch without launching another worker.
    retry.claim(code=3)
    assert retry.integrate("merge", "retry-worker", "protected repair") == "state=staged"
    assert run.git("rev-parse", "MERGE_HEAD") == run.git("rev-parse", "retry-worker")
    for stage in ("staged", "osv"):
        request = retry.check_request(launch, stage)
        observed = cast(Object, run.run("check-status", "--request", request, code=4))
        assert observed["status"] == "unknown"
        run.run("check-start", "--request", request)
        assert await_protected_check(run, request)["exit_code"] == 0
    retry.seal(launch)
    assert cast(dict[str, Object], run.state()["checks"])[candidate] == receipt


def test_protected_staged_full_check_survives_controller_restart(
    protected_retry: ProtectedRetry,
) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    launch = str(retry.claim()["launch"])
    retry.stage(launch, checks=False)
    started, release = hold_protected_check(run, "staged")
    request = retry.check_request(launch, "staged")
    short = run.request(
        "short-staged", cast(Object, json.loads(request.read_text())) | {"timeout_seconds": 600}
    )
    try:
        run.run("check-start", "--request", short, code=3)
        assert not started.exists()
        assert cast(Object, run.run("check-start", "--request", request))["status"] == "running"
        await_path(started)
        assert started.read_text() == "staged\n"
        # Each call uses a fresh controller process. The original starter has already exited.
        observed = cast(Object, run.run("check-status", "--request", request, elapsed=2864))
        assert (observed["status"], observed["timeout_seconds"]) == ("running", 7200)
        overdue = cast(Object, run.run("check-status", "--request", request, elapsed=7321, code=4))
        assert overdue["status"] == "overdue"
        assert overdue["running"] is True
        another = run.request(
            "other-staged",
            cast(Object, json.loads(request.read_text()))
            | {
                "id": "another-staged",
            },
        )
        run.run("check-start", "--request", another, code=3)
    finally:
        release.touch()
    receipt = await_protected_check(run, request)
    assert receipt["retry_stage"] == "staged"
    assert receipt["exit_code"] == 0
    assert started.read_text() == "staged\n"
    retry.check(launch, "osv")
    retry.seal(launch)


def test_protected_staged_check_lost_before_spawn_cannot_be_started_again(
    protected_retry: ProtectedRetry, monkeypatch: pytest.MonkeyPatch
) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    launch = str(retry.claim()["launch"])
    retry.stage(launch, checks=False)
    started, release = hold_protected_check(run, "staged")
    release.touch()
    request = retry.check_request(launch, "staged")
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    jobs = importlib.import_module("execution_jobs")
    state = importlib.import_module("execution_state")
    with monkeypatch.context() as patch:
        patch.setenv("T3CODE_THREAD_ID", run.env["T3CODE_THREAD_ID"])
        patch.setattr(jobs.sys, "executable", str(run.root / "unavailable-python"))
        with pytest.raises(FileNotFoundError, match="unavailable-python"):
            jobs.check_job(
                state.Store(run.dag, run.sidecar), json.loads(request.read_text()), start=True
            )
    before = run.sidecar.read_bytes()
    for operation in ("check-status", "check-start", "check"):
        assert cast(Object, run.run(operation, "--request", request, code=4))["status"] == "lost"
    run.run(
        "check-start",
        "--request",
        run.request(
            "another-staged",
            cast(Object, json.loads(request.read_text())) | {"id": "another-staged"},
        ),
        code=3,
    )
    assert not started.exists()
    assert run.sidecar.read_bytes() == before
    retry.seal(launch, code=3)


def test_protected_watchdog_keeps_live_worker_and_candidate_past_ordinary_deadline(
    protected_retry: ProtectedRetry,
) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    launch = str(retry.claim(deadline="2000-01-01T00:00:00Z")["launch"])
    started, release = hold_protected_check(run, "candidate")
    worker_started, worker_release = run.root / "worker-started", run.root / "worker-release"
    run.env.update(TEST_WORKER_STARTED=str(worker_started), TEST_WORKER_RELEASE=str(worker_release))
    worker = run.repo / ".claude/worktrees/protected"
    host_args = ("--unit", "Fix_Unit", "--launch", launch, "--job-id", "host-job-1")
    wrong_host = (*host_args[:-1], "another-job")
    command = retry.candidate_command(launch, "run-retry")
    with subprocess.Popen(command, env=run.env, stdout=subprocess.PIPE, text=True) as wrapper:
        try:
            run.run("retry-bind-job", *host_args, "--worktree", worker)
            await_path(worker_started)
            run.run("retry-bind-job", *wrong_host, "--worktree", worker, code=3)
            run.run("retry-bind-job", *host_args, "--worktree", run.root / "other", code=3)
            run.run("retry-status", *wrong_host, "--host-status", "live", code=3)
            live = cast(
                Object, run.run("retry-status", *host_args, "--host-status", "live", elapsed=2864)
            )
            assert (live["status"], live["phase"]) == ("live", "worker")
            assert live["worktree"] == str(worker)
            assert (
                cast(
                    Object,
                    run.run("retry-status", *host_args, "--host-status", "live", elapsed=21601),
                )["status"]
                == "overdue"
            )
            worker_release.touch()
            await_path(started)
            assert started.read_text() == "candidate\n"
            request = run.root / "wrapper-output/candidate-request.json"
            observed = cast(Object, run.run("check-status", "--request", request, elapsed=2864))
            assert (observed["status"], observed["timeout_seconds"]) == ("running", 7200)
            checking = cast(
                Object, run.run("retry-status", *host_args, "--host-status", "live", elapsed=2864)
            )
            assert (checking["status"], checking["phase"]) == ("live", "candidate")
            wrapper.terminate()
            wrapper.communicate(timeout=10)
            checking = cast(
                Object,
                run.run("retry-status", *host_args, "--host-status", "terminal", elapsed=2864),
            )
            assert (checking["status"], checking["phase"], checking["check_id"]) == (
                "live",
                "candidate",
                f"retry-{launch}-candidate",
            )
            assert (
                cast(
                    Object,
                    run.run("retry-status", *host_args, "--host-status", "terminal", elapsed=7321),
                )["status"]
                == "overdue"
            )
            retry.claim(code=3)
        finally:
            worker_release.touch()
            release.touch()
    assert await_protected_check(run, request)["exit_code"] == 0
    assert (
        cast(Object, run.run("retry-status", *host_args, "--host-status", "terminal"))["status"]
        == "terminal"
    )
    recovered = subprocess.run(
        [
            "bash",
            str(SCRIPT.with_name("codex.sh")),
            "finish-retry",
            str(worker),
            str(run.root / "retry.envelope"),
            str(run.root / "resumed-output"),
            str(run.root / "wrapper-output/last.txt"),
            str(run.dag),
            str(run.sidecar),
        ],
        env=run.env,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    assert "verify: pass" in recovered.stdout
    assert started.read_text() == "candidate\n"


@pytest.mark.parametrize(
    "problem", ["missing-scan", "skipped-scan", "failed-staged", "different-tree", "wrong-command"]
)
def test_protected_retry_requires_three_passing_same_tree_receipts(
    protected_retry: ProtectedRetry, problem: str
) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    launch = str(retry.claim()["launch"])
    retry.stage(launch, checks=False)
    if problem == "different-tree":
        path = run.repo / "src/Fix_Unit/fix.txt"
        path.write_text("different in-scope tree")
        run.git("add", "--", str(path))
        retry.check(launch, "staged", code=3)
        retry.check(launch, "osv", code=3)
    elif problem == "wrong-command":
        retry.check(launch, "staged", command="true", code=3)
    elif problem == "failed-staged":
        run.env["TEST_VERIFY_FAILURE"] = "1"
        retry.check(launch, "staged", code=1)
        retry.check(launch, "osv")
    else:
        retry.check(launch, "staged")
        if problem == "skipped-scan":
            run.env["TEST_OSV_RESULT"] = "Skipped"
            retry.check(launch, "osv", code=3)
    retry.seal(launch, code=3)


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("", 0),
        ("no-sources", 1),
        ("wrong-hook", 3),
        ("lockfile", 3),
        ("ignored", 3),
        ("changed", 3),
        ("changed-index", 3),
    ],
)
def test_protected_osv_scans_standalone_staged_tree(
    protected_retry: ProtectedRetry, mode: str, code: int
) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    launch = str(retry.claim()["launch"])
    retry.stage(launch, checks=False)
    retry.check(launch, "staged")
    tree = run.git("write-tree")
    ignored = run.repo / ".mz/package-lock.json"
    ignored.parent.mkdir(exist_ok=True)
    ignored.write_text("not part of the staged tree")
    trace = run.root / "osv-cwd"
    run.env.update(
        TEST_OSV_ORIGINAL=str(run.repo),
        TEST_OSV_TREE=tree,
        TEST_OSV_TRACE=str(trace),
        TEST_OSV_MODE=mode,
    )
    request = retry.check_request(launch, "osv")
    result = cast(Object, run.run("check", "--request", request, code=code))
    assert (result["worktree"], run.git("write-tree")) == (str(run.repo), tree)
    assert not Path(trace.read_text().strip()).exists()
    assert result["exit_code"] == (128 if mode == "no-sources" else 0)
    retry.seal(launch, code=3 if code else 0)
    if code:
        return
    assert result["osv_scan_tree"] == tree
    assert run.run("check-status", "--request", request) == result
    commit = retry.integrate("conclude").removeprefix("tip=")
    args = retry.receipt_args(launch, commit)
    state = run.sidecar.read_bytes()
    invalid = run.state()
    checked = cast(dict[str, Object], invalid["checks"])["osv-check"]
    checked["osv_scan_tree"] = run.git("rev-parse", "HEAD^1^{tree}")
    run.sidecar.write_text(json.dumps(invalid))
    run.run(*args, code=3)
    run.sidecar.write_bytes(state)
    run.run(*args)
    run.run(*args)


@pytest.mark.parametrize("stage", ["candidate", "staged", "osv"])
def test_protected_restart_revalidates_each_sealed_log(
    protected_retry: ProtectedRetry, stage: str
) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    launch = str(retry.claim()["launch"])
    retry.stage(launch)
    retry.seal(launch)
    commit = retry.integrate("conclude").removeprefix("tip=")
    args = retry.receipt_args(launch, commit)
    checked = cast(dict[str, Object], run.state()["checks"])[
        f"retry-{launch}-candidate" if stage == "candidate" else f"{stage}-check"
    ]
    log = Path(str(checked["log"]))
    original = log.read_bytes()
    log.write_bytes(original + b"changed")
    run.run(*args, code=3)
    log.write_bytes(original)
    run.run(*args)
    review = run.group("restart-review")
    run.review(review)
    log.write_bytes(original + b"changed again")
    run.run(*args[:-3], code=3)


def test_protected_candidate_restart_reuses_only_the_recorded_launch(
    protected_retry: ProtectedRetry,
) -> None:
    retry = protected_retry
    run = retry.execution
    retry.authorize()
    launch = str(retry.claim()["launch"])
    result = retry.run_candidate(launch)
    assert result["verify"] == "pass"
    before = run.sidecar.read_bytes()
    out = run.root / "resumed-output"
    recovered = subprocess.run(
        [
            "bash",
            str(SCRIPT.with_name("codex.sh")),
            "finish-retry",
            result["worktree"],
            str(run.root / "retry.envelope"),
            str(out),
            str(run.root / "last-message.txt"),
            str(run.dag),
            str(run.sidecar),
        ],
        env=run.env,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert "verify: pass" in recovered.stdout
    assert json.loads((out / "verify-receipt.json").read_text())["reused"] is True
    assert run.sidecar.read_bytes() == before
    worker = Path(result["worktree"])
    run.git("switch", "-c", "same-commit-different-branch", cwd=worker)
    request = run.root / "wrapper-output/candidate-request.json"
    run.run("check-status", "--request", request, code=3)
    assert run.sidecar.read_bytes() == before


def test_completed_protected_retry_does_not_take_a_later_units_grant(
    protected_retry: ProtectedRetry,
) -> None:
    first = protected_retry
    run = first.execution
    first.authorize()
    launch = str(first.claim()["launch"])
    first.stage(launch)
    first.seal(launch)
    commit = first.integrate("conclude").removeprefix("tip=")
    receipt = run.run(*first.receipt_args(launch, commit))
    run.review(run.group("first-current-review"))
    run.units = cast(list[Unit], json.loads(run.dag.read_text())["units"])

    unit = run.merge("Later_Unit")
    for name in ("later-review-first", "later-review-second"):
        fail_review(run, name)
        run.repair(unit)
    group = run.group("later-retained")
    run.review(group, code=1, verdict="FAIL")
    unit["status"] = "blocked"
    unit["exclusive"] = True
    cast(Object, unit).update(attempts=3, backend="codex")
    run.write_dag()
    baseline = run.root / "Later_Unit-retry-baseline.json"
    baseline.write_bytes(run.dag.read_bytes())
    unit["spec"] = "Later unit's approved repair contract"
    retained = cast(dict[str, Object], run.state()["merges"])["Later_Unit"]
    cast(Object, unit)["protected_retry"] = hashlib.sha256(
        json.dumps(retained, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    run.write_dag()
    candidate = run.root / "later-dag.json"
    candidate.write_bytes(run.dag.read_bytes())
    later = ProtectedRetry(
        run, unit, group, candidate, hashlib.sha256(candidate.read_bytes()).hexdigest()
    )
    later.authorize(message="owner-message-later")
    assert later.ready() == ["Later_Unit"]
    assert str(later.claim()["launch"]) != launch
    recorded = cast(Object, run.run(*first.receipt_args(launch, commit)[:-3]))
    assert recorded["review_attempts"] == cast(Object, receipt)["review_attempts"]


@pytest.mark.parametrize("parent_changed", [False, True])
def test_ordered_contract_edit_uses_pre_merge_evidence(
    execution: Execution, parent_changed: bool
) -> None:
    run = execution
    run.merge("U1_Base")
    run.review(run.group())
    unit = run.unit("U2_Extend", "U1_Base")
    unit["owns"] = ["src/U1_Base/billing.py"]
    path = run.repo / unit["owns"][0]
    path.write_text("def invoice(amount: int) -> int:\n    return amount\n")
    run.git("add", unit["owns"][0])
    run.git("commit", "-qm", "billing contract")
    unit["base_commit"] = run.git("rev-parse", "HEAD")
    candidate = run.root / "candidate"
    run.git("worktree", "add", "-qb", "U2_Extend", str(candidate))
    (candidate / unit["owns"][0]).write_text(
        "def invoice(amount: int, currency: str = 'USD') -> int:\n    return amount\n"
    )
    run.git("commit", "-qam", "extend contract", cwd=candidate)
    unit["head_commit"] = run.git("rev-parse", "HEAD", cwd=candidate)
    unit["status"] = "done"
    cast(Object, unit)["assumptions"] = [
        {
            "id": "A1",
            "dependency": "U1_Base",
            "subject": "invoice",
            "expected": "def invoice(amount: int) -> int",
            "evidence_paths": [unit["owns"][0]],
            "kind": "api",
        }
    ]
    run.write_dag()
    check = cast(
        Object,
        run.run(
            "reconcile",
            "--stage",
            "pre_integration",
            "--unit",
            "U2_Extend",
            "--worktree",
            run.repo,
            "--candidate-worktree",
            candidate,
        ),
    )
    assert check["can_integrate"] is True
    if parent_changed:
        run.git("commit", "--allow-empty", "-qm", "advance integration")
    run.git("merge", "--no-ff", "U2_Extend", "-m", "merge U2_Extend")
    unit["status"] = "merged"
    run.write_dag()
    if parent_changed:
        run.run(
            "record-merge",
            "--unit",
            "U2_Extend",
            "--worktree",
            run.repo,
            "--commit",
            "HEAD",
            code=1,
        )
        assert "pre-integration check failed" in run.stderr
        return
    recorded = cast(
        Object,
        run.run("record-merge", "--unit", "U2_Extend", "--worktree", run.repo, "--commit", "HEAD"),
    )
    assert recorded["merge_commit"] == run.git("rev-parse", "HEAD")


@pytest.mark.parametrize("checkpoint", [False, True])
def test_unreviewed_wave_keeps_dependency_depth(execution: Execution, checkpoint: bool) -> None:
    run = execution
    run.merge("U1_Base")
    second = run.unit("U2_Extend", "U1_Base")
    third = run.unit("U3_Client", "U2_Extend")
    second["verify"] = third["verify"] = "pytest -q"
    cast(Object, second)["planning_tier"] = "finalized" if checkpoint else "partial"
    cast(Object, third)["planning_tier"] = "preliminary"
    run.write_dag()
    if checkpoint:
        run.run("wave-checkpoint", "--worktree", run.repo)
    else:
        run.run("rolling-wave-init")
    units = json.loads(run.dag.read_text())["units"]
    assert units[2]["planning_tier"] == "preliminary"
    if not checkpoint:
        assert units[1]["planning_tier"] == "partial"
