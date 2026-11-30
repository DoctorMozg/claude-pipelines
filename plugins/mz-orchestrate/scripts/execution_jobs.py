from __future__ import annotations

import fcntl
import logging
import os
import subprocess
import sys
from pathlib import Path

from execution_checks import (
    check_context,
    check_environment_digest,
    fingerprint,
    log_directory,
    run_check,
)
from execution_state import ExecutionError, Object, Store, digest, file_hash, git, obj, text


def check_job(store: Store, request: Object, *, start: bool) -> tuple[Object, int]:
    name = text(request.get("id"), "check.id")
    text(request.get("command"), "check.command")
    worktree = Path(text(request.get("worktree"))).resolve()
    if worktree != Path(git(worktree, "rev-parse", "--show-toplevel")).resolve():
        raise ExecutionError("check worktree must be a repository root")
    context = check_context(request)
    directory = log_directory(store, worktree, context)
    current_environment = check_environment_digest()
    lock_path = directory / f"job-{digest(name)}.lock"
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            owned = False
        else:
            owned = True
        state = store.read()
        entry = obj(state.get("check_jobs", {})).get(name)
        job = obj(entry) if entry is not None else {}
        launch_environment = text(job.get("environment_digest", current_environment))
        identity = fingerprint(worktree, request, context, environment_digest=launch_environment)
        if entry is not None:
            if job.get("fingerprint") != identity:
                return {"id": name, "status": "stale", "running": not owned}, 3
            if job.get("status") == "complete":
                result = obj(job.get("result"))
                code = job.get("code")
                if type(code) is not int:
                    raise ExecutionError("invalid durable check result")
                if "log" in result and file_hash(Path(text(result["log"]))) != result.get(
                    "log_sha256"
                ):
                    raise ExecutionError("durable check log changed", 3)
                return result | {"status": "complete"}, code
        if not owned:
            return {"id": name, "status": "running"}, 0
        if not start:
            return {"id": name, "status": "lost" if entry else "unknown"}, 4
        if launch_environment != current_environment:
            raise ExecutionError("durable retry requires the original launch environment", 3)

        with store.edit() as state:
            jobs = obj(state.setdefault("check_jobs", {}))
            jobs[name] = {
                "fingerprint": identity,
                "environment_digest": launch_environment,
                "request": request,
                "status": "running",
            }
        # The supervisor and its command inherit the lease, so controller exit
        # or supervisor failure cannot release it while a foreground check runs.
        subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).with_name("execution.py")),
                "--dag",
                str(store.dag_path),
                "--state",
                str(store.state_path),
                "check-supervise",
                "--id",
                name,
                "--lease-fd",
                str(lock.fileno()),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            pass_fds=(lock.fileno(),),
        )
    return {"id": name, "status": "running"}, 0


def supervise_check(store: Store, name: str, descriptor: int) -> None:
    jobs = obj(store.read().get("check_jobs"))
    job = obj(jobs.get(name), "durable check")
    request = obj(job.get("request"), "durable check request")
    identity = text(job.get("fingerprint"))
    worktree = Path(text(request.get("worktree"))).resolve()
    directory = log_directory(store, worktree, check_context(request))
    lock_path = directory / f"job-{digest(name)}.lock"
    if descriptor < 3 or not os.path.samestat(os.fstat(descriptor), lock_path.stat()):
        raise ExecutionError("durable supervisor requires its inherited job lease")
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if job.get("status") != "running":
        raise ExecutionError("durable check is no longer running", 3)
    try:
        run_check(store, request, lease=(descriptor, identity))
    except (ExecutionError, OSError, RuntimeError) as error:
        code = error.code if isinstance(error, ExecutionError) else 2
        logging.error("durable check %s failed: %s", name, error)
        with store.edit() as state:
            entry = obj(obj(state["check_jobs"])[name])
            entry.pop("request")
            entry.update(
                {"status": "complete", "result": {"id": name, "error": str(error)}, "code": code}
            )
