"""Store source-backed service notes independently of the generated graph."""

import argparse
import fcntl
import json
import logging
import re
from pathlib import Path
from typing import TypedDict

from workspace_inventory import (
    WorkspaceError,
    atomic_write,
    load_config,
    read_json,
    relative_path,
    valid_checkout,
    workspace_file,
    workspace_git,
)

LOGGER = logging.getLogger(__name__)
MEMO_FILE = Path(".mz/workspace-memos.json")
MEMO_LOCK = MEMO_FILE.with_suffix(".lock")
MEMO_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}")
STATUSES = ("open", "verified", "resolved")


class Memo(TypedDict):
    repo: str
    id: str
    finding: str
    evidence: list[str]
    revision: str
    status: str


def memo_arguments(parser: argparse.ArgumentParser) -> None:
    operations = parser.add_subparsers(dest="memo_operation", required=True)
    listing = operations.add_parser("list", help="List memos for a repository as JSON.")
    listing.add_argument("repo")
    listing.add_argument("--all", action="store_true", help="Include resolved memos.")
    put = operations.add_parser("put", help="Add or replace a memo with the same ID.")
    put.add_argument("repo")
    put.add_argument("id")
    put.add_argument("--finding", required=True)
    put.add_argument("--evidence", action="append", required=True, metavar="FILE[:LINE]")
    put.add_argument("--status", choices=STATUSES, default="open")
    remove = operations.add_parser("remove", help="Remove an incorrect or duplicate memo.")
    remove.add_argument("repo")
    remove.add_argument("id")


def _read_memos(root: Path) -> dict[tuple[str, str], Memo]:
    path = workspace_file(root, MEMO_FILE)
    try:
        value = read_json(path)
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict) or value.get("version") != 1:
        raise WorkspaceError(f"Unrecognized memo file format in {MEMO_FILE}.")
    rows = value.get("memos")
    if not isinstance(rows, list):
        raise WorkspaceError(f"Expected a list of memos in {MEMO_FILE}.")
    memos: dict[tuple[str, str], Memo] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise WorkspaceError(f"Invalid memo in {MEMO_FILE}.")
        repo, memo_id = row.get("repo"), row.get("id")
        finding, evidence = row.get("finding"), row.get("evidence")
        revision, status = row.get("revision"), row.get("status")
        if (
            not isinstance(repo, str)
            or not isinstance(memo_id, str)
            or not MEMO_ID.fullmatch(memo_id)
            or not isinstance(finding, str)
            or not finding.strip()
            or not isinstance(evidence, list)
            or not evidence
            or not all(isinstance(item, str) for item in evidence)
            or not isinstance(revision, str)
            or not isinstance(status, str)
            or status not in STATUSES
            or (repo, memo_id) in memos
        ):
            raise WorkspaceError(f"Invalid or duplicate memo in {MEMO_FILE}.")
        memos[repo, memo_id] = Memo(
            repo=repo,
            id=memo_id,
            finding=finding,
            evidence=evidence,
            revision=revision,
            status=status,
        )
    return memos


def list_memos(root: Path, repos: set[str], *, include_resolved: bool = False) -> list[Memo]:
    return [
        memo
        for (repo, _), memo in sorted(_read_memos(root).items())
        if repo in repos and (include_resolved or memo["status"] != "resolved")
    ]


def _new_memo(root: Path, relative: str, args: argparse.Namespace) -> Memo:
    finding: str = args.finding.strip()
    if not finding or any(ord(char) < 32 and char not in "\n\t" for char in finding):
        raise WorkspaceError("A memo finding must be non-empty text.")
    checkout = valid_checkout(root, relative)
    evidence: set[str] = set()
    for reference in args.evidence:
        path, separator, line = reference.rpartition(":")
        if not separator or not (line.isascii() and line.isdecimal()):
            path, line = reference, ""
        elif not line.lstrip("0"):
            raise WorkspaceError("Memo evidence line numbers must be positive.")
        source = relative_path(path)
        try:
            target = (checkout / source).resolve()
        except RuntimeError as error:
            raise WorkspaceError(f"Could not resolve memo evidence: {source}") from error
        if not target.is_relative_to(checkout) or ".git" in target.relative_to(checkout).parts:
            raise WorkspaceError("Memo evidence must point to a source file in the checkout.")
        if not target.is_file():
            raise WorkspaceError(f"Memo evidence file does not exist: {source}")
        evidence.add(f"{source}:{line}" if line else source)
    return Memo(
        repo=args.repo,
        id=args.id,
        finding=finding,
        evidence=sorted(evidence),
        revision=workspace_git(checkout, "rev-parse", "--verify", "HEAD"),
        status=args.status,
    )


def run_memo(root: Path, args: argparse.Namespace) -> None:
    relative = load_config(root).repositories.get(args.repo)
    if relative is None:
        raise WorkspaceError(f"Unknown repository ID: {args.repo}")
    if args.memo_operation == "list":
        print(json.dumps(list_memos(root, {args.repo}, include_resolved=args.all)))
        return
    if not MEMO_ID.fullmatch(args.id):
        raise WorkspaceError("Memo IDs must be 1 to 80 letters, digits, underscores or hyphens.")
    key = (args.repo, args.id)
    memo = _new_memo(root, relative, args) if args.memo_operation == "put" else None
    path = workspace_file(root, MEMO_FILE)
    with workspace_file(root, MEMO_LOCK).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        memos = _read_memos(root)
        if memos.get(key) != memo:
            if memo is None:
                del memos[key]
            else:
                memos[key] = memo
            document = {"version": 1, "memos": [value for _, value in sorted(memos.items())]}
            atomic_write(path, (json.dumps(document, indent=2) + "\n").encode())
            LOGGER.debug("Updated workspace memo %s/%s", *key)
    print(json.dumps(memo))
