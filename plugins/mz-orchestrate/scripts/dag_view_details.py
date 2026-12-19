"""Review, check and artifact details behind dag_view.py's side panel."""

from __future__ import annotations

import glob
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, TypedDict, cast

from execution_redact import redact_text
from execution_reviews import classify_group_record

log = logging.getLogger("dag_view")

# dag.json and execution.json are untrusted, schema-loose JSON: Any until checked at use.
Obj = dict[str, Any]

# execution_reviews.MAX_REVIEW_REPAIRS; not imported, since that module needs Python 3.12.
MAX_REVIEW_REPAIRS = 2
TEXT_CAP = 96 * 1024
SCAN_CAP = 512 * 1024
TOP_FINDINGS = 6
TAIL_LINES = 20
SIDECAR_NAME = re.compile(r"^[0-9a-f]{16}\.js$")
# Reviewers label findings Critical/Major/Minor, High/Medium/Low or Codex's P0-P3; the page
# script reuses this source to highlight the same lines, so it stays JS-compatible.
SEVERITY_SOURCE = (
    r"^\s*(?:#{1,6}\s*)?(?:(?:[-*+]|\d+[.)])\s*)*(?:\*\*|__)?\[?"
    r"(critical|blocker|high|p0|p1|major|medium|p2|minor|low|nit|p3)"
    r"\]?(?:\*\*|__)?\s*(?:[:\u2014\u2013\u00b7(]|-\s)"
)
SEVERITY = re.compile(SEVERITY_SOURCE, re.IGNORECASE)
LEVEL = {
    **dict.fromkeys(("critical", "blocker", "high", "p0", "p1"), "critical"),
    **dict.fromkeys(("major", "medium", "p2"), "major"),
    **dict.fromkeys(("minor", "low", "nit", "p3"), "minor"),
}
VERDICT = re.compile(r"VERDICT:\s*\**\s*(PASS|FAIL)\b")
# Design-review inputs, not reviewer output: their severity words would be false findings.
NOT_FINDINGS = {"rubric.md", "questions.md", "answers.md", "spec.md"}
GROUP_STATUS_CLASS = {
    "passed": "st-done",
    "failed": "st-failed",
    "unavailable": "st-blocked",
    "running": "st-running",
}
FILE_ORDER = ("code_review", "size", "grades", "questions", "answers", "rubric", "spec")


class FileRef(TypedDict):
    key: str
    name: str
    uri: str
    bytes: int


class Findings(TypedDict):
    critical: int
    major: int
    minor: int
    verdict: str | None
    top: list[str]


class GroupInfo(TypedDict):
    id: str
    status: str
    disposition: str
    raw_verdict: str | None
    superseded: bool
    deferred_count: int
    cls: str
    shipment: str
    units: list[str]
    changed_lines: int | None
    isolation: str | None
    failure: str | None
    repair: bool
    size_alerts: list[str]
    when: str | None
    findings: Findings
    files: list[FileRef]


class CheckInfo(TypedDict):
    id: str
    ok: bool
    exit_code: int | None
    timed_out: bool
    reused: bool
    reuse_count: int
    cache_reason: str | None
    time_saved: str | None
    duration: str | None
    command: str
    tail: list[str]
    log: FileRef | None


class MergeInfo(TypedDict):
    changed_lines: int | None
    repairs_used: int
    repairs_allowed: int
    size_alerts: list[str]
    merge_commit: str | None


class Sidecar(TypedDict):
    name: str
    text: str
    truncated: bool
    bytes: int
    tail: bool


def boundary(name: str) -> re.Pattern[str]:
    """Match an id as a whole token, so unit `A` never claims check `merge-A_Unit`."""
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")


def fmt_seconds(seconds: object) -> str | None:
    if not isinstance(seconds, int | float) or isinstance(seconds, bool):
        return None
    whole = int(seconds)
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m {whole % 60:02d}s"
    return f"{whole // 3600}h {whole % 3600 // 60:02d}m"


def strings(value: object) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


def scan_findings(text: str) -> Findings:
    counts = {"critical": 0, "major": 0, "minor": 0}
    top: list[str] = []
    for line in text.splitlines():
        match = SEVERITY.match(line)
        if not match:
            continue
        level = LEVEL[match.group(1).lower()]
        counts[level] += 1
        if level != "minor" and len(top) < TOP_FINDINGS:
            plain = re.sub(r"\*\*|__", "", line).strip().lstrip("#-*+ ")
            top.append(re.sub(r"^\d+[.)]\s*", "", plain)[:280])
    verdicts = VERDICT.findall(text)
    return {
        "critical": counts["critical"],
        "major": counts["major"],
        "minor": counts["minor"],
        "verdict": verdicts[-1] if verdicts else None,
        "top": top,
    }


def merge_findings(parts: list[Findings]) -> Findings:
    verdicts = [p["verdict"] for p in parts if p["verdict"]]
    verdict = "FAIL" if "FAIL" in verdicts else (verdicts[0] if verdicts else None)
    top = [line for p in parts for line in p["top"]][:TOP_FINDINGS]
    return {
        "critical": sum(p["critical"] for p in parts),
        "major": sum(p["major"] for p in parts),
        "minor": sum(p["minor"] for p in parts),
        "verdict": verdict,
        "top": top,
    }


class FileStore:
    """Writes each task-dir file's text to a small JS sidecar the page loads on demand.

    The page is regenerated on every liveness step, so a sidecar is keyed by path, size and
    mtime and written only once; files outside the task dir are never read.
    """

    def __init__(self, task_dir: Path, folder: Path) -> None:
        self.task_dir = task_dir.resolve()
        self.folder = folder
        self.used: set[str] = set()
        self.refs: dict[Path, FileRef] = {}

    def inside(self, path: Path) -> Path | None:
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):
            return None
        if not resolved.is_relative_to(self.task_dir) or not resolved.is_file():
            return None
        return resolved

    def listing(self, folder: Path) -> list[Path]:
        """Files of a task-dir folder; a folder named by untrusted ids may point anywhere."""
        try:
            resolved = folder.resolve()
        except (OSError, RuntimeError):
            return []
        if not resolved.is_relative_to(self.task_dir) or not resolved.is_dir():
            return []
        return sorted(p for p in resolved.iterdir() if p.is_file())

    def read(self, path: Path, cap: int = SCAN_CAP) -> str:
        resolved = self.inside(path)
        if resolved is None:
            return ""
        with resolved.open("rb") as source:
            return redact_text(source.read(cap).decode("utf-8", errors="replace"))

    def ref(self, path: Path, tail: bool = False) -> FileRef | None:
        resolved = self.inside(path)
        if resolved is None:
            return None
        if resolved in self.refs:
            return self.refs[resolved]
        info = resolved.stat()
        key = hashlib.sha1(
            f"{resolved}\0{info.st_size}\0{info.st_mtime_ns}\0{tail}".encode()
        ).hexdigest()[:16]
        target = self.folder / f"{key}.js"
        if not target.exists():
            self.write(target, key, resolved, info.st_size, tail)
        self.used.add(target.name)
        ref: FileRef = {
            "key": key,
            "name": str(resolved.relative_to(self.task_dir)),
            "uri": resolved.as_uri(),
            "bytes": info.st_size,
        }
        self.refs[resolved] = ref
        return ref

    def write(self, target: Path, key: str, path: Path, size: int, tail: bool) -> None:
        with path.open("rb") as source:
            if tail and size > TEXT_CAP:
                source.seek(size - TEXT_CAP)
            raw = source.read(TEXT_CAP)
        text = (
            "(binary file)"
            if b"\0" in raw[:8192]
            else redact_text(raw.decode("utf-8", errors="replace"))
        )
        payload: Sidecar = {
            "name": path.name,
            "text": text,
            "truncated": size > TEXT_CAP,
            "bytes": size,
            "tail": tail,
        }
        self.folder.mkdir(parents=True, exist_ok=True)
        target.write_text(
            f"window.__dagFile({json.dumps(key)},{json.dumps(payload)});\n", encoding="utf-8"
        )

    def prune(self) -> None:
        """Drop sidecars of files that changed or left the run; only our own names are touched."""
        if not self.folder.is_dir():
            return
        stale = [
            p
            for p in self.folder.iterdir()
            if SIDECAR_NAME.match(p.name) and p.name not in self.used
        ]
        for path in stale:
            path.unlink()
        if stale:
            log.info("removed %d stale detail files from %s", len(stale), self.folder)


class RunDetails:
    """Joins execution.json with the task dir's review, worker and ship files."""

    def __init__(
        self, units: list[Obj], shipments: list[Obj], execution: Obj | None, store: FileStore
    ) -> None:
        self.units = units
        self.shipments = shipments
        self.execution = execution or {}
        self.store = store
        self.task_dir = store.task_dir
        self.groups = self.collect_groups()
        self.checks = self.collect_checks()

    def section(self, key: str) -> dict[str, Obj]:
        value = self.execution.get(key)
        if not isinstance(value, dict):
            return {}
        return {str(k): v for k, v in value.items() if isinstance(v, dict)}

    def ordered(self, refs: list[FileRef]) -> list[FileRef]:
        def rank(ref: FileRef) -> tuple[int, str]:
            name = Path(ref["name"]).name
            for index, stem in enumerate(FILE_ORDER):
                if stem in name:
                    return index, name
            return len(FILE_ORDER), name

        return sorted(refs, key=rank)

    @staticmethod
    def submitted(group: Obj) -> Obj | None:
        """Passing evidence, or the submission a failed, unavailable or superseded review kept."""
        for key in ("evidence", "failed_evidence", "superseded_evidence"):
            value = group.get(key)
            if isinstance(value, dict):
                return value
        history = group.get("evidence_history")
        if isinstance(history, list):
            for entry in reversed(history):
                if isinstance(entry, dict) and isinstance(entry.get("evidence"), dict):
                    return cast(Obj, entry["evidence"])
        return None

    def group_paths(self, name: str, group: Obj) -> list[Path]:
        paths: list[Path] = []
        candidates: list[Obj] = []
        for key in ("evidence", "failed_evidence", "superseded_evidence"):
            val = group.get(key)
            if isinstance(val, dict):
                candidates.append(val)
        history = group.get("evidence_history")
        if isinstance(history, list):
            for entry in history:
                if isinstance(entry, dict) and isinstance(entry.get("evidence"), dict):
                    candidates.append(entry["evidence"])
        for evidence in candidates:
            for artifact in evidence.get("artifacts") or []:
                if isinstance(artifact, dict) and isinstance(artifact.get("path"), str):
                    paths.append(Path(artifact["path"]))
        paths.extend(self.store.listing(self.task_dir / "reviews" / name))
        paths.extend(self.units_dir_matches(name))
        return paths

    def units_dir_matches(self, name: str) -> list[Path]:
        pattern = str(self.task_dir / "units" / f"{glob.escape(name)}.*")
        return [Path(p) for p in sorted(glob.glob(pattern))]

    def collect_groups(self) -> dict[str, GroupInfo]:
        result: dict[str, GroupInfo] = {}
        for name, group in sorted(self.section("groups").items()):
            refs = [r for r in (self.store.ref(p) for p in self.group_paths(name, group)) if r]
            unique = list({r["key"]: r for r in refs}.values())
            scanned = [
                scan_findings(self.store.read(self.task_dir / r["name"]))
                for r in unique
                if r["name"].endswith(".md") and Path(r["name"]).name not in NOT_FINDINGS
            ]
            findings = merge_findings(scanned)
            evidence = self.submitted(group)
            if findings["verdict"] is None and evidence is not None:
                verdict = evidence.get("verdict")
                findings["verdict"] = verdict if isinstance(verdict, str) else None
            classified = classify_group_record(group)
            status = classified["status"]
            deferred_list = evidence.get("deferred") if isinstance(evidence, dict) else None
            deferred_count = len(deferred_list) if isinstance(deferred_list, list) else 0
            alerts = group.get("size_alerts")
            result[name] = {
                "id": name,
                "status": status,
                "disposition": str(classified["disposition"]),
                "raw_verdict": (
                    str(classified["raw_verdict"])
                    if classified["raw_verdict"] is not None
                    else None
                ),
                "superseded": bool(classified["superseded"]),
                "deferred_count": deferred_count,
                "cls": GROUP_STATUS_CLASS.get(status, "st-pending"),
                "shipment": str(group.get("shipment") or ""),
                "units": strings(group.get("units")),
                "changed_lines": group.get("changed_lines")
                if isinstance(group.get("changed_lines"), int)
                else None,
                "isolation": evidence.get("isolation") if evidence is not None else None,
                "failure": str(group["failure"]) if group.get("failure") else None,
                "repair": group.get("repair_scope") is not None,
                "size_alerts": [
                    f"{unit}: {alert}"
                    for unit, values in (alerts.items() if isinstance(alerts, dict) else [])
                    for alert in strings(values)
                ],
                "when": self.newest(unique),
                "findings": findings,
                "files": self.ordered(unique),
            }
        log.info("collected %d review groups", len(result))
        return result

    def newest(self, refs: list[FileRef]) -> str | None:
        times = [(self.task_dir / r["name"]).stat().st_mtime for r in refs]
        return time.strftime("%m-%d %H:%M", time.localtime(max(times))) if times else None

    def collect_checks(self) -> dict[str, CheckInfo]:
        result: dict[str, CheckInfo] = {}
        for name, check in self.section("checks").items():
            code = check.get("exit_code")
            timed_out = check.get("timed_out") is True
            ok = code == 0 and not timed_out
            log_path = check.get("log")
            raw_reuse = check.get("reuse_count", 0)
            reuse_count = (
                raw_reuse if isinstance(raw_reuse, int) and not isinstance(raw_reuse, bool) else 0
            )
            raw_reason = check.get("cache_reason")
            result[name] = {
                "id": name,
                "ok": ok,
                "exit_code": code if isinstance(code, int) else None,
                "timed_out": timed_out,
                "reused": check.get("reused") is True,
                "reuse_count": reuse_count,
                "cache_reason": str(raw_reason) if isinstance(raw_reason, str) else None,
                "time_saved": fmt_seconds(check.get("time_saved_seconds")),
                "duration": fmt_seconds(check.get("duration_seconds")),
                "command": redact_text(str(check.get("command") or "")),
                # A passing check's tail is in its log sidecar; only failures are worth the bytes.
                "tail": []
                if ok
                else [redact_text(line) for line in strings(check.get("tail"))[-TAIL_LINES:]],
                "log": self.store.ref(Path(log_path), tail=True)
                if isinstance(log_path, str)
                else None,
            }
        return result

    def unit_groups(self, unit_id: str) -> list[str]:
        return [g["id"] for g in self.groups.values() if unit_id in g["units"]]

    def ship_groups(self, ship_id: str) -> list[str]:
        members = {u["id"] for u in self.units if u.get("shipment") == ship_id}
        return [
            g["id"]
            for g in self.groups.values()
            if g["shipment"] == ship_id or members & set(g["units"])
        ]

    def unit_checks(self, unit_id: str) -> list[str]:
        token = boundary(unit_id)
        return [name for name in self.checks if token.search(name)]

    def ship_checks(self, ship_id: str) -> list[str]:
        token = boundary(ship_id)
        worktrees = {
            str(record.get("integration_worktree"))
            for key in ("merges", "groups")
            for record in self.section(key).values()
            if record.get("shipment") == ship_id and record.get("integration_worktree")
        }
        raw = self.section("checks")
        return [
            name
            for name in self.checks
            if token.search(name) or str(raw[name].get("worktree")) in worktrees
        ]

    def merge(self, unit_id: str) -> MergeInfo | None:
        merge = self.section("merges").get(unit_id)
        if merge is None:
            return None
        attempts = strings(merge.get("review_attempts"))
        approved = merge.get("approved_repairs")
        return {
            "changed_lines": merge.get("changed_lines")
            if isinstance(merge.get("changed_lines"), int)
            else None,
            "repairs_used": max(len(attempts) - 1, 0),
            "repairs_allowed": MAX_REVIEW_REPAIRS + (approved if isinstance(approved, int) else 0),
            "size_alerts": strings(merge.get("size_alerts")),
            "merge_commit": str(merge["merge_commit"]) if merge.get("merge_commit") else None,
        }

    def unit_files(self, unit_id: str) -> list[FileRef]:
        """Worker results and reports: `units/<id>.md`, `units/<id>.<n>.result.txt` and gates."""
        paths = [
            p for p in self.units_dir_matches(unit_id) if p.name.endswith((".md", ".result.txt"))
        ]
        return [r for r in (self.store.ref(p) for p in paths) if r]

    def unit_verdict(self, files: list[FileRef]) -> str | None:
        """A review unit's own verdict, from the last VERDICT line of its report."""
        for ref in reversed(files):
            if ref["name"].endswith(".md"):
                verdict = scan_findings(self.store.read(self.task_dir / ref["name"]))["verdict"]
                if verdict:
                    return verdict
        return None

    def ship_files(self, ship_id: str) -> list[FileRef]:
        paths = [
            p for p in self.store.listing(self.task_dir / "ship" / ship_id) if p.suffix == ".md"
        ]
        return [r for r in (self.store.ref(p) for p in paths) if r]
