from __future__ import annotations

import logging
import os
import signal
import subprocess
import tempfile
from contextlib import suppress
from pathlib import Path
from time import monotonic, time
from typing import cast

from execution_state import (
    ExecutionError,
    Json,
    Object,
    Store,
    digest,
    file_hash,
    file_identity,
    git,
    obj,
    strings,
    text,
)


def check_context(request: Object) -> Object | None:
    context = request.get("cache_context")
    if not isinstance(context, dict) or context.get("complete") is not True:
        return None
    toolchain = context.get("toolchain")
    extras = context.get("extra_inputs")
    if not isinstance(toolchain, str) or not toolchain or not isinstance(extras, list):
        return None
    if any(not isinstance(path, str) or not Path(path).is_absolute() for path in extras):
        return None
    return context


def check_environment_digest() -> str:
    return digest({key: value for key, value in os.environ.items()})


def fingerprint(
    worktree: Path,
    request: Object,
    context: Object | None,
    *,
    environment_digest: str | None = None,
) -> str:
    names = git(worktree, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split(
        "\0"
    )
    paths = sorted({name for name in names if name})
    index_path = Path(git(worktree, "rev-parse", "--path-format=absolute", "--git-path", "index"))
    info: Object = {
        "worktree": str(worktree),
        "git_dir": git(worktree, "rev-parse", "--absolute-git-dir"),
        "common_dir": git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir"),
        "head": git(worktree, "rev-parse", "HEAD"),
        "index": file_identity(index_path),
        "files": [file_identity(worktree / name) for name in paths],
        "command": request.get("command"),
        "timeout_seconds": request.get("timeout_seconds"),
        "environment_digest": environment_digest or check_environment_digest(),
        "cache_context": context,
        "extra_inputs": [
            file_identity(Path(path)) for path in strings(context.get("extra_inputs", []))
        ]
        if context is not None
        else [],
    }
    return digest(info)


def log_directory(store: Store, worktree: Path, context: Object | None) -> Path:
    directory = store.state_path.resolve().parent / f"{store.state_path.stem}.logs"
    # Receipts must not invalidate themselves merely by being written. Inside a
    # worktree they belong in an ignored state directory, never the source set.
    try:
        relative = directory.relative_to(worktree)
    except ValueError:
        pass
    else:
        result = subprocess.run(
            ["git", "-C", str(worktree), "check-ignore", "--no-index", "--quiet", str(relative)],
            capture_output=True,
            check=False,
        )
        if result.returncode:
            raise ExecutionError("execution state/log directory inside worktree must be ignored")
    if context is not None:
        for value in strings(context.get("extra_inputs", [])):
            extra = Path(value).resolve()
            if extra == directory or extra in directory.parents:
                raise ExecutionError("command logs cannot be inside a declared input")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def receipt_repo(store: Store, worktree: Path) -> str | None:
    repos = {value for unit in store.units().values() if isinstance(value := unit.get("repo"), str)}
    if str(worktree) in repos:
        return str(worktree)
    if not repos:
        return None
    common_dir = git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir")
    matches = []
    for repo in sorted(repos):
        try:
            if (
                git(Path(repo), "rev-parse", "--path-format=absolute", "--git-common-dir")
                == common_dir
            ):
                matches.append(repo)
        except ExecutionError:
            logging.debug("cannot identify check timing repository %s", repo)
    return matches[0] if len(matches) == 1 else None


def compact_result(result: Object, code: int) -> Object:
    compact = {key: value for key, value in result.items() if key != "tail"}
    if code and "tail" in result:
        excerpt = "\n".join(strings(result["tail"]))[-1600:]
        compact["tail"] = cast(list[Json], excerpt.splitlines())
    return compact


def run_check(
    store: Store,
    request: Object,
    *,
    lease: tuple[int, str] | None = None,
) -> tuple[Object, int]:
    name = text(request.get("id"), "check.id")
    command = text(request.get("command"), "check.command")
    timeout = request.get("timeout_seconds", 600)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise ExecutionError("timeout_seconds must be positive")
    worktree = Path(text(request.get("worktree"))).resolve()
    if worktree != Path(git(worktree, "rev-parse", "--show-toplevel")).resolve():
        raise ExecutionError("check worktree must be a repository root")
    context = check_context(request)
    directory = log_directory(store, worktree, context)
    before = fingerprint(worktree, request, context)
    repo = receipt_repo(store, worktree)
    if lease is not None and lease[1] != before:
        raise ExecutionError("durable check inputs changed before execution", 3)
    with store.edit() as state:
        previous = obj(state["checks"]).get(name)
        if (
            lease is None
            and context is not None
            and isinstance(previous, dict)
            and previous.get("fingerprint") == before
            and previous.get("cacheable") is True
            and previous.get("exit_code") == 0
        ):
            try:
                valid = file_hash(Path(text(previous.get("log")))) == previous.get("log_sha256")
            except ExecutionError:
                valid = False
            if valid:
                return {key: value for key, value in previous.items() if key != "command"} | {
                    "reused": True
                }, 0
    descriptor, log_name = tempfile.mkstemp(prefix="check-", suffix=".log", dir=directory)
    log = Path(log_name)
    timed_out = False
    with os.fdopen(descriptor, "wb") as output:
        started = monotonic()
        process = subprocess.Popen(
            ["bash", "--noprofile", "--norc", "-c", command],
            cwd=worktree,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            pass_fds=() if lease is None else (lease[0],),
        )
        try:
            exit_code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            exit_code = 124
            output.write(b"\nexecution: command timed out\n")
        duration = monotonic() - started
        finished_at = time()
    fingerprint_error: str | None = None
    try:
        after: str | None = fingerprint(worktree, request, context)
    except (ExecutionError, OSError, RuntimeError) as error:
        after = None
        fingerprint_error = str(error)[:1500]
        logging.error("check input fingerprint unavailable after execution: %s", fingerprint_error)
    with log.open("rb") as output_bytes:
        output_bytes.seek(max(0, log.stat().st_size - 65536))
        tail = [
            line[:1000]
            for line in output_bytes.read(65536).decode(errors="replace").splitlines()[-20:]
        ]
    receipt: Object = {
        "id": name,
        "worktree": str(worktree),
        "repo": repo,
        "duration_seconds": duration,
        "finished_at": finished_at,
        "command": command,
        "fingerprint": before,
        "after_fingerprint": after,
        "fingerprint_error": fingerprint_error,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "cacheable": context is not None and before == after and exit_code == 0,
        "log": str(log),
        "log_sha256": file_hash(log),
        "tail": cast(list[Json], tail),
        "reused": False,
    }
    result_code = 1 if exit_code != 0 else 4 if fingerprint_error is not None else 0
    if lease is not None and before != after:
        result_code = 3
    result = {key: value for key, value in receipt.items() if key != "command"}
    with store.edit() as state:
        obj(state["checks"])[name] = receipt
        if lease is not None:
            job = obj(obj(state["check_jobs"])[name])
            job.pop("request")
            job.update({"status": "complete", "result": result, "code": result_code})
    return result, result_code
