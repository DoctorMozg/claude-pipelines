from __future__ import annotations

from pathlib import Path
from typing import TypedDict

from execution_state import git

# A merge past any of these limits needs an over-engineering review before its group can pass.
FILE_GROWTH_LINES = 300
UNIT_CHANGED_LINES = 400
REPAIR_GROWTH_FACTOR = 2
REPAIR_GROWTH_MIN_LINES = 100


class FileChange(TypedDict):
    path: str
    added: int
    deleted: int
    binary: bool


class SizeCheck(TypedDict):
    worktree: Path
    base: str
    changes: list[FileChange]
    changed_lines: int
    first_changed_lines: int


def base_line_counts(worktree: Path, base: str, paths: list[str]) -> dict[str, int]:
    if not paths:
        return {}
    # Diffing against the empty tree makes numstat report every file's full line count.
    empty = git(worktree, "hash-object", "-t", "tree", "/dev/null")
    raw = git(
        worktree,
        "--literal-pathspecs",
        "diff",
        "--no-renames",
        "--numstat",
        "-z",
        empty,
        base,
        "--",
        *paths,
    )
    counts: dict[str, int] = {}
    for line in (item for item in raw.split("\0") if item):
        added, _, path = line.split("\t", 2)
        if added != "-":
            counts[path] = int(added)
    return counts


def size_alerts(check: SizeCheck) -> list[str]:
    text_changes = [change for change in check["changes"] if not change["binary"]]
    before = base_line_counts(
        check["worktree"], check["base"], [change["path"] for change in text_changes]
    )
    alerts: list[str] = []
    for change in text_changes:
        old = before.get(change["path"], 0)
        new = old + change["added"] - change["deleted"]
        if new - old > FILE_GROWTH_LINES and new > 2 * old:
            alerts.append(f"{change['path']} grew from {old} to {new} lines")
    if check["changed_lines"] > UNIT_CHANGED_LINES:
        alerts.append(f"unit changed {check['changed_lines']} lines (limit {UNIT_CHANGED_LINES})")
    first = check["first_changed_lines"]
    grown = check["changed_lines"] - first
    if (
        first
        and check["changed_lines"] > REPAIR_GROWTH_FACTOR * first
        and (grown > REPAIR_GROWTH_MIN_LINES)
    ):
        alerts.append(
            f"repairs grew the unit from {first} to {check['changed_lines']} changed lines"
        )
    return alerts
