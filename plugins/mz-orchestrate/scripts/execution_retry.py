from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from uuid import uuid4

from execution_state import (
    ExecutionError,
    Json,
    Object,
    Store,
    digest,
    file_hash,
    git,
    obj,
    strings,
    text,
    unit_digest,
)

OSV_COMMAND = (
    'test -z "${SKIP:-}" && uv run --locked pre-commit run osv-scanner'
    " --hook-stage pre-push --all-files"
)

BACKEND_FIELDS = {
    "backend_used",
    "task_id",
    "thread_id",
    "worktree",
    "worktree_branch",
    "note",
    "deadline",
    "extended",
}
RESULT_FIELDS = {"status", "head_commit", "result", "ended_at", *BACKEND_FIELDS}


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ExecutionError(f"protected retry: {reason}", 3)


def history(state: Object, name: str) -> list[Json]:
    value = obj(state.get("retry_grants", {})).get(name, [])
    if not isinstance(value, list):
        raise ExecutionError(f"invalid retry history for {name}", 3)
    return value


def current_grant(state: Object, name: str) -> Object:
    grants = history(state, name)
    return obj(grants[-1]) if grants else {}


def protected_retry(state: Object, unit: Object) -> bool:
    if "protected_retry" in unit:
        return True
    name = text(unit.get("id"))
    grant = current_grant(state, name)
    if not grant:
        return False
    bound = obj(grant.get("binding"))
    same_launch = (
        isinstance(grant.get("launch"), str)
        and unit.get("launch_id") == grant.get("launch")
        and unit.get("attempts") == bound.get("attempt")
    )
    if grant.get("status") == "complete":
        return (
            same_launch
            and unit.get("status") == "merged"
            and unit_digest(unit) == bound.get("unit_digest")
        )
    retained = obj(state["merges"]).get(name)
    return same_launch or (
        isinstance(retained, dict)
        and digest(retained) == bound.get("retained")
        and unit_digest(unit) == bound.get("unit_digest")
    )


def private_storage(store: Store) -> Path:
    directory = store.state_path.parent
    uid = os.geteuid()
    require(
        directory == directory.resolve()
        and directory.stat().st_uid == uid
        and stat.S_IMODE(directory.stat().st_mode) == 0o700,
        "use a canonical coordinator directory owned by this user with mode 0700",
    )
    for parent in directory.parents:
        info = parent.stat()
        require(
            info.st_uid in {0, uid}
            and (not info.st_mode & 0o022 or bool(info.st_mode & stat.S_ISVTX)),
            f"untrusted writer on coordinator directory ancestor: {parent}",
        )
    require(store.dag_path.parent == directory, "DAG and sidecar must share private storage")
    for path in (
        store.dag_path,
        store.state_path,
        Path(f"{store.state_path}.lock"),
        directory / "state.md",
    ):
        if path.is_symlink() or path.exists():
            info = path.lstat()
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == uid
                and info.st_nlink == 1
                and not info.st_mode & 0o022,
                f"unsafe coordinator file: {path}",
            )
    return directory


def isolated_retry_command(directory: Path, command: list[str]) -> list[str]:
    # Keep the authority out of the worker/check process's filesystem view for the same UID.
    return [
        "bwrap",
        "--bind",
        "/",
        "/",
        "--unshare-pid",
        "--die-with-parent",
        "--new-session",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        str(directory),
        "--",
        *command,
    ]


def mark(store: Store, name: str, status: str, **fields: str) -> None:
    result = subprocess.run(
        [
            "bash",
            str(Path(__file__).with_name("dag.sh")),
            str(store.dag_path),
            "mark",
            name,
            status,
            *(f"{key}={value}" for key, value in fields.items()),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    require(result.returncode == 0, f"could not mark {name} {status}: {result.stderr.strip()}")


def reviewed_dag(path: Path, sha256: Json) -> Object:
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == sha256, f"reviewed DAG bytes changed: {path}")
    try:
        return obj(cast(Json, json.loads(raw)), "reviewed DAG")
    except ValueError as error:
        raise ExecutionError(f"invalid reviewed DAG {path}: {error}", 3) from error


@dataclass(frozen=True)
class RetrySnapshot:
    store: Store
    dag: Object
    state: Object

    def unit(self, name: str) -> Object:
        return obj(self.store.units(self.dag).get(name), name)

    def with_unit(self, unit: Object) -> Object:
        return self.dag | {
            "units": [
                unit if obj(item)["id"] == unit["id"] else item
                for item in cast(list[Json], self.dag["units"])
            ]
        }

    def binding(self, scope: Object) -> Object:
        from execution_reviews import (
            changed_paths,
            repairs_allowed,
            repairs_used,
            repo_identity,
            review_artifacts_valid,
            shipment_branch,
            snapshot_valid,
        )

        name = text(scope.get("unit"))
        unit = self.unit(name)
        require(
            unit.get("kind") == "change"
            and unit.get("exclusive") is True
            and unit.get("backend") == "codex"
            and unit.get("env") is None,
            "the reviewed change must use exclusive local Codex execution",
        )
        retained = obj(obj(self.state["merges"]).get(name), "retained merge")
        group = obj(obj(self.state["groups"]).get(text(scope.get("group"))), "failed group")
        require(
            retained.get("unit") == name
            and retained.get("review_group") is None
            and unit.get("protected_retry") == digest(retained),
            "retained receipt does not identify the unclaimed unit",
        )
        require(repairs_used(retained) == repairs_allowed(retained), "repair budget is not spent")
        require(
            group.get("id") == scope.get("group")
            and group.get("units") == [name]
            and group.get("status") == "failed"
            and group.get("evidence") is None,
            "the named group must be the failed single-unit review",
        )
        for group_key, merge_key in (
            ("head", "merge_commit"),
            ("base", "parent_commit"),
            ("paths", "paths"),
            ("repair_scope", "repair_scope"),
            ("repo", "repo"),
            ("shipment", "shipment"),
            ("integration_worktree", "integration_worktree"),
        ):
            require(
                group.get(group_key) == retained.get(merge_key),
                f"failed review {group_key} differs from retained merge",
            )
        require(
            obj(group.get("unit_digests")).get(name) == retained.get("spec_digest"),
            "historical unit digest differs from retained merge",
        )
        evidence = obj(group.get("failed_evidence"), "failed review evidence")
        require(evidence.get("verdict") == "FAIL", "historical review has no FAIL verdict")
        review_artifacts_valid(group, evidence)
        snapshot_valid(group)

        repo = Path(text(unit.get("repo"))).resolve()
        worktree = Path(text(retained.get("integration_worktree"))).resolve()
        shipment = text(unit.get("shipment"))
        common_dir = repo_identity(repo)
        branch = shipment_branch(self.dag, shipment)
        require(
            str(repo) == retained.get("repo")
            and shipment == retained.get("shipment")
            and str(worktree) == retained.get("integration_worktree")
            and worktree == Path(git(worktree, "rev-parse", "--show-toplevel")).resolve()
            and repo_identity(worktree) == common_dir
            and git(worktree, "symbolic-ref", "--short", "HEAD") == branch,
            "repository, shipment or integration branch changed",
        )
        frozen = text(group.get("head"))
        require(
            git(worktree, "rev-parse", f"{frozen}^{{tree}}") == group.get("snapshot_tree"),
            "frozen tree differs from the failed review",
        )
        attempts = strings(retained.get("review_attempts"))
        base = text(retained.get("parent_commit"))
        history_to_frozen = git(
            worktree, "rev-list", "--first-parent", "--reverse", f"{base}..{frozen}"
        ).splitlines()
        historical_base = text(retained.get("unit_base"))
        historical_head = text(retained.get("unit_head"))
        parents = git(worktree, "rev-list", "--parents", "-n", "1", frozen).split()[1:]
        require(
            len(attempts) >= 2
            and attempts[-1] == frozen
            and parents == [attempts[-2], historical_head]
            and parents[0] == retained.get("merge_parent")
            and historical_base == parents[0]
            and bool(history_to_frozen)
            and git(worktree, "rev-parse", f"{history_to_frozen[0]}^1") == base
            and [commit for commit in history_to_frozen if commit in attempts] == attempts,
            "retained attempts, first parent or original base changed",
        )
        repair_scope = obj(retained.get("repair_scope"), "historical repair scope")
        paths = strings(repair_scope.get("paths"))
        require(
            bool(paths)
            and repair_scope.get("intervening_merges") == []
            and not any(
                changed_paths(worktree, f"{commit}^1", commit, paths)
                for commit in history_to_frozen
                if commit not in attempts
            ),
            "intervening merge overlaps the failed review scope",
        )

        candidate = Path(text(scope.get("candidate"))).resolve()
        approved = reviewed_dag(candidate, scope.get("sha256"))
        approved_unit = RetrySnapshot(self.store, approved, self.state).unit(name)
        baseline = Path(text(scope.get("baseline"))).resolve()
        previous = reviewed_dag(baseline, scope.get("baseline_sha256"))
        historical_unit = RetrySnapshot(self.store, previous, self.state).unit(name)
        old_attempt = approved_unit.get("attempts")
        if type(old_attempt) is not int or old_attempt < len(attempts):
            raise ExecutionError("protected retry: approved DAG lacks a valid dispatch count", 3)
        require(
            approved_unit.get("status") == "blocked"
            and approved_unit.get("protected_retry") == unit.get("protected_retry")
            and historical_unit.get("attempts") == old_attempt
            and previous.get("task") == self.dag.get("task") == approved.get("task")
            and unit_digest(historical_unit) == retained.get("spec_digest")
            and historical_unit.get("head_commit") == historical_head
            and historical_unit.get("base_commit") == historical_base
            and unit_digest(unit) == unit_digest(approved_unit)
            and unit_digest(approved_unit) != retained.get("spec_digest"),
            "historical or revised unit differs from the reviewed contracts",
        )
        directory = private_storage(self.store)
        require(
            not any(
                directory.is_relative_to(root) or root.is_relative_to(directory)
                for root in (repo, worktree, common_dir)
            ),
            "coordinator storage must be separate from repository and integration data",
        )
        return {
            "unit": name,
            "group": group["id"],
            "candidate": str(candidate),
            "sha256": scope["sha256"],
            "baseline": str(baseline),
            "baseline_sha256": scope["baseline_sha256"],
            "approved_dag_digest": digest(approved),
            "approved_unit": approved_unit,
            "unit_digest": unit_digest(approved_unit),
            "dag_path": str(self.store.dag_path),
            "state_path": str(self.store.state_path),
            "task": self.dag.get("task"),
            "shipment": shipment,
            "repo": str(repo),
            "common_dir": str(common_dir),
            "worktree": str(worktree),
            "branch": branch,
            "retained": digest(retained),
            "review_attempts_digest": digest(cast(list[Json], attempts)),
            "failed_group": digest(group),
            "frozen": frozen,
            "tree": group["snapshot_tree"],
            "attempt": old_attempt + 1,
        }

    def match_grant(self, grant: Object, name: str) -> Object:
        bound = obj(grant.get("binding"), "retry binding")
        require(
            bound.get("unit") == name and self.binding(bound) == bound,
            "grant binding changed since the owner decision",
        )
        owner_decision(self.store, grant, bound)
        return bound

    def frozen_clean(self, bound: Object) -> None:
        path = Path(text(bound.get("worktree")))
        require(
            git(path, "rev-parse", "HEAD") == bound.get("frozen")
            and not git(path, "status", "--porcelain", "--untracked-files=all"),
            "integration checkout is dirty or its tip moved",
        )

    def match_approved_dag(self, bound: Object, unit: Object) -> None:
        require(
            digest(self.with_unit(unit)) == bound.get("approved_dag_digest"),
            "DAG changed outside the approved retry transition",
        )

    def running_unit(self, name: str, grant: Object, bound: Object, status: str) -> Object:
        unit = self.unit(name)
        running = obj(grant.get("running"), "claimed running record")
        allowed = BACKEND_FIELDS if status == "running" else RESULT_FIELDS
        require(
            unit.get("status") == status
            and unit.get("launch_id") == grant.get("launch")
            and unit.get("attempts") == bound.get("attempt")
            and {key: val for key, val in unit.items() if key not in allowed}
            == {key: val for key, val in running.items() if key not in allowed},
            "runtime fields do not match the consumed launch and attempt",
        )
        self.match_approved_dag(bound, obj(bound["approved_unit"]))
        return unit


def retry_preview(store: Store, scope: Object) -> Object:
    dag = store.dag()
    snapshot = RetrySnapshot(store, dag, store.read(dag))
    bound = snapshot.binding(scope)
    snapshot.match_approved_dag(bound, snapshot.unit(text(bound.get("unit"))))
    snapshot.frozen_clean(bound)
    return {"binding": bound, "binding_digest": digest(bound)}


def owner_decision(store: Store, grant: Object, bound: Object) -> None:
    reference = text(grant.get("decision_ref"), "authenticated owner decision reference")
    path = private_storage(store) / "retry-owner-decisions.json"
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise ExecutionError(
            "protected retry: no safe coordinator owner decision record", 3
        ) from error
    with os.fdopen(descriptor, encoding="utf-8") as source:
        info = os.fstat(source.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600,
            "owner decision record must be coordinator-owned with mode 0600",
        )
        try:
            decisions = obj(cast(Json, json.load(source)), "coordinator owner decisions")
        except ValueError as error:
            raise ExecutionError(f"invalid owner decision record {path}: {error}", 3) from error
    thread = os.environ.get("T3CODE_THREAD_ID")
    reply = obj(decisions.get(reference, {}), "T3 owner reply")
    message = reply.get("messageId")
    guidance = grant.get("guidance", "")
    expected = f"Retry {digest(bound)}" + (f"\n\n{guidance}" if guidance else "")
    require(
        bool(thread)
        and isinstance(message, str)
        and bool(message)
        and reference == f"t3:{thread}:{message}"
        and reply.get("sourceThreadId") == thread
        and isinstance(reply.get("itemId"), str)
        and bool(reply["itemId"])
        and reply.get("type") == "user_message"
        and reply.get("createdBy") == "user"
        and reply.get("creationSource") in {"web", "mobile"}
        and reply.get("visibility") == "local"
        and reply.get("status") == "completed"
        and reply.get("textTruncated") is False
        and reply.get("text") == expected,
        "request does not match a direct T3 owner reply on record",
    )


def retry_authorize(store: Store, request: Object) -> Object:
    # Only the coordinator calls this ingress after authenticating the owner in the host.
    decision = text(request.get("decision_ref"), "authenticated owner decision reference")
    guidance = request.get("guidance", "")
    require(isinstance(guidance, str) and "\0" not in guidance, "invalid guidance")
    private_storage(store)
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        name = text(obj(request.get("binding")).get("unit"))
        snapshot = RetrySnapshot(store, dag, state)
        bound = snapshot.match_grant(request, name)
        snapshot.match_approved_dag(bound, snapshot.unit(name))
        snapshot.frozen_clean(bound)
        all_grants = obj(state.setdefault("retry_grants", {}))
        require(
            not any(
                obj(grant).get("decision_ref") == decision
                for previous in all_grants
                for grant in history(state, previous)
            ),
            "the authenticated owner decision was already used",
        )
        previous = current_grant(state, name)
        require(
            previous.get("status") not in {"approved", "claimed", "sealed"},
            "reconcile or revoke the previous grant before replacing it",
        )
        grant: Object = {
            "decision_ref": decision,
            "guidance": guidance,
            "binding": bound,
            "status": "approved",
        }
        all_grants[name] = [*history(state, name), grant]
        store.save_locked(state)
        mark(store, name, "pending", note=str(guidance))
    logging.info("approved protected retry for %s at attempt %s", name, bound["attempt"])
    return grant


def pending_retry(store: Store, dag: Object, state: Object, name: str) -> Object:
    grant = current_grant(state, name)
    require(grant.get("status") == "approved", "no unused owner grant")
    snapshot = RetrySnapshot(store, dag, state)
    bound = snapshot.match_grant(grant, name)
    approved = obj(bound["approved_unit"])
    require(
        snapshot.unit(name) == approved | {"status": "pending", "note": grant["guidance"]},
        "pending transition differs from the authenticated Retry guidance",
    )
    snapshot.match_approved_dag(bound, approved)
    snapshot.frozen_clean(bound)
    return obj(obj(state["merges"])[name])


def retry_claim(store: Store, name: str, worker: Object) -> Object:
    from execution_reviews import ready

    run_task = text(worker.get("run_task"), "orchestration task")
    require(len(run_task.splitlines()) == 1 and run_task.strip() == run_task, "invalid run task")
    branch = text(worker.get("branch"), "worker branch")
    deadline = text(worker.get("deadline"), "deadline")
    private_storage(store)
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        require(
            any(obj(unit)["id"] == name for unit in ready(store, dag, state, retry_unit=name))
            and current_grant(state, name).get("status") == "approved",
            "unit is not ready with an unused owner grant",
        )
        grant = current_grant(state, name)
        bound = obj(grant["binding"])
        estimate = obj(bound["approved_unit"]).get("estimate_minutes")
        require(
            type(estimate) in {int, float}
            and math.isfinite(cast(float, estimate))
            and cast(float, estimate) > 0,
            "protected launch needs a positive estimate_minutes",
        )
        require(branch != bound["branch"], "worker and integration branches must differ")
        launch = uuid4().hex
        grant.update({"status": "claiming", "launch": launch, "run_task": run_task})
        store.save_locked(state)
        fields = dict.fromkeys(
            (
                "head_commit",
                "result",
                "backend_used",
                "task_id",
                "thread_id",
                "worktree",
                "worktree_branch",
            ),
            "",
        )
        fields.update(
            base_commit=text(bound["frozen"]),
            branch=branch,
            launch_id=launch,
            deadline=deadline,
            extended="no",
        )
        mark(store, name, "running", **fields)
        snapshot = RetrySnapshot(store, store.dag(), state)
        running = snapshot.unit(name)
        approved = obj(bound["approved_unit"])
        expected = approved | {
            "status": "running",
            "attempts": bound["attempt"],
            "note": grant["guidance"],
            **fields,
        }
        expected.pop("ended_at", None)
        require(
            type(running.get("started_at")) is int
            and {key: value for key, value in running.items() if key != "started_at"}
            == {key: value for key, value in expected.items() if key != "started_at"},
            "running transition failed",
        )
        snapshot.match_approved_dag(bound, approved)
        worker_expires_at = cast(int, running["started_at"]) + max(
            45 * 60, cast(float, estimate) * 60 + 30 * 60
        )
        grant.update(
            {"status": "claimed", "running": running, "worker_expires_at": worker_expires_at}
        )
        store.save_locked(state)
    logging.info("claimed protected retry %s for launch %s", name, launch)
    return {"launch": launch, "attempt": bound["attempt"], "guidance": grant["guidance"]}


def retry_revoke(store: Store, name: str, decision: str) -> Object:
    private_storage(store)
    with store.edit() as state:
        grant = current_grant(state, name)
        require(
            grant.get("decision_ref") == decision and grant.get("status") != "complete",
            "there is no outstanding grant for that owner decision",
        )
        grant["status"] = "revoked"
    return grant


def staged_identity(worktree: Path) -> Object:
    merge_path = Path(
        git(worktree, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD")
    )
    require(merge_path.is_file(), "integration worktree has no staged merge")
    return {
        "base": git(worktree, "rev-parse", "HEAD"),
        "head": merge_path.read_text().strip(),
        "tree": git(worktree, "write-tree"),
    }


def branch_reflog(worktree: Path, branch: Json) -> list[str]:
    return git(worktree, "reflog", "show", "--format=%H", f"refs/heads/{text(branch)}").splitlines()


def validate_worker_path(directory: Path, worktree: Path, grant: Object) -> None:
    expected = {None, str(worktree)}
    require(
        str(worktree) != obj(grant["binding"])["worktree"]
        and not worktree.is_relative_to(directory)
        and not directory.is_relative_to(worktree),
        "worker worktree must be separate from integration and coordinator storage",
    )
    require(
        grant.get("worker_worktree") in expected
        and obj(grant.get("worker_job", {})).get("worktree") in expected,
        "worker worktree differs from the claimed launch",
    )


def retry_bind_job(store: Store, name: str, request: Object) -> Object:
    directory = private_storage(store)
    worktree = Path(text(request.get("worktree"))).resolve()
    job: Object = {"id": text(request.get("job_id"), "host job ID"), "worktree": str(worktree)}
    with store.edit() as state:
        grant = current_grant(state, name)
        require(
            grant.get("status") == "claimed" and grant.get("launch") == request.get("launch"),
            "missing consumed retry grant for this launch",
        )
        snapshot = RetrySnapshot(store, store.dag(), state)
        snapshot.running_unit(name, grant, obj(grant["binding"]), "running")
        validate_worker_path(directory, worktree, grant)
        require(
            "worker_job" not in grant or grant["worker_job"] == job,
            "a different host job is already bound to this launch",
        )
        grant["worker_job"] = job
    return job


def retry_worker(store: Store, name: str, request: Object) -> Object:
    directory = private_storage(store)
    worktree = Path(text(request.get("worktree"))).resolve()
    start = request.get("start") is True
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        snapshot = RetrySnapshot(store, dag, state)
        grant = current_grant(state, name)
        launch = text(request.get("launch"))
        require(
            grant.get("status") == "claimed" and grant.get("launch") == launch,
            "missing consumed retry grant for this launch",
        )
        bound = snapshot.match_grant(grant, name)
        snapshot.frozen_clean(bound)
        unit = snapshot.running_unit(name, grant, bound, "running")
        validate_worker_path(directory, worktree, grant)
        if start:
            require(
                grant.get("worker_worktree") is None and not worktree.exists(),
                "protected worker start was already consumed or its checkout already exists",
            )
            grant["worker_worktree"] = str(worktree)
            store.save_locked(state)
        return unit | {
            "coordinator_directory": str(directory),
            "retry_task": grant["run_task"],
            "worker_worktree": grant.get("worker_worktree"),
        }


def clean_source(worktree: Path) -> bool:
    return not git(worktree, "diff", "--name-only", "--ignore-submodules=none", "--") and not git(
        worktree, "ls-files", "--others", "--exclude-standard"
    )


def receipt_for(state: Object, check_id: str) -> Object:
    receipt = obj(state["checks"]).get(check_id)
    require(isinstance(receipt, dict), f"missing protected check receipt: {check_id}")
    return obj(receipt)


@dataclass(frozen=True)
class RetryCheck:
    unit: str
    launch: str
    stage: str
    worktree: Path

    def identity(self, snapshot: RetrySnapshot, command: str) -> Object:
        from execution_reviews import repo_identity

        grant = current_grant(snapshot.state, self.unit)
        require(
            grant.get("status") in {"claimed", "sealed"} and grant.get("launch") == self.launch,
            "missing consumed retry grant for this check",
        )
        bound = snapshot.match_grant(grant, self.unit)
        unit = snapshot.running_unit(
            self.unit, grant, bound, "running" if self.stage == "candidate" else "done"
        )
        require(
            command == (OSV_COMMAND if self.stage == "osv" else unit.get("verify")),
            "check command differs from the approved command for this stage",
        )
        require(
            str(repo_identity(self.worktree)) == bound["common_dir"]
            and clean_source(self.worktree),
            "check worktree is foreign or has unchecked source changes",
        )
        directory = private_storage(snapshot.store)
        require(
            not self.worktree.is_relative_to(directory)
            and not directory.is_relative_to(self.worktree),
            "check worktree overlaps private coordinator storage",
        )
        frozen = text(bound["frozen"])
        branch = f"refs/heads/{unit['branch']}"
        worker_head = git(self.worktree, "rev-parse", "--verify", branch)
        candidate: Object = {
            "base": frozen,
            "head": worker_head,
            "tree": git(self.worktree, "rev-parse", f"{worker_head}^{{tree}}"),
        }
        require(
            git(self.worktree, "rev-list", "--parents", "-n", "1", worker_head).split()[1:]
            == [frozen],
            "candidate is not a single commit directly on the frozen tip",
        )
        delta = ("diff", "--no-renames", "--name-only", "-z", frozen, worker_head, "--")
        excluded = [f":(exclude,glob){pattern}" for pattern in strings(unit["owns"])]
        require(
            bool(git(self.worktree, *delta)) and not git(self.worktree, *delta, *excluded),
            "repair changes paths outside its approved scope",
        )
        if self.stage == "candidate":
            snapshot.frozen_clean(bound)
            require(
                str(self.worktree) == grant.get("worker_worktree")
                and git(self.worktree, "symbolic-ref", "HEAD") == branch
                and git(self.worktree, "rev-parse", "HEAD") == worker_head
                and git(self.worktree, "write-tree") == candidate["tree"],
                "candidate check requires the clean committed worker tip",
            )
        else:
            require(
                str(self.worktree) == bound["worktree"]
                and worker_head == unit.get("head_commit")
                and staged_identity(self.worktree) == candidate,
                "staged merge differs from the verified candidate tree",
            )
            candidate_id = text(grant.get("candidate_check"), "passing committed candidate receipt")
            checked = receipt_for(snapshot.state, candidate_id)
            validate_check(checked, self, candidate, "candidate", text(unit.get("verify")))
        return candidate


def validate_check(
    checked: Object, check: RetryCheck, identity: Object, stage: str, command: str
) -> None:
    require(
        checked.get("retry_unit") == check.unit
        and checked.get("retry_launch") == check.launch
        and checked.get("retry_stage") == stage
        and checked.get("retry_identity") == identity
        and checked.get("command") == command
        and checked.get("exit_code") == 0
        and checked.get("cacheable") is False
        and checked.get("reused") is False
        and isinstance(checked.get("fingerprint"), str)
        and checked["fingerprint"] == checked.get("after_fingerprint")
        and (stage == "candidate" or checked.get("worktree") == str(check.worktree)),
        f"missing or invalid passing {stage} receipt for this launch and tree",
    )
    log = Path(text(checked.get("log")))
    require(file_hash(log) == checked.get("log_sha256"), f"{stage} check log changed")
    if stage == "osv":
        require(
            checked.get("osv_scan_tree") == identity["tree"],
            "OSV scan tree differs from staged tree",
        )
        require(osv_passed(log), "the all-files OSV hook did not report Passed")


def osv_passed(log: Path) -> bool:
    with log.open(encoding="utf-8", errors="replace") as output:
        return any(re.fullmatch(r"osv-scanner\.{3,}Passed\s*", line) for line in output)


def retry_seal(store: Store, name: str, request: Object) -> Object:
    launch = text(request.get("launch"))
    private_storage(store)
    with store.edit() as state:
        snapshot = RetrySnapshot(store, store.dag(), state)
        grant = current_grant(state, name)
        bound = obj(grant.get("binding"))
        worktree = Path(text(bound.get("worktree")))
        check = RetryCheck(name, launch, "staged", worktree)
        unit = snapshot.unit(name)
        command = text(unit.get("verify"))
        staged = check.identity(snapshot, command)
        check_ids = {
            "candidate": text(request.get("candidate_check")),
            "staged": text(request.get("check")),
            "osv": text(request.get("osv_check")),
        }
        require(
            len(set(check_ids.values())) == 3
            and check_ids["candidate"] == grant.get("candidate_check"),
            "candidate, staged and OSV require three distinct receipts",
        )
        receipts: Object = {}
        for stage, check_id in check_ids.items():
            checked = receipt_for(state, check_id)
            validate_check(
                checked, check, staged, stage, OSV_COMMAND if stage == "osv" else command
            )
            if stage != "candidate":
                from execution_checks import current_retry_fingerprint

                require(
                    current_retry_fingerprint(worktree, checked) == checked["fingerprint"],
                    f"staged inputs differ from the {stage} check fingerprint",
                )
            receipts[stage] = {"id": check_id, "digest": digest(checked)}
        reflog = branch_reflog(worktree, bound["branch"])
        require(bool(reflog) and reflog[0] == staged["base"], "integration reflog is unavailable")
        sealed: Object = {
            "unit_digest": digest(unit),
            "staged": staged,
            "receipts": receipts,
            "reflog_digest": digest(cast(list[Json], reflog)),
        }
        if grant.get("status") == "sealed":
            require(grant.get("verification") == sealed, "sealed verification has changed")
            return sealed
        grant.update({"status": "sealed", "verification": sealed})
    return sealed


@dataclass(frozen=True)
class RetryMerge:
    worktree: Path
    commit: str
    launch: str | None
    approved: bool

    def validate(self, snapshot: RetrySnapshot, unit: Object, grant: Object) -> None:
        name = text(unit.get("id"))
        require(
            grant.get("status") in {"sealed", "complete"}
            and self.launch is not None
            and grant.get("launch") == self.launch
            and unit.get("launch_id") == self.launch,
            "missing consumed retry grant for this verified launch",
        )
        bound = obj(grant.get("binding"))
        require(str(self.worktree) == bound.get("worktree"), "wrong integration worktree")
        owner_decision(snapshot.store, grant, bound)
        verified = obj(grant.get("verification"))
        staged = obj(verified.get("staged"))
        check = RetryCheck(name, self.launch or "", "staged", self.worktree)
        receipts = obj(verified.get("receipts"))
        for stage in ("candidate", "staged", "osv"):
            saved = obj(receipts.get(stage), f"sealed {stage} receipt")
            checked = receipt_for(snapshot.state, text(saved.get("id")))
            require(digest(checked) == saved.get("digest"), f"sealed {stage} receipt changed")
            validate_check(
                checked,
                check,
                staged,
                stage,
                OSV_COMMAND if stage == "osv" else text(unit.get("verify")),
            )
        require(
            git(self.worktree, "rev-list", "--parents", "-n", "1", self.commit).split()[1:]
            == [staged["base"], staged["head"]]
            and git(self.worktree, "rev-parse", f"{self.commit}^{{tree}}") == staged["tree"]
            and git(self.worktree, "rev-parse", f"{staged['head']}^{{tree}}") == staged["tree"],
            "descendant differs from the sealed candidate and staged merge",
        )
        if grant.get("status") == "complete":
            self.validate_replay(snapshot, unit, grant)
            return
        require(self.approved, "the protected merge needs --approved-repair")
        snapshot.match_grant(grant, name)
        status = text(unit.get("status"))
        require(status in {"done", "merged"}, "expected a verified or already concluded retry")
        snapshot.running_unit(name, grant, bound, status)
        require(
            digest(unit | {"status": "done"}) == verified.get("unit_digest"),
            "concluded runtime record differs from the sealed launch",
        )
        reflog = branch_reflog(self.worktree, bound["branch"])
        require(
            git(self.worktree, "rev-parse", "HEAD") == self.commit
            and bool(reflog)
            and reflog[0] == self.commit
            and digest(cast(list[Json], reflog[1:])) == verified["reflog_digest"]
            and not git(self.worktree, "status", "--porcelain", "--untracked-files=all"),
            "descendant differs from the sealed staged merge",
        )

    def validate_replay(self, snapshot: RetrySnapshot, unit: Object, grant: Object) -> None:
        recorded = obj(obj(snapshot.state["merges"]).get(text(unit.get("id"))))
        bound = obj(grant.get("binding"))
        require(
            unit.get("status") == "merged"
            and unit.get("attempts") == bound.get("attempt")
            and unit_digest(unit) == recorded.get("spec_digest")
            and unit.get("head_commit") == recorded.get("unit_head")
            and unit.get("base_commit") == recorded.get("unit_base")
            and self.commit == grant.get("completed_commit") == recorded.get("merge_commit")
            and self.worktree == Path(text(recorded.get("integration_worktree")))
            and self.commit
            in git(self.worktree, "rev-list", "--first-parent", "HEAD").splitlines(),
            "replay differs from the completed retry receipt",
        )
