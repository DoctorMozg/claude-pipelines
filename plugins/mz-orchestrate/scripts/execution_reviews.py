from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import cast

from execution_retry import (
    RetryMerge,
    RetrySnapshot,
    current_grant,
    mark,
    private_storage,
    protected_retry,
)
from execution_size import FileChange, size_alerts
from execution_state import (
    ExecutionError,
    Json,
    Object,
    Store,
    ancestor,
    file_hash,
    git,
    obj,
    strings,
    text,
    unit_digest,
)

# Each unit gets this many repairs after failed group reviews; more needs the out-of-plan gate.
MAX_REVIEW_REPAIRS = 2


def repo_identity(path: Path) -> Path:
    return Path(git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()


def records(state: Object, key: str) -> list[Object]:
    return [obj(value) for value in obj(state[key]).values()]


def changed_paths(worktree: Path, base: str, head: str, paths: list[str]) -> list[str]:
    output = git(
        worktree,
        "--literal-pathspecs",
        "diff",
        "--no-renames",
        "--name-only",
        "-z",
        base,
        head,
        "--",
        *paths,
    )
    return [path for path in output.split("\0") if path]


def unclaim_group(state: Object, group: Object) -> None:
    merges = obj(state["merges"])
    for member in strings(group.get("units")):
        merge = obj(merges.get(member))
        if merge.get("review_group") == group.get("id"):
            merge["review_group"] = None


def merge_valid(unit: Object, merge: Object) -> None:
    worktree = Path(text(merge.get("integration_worktree")))
    if (
        unit.get("status") != "merged"
        or unit_digest(unit) != merge.get("spec_digest")
        or unit.get("head_commit") != merge.get("unit_head")
        or unit.get("base_commit") != merge.get("unit_base")
        or str(Path(text(unit.get("repo"))).resolve()) != merge.get("repo")
        or not ancestor(worktree, text(merge.get("merge_commit")), "HEAD")
    ):
        raise ExecutionError(f"stale merge evidence: {merge.get('unit')}", 3)


def repairs_used(merge: Object) -> int:
    return max(len(strings(merge.get("review_attempts", []))) - 1, 0)


def repairs_allowed(merge: Object) -> int:
    approved = merge.get("approved_repairs", 0)
    return MAX_REVIEW_REPAIRS + (approved if isinstance(approved, int) else 0)


def record_merge(store: Store, name: str, receipt: RetryMerge) -> Object:
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        snapshot = RetrySnapshot(store, dag, state)
        unit = snapshot.unit(name)
        worktree = receipt.worktree.resolve()
        commit = git(worktree, "rev-parse", "--verify", f"{receipt.commit}^{{commit}}")
        receipt = RetryMerge(worktree, commit, receipt.launch, receipt.approved)
        grant = current_grant(state, name)
        protected = protected_retry(state, unit) or receipt.launch is not None
        if protected:
            private_storage(store)
            if receipt.launch is None and grant.get("status") == "complete":
                receipt = RetryMerge(worktree, commit, text(grant.get("launch")), receipt.approved)
            receipt.validate(snapshot, unit, grant)
            if grant.get("status") == "complete":
                return obj(obj(state["merges"])[name])
        merge = build_merge(state, unit, receipt, protected=protected)
        if protected:
            if unit.get("status") == "done":
                mark(store, name, "merged")
            grant.update({"status": "complete", "completed_commit": commit})
        if not protected and merge is obj(state["merges"]).get(name):
            return merge
        obj(state["merges"])[name] = merge
        store.save_locked(state)
        return merge


def build_merge(state: Object, unit: Object, receipt: RetryMerge, *, protected: bool) -> Object:
    name = text(unit.get("id"))
    if unit.get("kind") != "change" or (unit.get("status") != "merged" and not protected):
        raise ExecutionError("only merged change units can record merge evidence")
    worktree, commit = receipt.worktree, receipt.commit
    repo = Path(text(unit.get("repo"))).resolve()
    if repo_identity(repo) != repo_identity(worktree):
        raise ExecutionError("integration worktree belongs to another repository", 3)
    first_parent = git(worktree, "rev-list", "--first-parent", "HEAD").splitlines()
    parent = git(worktree, "rev-parse", f"{commit}^1")
    unit_head = text(unit.get("head_commit"))
    unit_base = text(unit.get("base_commit"))
    parents = git(worktree, "rev-list", "--parents", "-n", "1", commit).split()[1:]
    if (
        commit not in first_parent
        or (unit_head != commit and unit_head not in parents[1:])
        or not ancestor(worktree, unit_head, commit)
        or not ancestor(worktree, unit_base, unit_head)
        or not ancestor(worktree, unit_base, parent)
    ):
        raise ExecutionError("merge/base/head provenance does not match unit", 3)
    recorded = obj(state["merges"]).get(name)
    existing = recorded if isinstance(recorded, dict) else None
    initial_base = unit_base if unit_head == commit else parent
    diff_base = initial_base
    repair_scope: Object = {}
    attempts = [commit]
    approved_repairs = 0
    if existing is not None:
        approved_repairs = repairs_allowed(existing) - MAX_REVIEW_REPAIRS
        diff_base = text(existing.get("parent_commit"))
        previous_commit = text(existing.get("merge_commit"))
        attempts = strings(existing.get("review_attempts", [previous_commit]))
        if previous_commit != commit:
            if previous_commit not in first_parent or not ancestor(
                worktree, previous_commit, parent
            ):
                raise ExecutionError("repair does not descend from the recorded merge", 3)
            attempts = [*attempts, commit]
            if receipt.approved:
                approved_repairs += 1
            if len(attempts) - 1 > MAX_REVIEW_REPAIRS + approved_repairs:
                raise ExecutionError(
                    f"{name} already used its {len(attempts) - 2} review repairs; "
                    "take it to the out-of-plan gate and pass --approved-repair only "
                    "after the user chooses Retry",
                    1,
                )
            previous_scope = obj(existing.get("repair_scope", {}))
            repair_paths = changed_paths(worktree, initial_base, commit, [])
            # Keep paths from earlier attempts even when a repair restores their original bytes.
            scope = sorted(
                set(strings(previous_scope.get("paths", existing.get("paths")))) | set(repair_paths)
            )
            intervening: list[Json] = []
            if scope:
                for revision in git(
                    worktree, "rev-list", "--first-parent", "--reverse", f"{diff_base}..{parent}"
                ).splitlines():
                    if revision not in attempts:
                        overlap = changed_paths(worktree, f"{revision}^1", revision, scope)
                        if overlap:
                            intervening.append(
                                {"commit": revision, "paths": cast(list[Json], overlap)}
                            )
            repair_scope = {
                "repair_base": initial_base,
                "repair_paths": cast(list[Json], repair_paths),
                "paths": cast(list[Json], scope),
                "intervening_merges": intervening,
            }
        else:
            repair_scope = obj(existing.get("repair_scope", {}))
    scope = strings(repair_scope.get("paths", []))
    raw = (
        git(
            worktree,
            "--literal-pathspecs",
            "diff",
            "--no-renames",
            "--numstat",
            "-z",
            diff_base,
            commit,
            "--",
            *scope,
        )
        if scope or not repair_scope
        else ""
    )
    paths: list[str] = []
    changes: list[FileChange] = []
    changed = 0
    risky = unit.get("risk") is True
    risk_parts = {
        "auth",
        "authentication",
        "authorization",
        "security",
        "schema",
        "schemas",
        "migration",
        "migrations",
        "api",
        "apis",
        "interface",
        "interfaces",
        "contract",
        "contracts",
    }
    for line in raw.split("\0"):
        if not line:
            continue
        added, deleted, path = line.split("\t", 2)
        paths.append(path)
        binary = added == "-" or deleted == "-"
        changes.append(
            {
                "path": path,
                "added": 0 if binary else int(added),
                "deleted": 0 if binary else int(deleted),
                "binary": binary,
            }
        )
        changed += 0 if binary else int(added) + int(deleted)
        parts = set(re.split(r"[^a-z0-9]+", path.lower()))
        risky = (
            risky
            or binary
            or bool(parts & risk_parts)
            or Path(path).suffix.lower() in {".sql", ".proto", ".graphql"}
        )
    first_changed = 0
    if existing is not None:
        recorded_first = existing.get("first_changed_lines", existing.get("changed_lines"))
        first_changed = recorded_first if isinstance(recorded_first, int) else 0
    alerts = size_alerts(
        {
            "worktree": worktree,
            "base": diff_base,
            "changes": changes,
            "changed_lines": changed,
            "first_changed_lines": first_changed if repair_scope else 0,
        }
    )
    if alerts:
        logging.warning("unit %s needs a size review: %s", name, "; ".join(alerts))
    merge: Object = {
        "unit": name,
        "repo": str(repo),
        "shipment": text(unit.get("shipment")),
        "integration_worktree": str(worktree),
        "spec_digest": unit_digest(unit),
        "unit_head": unit_head,
        "unit_base": unit_base,
        "merge_commit": commit,
        "parent_commit": diff_base,
        "merge_parent": parent,
        "paths": cast(list[Json], scope if repair_scope else paths),
        "changed_lines": changed,
        "first_changed_lines": first_changed or changed,
        "size_alerts": cast(list[Json], alerts),
        "risky": risky,
        "review_group": None,
    }
    if approved_repairs:
        merge["approved_repairs"] = approved_repairs
    if repair_scope:
        merge["repair_scope"] = repair_scope
    if existing is None or "review_attempts" in existing or repair_scope:
        merge["review_attempts"] = cast(list[Json], attempts)
    for other in records(state, "merges"):
        if (
            other.get("integration_worktree") == str(worktree)
            and other.get("shipment") != merge["shipment"]
        ):
            raise ExecutionError(
                f"worktree {worktree} already holds merges of shipment {other.get('shipment')}, "
                f"not {merge['shipment']}",
                3,
            )
    if existing is not None and existing | {"review_group": None} == merge:
        return existing
    if existing is not None and not protected:
        for group in records(state, "groups"):
            if name in strings(group.get("units")):
                if group.get("outcome") != "superseded":
                    group["previous_outcome"] = group.get("outcome", group.get("status"))
                    group["outcome"] = "superseded"
                group["status"] = "failed"
                group["evidence"] = None
                unclaim_group(state, group)
    return merge


def group_create(store: Store, repo: Path | None, worktree: Path | None, snapshot: Path) -> Object:
    if (repo is None) == (worktree is None):
        raise ExecutionError("group needs exactly one of --repo or --worktree")
    snapshot = snapshot.absolute()
    if snapshot.exists() or snapshot.is_symlink():
        raise ExecutionError("review snapshot path already exists")
    with store.edit() as state:
        candidates = [
            value
            for value in records(state, "merges")
            if value.get("review_group") is None
            and (
                value.get("integration_worktree") == str(worktree.resolve())
                if worktree is not None
                else value.get("repo") == str(cast(Path, repo).resolve())
            )
        ]
        if not candidates:
            raise ExecutionError("no ungrouped merge evidence", 4)
        # One group never spans shipments: pin to the first candidate's integration worktree.
        pinned = text(candidates[0].get("integration_worktree"))
        candidates = [item for item in candidates if item.get("integration_worktree") == pinned]
        repo = Path(text(candidates[0].get("repo")))
        worktree = Path(pinned)
        history = git(worktree, "rev-list", "--first-parent", "--reverse", "HEAD").splitlines()
        positions = {sha: index for index, sha in enumerate(history)}
        for candidate in candidates:
            merge_valid(store.unit(text(candidate.get("unit"))), candidate)
        candidates.sort(key=lambda item: positions.get(text(item.get("merge_commit")), -1))
        selected: list[Object] = []
        count = 0
        frontier = strings(store.unit(text(candidates[0].get("unit"))).get("depends_on", []))
        for candidate in candidates:
            size = candidate.get("changed_lines")
            if not isinstance(size, int):
                raise ExecutionError("invalid merge line count")
            if selected and (
                len(selected) >= 3
                or count + size > 400
                or candidate.get("risky") is True
                or selected[-1].get("risky") is True
                or candidate.get("repair_scope") is not None
                or candidate.get("parent_commit") != selected[-1].get("merge_commit")
                or strings(store.unit(text(candidate.get("unit"))).get("depends_on", []))
                != frontier
            ):
                break
            selected.append(candidate)
            count += size
            if (
                candidate.get("risky") is True
                or size > 400
                or candidate.get("repair_scope") is not None
            ):
                break
        groups = obj(state["groups"])
        name = f"review-{len(groups) + 1:04d}"
        head = text(selected[-1].get("merge_commit"))
        git(repo, "worktree", "add", "--detach", str(snapshot), head)
        group: Object = {
            "id": name,
            "repo": str(repo),
            "shipment": candidates[0].get("shipment"),
            "integration_worktree": str(worktree),
            "base": selected[0]["parent_commit"],
            "head": head,
            "units": [item["unit"] for item in selected],
            "unit_digests": {text(item.get("unit")): item["spec_digest"] for item in selected},
            "paths": cast(
                list[Json], sorted({path for item in selected for path in strings(item["paths"])})
            ),
            "changed_lines": count,
            "snapshot_path": str(snapshot),
            "snapshot_tree": git(snapshot, "rev-parse", "HEAD^{tree}"),
            "status": "pending",
            "evidence": None,
        }
        if "repair_scope" in selected[0]:
            group["repair_scope"] = selected[0]["repair_scope"]
        oversized = {
            text(item.get("unit")): item["size_alerts"]
            for item in selected
            if strings(item.get("size_alerts", []))
        }
        if oversized:
            group["size_alerts"] = cast(Json, oversized)
        groups[name] = group
        for item in selected:
            item["review_group"] = name
    return group


def group_valid(units: dict[str, Object], state: Object, group: Object) -> None:
    merges = obj(state["merges"])
    for name in strings(group.get("units")):
        merge = obj(merges.get(name))
        merge_valid(obj(units.get(name)), merge)
        if merge.get("review_group") != group.get("id") or obj(group.get("unit_digests")).get(
            name
        ) != merge.get("spec_digest"):
            raise ExecutionError("group membership changed", 3)
    snapshot_valid(group)


def snapshot_valid(group: Object) -> None:
    snapshot = Path(text(group.get("snapshot_path")))
    if (
        git(snapshot, "rev-parse", "HEAD") != group.get("head")
        or git(snapshot, "rev-parse", "HEAD^{tree}") != group.get("snapshot_tree")
        or git(snapshot, "status", "--porcelain", "--untracked-files=all")
    ):
        raise ExecutionError("review snapshot was changed", 3)


def group_review_isolation() -> str:
    if os.environ.get("MZ_ORCHESTRATE_GROUP_REVIEW_ISOLATION", "optional") == "optional":
        return "optional"
    return "required"


def design_batch_valid(batch: Object, units: list[str], artifacts: set[Path]) -> None:
    if len(units) < 2 or set(batch) != set(units):
        raise ExecutionError("batched design evidence must cover every group member", 4)
    used: set[Path] = set()
    for unit in units:
        files = obj(batch[unit], "batched design member")
        questions = Path(text(files.get("questions"))).resolve()
        if questions not in artifacts:
            raise ExecutionError(f"batched questions unavailable for {unit}", 4)
        with questions.open("r", encoding="utf-8", errors="replace") as source:
            content = source.read(4097)
        body = [line.strip() for line in content.splitlines() if line.strip()]
        if body and body[0].startswith("# "):
            body.pop(0)
        required = {"questions"}
        if len(content) > 4096 or body != ["No questions."]:
            required |= {"answers", "grades"}
        if set(files) != required:
            raise ExecutionError(f"incomplete batched design evidence for {unit}", 4)
        member = {Path(text(value)).resolve() for value in files.values()}
        if len(member) != len(files) or not member <= artifacts or member & used:
            raise ExecutionError(f"batched design artifacts are missing or shared for {unit}", 4)
        used.update(member)
    if not artifacts - used:
        raise ExecutionError("batched review is missing its code review artifact", 4)


def review_artifacts_valid(group: Object, evidence: Object) -> set[Path]:
    for key in ("base", "head", "units", "repair_scope"):
        if evidence.get(key) != group.get(key):
            raise ExecutionError(f"review evidence {key} does not match snapshot", 3)
    if evidence.get("group") != group.get("id"):
        raise ExecutionError("review evidence names another group", 3)
    isolation = evidence.get("isolation")
    if isolation != "qualified" and not (
        isolation == "unqualified" and group_review_isolation() == "optional"
    ):
        raise ExecutionError("required review isolation unavailable", 4)
    required = {"code", "design"}
    skipped = evidence.get("design_skipped")
    # A repair that changed no interface is checked by code review alone.
    if group.get("repair_scope") is not None and isinstance(skipped, str) and skipped.strip():
        required = {"code"}
    if not required.issubset(strings(evidence.get("roles", []))) or set(
        strings(evidence.get("coverage", []))
    ) != set(strings(group.get("units"))):
        raise ExecutionError("required review roles or per-unit coverage unavailable", 4)
    artifacts = evidence.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise ExecutionError("required review artifacts unavailable", 4)
    artifact_paths: set[Path] = set()
    for value in artifacts:
        artifact = obj(value)
        path = Path(text(artifact.get("path")))
        if file_hash(path) != artifact.get("sha256"):
            raise ExecutionError("review artifact has changed", 3)
        artifact_paths.add(path.resolve())
    if "design_batch" in evidence:
        design_batch_valid(
            obj(evidence["design_batch"]), strings(group.get("units")), artifact_paths
        )
    return artifact_paths


def evidence_valid(group: Object, evidence: Object) -> None:
    artifact_paths = review_artifacts_valid(group, evidence)
    if evidence.get("verdict") != "PASS":
        if evidence.get("verdict") == "FAIL":
            raise ExecutionError("review failed", 1)
        raise ExecutionError("invalid review verdict")
    oversized = obj(group.get("size_alerts", {}))
    if oversized:
        size_review = obj(evidence.get("size_review", {}), "size_review")
        for unit in oversized:
            report = size_review.get(unit)
            if not isinstance(report, str) or Path(report).resolve() not in artifact_paths:
                raise ExecutionError(f"oversized unit {unit} needs its size review artifact", 4)


def review_result(store: Store, name: str, evidence: Object) -> Object:
    error: ExecutionError | None = None
    with store.locked():
        state = store.read()
        group = obj(obj(state["groups"]).get(name), "group")
        if not all(
            obj(obj(state["merges"]).get(member)).get("review_group") == name
            for member in strings(group.get("units"))
        ):
            raise ExecutionError(f"review group {name} no longer holds its claims", 3)
        if group.get("status") == "passed" and group.get("evidence") == evidence:
            group_valid(store.units(), state, group)
            evidence_valid(group, evidence)
            return group
        try:
            group_valid(store.units(), state, group)
            evidence_valid(group, evidence)
        except ExecutionError as failure:
            error = failure
            group["status"] = "unavailable" if failure.code == 4 else "failed"
            group["outcome"] = "failed" if failure.code == 1 else "invalid_evidence"
            # `evidence` holds only passing evidence; the rejected submission stays on record.
            group["evidence"] = None
            group["failed_evidence"] = evidence
            group["failure"] = str(failure)
            if failure.code == 1:
                unclaim_group(state, group)
                merges = obj(state["merges"])
                left = ", ".join(
                    f"{unit}={repairs_allowed(merge) - repairs_used(merge)}"
                    for unit in strings(group.get("units"))
                    for merge in [obj(merges.get(unit))]
                )
                error = ExecutionError(
                    f"{failure}; repairs left: {left} (0 means the out-of-plan gate)", 1
                )
        else:
            group["status"] = "passed"
            group["outcome"] = "passed"
            group["evidence"] = evidence
            group.pop("failed_evidence", None)
            group.pop("failure", None)
        store.save_locked(state)
    if error:
        raise error
    if evidence.get("isolation") == "unqualified":
        logging.warning("review group %s passed with unqualified isolation", name)
    return group


def deferrals_valid(deferred: Json) -> list[Json]:
    if not isinstance(deferred, list) or not deferred:
        raise ExecutionError("deferral needs at least one finding")
    for value in deferred:
        item = obj(value, "deferred finding")
        for key in ("key", "reason"):
            if not isinstance(item.get(key), str) or not text(item.get(key)).strip():
                raise ExecutionError(f"deferred finding needs a nonempty {key}")
    return deferred


def review_defer(store: Store, name: str, request: Object) -> Object:
    """Pass a group that failed only on findings the user chose to defer."""
    items = deferrals_valid(request.get("deferred"))
    with store.locked():
        state = store.read()
        group = obj(obj(state["groups"]).get(name), "group")
        if group.get("status") != "failed" or group.get("failure") != "review failed":
            raise ExecutionError(f"review group {name} did not fail on findings", 3)
        merges = obj(state["merges"])
        for member in strings(group.get("units")):
            merge = obj(merges.get(member))
            if merge.get("review_group") is not None:
                raise ExecutionError(f"{member} is already claimed by another review group", 3)
            # A repair merged since the failure is not what the deferred findings were about.
            if not ancestor(
                Path(text(group.get("snapshot_path"))),
                text(merge.get("merge_commit")),
                text(group.get("head")),
            ):
                raise ExecutionError(f"{member} changed since review group {name} failed", 3)
            merge["review_group"] = name
        passing = obj(group.get("failed_evidence"), "failed evidence") | {
            "verdict": "PASS",
            "deferred": items,
            "deferred_by": "user",
        }
        # Same snapshot, artifacts and size reports as the failed review; only the verdict differs.
        group_valid(store.units(), state, group)
        evidence_valid(group, passing)
        group["status"] = "passed"
        group["evidence"] = passing
        group.pop("failed_evidence", None)
        group.pop("failure", None)
        store.save_locked(state)
    logging.info("review group %s passed with %d user-deferred findings", name, len(items))
    return group


def ready(
    store: Store,
    dag: Object | None = None,
    state: Object | None = None,
    *,
    retry_unit: str | None = None,
) -> list[Json]:
    from execution_retry import pending_retry

    if dag is None:
        dag = store.dag()
    if state is None:
        state = store.read(dag)
    units = store.units(dag)
    valid_merges: set[str] = set()
    passed_units: set[str] = set()
    diagnostic_count = 0

    def diagnose(error: ExecutionError) -> None:
        nonlocal diagnostic_count
        if diagnostic_count < 20:
            logging.warning("review readiness excludes stale evidence: %s", str(error)[:1000])
        diagnostic_count += 1

    for merge in records(state, "merges"):
        try:
            merge_valid(obj(units.get(text(merge.get("unit")))), merge)
            valid_merges.add(text(merge.get("unit")))
        except ExecutionError as error:
            diagnose(error)
    for group in records(state, "groups"):
        if group.get("status") == "passed":
            try:
                group_valid(units, state, group)
                evidence_valid(group, obj(group.get("evidence")))
                passed_units.update(set(strings(group.get("units"))) & valid_merges)
            except ExecutionError as error:
                diagnose(error)
    result = subprocess.run(
        ["bash", str(Path(__file__).with_name("dag.sh")), "-", "ready"],
        input=json.dumps(dag),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise ExecutionError(f"DAG readiness failed: {result.stderr[-1500:]}")
    merges = obj(state["merges"])
    candidates: list[Json] = [units[name] for name in result.stdout.splitlines() if name]
    eligible: list[Json] = []
    for value in candidates:
        unit = obj(value)
        candidate = text(unit.get("id"))
        dependencies = strings(unit.get("depends_on", []))
        change_dependencies = [name for name in dependencies if units[name].get("kind") == "change"]
        if not all(name in passed_units for name in change_dependencies):
            continue
        authorized_receipt = None
        if protected_retry(state, unit):
            if candidate != retry_unit:
                continue
            try:
                authorized_receipt = pending_retry(store, dag, state, candidate)
            except (ExecutionError, OSError) as error:
                diagnose(ExecutionError(str(error)))
                continue
        blocked = False
        for name in change_dependencies:
            dependency = obj(merges[name])
            worktree = Path(text(dependency.get("integration_worktree")))
            for key, later_value in merges.items():
                later = obj(later_value)
                if key == candidate and later is authorized_receipt:
                    continue
                if (
                    later.get("integration_worktree") != dependency.get("integration_worktree")
                    or text(later.get("unit")) in passed_units
                ):
                    continue
                if ancestor(
                    worktree, text(dependency.get("merge_commit")), text(later.get("merge_commit"))
                ) and set(strings(dependency["paths"])) & set(strings(later["paths"])):
                    blocked = True
        if not blocked and all(
            synced_with_parents(dag, unit, units[name], obj(merges[name]))
            for name in change_dependencies
        ):
            eligible.append(value)
    return eligible


def shipment_branch(dag: Object, shipment: str) -> str:
    for value in cast(list[Json], dag.get("shipments", [])):
        record = obj(value)
        if record.get("id") == shipment:
            branch = record.get("branch")
            return (
                branch
                if isinstance(branch, str) and branch
                else (f"orchestrate/{text(dag.get('task'))}/{shipment}")
            )
    raise ExecutionError(f"unknown shipment: {shipment}")


def synced_with_parents(dag: Object, unit: Object, dependency: Object, merge: Object) -> bool:
    """A dependent needs its own shipment's branch to hold an ancestor shipment's merge."""
    own, parent = text(unit.get("shipment")), text(dependency.get("shipment"))
    if own == parent:
        return True
    branch = shipment_branch(dag, own)
    repo = Path(text(merge.get("repo")))
    exists = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
        capture_output=True,
        check=False,
    )
    # A branch that doesn't exist yet is created from the parent tip at first dispatch.
    if exists.returncode or ancestor(repo, text(merge.get("merge_commit")), f"refs/heads/{branch}"):
        return True
    logging.warning(
        "unit %s not ready: parent shipment %s not merged into %s yet",
        unit.get("id"),
        parent,
        branch,
    )
    return False
