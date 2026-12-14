#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from execution_checks import compact_result, run_check
from execution_final import final_review_scope
from execution_jobs import check_job, supervise_check
from execution_reviews import (
    group_create,
    group_review_isolation,
    ready,
    record_merge,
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
    for name in ("init", "ready", "summary"):
        commands.add_parser(name)
    merge = commands.add_parser("record-merge")
    merge.add_argument("--unit", required=True)
    merge.add_argument("--worktree", type=Path, required=True)
    merge.add_argument("--commit", required=True)
    merge.add_argument("--approved-repair", action="store_true")
    group = commands.add_parser("group")
    scope = group.add_mutually_exclusive_group(required=True)
    scope.add_argument("--repo", type=Path)
    scope.add_argument("--worktree", type=Path)
    group.add_argument("--snapshot-path", type=Path, required=True)
    review = commands.add_parser("review-result")
    review.add_argument("--group", required=True)
    review.add_argument("--evidence", type=Path, required=True)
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
    store = Store(args.dag.resolve(), args.state.resolve())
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
            output = ready(store)
        elif args.command == "record-merge":
            output = record_merge(
                store, args.unit, args.worktree, args.commit, args.approved_repair
            )
        elif args.command == "group":
            output = group_create(store, args.repo, args.worktree, args.snapshot_path)
        elif args.command == "review-result":
            output = review_result(store, args.group, read_json(args.evidence))
        elif args.command == "check":
            output, code = run_check(store, read_json(args.request))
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
