#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from execution_checks import RETRY_FIELDS, compact_result, run_check
from execution_final import final_review_scope
from execution_jobs import check_job, retry_status, supervise_check, wait_retry_check
from execution_retry import (
    RetryMerge,
    retry_authorize,
    retry_bind_job,
    retry_claim,
    retry_preview,
    retry_revoke,
    retry_seal,
    retry_worker,
)
from execution_reviews import (
    group_create,
    group_review_isolation,
    ready,
    record_merge,
    review_defer,
    review_result,
)
from execution_state import (
    ExecutionError,
    Json,
    Store,
    obj,
    phase_resume,
    phase_save,
    read_json,
)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Deterministic orchestration execution evidence")
    result.add_argument("--dag", type=Path, required=True)
    result.add_argument("--state", type=Path, required=True)
    commands = result.add_subparsers(dest="command", required=True)
    for name in ("init", "summary"):
        commands.add_parser(name)
    commands.add_parser("ready").add_argument("--retry-unit")
    merge = commands.add_parser("record-merge")
    merge.add_argument("--unit", required=True)
    merge.add_argument("--worktree", type=Path, required=True)
    merge.add_argument("--commit", required=True)
    merge.add_argument("--approved-repair", action="store_true")
    merge.add_argument("--retry-launch")
    preview = commands.add_parser("retry-preview")
    preview.add_argument("--unit", required=True)
    preview.add_argument("--group", required=True)
    preview.add_argument("--candidate", required=True)
    preview.add_argument("--sha256", required=True)
    preview.add_argument("--baseline", required=True)
    preview.add_argument("--baseline-sha256", required=True)
    commands.add_parser("retry-authorize").add_argument("--request", type=Path, required=True)
    claim = commands.add_parser("retry-claim")
    claim.add_argument("--unit", required=True)
    claim.add_argument("--branch", required=True)
    claim.add_argument("--run-task", required=True)
    claim.add_argument("--deadline", required=True)
    worker = commands.add_parser("retry-worker")
    worker.add_argument("--unit", required=True)
    worker.add_argument("--launch", required=True)
    worker.add_argument("--worktree", type=Path, required=True)
    worker.add_argument("--start", action="store_true")
    bind_job = commands.add_parser("retry-bind-job")
    bind_job.add_argument("--unit", required=True)
    bind_job.add_argument("--launch", required=True)
    bind_job.add_argument("--job-id", required=True)
    bind_job.add_argument("--worktree", type=Path, required=True)
    status = commands.add_parser("retry-status")
    status.add_argument("--unit", required=True)
    status.add_argument("--launch", required=True)
    status.add_argument("--job-id")
    status.add_argument("--host-status", choices=("live", "terminal", "unknown"), default="unknown")
    seal = commands.add_parser("retry-seal")
    seal.add_argument("--unit", required=True)
    seal.add_argument("--launch", required=True)
    seal.add_argument("--check", required=True)
    seal.add_argument("--candidate-check", required=True)
    seal.add_argument("--osv-check", required=True)
    revoke = commands.add_parser("retry-revoke")
    revoke.add_argument("--unit", required=True)
    revoke.add_argument("--decision-ref", required=True)
    group = commands.add_parser("group")
    scope = group.add_mutually_exclusive_group(required=True)
    scope.add_argument("--repo", type=Path)
    scope.add_argument("--worktree", type=Path)
    group.add_argument("--snapshot-path", type=Path, required=True)
    review = commands.add_parser("review-result")
    review.add_argument("--group", required=True)
    review.add_argument("--evidence", type=Path, required=True)
    defer = commands.add_parser("review-defer")
    defer.add_argument("--group", required=True)
    defer.add_argument("--deferred", type=Path, required=True)
    for name in ("check", "check-start", "check-status"):
        check = commands.add_parser(name)
        check.add_argument("--request", type=Path, required=True)
        check.add_argument("--compact", action="store_true")
    for name in ("phase-save", "final-review-scope"):
        commands.add_parser(name).add_argument("--request", type=Path, required=True)
    supervisor = commands.add_parser("check-supervise")
    supervisor.add_argument("--id", required=True)
    supervisor.add_argument("--lease-fd", type=int, required=True)
    resume = commands.add_parser("phase-resume")
    resume.add_argument("--unit", required=True)
    resume.add_argument("--phase", required=True)
    resume.add_argument("--worktree")
    return result


def main() -> int:
    args = parser().parse_args()
    store = Store(args.dag.absolute(), args.state.absolute())
    try:
        store.read()
        output: Json
        code = 0
        if args.command == "init":
            with store.edit() as state:
                output = {
                    "schema_version": state["schema_version"],
                    "state": str(store.state_path),
                    "group_review_isolation": group_review_isolation(),
                }
        elif args.command == "ready":
            output = ready(store, retry_unit=args.retry_unit)
        elif args.command == "record-merge":
            output = record_merge(
                store,
                args.unit,
                RetryMerge(args.worktree, args.commit, args.retry_launch, args.approved_repair),
            )
        elif args.command == "retry-preview":
            output = retry_preview(
                store,
                {
                    "unit": args.unit,
                    "group": args.group,
                    "candidate": args.candidate,
                    "sha256": args.sha256,
                    "baseline": args.baseline,
                    "baseline_sha256": args.baseline_sha256,
                },
            )
        elif args.command == "retry-authorize":
            output = retry_authorize(store, read_json(args.request))
        elif args.command == "retry-claim":
            output = retry_claim(
                store,
                args.unit,
                {"branch": args.branch, "deadline": args.deadline, "run_task": args.run_task},
            )
        elif args.command == "retry-worker":
            output = retry_worker(
                store,
                args.unit,
                {
                    "launch": args.launch,
                    "worktree": str(args.worktree),
                    "start": args.start,
                },
            )
        elif args.command == "retry-bind-job":
            output = retry_bind_job(
                store,
                args.unit,
                {"launch": args.launch, "job_id": args.job_id, "worktree": str(args.worktree)},
            )
        elif args.command == "retry-status":
            output = retry_status(
                store,
                args.unit,
                {"launch": args.launch, "job_id": args.job_id, "host_status": args.host_status},
            )
        elif args.command == "retry-seal":
            output = retry_seal(
                store,
                args.unit,
                {
                    "launch": args.launch,
                    "check": args.check,
                    "candidate_check": args.candidate_check,
                    "osv_check": args.osv_check,
                },
            )
        elif args.command == "retry-revoke":
            output = retry_revoke(store, args.unit, args.decision_ref)
        elif args.command == "group":
            output = group_create(store, args.repo, args.worktree, args.snapshot_path)
        elif args.command == "review-result":
            output = review_result(store, args.group, read_json(args.evidence))
        elif args.command == "review-defer":
            output = review_defer(store, args.group, read_json(args.deferred))
        elif args.command == "check":
            request = read_json(args.request)
            runner = wait_retry_check if RETRY_FIELDS.intersection(request) else run_check
            output, code = runner(store, request)
        elif args.command in ("check-start", "check-status"):
            output, code = check_job(
                store, read_json(args.request), start=args.command == "check-start"
            )
        elif args.command == "check-supervise":
            supervise_check(store, args.id, args.lease_fd)
            return 0
        elif args.command == "final-review-scope":
            output = final_review_scope(store, read_json(args.request))
        elif args.command == "phase-save":
            output = phase_save(store, read_json(args.request))
        elif args.command == "phase-resume":
            output = phase_resume(store, args.unit, args.phase, args.worktree)
        else:
            state = store.read()
            output = {key: len(obj(state[key])) for key in ("merges", "groups", "checks", "phases")}
        if getattr(args, "compact", False):
            output = compact_result(obj(output), code)
        print(json.dumps(output, sort_keys=True))
        return code
    except (ExecutionError, OSError, RuntimeError) as error:
        code = error.code if isinstance(error, ExecutionError) else 2
        logging.error("execution %s: %s", args.command, error)
        print(json.dumps({"error": str(error), "exit_code": code}))
        return code


if __name__ == "__main__":
    sys.exit(main())
