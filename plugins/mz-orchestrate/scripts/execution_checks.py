from __future__ import annotations

import logging
import math
import os
import signal
import subprocess
import tempfile
from contextlib import suppress
from pathlib import Path
from time import monotonic, time
from typing import cast

from execution_retry import (
    RetryCheck,
    RetrySnapshot,
    current_grant,
    isolated_retry_command,
    osv_passed,
    private_storage,
    require,
)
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

RETRY_FIELDS = {"retry_launch", "retry_unit", "retry_stage"}
PROTECTED_FULL_CHECK_TIMEOUT = 7200


def retry_check(request: Object, worktree: Path) -> RetryCheck | None:
    if not RETRY_FIELDS.intersection(request):
        return None
    stage = text(request.get("retry_stage"), "retry_stage")
    require(stage in {"candidate", "staged", "osv"}, "unknown protected verification stage")
    require(
        "cache_context" in request and request["cache_context"] is None,
        "protected verification requires cache_context: null",
    )
    return RetryCheck(
        text(request.get("retry_unit")), text(request.get("retry_launch")), stage, worktree
    )


def check_timeout(request: Object, retry: RetryCheck | None) -> int | float:
    full_check = retry is not None and retry.stage in {"candidate", "staged"}
    minimum = PROTECTED_FULL_CHECK_TIMEOUT if full_check else 600
    timeout = request.get("timeout_seconds", minimum)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ExecutionError("timeout_seconds must be finite and positive")
    if full_check:
        require(timeout >= minimum, f"full verification needs at least {minimum} seconds")
    return timeout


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
        "index": (
            git(worktree, "ls-files", "--stage", "-z")
            if request.get("retry_launch") is not None
            else file_identity(index_path)
        ),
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


def current_retry_fingerprint(worktree: Path, receipt: Object) -> str:
    return fingerprint(
        worktree,
        receipt,
        None,
        environment_digest=text(receipt.get("environment_digest")),
    )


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
    worktree = Path(text(request.get("worktree"))).resolve()
    if worktree != Path(git(worktree, "rev-parse", "--show-toplevel")).resolve():
        raise ExecutionError("check worktree must be a repository root")
    context = check_context(request)
    retry = retry_check(request, worktree)
    timeout = check_timeout(request, retry)
    retry_identity = None
    invocation = ["bash", "--noprofile", "--norc", "-c", command]
    if retry is not None:
        require(
            lease is not None,
            "protected verification requires its durable job lease",
        )
        require(
            not os.environ.get("SKIP"), "protected checks require both hook stages without SKIP"
        )
        dag = store.dag()
        state = store.read(dag)
        retry_identity = retry.identity(RetrySnapshot(store, dag, state), command)
        grant = current_grant(state, retry.unit)
        job = obj(obj(state.get("check_jobs")).get(name), "protected check job")
        require(
            obj(grant.get("check_jobs")).get(retry.stage) == name
            and job.get("retry_identity") == retry_identity,
            "verification job differs from the consumed launch and tree",
        )
        invocation = isolated_retry_command(private_storage(store), invocation)
    directory = log_directory(store, worktree, context)
    environment = check_environment_digest()
    inputs = request if retry is None else request | {"timeout_seconds": timeout}
    before = fingerprint(worktree, inputs, context, environment_digest=environment)
    repo = receipt_repo(store, worktree)
    if lease is not None and lease[1] != before:
        raise ExecutionError("durable check inputs changed before execution", 3)
    with store.edit() as state:
        previous = obj(state["checks"]).get(name)
        check_id_available(state, name, retry)
        if isinstance(previous, dict) and previous.get("retry_launch") is not None:
            raise ExecutionError("protected check receipt IDs are immutable", 3)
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
        if retry is not None:
            with store.edit() as state:
                job = obj(obj(state["check_jobs"])[name])
                job["log"] = str(log)
        started = monotonic()
        process = subprocess.Popen(
            invocation,
            cwd=worktree,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            pass_fds=() if lease is None or retry is not None else (lease[0],),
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
        after: str | None = fingerprint(
            worktree,
            inputs,
            context,
            environment_digest=environment,
        )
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
    if retry is not None:
        receipt.update(
            {
                "retry_unit": retry.unit,
                "retry_launch": retry.launch,
                "retry_stage": retry.stage,
                "retry_identity": retry_identity,
                "timeout_seconds": timeout,
                "environment_digest": environment,
            }
        )
    result_code = 1 if exit_code != 0 else 4 if fingerprint_error is not None else 0
    if (lease is not None or retry is not None) and before != after:
        result_code = 3
    if retry is not None and retry.stage == "osv" and result_code == 0 and not osv_passed(log):
        receipt["verification_error"] = "the all-files OSV hook did not report Passed"
        result_code = 3
    result = {key: value for key, value in receipt.items() if key != "command"}
    with store.edit() as state:
        checks = obj(state["checks"])
        previous = checks.get(name)
        check_id_available(state, name, retry)
        if isinstance(previous, dict) and previous.get("retry_launch") is not None:
            raise ExecutionError("protected check receipt IDs are immutable", 3)
        if retry is not None:
            snapshot = RetrySnapshot(store, store.dag(), state)
            require(
                retry.identity(snapshot, command) == retry_identity,
                "tree changed during protected verification",
            )
            if retry.stage == "candidate":
                grant = current_grant(state, retry.unit)
                require(
                    "candidate_check" not in grant,
                    "candidate check already recorded for this launch",
                )
                grant["candidate_check"] = name
        checks[name] = receipt
        if lease is not None:
            job = obj(obj(state["check_jobs"])[name])
            job.pop("request")
            job.update(
                {
                    "status": "complete",
                    "result": result,
                    "code": result_code,
                    "finished_at": time(),
                }
            )
    return result, result_code


def check_id_available(state: Object, name: str, retry: RetryCheck | None) -> None:
    job = obj(state.get("check_jobs", {})).get(name)
    if retry is None and isinstance(job, dict) and job.get("retry") is not None:
        raise ExecutionError("check ID belongs to a protected verification job", 3)
