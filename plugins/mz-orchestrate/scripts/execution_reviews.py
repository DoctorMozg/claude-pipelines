from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from execution_budget import summarize_review_group_budgets_from_state
from execution_findings import maybe_sync_finding_artifacts, record_user_deferrals
from execution_gates import withheld_by_gates
from execution_repairs import (
    FAMILY_REPAIR_CAP,
    blocked_families,
    record_invalid_evidence,
    record_repair_merge,
    record_review_failure,
)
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
REVIEW_DISPOSITIONS = ("accepted", "accepted_with_deferrals", "repair_required", "blocked")
RAW_VERDICTS = ("PASS", "FAIL", "INCOMPLETE", "UNKNOWN")
ALLOWED_GROUP_ROLES = frozenset({"code", "design", "size"})


def classify_group_record(group: Mapping[str, Any]) -> dict[str, Any]:
    """Classify any group record, preserving unknown historical data and legacy review-defer."""
    status = str(group.get("status") or "pending")
    outcome = group.get("outcome")
    superseded = outcome == "superseded" or group.get("superseded") is True
    evidence = group.get("evidence") if isinstance(group.get("evidence"), dict) else None
    failed_ev = (
        group.get("failed_evidence") if isinstance(group.get("failed_evidence"), dict) else None
    )
    superseded_ev = (
        group.get("superseded_evidence")
        if isinstance(group.get("superseded_evidence"), dict)
        else None
    )
    explicit_disp = group.get("disposition")
    explicit_raw = group.get("raw_verdict")

    if status == "passed" and evidence is not None:
        effective_outcome = "passed"
    elif isinstance(outcome, str) and outcome:
        effective_outcome = outcome
    elif status == "pending":
        effective_outcome = "pending"
    else:
        effective_outcome = "unknown"

    if isinstance(explicit_disp, str) and explicit_disp in (
        *REVIEW_DISPOSITIONS,
        "pending",
        "unknown",
    ):
        disposition = explicit_disp
    elif status == "pending" and outcome is None and evidence is None and failed_ev is None:
        disposition = "pending"
    elif status == "passed" and evidence is not None:
        has_def = bool(evidence.get("deferred")) or bool(evidence.get("deferred_by"))
        if evidence.get("disposition") == "accepted_with_deferrals" or has_def:
            disposition = "accepted_with_deferrals"
        elif evidence.get("verdict") == "PASS":
            disposition = "accepted"
        else:
            disposition = "unknown"
    elif status == "unavailable" or outcome == "invalid_evidence":
        disposition = "blocked"
    elif outcome == "failed" or group.get("failure") == "review failed":
        disposition = "repair_required"
    elif superseded:
        prev_disp = group.get("previous_disposition")
        prev_out = group.get("previous_outcome")
        if isinstance(prev_disp, str) and prev_disp in (*REVIEW_DISPOSITIONS, "unknown"):
            disposition = prev_disp
        elif prev_out == "failed" or group.get("failure") == "review failed":
            disposition = "repair_required"
        elif prev_out == "invalid_evidence":
            disposition = "blocked"
        elif prev_out == "passed":
            if superseded_ev is not None and (
                superseded_ev.get("deferred") or superseded_ev.get("deferred_by")
            ):
                disposition = "accepted_with_deferrals"
            else:
                disposition = "accepted"
        else:
            disposition = "unknown"
    else:
        disposition = "unknown"

    raw_verdict: str | None
    if isinstance(explicit_raw, str) and explicit_raw:
        raw_verdict = explicit_raw
    elif disposition == "pending":
        raw_verdict = None
    elif evidence is not None:
        ev_raw = evidence.get("raw_verdict")
        if isinstance(ev_raw, str) and ev_raw:
            raw_verdict = ev_raw
        elif evidence.get("deferred_by") == "user":
            raw_verdict = "FAIL"
        elif isinstance(evidence.get("verdict"), str) and evidence["verdict"]:
            raw_verdict = str(evidence["verdict"])
        else:
            raw_verdict = "unknown"
    elif failed_ev is not None:
        fev_raw = failed_ev.get("raw_verdict") or failed_ev.get("verdict")
        raw_verdict = str(fev_raw) if isinstance(fev_raw, str) and fev_raw else "unknown"
    elif superseded_ev is not None:
        sev_raw = superseded_ev.get("raw_verdict") or superseded_ev.get("verdict")
        raw_verdict = str(sev_raw) if isinstance(sev_raw, str) and sev_raw else "unknown"
    else:
        raw_verdict = "unknown"

    return {
        "status": status,
        "effective_outcome": effective_outcome,
        "disposition": disposition,
        "raw_verdict": raw_verdict,
        "superseded": superseded,
    }


def _append_evidence_history(group: Object, entry: Object) -> None:
    existing = group.get("evidence_history")
    history_list: list[Json] = list(existing) if isinstance(existing, list) else []
    history_list.append(entry)
    group["evidence_history"] = history_list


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
        existing_val = obj(state["merges"]).get(name)
        existing_merge = obj(existing_val) if isinstance(existing_val, dict) else None
        if not protected and (
            existing_merge is None or existing_merge.get("merge_commit") != commit
        ):
            from execution_reconcile import has_adaptive_features, reconcile_unit

            if has_adaptive_features(dag, state):
                records_by_unit = obj(obj(state.get("reconcile", {})).get("units", {}))
                pre_check = obj(records_by_unit.get(name, {}))
                if pre_check.get("needs_pre_merge_check") is True:
                    raise ExecutionError(
                        f"unit {name} requires passing pre_integration reconcile"
                        " before record-merge",
                        1,
                    )
                # The candidate may intentionally change the interface it consumed from its parent.
                if not (
                    pre_check.get("checked_stage") == "pre_integration"
                    and pre_check.get("can_integrate") is True
                    and pre_check.get("candidate_head") == unit.get("head_commit")
                    and pre_check.get("spec_digest") == unit_digest(unit)
                    and pre_check.get("checked_revision")
                    == git(worktree, "rev-parse", f"{commit}^1")
                ):
                    pre_check = reconcile_unit(
                        store, dag, state, unit, stage="pre_integration", worktree=worktree
                    )
                if pre_check.get("can_integrate") is not True:
                    store.save_locked(state)
                    raise ExecutionError(
                        f"pre-integration check failed for {name}: {pre_check.get('freshness')}",
                        1,
                    )
        merge = build_merge(state, unit, receipt, protected=protected)
        if protected:
            if unit.get("status") == "done":
                mark(store, name, "merged")
            grant.update({"status": "complete", "completed_commit": commit})
        if not protected and merge is obj(state["merges"]).get(name):
            return merge
        record_repair_merge(
            state,
            dag,
            unit=unit,
            existing_merge=existing_merge,
            new_merge=merge,
            approved=receipt.approved or protected,
        )
        obj(state["merges"])[name] = merge
        if not protected:
            from execution_reconcile import has_adaptive_features, propagate_contract_changes

            if has_adaptive_features(dag, state):
                propagate_contract_changes(store, dag, state, source_unit=name, worktree=worktree)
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
            capped = blocked_families(state, [name])
            if capped and not receipt.approved and unit_digest(unit) == existing.get("spec_digest"):
                raise ExecutionError(
                    f"repair_blocked: family_cap for {', '.join(capped)}; {name} already failed "
                    f"{FAMILY_REPAIR_CAP} repairs of it. Take it to the out-of-plan gate: "
                    "Defer the remaining variants or Re-plan the unit",
                    1,
                )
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
    risky = unit.get("risk") is True or unit.get("risk") == "high"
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
                classified = classify_group_record(group)
                if group.get("outcome") != "superseded":
                    prev_out = classified["effective_outcome"]
                    if prev_out == "unknown":
                        prev_out = group.get("outcome", group.get("status"))
                    group["previous_outcome"] = prev_out
                    group["previous_disposition"] = classified["disposition"]
                    group["previous_raw_verdict"] = classified["raw_verdict"]
                    group["outcome"] = "superseded"
                    group["superseded"] = True
                if group.get("evidence") is not None:
                    group["superseded_evidence"] = group["evidence"]
                    _append_evidence_history(
                        group,
                        {
                            "event": "superseded",
                            "status": group.get("status"),
                            "outcome": group.get("previous_outcome"),
                            "disposition": group.get("previous_disposition"),
                            "raw_verdict": group.get("previous_raw_verdict"),
                            "evidence": group["evidence"],
                        },
                    )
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
            "disposition": "pending",
            "raw_verdict": None,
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


def repair_review_roles(group: Object, evidence: Object) -> set[str]:
    """Roles a repair-group review must carry; a repair is checked by code review alone."""
    # Size findings are checked through the size_review artifacts, not a role.
    changed = evidence.get("interface_changed") is True or evidence.get("design_changed") is True
    roles = set(strings(evidence.get("roles", [])))
    if changed:
        reason = evidence.get("design_reason")
        if not isinstance(reason, str) or not reason.strip() or "\n" in reason.strip():
            raise ExecutionError(
                "interface_changed/design_changed needs a one-line design_reason", 4
            )
        return {"code", "design"}
    if "design" in roles or "design_batch" in evidence:
        raise ExecutionError(
            "design review is refused on a repair group unless interface_changed or "
            "design_changed is true with a design_reason",
            4,
        )
    return {"code"}


def repair_reviewed_paths_valid(group: Object, evidence: Object) -> None:
    reviewed = evidence.get("reviewed_paths")
    if reviewed is None:
        return
    allowed = set(strings(obj(group.get("repair_scope")).get("repair_paths", [])))
    allowed |= set(strings(evidence.get("affected_callers", [])))
    extra = sorted(set(strings(reviewed)) - allowed)
    if extra:
        raise ExecutionError(
            f"repair review covers paths beyond the repair: {', '.join(extra)}; "
            "review only repair_paths and named affected_callers",
            4,
        )


def review_artifacts_valid(group: Object, evidence: Object) -> set[Path]:
    if group.get("repair_scope") is not None and "repair_scope" not in evidence:
        evidence["repair_scope"] = group["repair_scope"]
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
    if (
        isinstance(skipped, str)
        and skipped.strip()
        and (evidence.get("interface_changed") is True or evidence.get("design_changed") is True)
    ):
        raise ExecutionError("design review cannot be skipped when interface or design changed", 4)
    submitted_roles = strings(evidence.get("roles", []))
    unknown_roles = sorted(set(submitted_roles) - ALLOWED_GROUP_ROLES)
    if unknown_roles:
        raise ExecutionError(f"unsupported review role(s): {', '.join(unknown_roles)}", 4)
    if group.get("repair_scope") is not None:
        repair_reviewed_paths_valid(group, evidence)
        required = repair_review_roles(group, evidence)
    if not required.issubset(submitted_roles) or set(strings(evidence.get("coverage", []))) != set(
        strings(group.get("units"))
    ):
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
    raw = evidence.get("raw_verdict")
    if raw is not None and (not isinstance(raw, str) or raw not in RAW_VERDICTS):
        raise ExecutionError("invalid raw_verdict")
    disp = evidence.get("disposition")
    if disp is not None and (not isinstance(disp, str) or disp not in REVIEW_DISPOSITIONS):
        raise ExecutionError("invalid review disposition")
    if "deferred" in evidence and evidence["deferred"] is not None:
        deferrals_valid(evidence["deferred"])
    if disp == "accepted_with_deferrals" and not evidence.get("deferred"):
        raise ExecutionError("accepted_with_deferrals requires deferred findings")
    if evidence.get("verdict") != "PASS":
        if evidence.get("verdict") == "FAIL":
            raise ExecutionError("review failed", 1)
        raise ExecutionError("invalid review verdict")
    if disp in {"repair_required", "blocked"}:
        raise ExecutionError("passing review cannot carry a failing disposition")
    oversized = obj(group.get("size_alerts", {}))
    if oversized:
        size_review = obj(evidence.get("size_review", {}), "size_review")
        for unit in oversized:
            report = size_review.get(unit)
            if not isinstance(report, str) or Path(report).resolve() not in artifact_paths:
                raise ExecutionError(f"oversized unit {unit} needs its size review artifact", 4)


def _archive_prior_failure(group: Object, event: str) -> None:
    if group.get("failed_evidence") is not None or group.get("failure") is not None:
        classified = classify_group_record(group)
        _append_evidence_history(
            group,
            {
                "event": event,
                "status": group.get("status"),
                "outcome": group.get("outcome"),
                "disposition": classified["disposition"],
                "raw_verdict": classified["raw_verdict"],
                "evidence": group.get("failed_evidence"),
                "failure": group.get("failure"),
            },
        )


def review_result(store: Store, name: str, evidence: Object) -> Object:
    error: ExecutionError | None = None
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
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
        budget_summary = summarize_review_group_budgets_from_state(
            state, name, state_path=store.state_path
        )
        has_budget_entries = int(cast(int, budget_summary["reviewer_count"])) > 0
        if has_budget_entries:
            group["review_budgets"] = budget_summary
        try:
            group_valid(store.units(), state, group)
            evidence_valid(group, evidence)
            if has_budget_entries and budget_summary.get("all_coverage_complete") is False:
                inc_raw = budget_summary.get("incomplete_coverage_reviewers")
                inc_list = [str(x) for x in inc_raw] if isinstance(inc_raw, list) else []
                raise ExecutionError(
                    f"incomplete reviewer coverage under time budget: {', '.join(inc_list)}",
                    4,
                )
        except ExecutionError as failure:
            error = failure
            _archive_prior_failure(group, "prior_failed")
            ev_raw = evidence.get("raw_verdict")
            ev_verdict = evidence.get("verdict")
            group["status"] = "unavailable" if failure.code == 4 else "failed"
            group["outcome"] = "failed" if failure.code == 1 else "invalid_evidence"
            group["disposition"] = "repair_required" if failure.code == 1 else "blocked"
            if failure.code == 1:
                group["raw_verdict"] = (
                    ev_raw if isinstance(ev_raw, str) and ev_raw in RAW_VERDICTS else "FAIL"
                )
            else:
                group["raw_verdict"] = (
                    ev_raw
                    if isinstance(ev_raw, str) and ev_raw in {"INCOMPLETE", "UNKNOWN"}
                    else ("FAIL" if ev_verdict == "FAIL" and failure.code != 4 else "INCOMPLETE")
                )
            # `evidence` holds only passing evidence; the rejected submission stays on record.
            group["evidence"] = None
            group["failed_evidence"] = evidence
            group["failure"] = str(failure)
            if failure.code == 1:
                unclaim_group(state, group)
                escalations = record_review_failure(
                    state,
                    dag,
                    round_id=name,
                    shipment=str(group.get("shipment") or ""),
                    units=strings(group.get("units")),
                    evidence=evidence,
                )
                merges = obj(state["merges"])
                left = ", ".join(
                    f"{unit}={repairs_allowed(merge) - repairs_used(merge)}"
                    for unit in strings(group.get("units"))
                    for merge in [obj(merges.get(unit))]
                )
                capped = blocked_families(state, strings(group.get("units")))
                if capped:
                    group["repair_blocked"] = "family_cap"
                    group["blocked_families"] = cast(list[Json], capped)
                    failure = ExecutionError(
                        f"{failure}; repair_blocked: family_cap for {', '.join(capped)}", 1
                    )
                esc_suffix = f"; escalations: {', '.join(escalations)}" if escalations else ""
                error = ExecutionError(
                    f"{failure}; repairs left: {left} (0 means the out-of-plan gate){esc_suffix}",
                    1,
                )
            else:
                record_invalid_evidence(
                    state,
                    dag,
                    round_id=name,
                    shipment=str(group.get("shipment") or ""),
                    units=strings(group.get("units")),
                    reason=str(failure),
                )
        else:
            _archive_prior_failure(group, "recovered_after_failure")
            has_deferrals = bool(evidence.get("deferred")) or (
                evidence.get("disposition") == "accepted_with_deferrals"
            )
            ev_raw = evidence.get("raw_verdict")
            group["status"] = "passed"
            group["outcome"] = "passed"
            group["disposition"] = "accepted_with_deferrals" if has_deferrals else "accepted"
            group["raw_verdict"] = (
                ev_raw if isinstance(ev_raw, str) and ev_raw in RAW_VERDICTS else "PASS"
            )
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
        dag = store.dag()
        state = store.read(dag)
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
        failed_ev = obj(group.get("failed_evidence"), "failed evidence")
        orig_raw_val = failed_ev.get("raw_verdict") or failed_ev.get("verdict")
        orig_raw = (
            str(orig_raw_val)
            if isinstance(orig_raw_val, str) and orig_raw_val in RAW_VERDICTS
            else "FAIL"
        )
        passing = failed_ev | {
            "raw_verdict": orig_raw,
            "verdict": "PASS",
            "disposition": "accepted_with_deferrals",
            "deferred": items,
            "deferred_by": "user",
        }
        # Same snapshot, artifacts and size reports as the failed review; only the verdict differs.
        group_valid(store.units(), state, group)
        evidence_valid(group, passing)
        _archive_prior_failure(group, "deferred_by_user")
        group["status"] = "passed"
        group["outcome"] = "passed"
        group["raw_verdict"] = orig_raw
        group["disposition"] = "accepted_with_deferrals"
        group["evidence"] = passing
        group.pop("failed_evidence", None)
        group.pop("failure", None)
        record_user_deferrals(
            state,
            group_id=name,
            shipment=str(group.get("shipment") or ""),
            units=strings(group.get("units", [])),
            deferred=items,
        )
        store.save_locked(state)
        maybe_sync_finding_artifacts(store, dag, state, request)
    logging.info("review group %s passed with %d user-deferred findings", name, len(items))
    return group


def validated_passed_change_units(
    units: dict[str, Object],
    state: Object,
    *,
    log_diagnostics: bool = False,
) -> tuple[set[str], set[str]]:
    valid_merges: set[str] = set()
    passed_units: set[str] = set()
    diagnostic_count = 0

    def diagnose(error: ExecutionError) -> None:
        nonlocal diagnostic_count
        if log_diagnostics and diagnostic_count < 20:
            logging.warning("review readiness excludes stale evidence: %s", str(error)[:1000])
        diagnostic_count += 1

    for merge in records(state, "merges"):
        uid_raw = merge.get("unit")
        if not isinstance(uid_raw, str) or uid_raw not in units:
            continue
        try:
            merge_valid(obj(units.get(uid_raw)), merge)
            valid_merges.add(uid_raw)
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
    return valid_merges, passed_units


def ready(
    store: Store,
    dag: Object | None = None,
    state: Object | None = None,
    *,
    retry_unit: str | None = None,
) -> list[Json]:
    from execution_reconcile import filter_and_serialize_ready_candidates

    top_level = dag is None and state is None
    if top_level:
        with store.locked():
            loaded_dag = store.dag()
            loaded_state = store.read(loaded_dag)
            eligible_top, prot_fence = _compute_ready_raw(
                store, loaded_dag, loaded_state, retry_unit=retry_unit
            )
            filtered, _held, mutated = filter_and_serialize_ready_candidates(
                store,
                loaded_dag,
                loaded_state,
                eligible_top,
                has_protected_exclusive_fence=prot_fence,
            )
            if mutated:
                store.save_locked(loaded_state)
            return filtered

    if dag is None:
        dag = store.dag()
    if state is None:
        state = store.read(dag)
    raw_eligible, prot_fence_inline = _compute_ready_raw(store, dag, state, retry_unit=retry_unit)
    filtered_inline, _held_inline, _ = filter_and_serialize_ready_candidates(
        store,
        dag,
        state,
        raw_eligible,
        has_protected_exclusive_fence=prot_fence_inline,
    )
    return filtered_inline


def ready_command(
    store: Store,
    *,
    retry_unit: str | None = None,
    include_held: bool = False,
    auto_refresh: bool = False,
    worktree: Path | None = None,
) -> Json:
    from execution_reconcile import (
        controlled_refresh,
        filter_and_serialize_ready_candidates,
        has_active_protected_retry_grant,
    )

    with store.locked():
        loaded_dag = store.dag()
        loaded_state = store.read(loaded_dag)
        eligible_top, prot_fence = _compute_ready_raw(
            store, loaded_dag, loaded_state, retry_unit=retry_unit
        )
        filtered, held, mutated = filter_and_serialize_ready_candidates(
            store,
            loaded_dag,
            loaded_state,
            eligible_top,
            worktree=worktree,
            has_protected_exclusive_fence=prot_fence,
        )
        frozen = has_active_protected_retry_grant(loaded_state, loaded_dag)
        if mutated:
            store.save_locked(loaded_state)

    refreshed_ids: list[str] = []
    if auto_refresh and not frozen:
        refresh_targets = [
            str(h.get("unit"))
            for h in held
            if h.get("hold_reason") == "needs_refresh" and isinstance(h.get("unit"), str)
        ]
        for uid in refresh_targets:
            try:
                ref = controlled_refresh(
                    store,
                    {
                        "unit": uid,
                        "worktree": str(worktree) if worktree is not None else None,
                        "trigger": "auto_reconcile:ready",
                        "reason": "upstream_contract_changed",
                    },
                )
                if ref.get("status") == "refreshed" and ref.get("freshness") == "current":
                    refreshed_ids.append(uid)
            except ExecutionError:
                continue

        if refresh_targets:
            with store.locked():
                loaded_dag = store.dag()
                loaded_state = store.read(loaded_dag)
                eligible_top, prot_fence = _compute_ready_raw(
                    store, loaded_dag, loaded_state, retry_unit=retry_unit
                )
                filtered, held, mutated = filter_and_serialize_ready_candidates(
                    store,
                    loaded_dag,
                    loaded_state,
                    eligible_top,
                    worktree=worktree,
                    has_protected_exclusive_fence=prot_fence,
                )
                if mutated:
                    store.save_locked(loaded_state)

    gated = withheld_by_gates(loaded_state)
    withheld = [name for name in map(_unit_id, filtered) if name in gated]
    filtered = [unit for unit in filtered if _unit_id(unit) not in gated]
    pending_gates = cast(list[Json], loaded_state.get("pending_gates") or [])
    if withheld:
        logging.warning(
            "ready: %s wait behind %d pending gate(s)", ", ".join(withheld), len(pending_gates)
        )
    if include_held:
        return {
            "ready": filtered,
            "held": cast(list[Json], held),
            "auto_refreshed": cast(list[Json], refreshed_ids),
            "pending_gates": pending_gates,
            "gated": cast(list[Json], withheld),
        }
    return filtered


def _unit_id(unit: Json) -> str:
    return str(obj(unit).get("id"))


def _compute_ready_raw(
    store: Store,
    dag: Object,
    state: Object,
    *,
    retry_unit: str | None = None,
) -> tuple[list[Json], bool]:
    from execution_retry import pending_retry

    units = store.units(dag)
    if any(
        str(u.get("status") or "pending") == "running" and u.get("exclusive") is True
        for u in units.values()
    ):
        return [], False

    _valid_merges, passed_units = validated_passed_change_units(units, state, log_diagnostics=True)
    diagnostic_count = 0

    def diagnose(error: ExecutionError) -> None:
        nonlocal diagnostic_count
        if diagnostic_count < 20:
            logging.warning("review readiness excludes stale evidence: %s", str(error)[:1000])
        diagnostic_count += 1

    # Query dag.sh without premature exclusive/planning_tier collapse so non-current exclusive
    # units never starve independent ready units and held unfinalized frontier units are visible.
    projected_dag = dict(dag) | {
        "units": [
            dict(obj(u)) | {"exclusive": False, "planning_tier": "finalized"}
            for u in cast(list[Json], dag.get("units", []))
            if isinstance(u, dict)
        ]
    }
    result = subprocess.run(
        ["bash", str(Path(__file__).with_name("dag.sh")), "-", "ready"],
        input=json.dumps(projected_dag),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise ExecutionError(f"DAG readiness failed: {result.stderr[-1500:]}")
    merges = obj(state["merges"])
    candidates: list[Json] = [units[name] for name in result.stdout.splitlines() if name]
    eligible: list[Json] = []
    protected_exclusive_fence = False
    for value in candidates:
        unit = obj(value)
        candidate = text(unit.get("id"))
        dependencies = strings(unit.get("depends_on", []))
        change_dependencies = [name for name in dependencies if units[name].get("kind") == "change"]
        if not all(name in passed_units for name in change_dependencies):
            continue
        authorized_receipt = None
        if protected_retry(state, unit):
            if (
                unit.get("exclusive") is True
                and str(unit.get("planning_tier") or "finalized") == "finalized"
                and candidate != retry_unit
            ):
                protected_exclusive_fence = True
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
    return eligible, protected_exclusive_fence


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
