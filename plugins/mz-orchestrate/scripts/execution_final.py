from __future__ import annotations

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
            or prior.get("complete") is not True
            or prior.get("worktree") != str(worktree)
            or prior.get("start_commit") != start
        ):
            raise ExecutionError("complete full review of the same integration base required")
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
        if base not in history or base == head or not ancestor(worktree, start, base):
            raise ExecutionError("prior review is not an earlier integration snapshot")
        if git(worktree, "status", "--porcelain", "--untracked-files=all"):
            raise ExecutionError("integration worktree is not clean")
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
            merge_valid(store, merge)
        changed = changed_paths(worktree, base, head, [])
        tracked = set(git(worktree, "ls-tree", "-r", "--name-only", "-z", head).split("\0"))
        affected = set(strings(request.get("affected_paths"), "affected_paths"))
        if not changed or not affected <= (tracked | set(changed)) - {""}:
            raise ExecutionError("no delta or an affected path is outside the reviewed tree")
    except (ExecutionError, OSError, RuntimeError) as error:
        logging.info("using full integration review: %s", error)
        return full | {"reason": str(error)}
    return {
        "mode": "delta",
        "base": base,
        "head": head,
        "paths": cast(list[Json], sorted(set(changed) | affected)),
    }
