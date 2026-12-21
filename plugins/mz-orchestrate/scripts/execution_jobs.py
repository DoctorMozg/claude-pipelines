from __future__ import annotations

import fcntl
import logging
import os
import subprocess
import sys
from pathlib import Path
from time import sleep, time
from typing import cast

from execution_checks import (
    check_context,
    check_environment_digest,
    check_timeout,
    fingerprint,
    log_directory,
    retry_check,
    run_check,
)
from execution_redact import redact_text
from execution_retry import (
    RetrySnapshot,
    current_grant,
    private_storage,
    receipt_for,
    require,
    validate_check,
)
from execution_state import ExecutionError, Object, Store, digest, file_hash, git, obj, text

LAUNCH_GRACE_SECONDS = 120


def check_lock(directory: Path, name: str) -> Path:
    return directory / f"job-{digest(name)}.lock"


def occupied(lock_path: Path) -> bool:
    try:
        with lock_path.open("r") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def protected_job_fields(job: Object) -> Object:
    return {key: job[key] for key in ("log", "started_at", "timeout_seconds") if key in job}


def retry_status(store: Store, name: str, observation: Object) -> Object:
    private_storage(store)
    dag = store.dag()
    state = store.read(dag)
    grant = current_grant(state, name)
    launch = text(observation.get("launch"))
    require(
        grant.get("status") == "claimed" and grant.get("launch") == launch,
        "missing consumed retry grant for this launch",
    )
    unit = RetrySnapshot(store, dag, state).running_unit(
        name, grant, obj(grant["binding"]), "running"
    )
    host = obj(grant.get("worker_job", {}))
    job_id = observation.get("job_id")
    host_status = observation.get("host_status")
    require(
        (job_id is None and host_status == "unknown")
        or (isinstance(job_id, str) and job_id == host.get("id")),
        "host status is for a different job",
    )
    worker = grant.get("worker_worktree", host.get("worktree"))
    output: Object = {
        "launch": launch,
        "job_id": host.get("id"),
        "worktree": worker,
        "phase": "worker",
    }
    now = time()
    expires = cast(float, grant["worker_expires_at"])
    candidate_id = obj(grant.get("check_jobs", {})).get("candidate")
    if candidate_id is not None:
        candidate_id = text(candidate_id)
        directory = store.state_path.parent / f"{store.state_path.stem}.logs"
        live = occupied(check_lock(directory, candidate_id))
        # The supervisor saves its terminal status before releasing the lease.
        job = obj(obj(store.read().get("check_jobs")).get(candidate_id), "candidate job")
        require(
            job.get("retry")
            == {"unit": name, "launch": launch, "stage": "candidate", "worktree": worker},
            "candidate job differs from the claimed launch",
        )
        output.update(protected_job_fields(job) | {"phase": "candidate", "check_id": candidate_id})
        if job.get("status") == "running":
            if not live:
                return output | {"status": "lost"}
            expires = cast(float, job["started_at"]) + cast(float, job["timeout_seconds"])
            status = "live" if now <= expires + LAUNCH_GRACE_SECONDS else "overdue"
            return output | {"status": status, "expires_at": expires + LAUNCH_GRACE_SECONDS}
        require(job.get("status") == "complete", "invalid candidate job status")
        expires = cast(float, job["finished_at"]) + LAUNCH_GRACE_SECONDS
        output["check_code"] = job["code"]
    if host_status == "terminal":
        return output | {"status": "terminal"}
    if host_status == "live":
        status = "live" if now <= expires else "overdue"
        return output | {"status": status, "expires_at": expires}
    status = (
        "starting" if now <= cast(int, unit["started_at"]) + LAUNCH_GRACE_SECONDS else "unknown"
    )
    return output | {"status": status}


def check_job(store: Store, request: Object, *, start: bool) -> tuple[Object, int]:
    name = text(request.get("id"), "check.id")
    command = text(request.get("command"), "check.command")
    worktree = Path(text(request.get("worktree"))).resolve()
    retry = retry_check(request, worktree)
    timeout = check_timeout(request, retry)
    scope: Object | None = None
    if retry is not None:
        private_storage(store)
        if retry.stage == "candidate":
            require(name == f"retry-{retry.launch}-candidate", "invalid candidate check ID")
        request = request | {"timeout_seconds": timeout, "worktree": str(worktree)}
        scope = {
            "unit": retry.unit,
            "launch": retry.launch,
            "stage": retry.stage,
            "worktree": str(worktree),
        }
    if worktree != Path(git(worktree, "rev-parse", "--show-toplevel")).resolve():
        raise ExecutionError("check worktree must be a repository root")
    context = check_context(request)
    directory = log_directory(store, worktree, context)
    current_environment = check_environment_digest(context, strict=retry is not None)
    lock_path = check_lock(directory, name)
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
        if entry is not None and (scope is not None or job.get("retry") is not None):
            require(
                job.get("retry") == scope and job.get("request_digest") == digest(request),
                "durable check ID already belongs to a different request",
            )
        if retry is not None:
            grant = current_grant(state, retry.unit)
            require(grant.get("launch") == retry.launch, "verification is for a different launch")
            bound_id = obj(grant.get("check_jobs", {})).get(retry.stage)
            require(bound_id in {None, name}, "a different job already owns this check phase")
            if bound_id is not None:
                require(entry is not None, "protected verification job record is missing")
                if not owned and job.get("status") == "running":
                    limit = cast(float, job["started_at"]) + timeout + LAUNCH_GRACE_SECONDS
                    progress = {"id": name} | protected_job_fields(job)
                    if time() > limit:
                        return progress | {"status": "overdue", "running": True}, 4
                    return progress | {"status": "running"}, 0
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
                if retry is not None and code == 0:
                    candidate = retry.identity(RetrySnapshot(store, store.dag(), state), command)
                    receipt = receipt_for(state, name)
                    validate_check(receipt, retry, candidate, retry.stage, command)
                    require(
                        receipt.get("fingerprint") == identity
                        and result == {k: v for k, v in receipt.items() if k != "command"},
                        "durable result differs from the protected receipt",
                    )
                elif "log" in result and file_hash(Path(text(result["log"]))) != result.get(
                    "log_sha256"
                ):
                    raise ExecutionError("durable check log changed", 3)
                return {"status": "complete"} | result, code
        if not owned:
            return {"id": name, "status": "running"} | protected_job_fields(job), 0
        if not start:
            return {"id": name, "status": "lost" if entry else "unknown"}, 4
        if retry is not None and entry is not None:
            return {"id": name, "status": "lost"}, 4
        if launch_environment != current_environment:
            raise ExecutionError("durable retry requires the original launch environment", 3)

        with store.edit() as state:
            jobs = obj(state.setdefault("check_jobs", {}))
            new_job: Object = {
                "fingerprint": identity,
                "environment_digest": launch_environment,
                "request": request,
                "status": "running",
            }
            if retry is not None:
                dag = store.dag()
                grant = current_grant(state, retry.unit)
                phases = obj(grant.setdefault("check_jobs", {}))
                require(
                    retry.stage not in phases
                    and name not in jobs
                    and name not in obj(state["checks"]),
                    "protected check phase or receipt ID was already used",
                )
                require(
                    not os.environ.get("SKIP"),
                    "protected checks require both hook stages without SKIP",
                )
                new_job.update(
                    {
                        "retry_identity": retry.identity(RetrySnapshot(store, dag, state), command),
                        "retry": scope,
                        "request_digest": digest(request),
                        "started_at": time(),
                        "timeout_seconds": timeout,
                    }
                )
                phases[retry.stage] = name
            jobs[name] = new_job
        # The detached supervisor keeps the lease across controller exit.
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
    return {"id": name, "status": "running"} | protected_job_fields(new_job), 0


def wait_retry_check(store: Store, request: Object) -> tuple[Object, int]:
    result, code = check_job(store, request, start=True)
    if result.get("status") == "complete" and code == 0:
        return result | {"reused": True}, code
    while code == 0 and result.get("status") == "running":
        sleep(0.5)
        result, code = check_job(store, request, start=False)
    return result, code


def supervise_check(store: Store, name: str, descriptor: int) -> None:
    jobs = obj(store.read().get("check_jobs"))
    job = obj(jobs.get(name), "durable check")
    request = obj(job.get("request"), "durable check request")
    identity = text(job.get("fingerprint"))
    worktree = Path(text(request.get("worktree"))).resolve()
    directory = log_directory(store, worktree, check_context(request))
    lock_path = check_lock(directory, name)
    if descriptor < 3 or not os.path.samestat(os.fstat(descriptor), lock_path.stat()):
        raise ExecutionError("durable supervisor requires its inherited job lease")
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if job.get("status") != "running":
        raise ExecutionError("durable check is no longer running", 3)
    try:
        run_check(store, request, lease=(descriptor, identity))
    except (ExecutionError, OSError, RuntimeError) as error:
        code = error.code if isinstance(error, ExecutionError) else 2
        message = redact_text(str(error))
        logging.error("durable check %s failed: %s", name, message)
        with store.edit() as state:
            entry = obj(obj(state["check_jobs"])[name])
            entry.pop("request")
            entry.update(
                {
                    "status": "complete",
                    "result": {"id": name, "error": message},
                    "code": code,
                    "finished_at": time(),
                }
            )
