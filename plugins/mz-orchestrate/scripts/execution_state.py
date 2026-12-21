from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import cast

Json = str | int | float | bool | list["Json"] | dict[str, "Json"] | None
Object = dict[str, Json]
TEST_PHASES = ("test_author", "test_review", "red")
PHASES = (*TEST_PHASES, "implementation", "local_verification", "verification")
PROCEDURE = "v1"
ASSUMPTION_KINDS = (
    "contract",
    "api",
    "interface",
    "symbol",
    "schema",
    "error_semantics",
    "storage",
    "registry",
    "file",
    "config",
    "behavior",
)
PLANNING_TIERS = ("finalized", "partial", "preliminary")


class ExecutionError(Exception):
    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(message)
        self.code = code


def obj(value: Json, name: str = "value") -> Object:
    if not isinstance(value, dict):
        raise ExecutionError(f"{name} must be an object")
    return value


def text(value: Json, name: str = "value") -> str:
    if not isinstance(value, str) or not value:
        raise ExecutionError(f"{name} must be a nonempty string")
    return value


def strings(value: Json, name: str = "value") -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ExecutionError(f"{name} must be a string array")
    return cast(list[str], value)


def digest(value: Json) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def read_json(path: Path) -> Object:
    try:
        return obj(cast(Json, json.loads(path.read_text())), str(path))
    except (OSError, ValueError) as error:
        raise ExecutionError(f"cannot read JSON {path}: {error}") from error


def git(path: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(path), *args], capture_output=True, check=False)
    if result.returncode:
        raise ExecutionError(
            f"git {args[0]} failed: {result.stderr.decode(errors='replace')[-1500:]}"
        )
    return result.stdout.decode(errors="surrogateescape").rstrip("\n")


def ancestor(path: Path, older: str, newer: str) -> bool:
    result = subprocess.run(
        ["git", "-C", str(path), "merge-base", "--is-ancestor", older, newer],
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def file_identity(
    path: Path, seen: frozenset[Path] = frozenset(), root: Path | None = None
) -> Json:
    absolute = Path(os.path.abspath(path))
    # Paths under root are recorded relative to it so identical trees in different checkouts match.
    label = (
        str(absolute.relative_to(root)) if root and absolute.is_relative_to(root) else str(absolute)
    )
    try:
        info = absolute.lstat()
    except FileNotFoundError:
        return {"path": label, "missing": True}
    if absolute in seen:
        raise ExecutionError(f"cyclic input path: {absolute}")
    visited = seen | {absolute}
    result: Object = {"path": label, "mode": info.st_mode}
    if stat.S_ISLNK(info.st_mode):
        target = os.readlink(absolute)
        result["link"] = target
        result["target"] = file_identity(absolute.parent / target, visited, root)
    elif stat.S_ISREG(info.st_mode):
        with absolute.open("rb") as source:
            result["sha256"] = hashlib.file_digest(source, "sha256").hexdigest()
    elif stat.S_ISDIR(info.st_mode):
        result["children"] = [
            file_identity(child, visited, root) for child in sorted(absolute.iterdir())
        ]
    else:
        raise ExecutionError(f"unsupported input file type: {absolute}")
    return result


def file_hash(path: Path) -> str:
    if not path.is_file() or path.is_symlink():
        raise ExecutionError(f"evidence is not a regular file: {path}", 3)
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def unit_digest(unit: Object) -> str:
    payload: Object = {
        key: unit.get(key)
        for key in (
            "id",
            "kind",
            "repo",
            "skill",
            "spec",
            "owns",
            "verify",
            "depends_on",
            "risk",
            "shipment",
        )
    }
    if unit.get("invariants") is not None:
        payload["invariants"] = unit["invariants"]
    if unit.get("assumptions") is not None:
        payload["assumptions"] = unit["assumptions"]
    return digest(payload)


def unit_depths(dag: Object) -> dict[str, int]:
    raw_units = dag.get("units")
    if not isinstance(raw_units, list):
        return {}
    units = [obj(u, "unit") for u in raw_units if isinstance(u, dict)]
    depths: dict[str, int] = {text(u.get("id"), "unit.id"): 0 for u in units}
    for _ in range(len(units)):
        changed = False
        for u in units:
            uid = text(u.get("id"), "unit.id")
            raw_deps = u.get("depends_on")
            deps = [str(d) for d in raw_deps] if isinstance(raw_deps, list) else []
            for dep in deps:
                if dep in depths and depths[dep] + 1 > depths[uid]:
                    depths[uid] = depths[dep] + 1
                    changed = True
        if not changed:
            break
    return depths


def validate_evidence_paths(value: Json, label: str = "evidence_paths") -> list[str]:
    paths = strings(value, label)
    if not paths:
        raise ExecutionError(f"{label} must be a non-empty array of relative paths")
    cleaned: list[str] = []
    for raw in paths:
        item = raw.strip()
        if not item or "\0" in item or item.startswith("/") or ".." in Path(item).parts:
            raise ExecutionError(
                f"{label} entry {raw!r} must be a non-empty relative path without '..'"
            )
        cleaned.append(item)
    return cleaned


def validate_unit_assumptions(dag: Object, unit: Object) -> list[Object]:
    raw = unit.get("assumptions")
    if raw is None:
        return []
    uid = text(unit.get("id"), "unit.id")
    if not isinstance(raw, list):
        raise ExecutionError(f"{uid}: assumptions must be an array")
    raw_units = dag.get("units")
    all_ids = (
        {text(obj(item).get("id")) for item in raw_units if isinstance(item, dict)}
        if isinstance(raw_units, list)
        else {uid}
    )
    declared_deps = set(strings(unit.get("depends_on", []), f"{uid}.depends_on"))
    seen_ids: set[str] = set()
    validated: list[Object] = []
    for index, entry in enumerate(raw):
        item = obj(entry, f"{uid}.assumptions[{index}]")
        aid = text(item.get("id"), f"{uid}.assumptions[{index}].id").strip()
        if not aid:
            raise ExecutionError(f"{uid}: assumptions[{index}] needs a non-empty id")
        if aid in seen_ids:
            raise ExecutionError(f"{uid}: duplicate assumptions id {aid}")
        seen_ids.add(aid)
        dep = text(item.get("dependency"), f"{uid}.assumptions[{index}].dependency").strip()
        if dep == uid:
            raise ExecutionError(f"{uid}: assumption {aid} cannot depend on itself")
        if dep not in all_ids:
            raise ExecutionError(f"{uid}: assumption {aid} references unknown unit {dep}")
        if dep not in declared_deps:
            raise ExecutionError(
                f"{uid}: assumption {aid} dependency {dep} must be listed in depends_on"
            )
        subject = text(item.get("subject"), f"{uid}.assumptions[{index}].subject").strip()
        expected = text(item.get("expected"), f"{uid}.assumptions[{index}].expected").strip()
        if not subject or not expected:
            raise ExecutionError(f"{uid}: assumption {aid} needs non-empty subject and expected")
        ev_raw = item.get("evidence_paths") if "evidence_paths" in item else item.get("evidence")
        ev_paths = validate_evidence_paths(ev_raw, f"{uid}.assumptions[{index}].evidence_paths")
        record: Object = {
            "id": aid,
            "dependency": dep,
            "subject": subject,
            "expected": expected,
            "evidence_paths": cast(list[Json], ev_paths),
        }
        kind = item.get("kind")
        if kind is not None:
            if not isinstance(kind, str) or kind not in ASSUMPTION_KINDS:
                raise ExecutionError(
                    f"{uid}: assumption {aid} kind must be one of {', '.join(ASSUMPTION_KINDS)}"
                )
            record["kind"] = kind
        validated.append(record)
    return validated


def write_design_assertions(
    path: Path,
    *,
    unit: Object,
    dependency_id: Object,
    assertions: list[Object],
) -> Object:
    uid = text(unit.get("id"), "unit.id")
    spec_dig = unit_digest(unit)
    dep_json = json.dumps(dependency_id, sort_keys=True, separators=(",", ":"))
    lines = [
        f"# Design assertions: {uid}",
        "",
        f"- spec_digest: {spec_dig}",
        f"- dependency_identity_json: {dep_json}",
        "",
        "## Assertions",
    ]
    normalized: list[Json] = []
    for index, item in enumerate(assertions):
        aid = text(item.get("id"), f"assertions[{index}].id").strip()
        ev = str(item.get("evidence") or "").strip()
        exp = text(item.get("expected"), f"assertions[{index}].expected").strip()
        lines.append(f"- {aid} [{ev}]: {exp}" if ev else f"- {aid}: {exp}")
        normalized.append({"id": aid, "evidence": ev, "expected": exp})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {
        "path": str(path),
        "spec_digest": spec_dig,
        "dependency_identity": dependency_id,
        "assertions": normalized,
        "stale": False,
    }


def read_design_assertions(
    path: Path,
    *,
    store: Store | None = None,
    unit: Object | None = None,
) -> Object:
    if not path.is_file():
        return {
            "exists": False,
            "structured": False,
            "path": str(path),
            "spec_digest": None,
            "dependency_identity": None,
            "assertions": [],
            "stale": False,
        }
    content = path.read_text(encoding="utf-8", errors="replace")
    recorded_spec: str | None = None
    recorded_dep: Object | None = None
    has_spec_header = False
    has_dep_header = False
    assertions: list[Json] = []
    in_assertions = False
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if line.startswith("- spec_digest:"):
            has_spec_header = True
            recorded_spec = line.removeprefix("- spec_digest:").strip() or None
            continue
        if line.startswith("- dependency_identity_json:"):
            has_dep_header = True
            raw_json = line.removeprefix("- dependency_identity_json:").strip()
            try:
                parsed = json.loads(raw_json)
                if isinstance(parsed, dict):
                    recorded_dep = cast(Object, parsed)
            except ValueError:
                recorded_dep = None
            continue
        if line.startswith("## "):
            in_assertions = line.lower().startswith("## assertion")
            continue
        if in_assertions and line.startswith("- "):
            body = line[2:].strip()
            if ":" in body:
                head, exp = body.split(":", 1)
                head = head.strip()
                ev = ""
                if "[" in head and head.endswith("]"):
                    aid_part, ev_part = head.split("[", 1)
                    head = aid_part.strip()
                    ev = ev_part[:-1].strip()
                if head and exp.strip():
                    assertions.append({"id": head, "evidence": ev, "expected": exp.strip()})
    structured = has_spec_header or has_dep_header
    stale = False
    if structured and unit is not None:
        if recorded_spec is None or recorded_spec != unit_digest(unit):
            stale = True
        elif store is not None:
            try:
                current_dep = dependency_identity(store, unit)
            except ExecutionError:
                stale = True
            else:
                if recorded_dep != current_dep:
                    stale = True
    return {
        "exists": True,
        "structured": structured,
        "path": str(path),
        "spec_digest": recorded_spec,
        "dependency_identity": recorded_dep,
        "assertions": assertions,
        "stale": stale,
    }


@dataclass
class Store:
    dag_path: Path
    state_path: Path

    def dag(self) -> Object:
        dag = read_json(self.dag_path)
        values = dag.get("units")
        if not isinstance(values, list):
            raise ExecutionError("DAG must contain a units array")
        ids: set[str] = set()
        for value in values:
            unit = obj(value, "unit")
            name = text(unit.get("id"), "unit.id")
            if name in ids:
                raise ExecutionError(f"duplicate unit: {name}")
            ids.add(name)
        return dag

    def units(self, dag: Object | None = None) -> dict[str, Object]:
        if dag is None:
            dag = self.dag()
        return {
            text(unit.get("id")): unit
            for unit in (obj(value) for value in cast(list[Json], dag["units"]))
        }

    def unit(self, name: str) -> Object:
        units = self.units()
        if name not in units:
            raise ExecutionError(f"unknown unit: {name}")
        return units[name]

    def initial(self, dag: Object) -> Object:
        return {
            "schema_version": 1,
            "dag_path": str(self.dag_path.resolve()),
            "task": dag.get("task"),
            "merges": {},
            "groups": {},
            "checks": {},
            "phases": {},
        }

    def read(self, dag: Object | None = None) -> Object:
        if dag is None:
            dag = self.dag()
        state = read_json(self.state_path) if self.state_path.exists() else self.initial(dag)
        if state.get("schema_version") != 1:
            raise ExecutionError("unsupported execution sidecar schema")
        resolved_dag = self.dag_path.resolve()
        local_snapshot = self.state_path.resolve().parent / "dag.snapshot.json"
        stored_dag = state.get("dag_path")
        same_task = state.get("task") == dag.get("task")
        dag_matches = stored_dag == str(resolved_dag) or (
            same_task
            and local_snapshot.is_file()
            and (resolved_dag == local_snapshot or stored_dag == str(local_snapshot))
        )
        if not dag_matches or not same_task:
            raise ExecutionError("execution sidecar belongs to a different DAG")
        for key in ("merges", "groups", "checks", "phases"):
            obj(state.get(key), key)
        return state

    @contextmanager
    def locked(self) -> Iterator[None]:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(
            f"{self.state_path}.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def save_locked(self, state: Object) -> None:
        descriptor, temporary = tempfile.mkstemp(dir=self.state_path.parent)
        try:
            with os.fdopen(descriptor, "w") as output:
                json.dump(state, output, sort_keys=True, indent=2)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.state_path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    @contextmanager
    def edit(self) -> Iterator[Object]:
        with self.locked():
            state = self.read()
            yield state
            self.save_locked(state)


def dependency_identity(store: Store, unit: Object) -> Object:
    result: Object = {}
    for name in strings(unit.get("depends_on", [])):
        dependency = store.unit(name)
        identity: Object = {"spec_digest": unit_digest(dependency)}
        if dependency.get("kind") == "context":
            identity["result_sha256"] = file_hash(Path(text(dependency.get("result"))))
        else:
            head = dependency.get("head_commit")
            if not isinstance(head, str):
                raise ExecutionError("dependency head_commit must be a string")
            identity["head_commit"] = head
        result[name] = identity
    return result


def _test_region_identity(worktree: Path, path: Path, value: Json) -> Object:
    if not path.is_relative_to(worktree) or path.resolve(strict=True) != path:
        raise ExecutionError(f"test region path must be canonical and inside the worktree: {path}")
    region = obj(value, f"test region for {path}")
    start = text(region.get("start"), f"test region start for {path}")
    end = text(region.get("end"), f"test region end for {path}")
    if start == end or any("\r" in marker or "\n" in marker for marker in (start, end)):
        raise ExecutionError(f"test region markers must be distinct single lines: {path}")
    try:
        start_marker, end_marker = start.encode(), end.encode()
    except UnicodeEncodeError as error:
        raise ExecutionError(f"test region markers must be UTF-8: {path}") from error

    with path.open("rb") as source:
        mode = os.fstat(source.fileno()).st_mode
        lines = source.read().splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip(b"\r\n") == start_marker]
    ends = [i for i, line in enumerate(lines) if line.rstrip(b"\r\n") == end_marker]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ExecutionError(f"test region needs one ordered pair of marker lines: {path}")
    content = b"".join(lines[starts[0] : ends[0] + 1])
    return {
        "path": str(path),
        "mode": mode,
        "test_region_sha256": hashlib.sha256(content).hexdigest(),
    }


def phase_binding(store: Store, request: Object) -> Object:
    name = text(request.get("unit"))
    unit = store.unit(name)
    worktree = Path(text(request.get("worktree"))).resolve()
    if worktree != Path(git(worktree, "rev-parse", "--show-toplevel")).resolve():
        raise ExecutionError("phase worktree must be a repository root")
    inputs = strings(request.get("inputs"))
    artifacts = strings(request.get("artifacts"))
    if not inputs or not artifacts:
        raise ExecutionError("phase needs input and artifact evidence")
    test_regions = obj(request.get("test_regions", {}), "test_regions")
    if "test_regions" in request and request.get("phase") not in TEST_PHASES:
        raise ExecutionError("test_regions is only supported for test_author, test_review and red")
    if unknown := test_regions.keys() - inputs:
        raise ExecutionError(
            f"test region paths must be phase inputs: {', '.join(sorted(unknown))}"
        )
    for path in inputs:
        if not Path(path).is_file():
            raise ExecutionError(f"phase input is missing or not a regular file: {path}")
    return {
        "unit_digest": unit_digest(unit),
        "base_commit": unit.get("base_commit"),
        "worktree": str(worktree),
        "git_dir": git(worktree, "rev-parse", "--absolute-git-dir"),
        "procedure_version": PROCEDURE,
        "dependency_identity": dependency_identity(store, unit),
        "inputs": [
            _test_region_identity(worktree, Path(path), test_regions[path])
            if path in test_regions
            else file_identity(Path(path))
            for path in inputs
        ],
        "artifacts": [{"path": path, "sha256": file_hash(Path(path))} for path in artifacts],
    }


def phase_save(store: Store, request: Object) -> Object:
    phase = text(request.get("phase"))
    if (
        phase not in PHASES
        or request.get("status") != "complete"
        or request.get("procedure_version") != PROCEDURE
    ):
        raise ExecutionError("unsupported phase, status or procedure version")
    binding = phase_binding(store, request)
    if request.get("dependency_identity") != binding["dependency_identity"]:
        raise ExecutionError("phase dependency identity is stale", 3)
    receipt = {**request, "binding": binding}
    with store.edit() as state:
        phases = obj(state["phases"])
        name = text(request.get("unit"))
        for successor in PHASES[PHASES.index(phase) + 1 :]:
            phases.pop(f"{name}:{successor}", None)
        phases[f"{name}:{phase}"] = receipt
    return receipt


def phase_resume(store: Store, name: str, phase: str, worktree: str | None) -> Object:
    if phase not in PHASES:
        raise ExecutionError("unsupported recoverable phase")
    stale = False
    receipt: Object = {}
    with store.edit() as state:
        phases = obj(state["phases"])
        value = phases.get(f"{name}:{phase}")
        if isinstance(value, dict):
            receipt = value
            try:
                stale = (
                    receipt.get("procedure_version") != PROCEDURE
                    or (
                        worktree is not None
                        and str(Path(worktree).resolve()) != receipt.get("worktree")
                    )
                    or phase_binding(store, receipt) != receipt.get("binding")
                )
            except (ExecutionError, OSError, RuntimeError):
                stale = True
        else:
            stale = True
        if stale:
            for successor in PHASES[PHASES.index(phase) :]:
                phases.pop(f"{name}:{successor}", None)
    if stale:
        raise ExecutionError(f"phase evidence is stale or absent: {name}:{phase}", 3)
    return receipt
