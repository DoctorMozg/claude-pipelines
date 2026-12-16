from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import cast

from execution_reviews import changed_paths, merge_valid, records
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
)

COVERAGE_ROLES = {
    "code_lenses": (
        "bugs",
        "security",
        "architecture",
        "performance",
        "maintainability",
        "over-engineering",
    ),
    "blind_lenses": ("blinded_production", "blinded_security", "blinded_ops"),
    "design_review": ("ask", "answer", "grade"),
}
COVERAGE_FILES = {
    "code_lenses": {"phase3_wave_a.md"},
    "blind_lenses": {f"phase3_{role}.md" for role in COVERAGE_ROLES["blind_lenses"]},
    "design_review": {"questions.md", "answers.md", "grades.md"},
}


def review_coverage(prior: Object, report: Path, mode: str) -> Object:
    _, marker, payload = report.read_text(encoding="utf-8").rpartition("\n<final-coverage>\n")
    if not marker or not payload.rstrip().endswith("\n</final-coverage>"):
        raise ExecutionError("prior report has no final coverage receipt")
    manifest = obj(
        cast(Json, json.loads(payload.rstrip().removesuffix("\n</final-coverage>"))),
        "final coverage receipt",
    )
    required = strings(manifest.get("required"), "required coverage")
    if sorted(required) != sorted(COVERAGE_ROLES) or any(
        manifest.get(key) != prior.get(key) for key in ("start_commit", "head", "plan_sha256")
    ):
        raise ExecutionError("coverage does not match the required review or its snapshot")
    completed = obj(manifest.get("dimensions"), "completed review dimensions")
    if not completed or completed.keys() >= COVERAGE_ROLES.keys():
        raise ExecutionError("coverage must name a nonempty partial review")
    coverage: Object = {name: {"mode": "full"} for name in COVERAGE_ROLES}
    for name, value in completed.items():
        entry = obj(value, name)
        isolation = "not-required" if name == "code_lenses" else "qualified"
        if (
            name not in COVERAGE_ROLES
            or entry.get("complete") is not True
            or entry.get("isolation") != isolation
        ):
            raise ExecutionError(f"unexpected, incomplete or unqualified review dimension: {name}")
        artifacts = entry.get("artifacts")
        if not isinstance(artifacts, list) or not artifacts:
            raise ExecutionError(f"review dimension has no evidence: {name}")
        files: dict[str, str] = {}
        for value in artifacts:
            evidence = obj(value, "review dimension artifact")
            filename = text(evidence.get("name"), "review artifact name")
            content = text(evidence.get("text"), "review artifact text")
            if filename in files or (
                hashlib.sha256(content.encode()).hexdigest() != evidence.get("sha256")
            ):
                raise ExecutionError("duplicate or changed review dimension evidence")
            files[filename] = content
        roles = COVERAGE_ROLES[name]
        expected = COVERAGE_FILES[name]
        if name == "design_review" and files.keys() == {"questions.md"}:
            if files["questions.md"].strip() != "No questions.":
                raise ExecutionError("design review is missing its answers or grades")
            roles, expected = ("ask",), {"questions.md"}
        if (
            sorted(strings(entry.get("roles"), "completed roles")) != sorted(roles)
            or files.keys() != expected
        ):
            raise ExecutionError(f"review dimension omitted a role or artifact: {name}")
        coverage[name] = {"mode": mode}
    return coverage


def final_review_scope(store: Store, request: Object) -> Object:
    worktree = Path(text(request.get("worktree"))).resolve()
    ref = text(request.get("start_ref"))
    start = git(worktree, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    head = git(worktree, "rev-parse", "HEAD")
    full: Object = {"mode": "full", "base": start, "head": head}

    try:
        prior = obj(request.get("prior"), "prior full review")
        if (
            prior.get("mode") != "full"
            or not isinstance(prior.get("complete"), bool)
            or prior.get("worktree") != str(worktree)
            or prior.get("start_commit") != start
        ):
            raise ExecutionError("full-scope review of the same integration base required")
        plan = Path(text(request.get("plan")))
        report = Path(text(prior.get("report")))
        if (
            not plan.is_absolute()
            or not report.is_absolute()
            or file_hash(plan) != prior.get("plan_sha256")
            or file_hash(report) != prior.get("report_sha256")
        ):
            raise ExecutionError("prior plan or review artifact changed")
        base = text(prior.get("head"))
        history = git(worktree, "rev-list", "--first-parent", "HEAD").splitlines()
        if base not in history or not ancestor(worktree, start, base):
            raise ExecutionError("prior review is not an integration snapshot on this history")
        if git(worktree, "status", "--porcelain", "--untracked-files=all"):
            raise ExecutionError("integration worktree is not clean")
        resume: Object | None = None
        if prior["complete"] is False:
            resume = full | {
                "mode": "resume",
                "delta_base": base,
                "coverage": review_coverage(prior, report, "reuse" if base == head else "delta"),
                "prior_report": {"path": str(report), "sha256": prior["report_sha256"]},
            }
        if base == head:
            if resume is not None:
                return resume | {"paths": []}
            raise ExecutionError("prior review is not an earlier integration snapshot")
        if (
            request.get("impact_complete") is not True
            or request.get("high_risk_impact") is not False
        ):
            raise ExecutionError("affected paths could not be established")
        known = {
            text(merge.get("merge_commit")): merge
            for merge in records(store.read(), "merges")
            if merge.get("integration_worktree") == str(worktree)
        }
        for revision in history[: history.index(base)]:
            merge = known.get(revision)
            if merge is None or merge.get("risky") is not False:
                raise ExecutionError("unrecorded or high-risk change after full review")
            merge_valid(store.unit(text(merge.get("unit"))), merge)
        changed = changed_paths(worktree, base, head, [])
        tracked = set(git(worktree, "ls-tree", "-r", "--name-only", "-z", head).split("\0"))
        affected = set(strings(request.get("affected_paths"), "affected_paths"))
        if not changed or not affected <= (tracked | set(changed)) - {""}:
            raise ExecutionError("no delta or an affected path is outside the reviewed tree")
    except (ExecutionError, OSError, RuntimeError, ValueError) as error:
        logging.info("using full integration review: %s", error)
        return full | {"reason": str(error)}
    paths = cast(list[Json], sorted(set(changed) | affected))
    if resume is not None:
        return resume | {"paths": paths}
    return {
        "mode": "delta",
        "base": base,
        "head": head,
        "paths": paths,
    }
