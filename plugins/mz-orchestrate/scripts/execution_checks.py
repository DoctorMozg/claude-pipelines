from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
from contextlib import ExitStack, suppress
from fnmatch import fnmatchcase
from pathlib import Path
from time import monotonic, time
from typing import IO, cast

from execution_redact import redact_bytes, redact_text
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
# Only variables that can change a result key the cache; the rest of the environment is noise.
ENVIRONMENT_NAMES = {"PATH", "VIRTUAL_ENV", "LANG"}
ENVIRONMENT_PATTERNS = ("LC_*", "*_VERSION")
LONG_CHECK_SECONDS = 600
DEFAULT_MIN_FREE_GIB = 5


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
    declared = context.get("env", [])
    if not isinstance(declared, list) or any(not isinstance(name, str) for name in declared):
        return None
    return context


def check_environment_digest(context: Object | None = None, *, strict: bool = False) -> str:
    # Protected verification keeps hashing everything; ordinary checks hash the allowlist.
    if strict:
        return digest(dict(os.environ))
    declared = set(strings(context.get("env", []))) if context is not None else set()
    return digest(
        {
            key: value
            for key, value in os.environ.items()
            if key in ENVIRONMENT_NAMES | declared
            or any(fnmatchcase(key, pattern) for pattern in ENVIRONMENT_PATTERNS)
        }
    )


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
    protected = request.get("retry_launch") is not None
    info: Object = {
        "tree": git(worktree, "rev-parse", "HEAD^{tree}"),
        "index": git(worktree, "ls-files", "--stage", "-z"),
        "files": [file_identity(worktree / name, root=worktree) for name in paths],
        "command": request.get("command"),
        "retry_failed": request.get("retry_failed"),
        "timeout_seconds": request.get("timeout_seconds"),
        "environment_digest": environment_digest or check_environment_digest(context),
        "cache_context": context,
        "extra_inputs": [
            file_identity(Path(path)) for path in strings(context.get("extra_inputs", []))
        ]
        if context is not None
        else [],
    }
    if protected:
        # Protected receipts stay bound to one checkout and commit; ordinary ones are content-only.
        info["location"] = {
            "worktree": str(worktree),
            "git_dir": git(worktree, "rev-parse", "--absolute-git-dir"),
            "common_dir": git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir"),
            "head": git(worktree, "rev-parse", "HEAD"),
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


def osv_entries(source: Path) -> list[tuple[str, str, Path]]:
    entries: list[tuple[str, str, Path]] = []
    for entry in git(source, "ls-files", "--stage", "-z").split("\0"):
        if not entry:
            continue
        metadata, name = entry.split("\t", 1)
        mode, object_id, stage = metadata.split()
        path = source / name
        require(
            stage == "0"
            and mode in {"100644", "100755"}
            and path.resolve() == path
            and path.is_relative_to(source),
            "OSV snapshot requires regular tracked files",
        )
        entries.append((mode, object_id, path))
    return entries


def verify_osv_tree(source: Path, tree: str) -> None:
    mismatch = "OSV snapshot does not match the verified tree"
    require(
        git(source, "write-tree") == tree and not git(source, "ls-files", "--others", "-z"),
        mismatch,
    )
    object_format = git(source, "rev-parse", "--show-object-format")
    for mode, object_id, path in osv_entries(source):
        info = path.lstat()
        require(
            stat.S_ISREG(info.st_mode) and bool(info.st_mode & stat.S_IXUSR) == (mode == "100755"),
            mismatch,
        )
        blob = hashlib.new(object_format, f"blob {info.st_size}\0".encode())
        with path.open("rb") as content:
            while chunk := content.read(128 * 1024):
                blob.update(chunk)
        require(blob.hexdigest() == object_id, mismatch)


def prepare_osv_tree(worktree: Path, scratch: Path, tree: str) -> Path:
    require(
        not os.environ.keys() & set(git(worktree, "rev-parse", "--local-env-vars").splitlines()),
        "OSV snapshot requires an independent Git environment",
    )
    source = scratch / "source"
    source.mkdir()
    git(
        source,
        "init",
        "--quiet",
        "--template=",
        f"--object-format={git(worktree, 'rev-parse', '--show-object-format')}",
    )
    objects = git(worktree, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    (source / ".git/objects/info/alternates").write_text(f"{objects}\n", encoding="utf-8")
    git(source, "read-tree", tree)
    # Read raw blobs so checkout filters cannot change scanner inputs or run outside the sandbox.
    for mode, object_id, path in osv_entries(source):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as target:
            result = subprocess.run(
                ["git", "cat-file", "blob", object_id], cwd=source, stdout=target, check=False
            )
        require(result.returncode == 0, "could not materialize OSV snapshot blob")
        path.chmod(0o755 if mode == "100755" else 0o644)
    verify_osv_tree(source, tree)
    return source


def retry_failed_command(request: Object, retry: RetryCheck | None) -> str | None:
    declared = request.get("retry_failed")
    if declared is None:
        return None
    require(retry is None, "protected verification cannot declare retry_failed")
    if not isinstance(declared, dict) or not isinstance(declared.get("command"), str):
        raise ExecutionError(f"retry_failed must be an object with a command, got {declared!r}")
    return text(declared["command"], "retry_failed.command")


def preflight_floor_gib(request: Object, timeout: int | float) -> float | None:
    floor = request.get("min_free_gib", DEFAULT_MIN_FREE_GIB)
    if isinstance(floor, bool) or not isinstance(floor, (int, float)) or floor < 0:
        raise ExecutionError(f"min_free_gib must be a non-negative number, got {floor!r}")
    if timeout < LONG_CHECK_SECONDS and request.get("long") is not True:
        return None
    return floor


def preflight_problem(floor_gib: float, command: str, worktree: Path) -> str | None:
    free_gib = shutil.disk_usage(worktree).free / 2**30
    if free_gib < floor_gib:
        return f"preflight: {free_gib:.1f} GiB free on the worktree disk, need {floor_gib:g} GiB"
    if not re.search(r"\bdocker\b", command):
        return None
    try:
        info = subprocess.run(["docker", "info"], capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"preflight: docker info could not run: {error}"
    if info.returncode:
        return (
            f"preflight: docker info exited {info.returncode}, the Docker daemon is not answering"
        )
    return None


def run_command(
    invocation: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None,
    output: IO[bytes],
    timeout: int | float,
    pass_fds: tuple[int, ...],
) -> tuple[int, bool]:
    process = subprocess.Popen(
        invocation,
        cwd=cwd,
        env=env,
        stdout=output,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        pass_fds=pass_fds,
    )
    try:
        return process.wait(timeout=timeout), False
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        output.seek(0, os.SEEK_END)
        output.write(b"\nexecution: command timed out\n")
        return 124, True


def log_is_intact(receipt: Object) -> bool:
    try:
        return file_hash(Path(text(receipt.get("log")))) == receipt.get("log_sha256")
    except ExecutionError:
        return False


def number(value: Json, default: float = 0.0) -> float:
    return (
        float(value) if isinstance(value, int | float) and not isinstance(value, bool) else default
    )


def find_reusable(
    checks: Object, name: str, before: str
) -> tuple[str, Object, str] | tuple[None, None, str]:
    """Return (receipt id, receipt, reason) for a passing receipt with this fingerprint."""
    previous = checks.get(name)
    if not isinstance(previous, dict):
        reason = "no_prior_receipt"
    elif previous.get("exit_code") != 0:
        reason = "prior_failed"
    elif previous.get("cacheable") is not True:
        reason = "prior_not_cacheable"
    elif previous.get("fingerprint") != before:
        reason = "fingerprint_changed"
    elif not log_is_intact(previous):
        reason = "log_missing_or_corrupt"
    else:
        return name, previous, "exact_fingerprint_match"
    # Same content under another check ID (another worktree, or staged after candidate).
    others = [
        (other, receipt)
        for other, receipt in checks.items()
        if other != name
        and isinstance(receipt, dict)
        and receipt.get("retry_launch") is None
        and receipt.get("exit_code") == 0
        and receipt.get("cacheable") is True
        and receipt.get("fingerprint") == before
        and log_is_intact(receipt)
    ]
    if not others:
        return None, None, reason
    source, receipt = max(others, key=lambda item: number(obj(item[1]).get("finished_at")))
    return source, obj(receipt), "content_fingerprint_match"


def record_reuse(state: Object, name: str, source: str, reason: str, where: Object) -> Object:
    checks = obj(state["checks"])
    previous = obj(checks[source])
    saved = number(previous.get("duration_seconds"))
    now = time()
    updated = dict(previous) | {
        "reused": True,
        "reuse_count": int(number(previous.get("reuse_count"))) + 1,
        "time_saved_seconds": number(previous.get("time_saved_seconds")) + saved,
        "cache_decision": "hit",
        "cache_reason": reason,
        "last_reused_at": now,
    }
    checks[source] = updated
    reused = updated | where
    if source != name:
        # The copy answers for this check ID; its own counters start from this one reuse.
        reused |= {"id": name, "reuse_count": 1, "time_saved_seconds": saved}
    checks[name] = reused
    raw_decisions = state.get("cache_decisions")
    decisions: list[Json] = list(raw_decisions) if isinstance(raw_decisions, list) else []
    decision: Object = {
        "id": name,
        "source_id": source,
        "decision": "hit",
        "reason": reason,
        "time_saved_seconds": saved,
        "fingerprint": updated.get("fingerprint"),
        "recorded_at": now,
    }
    decisions.append(decision | where)
    state["cache_decisions"] = decisions
    return {key: value for key, value in reused.items() if key != "command"}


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
    rerun_command = retry_failed_command(request, retry)
    floor = preflight_floor_gib(request, timeout)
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
    environment = check_environment_digest(context, strict=retry is not None)
    inputs = request if retry is None else request | {"timeout_seconds": timeout}
    before = fingerprint(worktree, inputs, context, environment_digest=environment)
    repo = receipt_repo(store, worktree)
    if lease is not None and lease[1] != before:
        raise ExecutionError("durable check inputs changed before execution", 3)
    miss_reason = "no_prior_receipt"
    with store.edit() as state:
        previous = obj(state["checks"]).get(name)
        check_id_available(state, name, retry)
        if isinstance(previous, dict) and previous.get("retry_launch") is not None:
            raise ExecutionError("protected check receipt IDs are immutable", 3)
        if retry is not None:
            miss_reason = "protected_verification"
        elif lease is not None:
            miss_reason = "durable_job_execution"
        elif request.get("cache_context") is None:
            miss_reason = "no_cache_context"
        elif context is None:
            miss_reason = "incomplete_cache_context"
        else:
            source, _, miss_reason = find_reusable(obj(state["checks"]), name, before)
            if source is not None:
                where: Object = {"worktree": str(worktree), "repo": repo}
                return record_reuse(state, name, source, miss_reason, where), 0
    problem = preflight_problem(floor, command, worktree) if floor is not None else None
    if problem is not None:
        logging.error("check %s failed preflight: %s", name, problem)
        failure: Object = {"id": name, "status": "preflight_failed", "message": problem}
        if lease is not None:
            with store.edit() as state:
                job = obj(obj(state["check_jobs"])[name])
                job.pop("request")
                job.update(
                    {"status": "complete", "result": failure, "code": 4, "finished_at": time()}
                )
        return failure, 4
    descriptor, log_name = tempfile.mkstemp(prefix="check-", suffix=".log", dir=directory)
    log = Path(log_name)
    osv_tree = (
        text(retry_identity["tree"]) if retry_identity and retry and retry.stage == "osv" else None
    )
    osv_error: str | None = None
    with os.fdopen(descriptor, "wb") as output, ExitStack() as cleanup:
        raw_output = cleanup.enter_context(tempfile.TemporaryFile(dir=directory))
        if retry is not None:
            with store.edit() as state:
                job = obj(obj(state["check_jobs"])[name])
                job["log"] = str(log)
        started = monotonic()
        check_root = worktree
        check_env = None
        if osv_tree is not None:
            scratch = Path(
                cleanup.enter_context(tempfile.TemporaryDirectory(prefix="mz-osv-", dir="/tmp"))
            )
            check_root = prepare_osv_tree(worktree, scratch, osv_tree)
            check_env = os.environ | {"UV_PROJECT_ENVIRONMENT": str(scratch / "venv")}
        fds = () if lease is None or retry is not None else (lease[0],)
        exit_code, timed_out = run_command(
            invocation,
            cwd=check_root,
            env=check_env,
            output=raw_output,
            timeout=timeout,
            pass_fds=fds,
        )
        first_exit_code: int | None = None
        if rerun_command is not None and exit_code != 0 and not timed_out:
            first_exit_code = exit_code
            raw_output.seek(0, os.SEEK_END)
            raw_output.write(b"\nexecution: rerunning failed tests\n")
            raw_output.flush()
            exit_code, timed_out = run_command(
                ["bash", "--noprofile", "--norc", "-c", rerun_command],
                cwd=check_root,
                env=check_env,
                output=raw_output,
                timeout=timeout,
                pass_fds=fds,
            )
        if osv_tree is not None:
            try:
                verify_osv_tree(check_root, osv_tree)
            except (ExecutionError, OSError) as error:
                osv_error = redact_text(str(error))
                raw_output.write(f"\nexecution: {osv_error}\n".encode())
        duration = monotonic() - started
        finished_at = time()
        raw_output.flush()
        raw_output.seek(0)
        output.write(redact_bytes(raw_output.read()))
        output.flush()
        os.fsync(output.fileno())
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
        fingerprint_error = redact_text(str(error))[:1500]
        logging.error("check input fingerprint unavailable after execution: %s", fingerprint_error)
    with log.open("rb") as output_bytes:
        output_bytes.seek(max(0, log.stat().st_size - 65536))
        tail = [
            redact_text(line)[:1000]
            for line in output_bytes.read(65536).decode(errors="replace").splitlines()[-20:]
        ]
    receipt: Object = {
        "id": name,
        "worktree": str(worktree),
        "repo": repo,
        "duration_seconds": duration,
        "finished_at": finished_at,
        "command": redact_text(command),
        "fingerprint": before,
        "after_fingerprint": after,
        "fingerprint_error": fingerprint_error,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "cacheable": context is not None
        and before == after
        and exit_code == 0
        and first_exit_code is None,
        "log": str(log),
        "log_sha256": file_hash(log),
        "tail": cast(list[Json], tail),
        "reused": False,
    }
    if first_exit_code is not None:
        receipt["first_exit_code"] = first_exit_code
        if exit_code == 0:
            receipt["flaky"] = True
    if retry is None:
        receipt.update(
            {
                "reuse_count": 0,
                "time_saved_seconds": 0.0,
                "cache_decision": "miss",
                "cache_reason": miss_reason,
            }
        )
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
    if osv_tree is not None:
        if result_code == 0 and not osv_passed(log):
            osv_error = "the all-files OSV hook did not report Passed"
        if osv_error is not None:
            receipt["verification_error"] = osv_error
            result_code = 3
        elif result_code == 0:
            receipt["osv_scan_tree"] = osv_tree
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
        raw_decisions = state.get("cache_decisions")
        decisions_list = list(raw_decisions) if isinstance(raw_decisions, list) else []
        decisions_list.append(
            {
                "id": name,
                "worktree": str(worktree),
                "repo": repo,
                "decision": "miss",
                "reason": miss_reason,
                "time_saved_seconds": 0.0,
                "duration_seconds": duration,
                "fingerprint": before,
                "cacheable": receipt["cacheable"],
                "recorded_at": finished_at,
            }
        )
        state["cache_decisions"] = decisions_list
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
