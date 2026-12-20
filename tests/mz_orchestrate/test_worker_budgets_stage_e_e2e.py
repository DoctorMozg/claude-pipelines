from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, cast

import pytest

from mozg_pipelines.antigravity_rendering import render_antigravity_package
from mozg_pipelines.inventory import (
    build_antigravity_package_spec,
    build_codex_package_spec,
    discover_packages,
    load_migration_plan,
)
from mozg_pipelines.rendering import render_codex_package
from tests.mz_orchestrate.test_execution import SCRIPT, Object

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = SCRIPT.parent
SESSION_SH = SCRIPTS_DIR / "session.sh"
CODEX_SH = SCRIPTS_DIR / "codex.sh"
CLAUDE_HOOK_SH = REPO_ROOT / "plugins" / "mz-base" / "scripts" / "worker-budget-hook.sh"
BASH = shutil.which("bash") or "/bin/bash"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import execution_budget as eb  # noqa: E402
from execution_state import Json, Store  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _init_repo(path: Path) -> str:
    (path / "calc").mkdir(parents=True)
    (path / "calc" / "ops.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n")
    (path / ".gitignore").write_text(".mz/\n", encoding="utf-8")
    _git(path.parent, "init", "-q", str(path))
    _git(path, "config", "user.name", "smoke")
    _git(path, "config", "user.email", "smoke@example.invalid")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "base")
    return _git(path, "rev-parse", "HEAD")


def test_m13_legacy_pre_budget_lazy_resume_distinct_retries_no_burst_and_immutable_protected_state(
    tmp_path: Path,
) -> None:
    """M13: Legacy pre-budget runs resume lazily with zero reminder burst, retry attempts remain
    distinct without colliding, and protected_retry / merges / groups stay byte-for-byte intact."""
    now_ep = 1_800_200_000.0
    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"

    dag_data: dict[str, Any] = {
        "schema_version": 1,
        "task": "legacy-pre-budget-run",
        "project": str(tmp_path),
        "delivery": "pr",
        "shipments": [{"id": "S1", "title": "Shipment 1", "status": "running"}],
        "units": [
            {
                "id": "U_Merged",
                "title": "Already merged legacy unit",
                "kind": "change",
                "skill": "mz-dev-pipe:build",
                "shipment": "S1",
                "repo": str(tmp_path),
                "estimate_minutes": 15,
                "status": "merged",
                "attempts": 1,
                "started_at": int(now_ep - 3600),
                "ended_at": int(now_ep - 2700),
                "owns": ["src/a.py"],
                "verify": "true",
                "depends_on": [],
            },
            {
                "id": "U_Running",
                "title": "Running legacy unit already 27m in on 20m target",
                "kind": "change",
                "skill": "mz-dev-pipe:build",
                "shipment": "S1",
                "repo": str(tmp_path),
                "estimate_minutes": 20,
                "status": "running",
                "attempts": 1,
                "started_at": int(now_ep - 27 * 60),
                "owns": ["src/b.py"],
                "verify": "true",
                "depends_on": ["U_Merged"],
            },
        ],
    }
    dag_path.write_text(json.dumps(dag_data, indent=2) + "\n", encoding="utf-8")

    # Legacy execution.json WITHOUT "budgets", WITH protected_retry grant, merges, groups, checks
    protected_retries = {
        "U_Running": {
            "unit": "U_Running",
            "status": "authorized",
            "launch": "protected-launch-99",
            "decision_ref": "gate-owner-77",
        }
    }
    legacy_merges = {"U_Merged": {"unit": "U_Merged", "merge_commit": "deadbeef"}}
    legacy_groups = {"review-0001": {"id": "review-0001", "status": "passed"}}
    legacy_state: dict[str, Any] = {
        "schema_version": 1,
        "dag_path": str(dag_path.resolve()),
        "task": "legacy-pre-budget-run",
        "merges": copy.deepcopy(legacy_merges),
        "groups": copy.deepcopy(legacy_groups),
        "checks": {},
        "phases": {},
        "retries": copy.deepcopy(protected_retries),
    }
    state_path.write_text(json.dumps(legacy_state, indent=2) + "\n", encoding="utf-8")
    store = Store(dag_path, state_path)

    clock = eb.FakeClock(utc_epoch=now_ep, monotonic_seconds=50.0, process_token="m13-proc")

    # 1. Lazy safe resume at t=27m: MUST NOT emit a burst of 16m/19m/20m/25m reminders!
    resumed = eb.budget_status(store, unit_id="U_Running", clock=clock)
    assert resumed["budget_id"] == "unit:U_Running:attempt:1"
    assert resumed["reminder_due"] is False
    assert resumed["reminder_message"] is None
    assert resumed["emitted_thresholds"] == [
        "warn_80",
        "warn_95",
        "target_100",
        "overdue_5m",
    ]

    # 2. Advance +3m to 30m active: ONLY the next future threshold (overdue_10m) fires!
    clock.advance(180.0)
    next_tick = eb.budget_status(store, unit_id="U_Running", clock=clock)
    assert next_tick["reminder_due"] is True
    assert next_tick["coalesced_thresholds"] == ["overdue_10m"]

    # 3. Distinct retry attempt: increment attempts to 2 in dag.json and lazily query status / start
    dag_data["units"][1]["attempts"] = 2
    dag_data["units"][1]["started_at"] = int(clock.utc_epoch())
    dag_path.write_text(json.dumps(dag_data, indent=2) + "\n", encoding="utf-8")

    retry_status = eb.budget_status(store, unit_id="U_Running", clock=clock)
    assert retry_status["budget_id"] == "unit:U_Running:attempt:2"
    assert retry_status["attempt"] == 2
    assert retry_status["emitted_thresholds"] == []
    retry_durs = cast(dict[str, Any], retry_status["durations"])
    assert retry_durs["active_seconds"] == pytest.approx(0.0)

    # Verify attempt:1 was marked superseded with its historical thresholds intact, and protected
    # state (retries, merges, groups, schema_version) is byte-for-byte untouched!
    persisted = store.read(store.dag())
    assert persisted["schema_version"] == 1
    assert persisted["retries"] == cast(Json, protected_retries)
    assert persisted["merges"] == cast(Json, legacy_merges)
    assert persisted["groups"] == cast(Json, legacy_groups)
    entries = cast(dict[str, Any], cast(dict[str, Any], persisted["budgets"])["entries"])
    assert entries["unit:U_Running:attempt:1"]["status"] == "superseded"
    assert "overdue_10m" in entries["unit:U_Running:attempt:1"]["emitted_thresholds"]
    assert entries["unit:U_Running:attempt:2"]["status"] == "active"


def test_m14_controlled_runtime_smoke_claude_session_sh_and_hooks(tmp_path: Path) -> None:
    """M14 Smoke 1 (Claude Code): Exercise real session.sh (run + progress) with an isolated stub
    claude CLI, worktree budget-context.json bootstrap, and mz-base SessionStart/PostToolUse hooks
    without starting live agents or touching user sessions."""
    repo = tmp_path / "claude_app"
    base_sha = _init_repo(repo)

    dag_path = tmp_path / "dag.json"
    ctrl_state = tmp_path / "execution.json"
    dag_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "task": "smoke-claude",
                "project": str(repo),
                "delivery": "local",
                "shipments": [{"id": "S1", "title": "S1", "status": "running"}],
                "units": [
                    {
                        "id": "WU-Claude",
                        "title": "Claude smoke unit",
                        "kind": "change",
                        "skill": "mz-dev-pipe:build",
                        "shipment": "S1",
                        "repo": str(repo),
                        "estimate_minutes": 20,
                        "budget_breakdown": {
                            "implementation_minutes": 15,
                            "verification_minutes": 5,
                        },
                        "status": "running",
                        "attempts": 1,
                        "owns": ["calc/mul.py"],
                        "verify": "true",
                        "depends_on": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    env_file = tmp_path / "claude.envelope"
    env_file.write_text(
        "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
        "task: smoke-claude\n"
        "unit: WU-Claude\n"
        "title: Claude smoke unit\n"
        "kind: change\n"
        "skill: mz-dev-pipe:build\n"
        f"repo: {repo}\n"
        f"base-commit: {base_sha}\n"
        "branch: orch/smoke-claude/WU-Claude\n"
        "owns: calc/mul.py\n"
        "verify: true\n"
        "deadline: 2026-12-20T12:00:00Z\n"
        "budget-minutes: 20\n"
        "budget-breakdown: implementation=15,verification=5\n"
        "budget-id: unit:WU-Claude:attempt:1\n"
        f"budget-dag: {dag_path}\n"
        f"budget-controller-state: {ctrl_state}\n"
        "--- spec ---\nAdd mul.\nEND ORCH-UNIT\n",
        encoding="utf-8",
    )

    # Stub claude CLI handles `-w <name>` worktree creation, runs orchestrate-worker budget-start,
    # and executes the actual mz-base worker-budget-hook.sh inside the worktree!
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    hook_out_log = tmp_path / "claude_hooks.jsonl"
    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        "\n".join(
            [
                "#!/usr/bin/env bash",
                "set -euo pipefail",
                'case "${1:-}" in',
                "  auth)",
                '    printf \'%s\' \'{"loggedIn":true,"email":"w@example.invalid",'
                '"orgId":"o1","apiProvider":"firstParty"}\'',
                "    exit 0 ;;",
                "  agents) printf '[]'; exit 0 ;;",
                "esac",
                "wname=",
                "while [ $# -gt 0 ]; do",
                "  case $1 in -w) wname=$2; shift ;; esac",
                "  shift",
                "done",
                "cat >/dev/null",
                'wt="$PWD/.claude/worktrees/$wname"',
                'mkdir -p "$PWD/.claude/worktrees"',
                f'git worktree add -q -b orch/smoke-claude/WU-Claude "$wt" "{base_sha}"',
                'cd "$wt"',
                "mkdir -p .mz/orchestrate",
                'jq -nc --arg wt "$wt" \'{unit:"WU-Claude",worktree:$wt}\' '
                "> .mz/orchestrate/bstart.json",
                f'python3 "{SCRIPT}" --dag "{dag_path}" --state "{ctrl_state}" '
                "budget-start --request .mz/orchestrate/bstart.json >/dev/null",
                f'export CLAUDE_PLUGIN_ROOT="{REPO_ROOT / "plugins" / "mz-base"}"',
                'jq -nc --arg cwd "$wt" \'{hook_event_name:"SessionStart",cwd:$cwd}\' '
                f'| bash "{CLAUDE_HOOK_SH}" >> "{hook_out_log}"',
                "start_utc=$(jq -r '.budgets.entries[\"unit:WU-Claude:attempt:1\"].started_at_utc'"
                " .mz/orchestrate/execution.json)",
                'base_s=$(date -u -d "$start_utc" +%s)',
                "t16=$((base_s + 960))",
                "t20=$((base_s + 1200))",
                'jq -nc --arg cwd "$wt" \'{hook_event_name:"PostToolUse",cwd:$cwd}\' '
                f'| MZ_BUDGET_FAKE_NOW_UTC="$t16" bash "{CLAUDE_HOOK_SH}" >> "{hook_out_log}"',
                'jq -nc --arg cwd "$wt" \'{hook_event_name:"PostToolUse",cwd:$cwd}\' '
                f'| MZ_BUDGET_FAKE_NOW_UTC="$t20" bash "{CLAUDE_HOOK_SH}" >> "{hook_out_log}"',
                "printf '%s' '{\"is_error\":false,"
                '"result":"ORCH-RESULT v1\\nunit: WU-Claude\\nstatus: DONE\\nEND ORCH-RESULT"}\'',
                "",
            ]
        ),
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    out_json = tmp_path / "session_out.json"
    run_env = os.environ | {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    proc = subprocess.run(
        [
            BASH,
            str(SESSION_SH),
            "run",
            str(repo),
            "orch-smoke-claude-WU-Claude",
            "mz-dev-pipe:build",
            str(env_file),
            str(out_json),
        ],
        env=run_env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert out_json.is_file() or "ORCH-RESULT" in proc.stdout
    wt = repo / ".claude" / "worktrees" / "orch-smoke-claude-WU-Claude"
    assert (wt / ".mz" / "orchestrate" / "budget-context.json").is_file()

    hook_lines = [
        json.loads(line)
        for line in hook_out_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(hook_lines) == 3
    assert hook_lines[0]["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "target 20" in hook_lines[0]["hookSpecificOutput"]["additionalContext"]
    assert "Budget 80%" in hook_lines[1]["hookSpecificOutput"]["additionalContext"]
    assert "Report remaining ETA" in hook_lines[2]["hookSpecificOutput"]["additionalContext"]

    # Also verify `session.sh progress <worktree> <base-commit>` prints the budget status line!
    prog = subprocess.run(
        [BASH, str(SESSION_SH), "progress", str(wt), base_sha],
        env=run_env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "budget:" in prog.stdout


def test_m14_controlled_runtime_smoke_codex_package_and_codex_sh_worktree(tmp_path: Path) -> None:
    """M14 Smoke 2 (Codex): Render real Codex packages (mz-base + mz-dev-pipe), run real codex.sh
    with an isolated stub codex CLI that executes the rendered Codex mz-base hook, EXEC check,
    and worker commit, then sync budgets back to controller."""
    codex_plan = load_migration_plan(REPO_ROOT / "data/codex_migration.toml")
    codex_pkgs = {p.plan.name: p for p in discover_packages(codex_plan, REPO_ROOT)}
    # Place rendered Codex packages outside /tmp (under .mz/) so codex.sh's bwrap (--tmpfs /tmp,
    # --ro-bind / /) sees them read-only just like ~/.codex/plugins in production.
    mz_scratch = REPO_ROOT / ".mz"
    mz_scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=mz_scratch, prefix="codex_smoke_") as home_tmp_str:
        home_tmp = Path(home_tmp_str)
        codex_base_target = home_tmp / "codex_dist/mz-base"
        codex_pipe_target = home_tmp / "codex_dist/mz-dev-pipe"
        render_codex_package(
            build_codex_package_spec(codex_pkgs["mz-base"], REPO_ROOT, codex_base_target)
        )
        render_codex_package(
            build_codex_package_spec(codex_pkgs["mz-dev-pipe"], REPO_ROOT, codex_pipe_target)
        )
        rendered_codex_hook = codex_base_target / "scripts" / "worker-budget-hook.sh"
        assert rendered_codex_hook.is_file()

        repo = tmp_path / "codex_app"
        base_sha = _init_repo(repo)
        dag_path = tmp_path / "dag.json"
        ctrl_state = tmp_path / "controller_execution.json"
        dag_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "task": "smoke-codex",
                    "project": str(repo),
                    "delivery": "local",
                    "shipments": [{"id": "S1", "title": "S1", "status": "running"}],
                    "units": [
                        {
                            "id": "WU-Codex",
                            "title": "Codex smoke unit",
                            "kind": "change",
                            "skill": "mz-dev-pipe:build",
                            "shipment": "S1",
                            "repo": str(repo),
                            "estimate_minutes": 20,
                            "status": "running",
                            "attempts": 1,
                            "owns": ["calc/mul.py"],
                            "verify": "true",
                            "depends_on": [],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        env_file = tmp_path / "codex.envelope"
        env_file.write_text(
            "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
            "task: smoke-codex\n"
            "unit: WU-Codex\n"
            "title: Codex smoke unit\n"
            "kind: change\n"
            "skill: mz-dev-pipe:build\n"
            f"repo: {repo}\n"
            f"base-commit: {base_sha}\n"
            "branch: orch/smoke-codex/WU-Codex\n"
            "owns: calc/mul.py\n"
            "verify: true\n"
            "deadline: 2026-12-20T12:00:00Z\n"
            "budget-minutes: 20\n"
            f"budget-dag: {dag_path}\n"
            f"budget-controller-state: {ctrl_state}\n"
            "--- spec ---\nAdd mul(a, b).\nEND ORCH-UNIT\n",
            encoding="utf-8",
        )

        bin_dir = home_tmp / "bin"
        bin_dir.mkdir()
        fake_codex = bin_dir / "codex"
        fake_codex.write_text(
            "\n".join(
                [
                    "#!/usr/bin/env bash",
                    "set -euo pipefail",
                    'if [ "${1:-} ${2:-}" = "plugin list" ]; then',
                    "  printf 'mz-dev-pipe@mozg-pipelines installed, enabled 0.59.0 /x\\n'",
                    "  exit 0",
                    "fi",
                    "dir= last=",
                    "while [ $# -gt 0 ]; do",
                    "  case $1 in -C) dir=$2; shift ;; -o) last=$2; shift ;; esac",
                    "  shift",
                    "done",
                    'cd "$dir"',
                    f'export PLUGIN_ROOT="{codex_base_target}"',
                    "unset CLAUDE_PLUGIN_ROOT || true",
                    "start_utc=$(jq -r "
                    "'.budgets.entries[\"unit:WU-Codex:attempt:1\"].started_at_utc' "
                    ".mz/orchestrate/execution.json)",
                    'base_s=$(date -u -d "$start_utc" +%s)',
                    "t25=$((base_s + 1500))",
                    'jq -nc --arg cwd "$dir" \'{hook_event_name:"PostToolUse",cwd:$cwd}\' '
                    f'| MZ_BUDGET_FAKE_NOW_UTC="$t25" bash "{rendered_codex_hook}" '
                    '> "$dir/.mz/orchestrate/codex_hook.json"',
                    "mkdir -p calc",
                    "printf 'def mul(a: int, b: int) -> int:\\n    return a * b\\n' > calc/mul.py",
                    "printf 'Implemented mul.\\nSTATUS: DONE' > \"$last\"",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        fake_codex.chmod(0o755)

        run_env = os.environ | {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
        res = subprocess.run(
            [
                BASH,
                str(CODEX_SH),
                str(repo),
                "orch-smoke-codex-WU-Codex",
                str(env_file),
                str(tmp_path / "codex_out"),
            ],
            env=run_env,
            text=True,
            capture_output=True,
            check=True,
        )
        assert "status: DONE" in res.stdout
        assert "verify: pass" in res.stdout

        wt_codex = repo / ".claude" / "worktrees" / "orch-smoke-codex-WU-Codex"
        hook_json = json.loads(
            (wt_codex / ".mz" / "orchestrate" / "codex_hook.json").read_text(encoding="utf-8")
        )
        ctx_msg = hook_json["hookSpecificOutput"]["additionalContext"]
        assert "overdue +5m" in ctx_msg
        assert "coalesced 4 thresholds" in ctx_msg

        # Remove untracked smoke capture file and sync worker state back via EXEC budget-sync
        sync_proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--dag",
                str(dag_path),
                "--state",
                str(ctrl_state),
                "budget-sync",
                "--worker-state",
                str(wt_codex / ".mz" / "orchestrate" / "execution.json"),
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        synced = json.loads(sync_proc.stdout)
        assert "unit:WU-Codex:attempt:1" in synced["synced_entries"]


def test_m14_controlled_runtime_smoke_antigravity_package_hooks_and_strict_cli(
    tmp_path: Path,
) -> None:
    """M14 Smoke 3 (Antigravity): Render real Antigravity packages (mz-base + mz-dev-pipe),
    validate strict CLI when `agy` is installed, and execute `codex.sh brief` -> rendered
    Antigravity SessionStart/PreInvocation hooks -> `codex.sh finish` in a linked worktree."""
    agy_plan = load_migration_plan(REPO_ROOT / "data/antigravity_migration.toml")
    agy_pkgs = {p.plan.name: p for p in discover_packages(agy_plan, REPO_ROOT)}
    agy_base_dir = tmp_path / "agy_dist/mz-base"
    agy_pipe_dir = tmp_path / "agy_dist/mz-dev-pipe"
    render_antigravity_package(
        build_antigravity_package_spec(agy_pkgs["mz-base"], REPO_ROOT, agy_base_dir)
    )
    render_antigravity_package(
        build_antigravity_package_spec(agy_pkgs["mz-dev-pipe"], REPO_ROOT, agy_pipe_dir)
    )
    agy_hooks_json = json.loads((agy_base_dir / "hooks.json").read_text(encoding="utf-8"))
    assert set(agy_hooks_json["mz-base"].keys()) == {"SessionStart", "PreInvocation"}

    agy_bin = shutil.which("agy")
    if agy_bin is not None:
        val_proc = subprocess.run(
            [agy_bin, "plugin", "validate", str(agy_base_dir), "--strict"],
            text=True,
            capture_output=True,
            check=False,
        )
        assert val_proc.returncode == 0, val_proc.stdout + val_proc.stderr

    repo = tmp_path / "agy_app"
    base_sha = _init_repo(repo)
    dag_path = tmp_path / "dag.json"
    ctrl_state = tmp_path / "ctrl_exec.json"
    dag_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "task": "smoke-agy",
                "project": str(repo),
                "delivery": "local",
                "shipments": [{"id": "S1", "title": "S1", "status": "running"}],
                "units": [
                    {
                        "id": "WU-Agy",
                        "title": "Antigravity smoke unit",
                        "kind": "change",
                        "skill": "mz-dev-pipe:build",
                        "shipment": "S1",
                        "repo": str(repo),
                        "estimate_minutes": 20,
                        "status": "running",
                        "attempts": 1,
                        "owns": ["calc/div.py"],
                        "verify": "true",
                        "depends_on": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    wt = tmp_path / "wt-agy"
    _git(repo, "worktree", "add", "-q", "-b", "orch/smoke-agy/WU-Agy", str(wt), base_sha)
    env_file = tmp_path / "agy.envelope"
    env_file.write_text(
        "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
        "task: smoke-agy\n"
        "unit: WU-Agy\n"
        "title: Antigravity smoke unit\n"
        "kind: change\n"
        "skill: mz-dev-pipe:build\n"
        f"repo: {repo}\n"
        f"base-commit: {base_sha}\n"
        "branch: orch/smoke-agy/WU-Agy\n"
        "owns: calc/div.py\n"
        "verify: true\n"
        "deadline: 2026-12-20T12:00:00Z\n"
        "budget-minutes: 20\n"
        f"budget-dag: {dag_path}\n"
        f"budget-controller-state: {ctrl_state}\n"
        "--- spec ---\nAdd div(a, b).\nEND ORCH-UNIT\n",
        encoding="utf-8",
    )

    # 1. T3/Antigravity worker preparation via `codex.sh brief <envelope>` + worker budget-start
    brief_proc = subprocess.run(
        [BASH, str(CODEX_SH), "brief", str(env_file)],
        text=True,
        capture_output=True,
        check=True,
    )
    assert "budget-minutes: 20" in brief_proc.stdout
    assert "budget-start" in brief_proc.stdout
    agy_bstart = wt / "agy-bstart.json"
    agy_bstart.write_text(
        json.dumps({"unit": "WU-Agy", "worktree": str(wt), "phase": "setup"}),
        encoding="utf-8",
    )
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--dag",
            str(dag_path),
            "--state",
            str(wt / ".mz" / "orchestrate" / "execution.json"),
            "budget-start",
            "--request",
            str(agy_bstart),
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    agy_bstart.unlink()
    ctx_file = wt / ".mz" / "orchestrate" / "budget-context.json"
    assert ctx_file.is_file()

    # 2. Execute rendered Antigravity hook (SessionStart, PreInvocation no-op, PreInvocation 19m)
    agy_hook_sh = agy_base_dir / "scripts" / "worker-budget-hook.sh"
    assert agy_hook_sh.is_file()
    wt_exec_path = wt / ".mz" / "orchestrate" / "execution.json"
    wt_exec = json.loads(wt_exec_path.read_text(encoding="utf-8"))
    started_iso = wt_exec["budgets"]["entries"]["unit:WU-Agy:attempt:1"]["started_at_utc"]
    start_ep = eb.parse_utc_timestamp(started_iso)

    def _call_agy_hook(event: str, offset_sec: float) -> dict[str, Any]:
        h_env = os.environ | {
            "MZ_BUDGET_CONTEXT_FILE": str(ctx_file),
            "MZ_BUDGET_FAKE_NOW_UTC": eb.format_utc_timestamp(start_ep + offset_sec),
        }
        p = subprocess.run(
            ["bash", "-c", "./scripts/worker-budget-hook.sh"],
            input=json.dumps(
                {"hookEventName": event, "conversationId": "agy-conv-smoke", "cwd": str(wt)}
            ),
            env=h_env,
            cwd=agy_base_dir,
            text=True,
            capture_output=True,
            check=True,
        )
        return cast(dict[str, Any], json.loads(p.stdout))

    ss_out = _call_agy_hook("SessionStart", 10.0)
    assert "Worker time budget active" in ss_out["injectSteps"][0]["systemMessage"]["systemMessage"]

    noop_out = _call_agy_hook("PreInvocation", 120.0)
    assert noop_out == {}

    warn95_out = _call_agy_hook("PreInvocation", 19 * 60.0)
    assert "Budget 95%" in warn95_out["injectSteps"][0]["systemMessage"]["systemMessage"]

    # 3. Worker writes file and `codex.sh finish` verifies, commits, and returns ORCH-RESULT
    (wt / "calc" / "div.py").write_text("def div(a: float, b: float) -> float:\n    return a / b\n")
    last_msg = tmp_path / "agy_last.txt"
    last_msg.write_text("Added div.\nSTATUS: DONE\n", encoding="utf-8")
    fin_proc = subprocess.run(
        [
            BASH,
            str(CODEX_SH),
            "finish",
            str(wt),
            str(env_file),
            str(tmp_path / "agy_fin_out"),
            str(last_msg),
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    assert "ORCH-RESULT v1" in fin_proc.stdout
    assert "status: DONE" in fin_proc.stdout
    assert "verify: pass" in fin_proc.stdout


def test_m14_t3_transport_conformance_and_honest_overhead_benchmark(tmp_path: Path) -> None:
    """M14 Smoke 4 (T3 conformance + local deterministic overhead benchmark):
    Verify T3 capability detection, steer safety guards, host-t3.md naming isolation, and measure
    local deterministic latency with zero model calls."""
    # 1. T3 tool names (`mcp__t3-code__*`, `t3_thread_send`) inside plugins/ appear ONLY in
    #    host-t3.md (shared + vendored) and SKILL.md allowed-tools frontmatter.
    plugins_root = REPO_ROOT / "plugins"
    offenders: list[str] = []
    for md_file in plugins_root.rglob("*.md"):
        rel = md_file.relative_to(REPO_ROOT).as_posix()
        if md_file.name == "host-t3.md":
            continue
        content = md_file.read_text(encoding="utf-8")
        for line in content.splitlines():
            if line.startswith("allowed-tools:"):
                continue
            if "t3_thread_send" in line:
                offenders.append(rel)
                break
    assert offenders == [], f"T3 tool names leaked outside host-t3.md: {offenders}"

    # 2. T3 capability detection via CLI under T3CODE_THREAD_ID
    dag_path = tmp_path / "dag.json"
    state_path = tmp_path / "execution.json"
    units_24 = [
        {
            "id": f"U{i:02d}",
            "title": f"Unit {i}",
            "kind": "change",
            "skill": "mz-dev-pipe:build",
            "shipment": "S1",
            "repo": str(tmp_path),
            "estimate_minutes": 20,
            "status": "running" if i <= 4 else ("merged" if i > 20 else "pending"),
            "owns": [f"src/u{i}.py"],
            "verify": "true",
            "depends_on": [f"U{i - 4:02d}"] if 4 < i <= 20 else [],
        }
        for i in range(1, 25)
    ]
    dag_data: Object = {
        "schema_version": 1,
        "task": "bench-24",
        "project": str(tmp_path),
        "delivery": "local",
        "shipments": [{"id": "S1", "title": "S1", "status": "running"}],
        "units": cast(list[Json], units_24),
    }
    dag_path.write_text(json.dumps(dag_data), encoding="utf-8")
    store = Store(dag_path, state_path)

    t3_env = os.environ | {"T3CODE_THREAD_ID": "t3-parent-thread", "CONVERSATION_ID": "agy-1"}
    cap_proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--dag",
            str(dag_path),
            "--state",
            str(state_path),
            "budget-capabilities",
            "--backend",
            "t3:antigravity/gemini-4-carbon",
        ],
        env=t3_env,
        text=True,
        capture_output=True,
        check=True,
    )
    cap = json.loads(cap_proc.stdout)
    assert cap["host"] == "t3"
    assert cap["runtime"] == "antigravity"
    assert cap["supports_live_steer"] is False  # unconfirmed wakes-completed guard!
    assert cap["extra_model_calls"] == 0

    # 3. Measure honest local deterministic overhead (20 iterations each, 0 LLM calls)
    clock = eb.FakeClock(utc_epoch=1_800_300_000.0, monotonic_seconds=0.0, process_token="bench")
    for idx in range(1, 5):
        eb.budget_start(store, {"unit": f"U{idx:02d}"}, clock=clock)

    t0 = time.perf_counter()
    for _ in range(20):
        clock.advance(15.0)
        eb.budget_status(store, unit_id="U01", clock=clock)
    status_avg_ms = ((time.perf_counter() - t0) / 20.0) * 1000.0

    state_snap = store.read(dag_data)
    t1 = time.perf_counter()
    for _ in range(20):
        eb.compute_budget_rollup_and_critical_path(dag_data, state_snap, workers=4)
    rollup_avg_ms = ((time.perf_counter() - t1) / 20.0) * 1000.0

    hist = [
        {
            "kind": "change",
            "skill": "mz-dev-pipe:build",
            "complexity": "standard",
            "observed_active_seconds": float((10 + (k % 15)) * 60),
        }
        for k in range(50)
    ]
    t2 = time.perf_counter()
    for _ in range(20):
        eb.calibrate_budgets(dag_data, historical_records=hist)
    calibrate_avg_ms = ((time.perf_counter() - t2) / 20.0) * 1000.0

    hook_py = REPO_ROOT / "plugins" / "mz-base" / "scripts" / "worker_budget_hook.py"
    t3 = time.perf_counter()
    for _ in range(5):
        subprocess.run(
            [sys.executable, str(hook_py)],
            input='{"hook_event_name":"PostToolUse"}',
            text=True,
            capture_output=True,
            check=True,
        )
    hook_noop_ms = ((time.perf_counter() - t3) / 5.0) * 1000.0

    # Assert local deterministic overhead stays strictly bounded (well under 250ms per call)
    assert status_avg_ms < 100.0
    assert rollup_avg_ms < 50.0
    assert calibrate_avg_ms < 50.0
    assert hook_noop_ms < 250.0
