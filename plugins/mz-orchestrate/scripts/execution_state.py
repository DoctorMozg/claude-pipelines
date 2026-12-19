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


def file_identity(path: Path, seen: frozenset[Path] = frozenset()) -> Json:
    absolute = Path(os.path.abspath(path))
    try:
        info = absolute.lstat()
    except FileNotFoundError:
        return {"path": str(absolute), "missing": True}
    if absolute in seen:
        raise ExecutionError(f"cyclic input path: {absolute}")
    visited = seen | {absolute}
    result: Object = {"path": str(absolute), "mode": info.st_mode}
    if stat.S_ISLNK(info.st_mode):
        target = os.readlink(absolute)
        result["link"] = target
        result["target"] = file_identity(absolute.parent / target, visited)
    elif stat.S_ISREG(info.st_mode):
        with absolute.open("rb") as source:
            result["sha256"] = hashlib.file_digest(source, "sha256").hexdigest()
    elif stat.S_ISDIR(info.st_mode):
        result["children"] = [file_identity(child, visited) for child in sorted(absolute.iterdir())]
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
    return digest(payload)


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
        if state.get("dag_path") != str(self.dag_path.resolve()) or state.get("task") != dag.get(
            "task"
        ):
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
