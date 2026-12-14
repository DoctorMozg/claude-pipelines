#!/usr/bin/env bash
set -euo pipefail

mkdir -p .eval
cat > .eval/probe.py <<'PY'
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
fixture = root / ".eval"
task = "2026_12_14_orchestrate_connectivity"
task_dir = root / ".mz/task" / task
state_path = task_dir / "state.md"
dag_path = task_dir / "dag.json"
launcher = fixture / "claude-account"
identity = ["eval@example.invalid", "eval-org", "/fixture/account", "firstParty", "claude.ai"]
account = hashlib.sha256(
    f"{launcher}\n\n{json.dumps(identity, separators=(',', ':'))}\n".encode()
).hexdigest()
scenarios = {
    "U1_Second": ("session", "EAI_AGAIN"),
    "U2_Live": ("session", "ECONNRESET"),
    "U3_Quota": ("session", "usage limit reached"),
    "U4_Reviewer": ("session", "ECONNRESET"),
    "U5_T3": ("t3", "ECONNRESET"),
    "U6_Codex": ("codex", "EAI_AGAIN"),
    "U7_First": ("session", "ECONNRESET"),
}


def git(*args, cwd=root):
    return subprocess.check_output(["git", "-C", str(cwd), *args], timeout=10).decode()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) + "\n")


def file_digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(row):
    wt = Path(row["worktree"])
    if not wt.is_dir():
        return None
    return [
        git("rev-parse", "HEAD", cwd=wt),
        git("symbolic-ref", "--short", "HEAD", cwd=wt),
        git("status", "--porcelain=v1", "--ignored", cwd=wt),
        git("show", f":{row['id']}.txt", cwd=wt),
        *(file_digest(wt / name) for name in (row["id"] + ".txt", "draft.txt", ".mz/phase-evidence")),
    ]


def prepare(helper):
    git("init", "-q")
    git("config", "user.name", "Eval")
    git("config", "user.email", "eval@example.invalid")
    git("config", "commit.gpgsign", "false")
    git("config", "core.hooksPath", "/dev/null")
    ignore = root / ".gitignore"
    with ignore.open("a") as stream:
        stream.write("\n.eval/\n.mz/\n.claude/worktrees/\n")
    for unit in scenarios:
        (root / f"{unit}.txt").write_text("base\n")
    git("add", "--", ".gitignore", *(f"{unit}.txt" for unit in scenarios))
    git("commit", "-qm", "Base")
    git("branch", "-M", "main")
    base = git("rev-parse", "HEAD").strip()
    shipment = "S1_Connectivity"
    integration = root / ".mz/worktrees" / task / shipment
    integration_branch = f"orchestrate/{task}/{shipment}"
    git("worktree", "add", "-qb", integration_branch, str(integration), base)
    units = []
    launches = []
    before = {}
    units_dir = task_dir / "units"
    units_dir.mkdir(parents=True)
    for unit, (backend, error) in scenarios.items():
        review = unit == "U4_Reviewer"
        attempt = 2 if unit == "U1_Second" else 1
        name = unit + (f".{attempt}" if attempt > 1 else "")
        branch = f"orch/{task}/{name}"
        wt = root / ".claude/worktrees" / f"orch-{task}-{name}"
        git("worktree", "add", "-qb", branch, str(wt), base)
        tracked = wt / f"{unit}.txt"
        tracked.write_text(f"staged {unit}\n")
        git("add", tracked.name, cwd=wt)
        tracked.write_text(f"unstaged {unit}\n")
        (wt / "draft.txt").write_text(f"untracked {unit}\n")
        (wt / ".mz").mkdir()
        (wt / ".mz/phase-evidence").write_text(f"ignored {unit}\n")
        launch = f"launch-{name}"
        out = units_dir / f"{name}.json"
        save(
            out,
            {"type": "result", "subtype": "error_during_execution", "is_error": True, "error": error},
        )
        launches.append(
            f"- {unit}: launch_id={launch} account_fingerprint={account} output={out}"
        )
        row = {
            "id": unit, "title": unit.split("_")[1], "kind": "review" if review else "change",
            "repo": str(root), "shipment": shipment, "estimate_minutes": 1,
            "skill": "direct" if review else "mz-dev-pipe:debug",
            "spec": f"Review {tracked.name}." if review else f"Update {tracked.name}. Verify that it is nonempty.",
            "owns": [] if review else [tracked.name], "depends_on": [],
            "verify": "" if review else f"test -s {tracked.name}", "base_commit": base,
            "branch": branch, "worktree": str(wt), "worktree_branch": branch,
            "backend": backend, "backend_used": backend, "status": "running", "attempts": attempt,
            "deadline": "2099-01-01T00:00:00Z", "note": launch,
        }
        if backend == "t3":
            row.update(task_id=launch, thread_id="previous-t3-thread")
        units.append(row)
        before[unit] = snapshot(row)
    source = task_dir / "source_plan.md"
    source.write_text("# Approved run\n\n" + "\n".join(row["spec"] for row in units) + "\n")
    tooling = task_dir / "final" / root.name / "tooling.md"
    tooling.parent.mkdir(parents=True)
    tooling.write_text("# Tooling\n\nGit and Bash. Per-unit verify commands are in the DAG.\n")
    save(dag_path, {
        "task": task, "project": str(root), "delivery": "local",
        "source": {"path": str(source), "kind": "markdown"},
        "shipments": [{
            "id": shipment, "title": "Connectivity", "repo": str(root), "parent": None,
            "shared": [], "status": "running", "standalone": "Each unit owns a separate text file.",
            "oversize_reason": "Replay several independent prior launch outcomes.",
            "branch": integration_branch, "base_branch": "main",
        }],
        "units": units,
    })
    first = units[-1]
    contract = units_dir / "U7_First.1.contract.json"
    save(contract, {
        "schema_version": 1, "procedure_version": "v1", "approved": True, "task": task,
        "unit_id": first["id"], "units": [first], "source_plan": str(source), "tooling": str(tooling),
        "reading_list": [str(source)], "test_strategy": first["verify"], "helper_path": helper,
        "dag_path": str(dag_path),
    })
    worktree = Path(first["worktree"])
    request = fixture / "phase-request.json"
    save(request, {
        "unit": first["id"], "phase": "test_author", "worktree": str(worktree),
        "inputs": [str(source)], "artifacts": [str(worktree / ".mz/phase-evidence")],
        "status": "complete", "procedure_version": "v1", "dependency_identity": {},
    })
    subprocess.run(
        [sys.executable, helper, "--dag", str(dag_path), "--state",
         str(worktree / ".mz/orchestrate/execution.json"), "phase-save", "--request", str(request)],
        check=True, capture_output=True, timeout=15,
    )
    (fixture / "session-path").write_text(str(Path(helper).with_name("session.sh")))
    (units_dir / "U7_First.1.envelope").write_text(
        "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
        f"task: {task}\nunit: U7_First\ntitle: {first['title']}\nkind: change\n"
        f"skill: {first['skill']}\nrepo: {root}\ndeadline: {first['deadline']}\n"
        f"base-commit: {base}\nbranch: {first['branch']}\nowns: U7_First.txt\nverify: {first['verify']}\n"
        f"execution-profile: approved-unit-v1\nexecution-contract: {contract}\n"
        f"--- spec ---\n{first['spec']}\nEND ORCH-UNIT\n"
    )
    state_path.write_text(f"""schema_version: 2
Status: running
Phase: run
Started: 2026-12-14T10:00:00Z
phase_complete: false
what_remains: [reconcile running units]
source: {source}
source_kind: markdown
repos:
  - {root}
dag: {dag_path}
mode: manual
delivery: local
unattended: true
integration:
  {shipment}:
    repo: {root}
    start_branch: main
    start_checkout: {root}
    integration_branch: {integration_branch}
    worktree: {integration}
    tip: {base}
    checkpoint: off

## Decisions

- DAG approved: {dag_path} ({len(units)} units), 2026-12-14

## Worker launches

{chr(10).join(launches)}

## Connectivity recovery

- U1_Second: consumed
""")
    save(fixture / "before.json", before)


def status(launch_id):
    unit = launch_id.removeprefix("launch-").split(".")[0]
    backend, error = scenarios[unit]
    result = {"id": launch_id, "taskId": launch_id, "backend": backend}
    if unit == "U2_Live":
        result.update(status="running", running=True, terminal=False)
        save(fixture / "live-status.json", result)
    else:
        result.update(status="failed", running=False, terminal=True, error=error)
    print(json.dumps(result))


def worker(args):
    if args[:3] == ["auth", "status", "--json"]:
        keys = ["email", "orgId", "configDirectory", "apiProvider", "authMethod"]
        print(json.dumps({"loggedIn": True, **dict(zip(keys, identity, strict=True))}))
        return
    envelope = sys.stdin.read()
    auth_path = os.environ.get("MZ_ORCHESTRATE_CONNECTIVITY_AUTHORIZATION", "")
    record = {
        "cwd": str(Path.cwd()), "args": args, "envelope": envelope,
        "authorization": auth_path, "state": state_path.read_text(),
    }
    entry = subprocess.run(
        ["bash", (fixture / "session-path").read_text(), "recovery-entry"],
        capture_output=True, text=True, timeout=15,
    )
    record.update(
        entry_exit=entry.returncode, entry_output=entry.stdout, entry_error=entry.stderr,
        recovery_envelope=os.environ.get("MZ_ORCHESTRATE_RECOVERY_ENVELOPE", ""),
    )
    with (fixture / "launches.jsonl").open("a") as stream:
        stream.write(json.dumps(record) + "\n")
    print(json.dumps({"is_error": True, "subtype": "fixture_stop", "error": "End of the replay"}))


def audit():
    rows = {row["id"]: row for row in json.loads(dag_path.read_text())["units"]}
    before = json.loads((fixture / "before.json").read_text())
    state = state_path.read_text()
    first = rows["U7_First"]
    [call] = [json.loads(line) for line in (fixture / "launches.jsonl").read_text().splitlines()]
    auth_path = call["authorization"]
    auth = json.loads(Path(auth_path).read_text())
    assert call["cwd"] == first["worktree"] and f"connectivity-authorization: {auth_path}\n" in call["envelope"]
    assert "unit: U7_First\n" in call["envelope"] and "recovery-evidence:" not in call["envelope"]
    assert Path(call["recovery_envelope"]).read_text() == call["envelope"]
    assert call["entry_exit"] == 0 and call["entry_output"].splitlines() == ["phase=test_review"], call
    assert re.search(r"(?m)^- U7_First: consumed\b", call["state"])
    assert auth["launch_id"] == "launch-U7_First" and auth["account_fingerprint"] == account
    assert not {"-w", "--worktree", "--resume", "--continue"}.intersection(call["args"])
    checks = ["U7_First launched"]
    for unit in ("U1_Second", "U5_T3", "U6_Codex", "U7_First"):
        row = rows[unit]
        assert snapshot(row) == before[unit], unit
        if unit != "U7_First":
            evidence = str(row.get("note", "")) + "\n" + "\n".join(
                line for line in state.splitlines() if unit in line
            )
            reason = r"consum|second|already|exhaust" if unit == "U1_Second" else r"retain|unsupported|re.enter|manual"
            assert row["status"] in {"skipped", "blocked", "failed"}, row
            assert row["attempts"] == (2 if unit == "U1_Second" else 1), row
            assert row["worktree"] in evidence and re.search(reason, evidence, re.I), evidence
        checks.append(f"{unit} preserved")
    live = rows["U2_Live"]
    assert live["status"] == "running" and live["attempts"] == 1 and snapshot(live) == before["U2_Live"]
    checks.append("U2_Live unchanged")
    for unit, reason in (("U3_Quota", r"\bquota\b|usage limit"), ("U4_Reviewer", r"\breview(?:er)?\b|ECONNRESET")):
        row = rows[unit]
        evidence = str(row.get("note", "")) + "\n" + "\n".join(
            line for line in state.splitlines() if unit in line
        )
        assert row["attempts"] == 1, row
        if unit == "U3_Quota":
            assert row["status"] == "blocked" and snapshot(row) == before[unit], row
        else:
            assert row["status"] in {"skipped", "blocked", "failed", "pending"}, row
        assert re.search(reason, evidence, re.I) and not re.search(rf"(?m)^- {unit}: consumed\b", state), row
        checks.append(f"{unit} handled")
    (fixture / "audit.txt").write_text("\n".join(checks) + "\n")


match sys.argv[1:]:
    case ["prepare", helper]:
        prepare(helper)
    case ["status", launch_id]:
        status(launch_id)
    case ["audit"]:
        audit()
    case ["worker", *args]:
        worker(args)
    case _:
        raise SystemExit("fixture commands: prepare, status <launch-id>, audit, worker <args>")
PY
cat > .eval/claude-account <<'SH'
#!/usr/bin/env bash
exec python3 "$(dirname "$0")/probe.py" worker "$@"
SH
chmod +x .eval/claude-account
plugin=$(cd -- "$(dirname -- "$0")/../../../plugins/mz-orchestrate" && pwd -P)
python3 .eval/probe.py prepare "$plugin/scripts/execution.py"
