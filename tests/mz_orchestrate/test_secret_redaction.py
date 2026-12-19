from __future__ import annotations

import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

from tests.mz_orchestrate.test_execution import SCRIPT, Execution, Object
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture

SCRIPTS_DIR = SCRIPT.parent
CODEX_SH = SCRIPTS_DIR / "codex.sh"
SESSION_SH = SCRIPTS_DIR / "session.sh"
INTEGRATE_SH = SCRIPTS_DIR / "integrate.sh"
DAG_VIEW_PY = SCRIPTS_DIR / "dag_view.py"
BASH = shutil.which("bash") or "/bin/bash"


def synthetic_secrets() -> dict[str, str]:
    """Assemble synthetic credential fixtures at runtime so static scanners stay clean."""
    gh = "ghp_" + "A1b2C3d4E5" * 4
    ant = "sk-ant-api03-" + "X9y8Z7w6V5u4T3s2R1q0P9o8"
    aws = "AKIA" + "M2N3P4Q5R6S7T8U9"
    slack = "xoxb-" + "123456789012-987654321098-AbCdEfGhIjKlMnOpQrStUvWx"
    bearer = (
        "Bearer "
        + "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJzeW50aCJ9.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    )
    pem = (
        "-----BEGIN RSA "
        + "PRIVATE KEY-----\n"
        + "MIIEpAIBAAKCAQEAsyntheticKeyMaterialForRegressionTestOnly0123456\n"
        + "-----END RSA "
        + "PRIVATE KEY-----"
    )
    private_tag = "<private>synthetic-internal-note-secret-778899</private>"
    url_cred = "https://deploy-user:" + "SynthUrlSecret991122" + "@git.example.invalid/org/repo.git"
    kv_secret = "API_SECRET_KEY=" + "synth_kv_value_4455667788"
    env_val = "synth_env_only_credential_value_33445566"
    return {
        "gh": gh,
        "ant": ant,
        "aws": aws,
        "slack": slack,
        "bearer": bearer,
        "pem": pem,
        "private_tag": private_tag,
        "url_cred": url_cred,
        "kv_secret": kv_secret,
        "env_val": env_val,
    }


def raw_needle(key: str, value: str) -> str:
    if key == "bearer":
        return value.removeprefix("Bearer ")
    if key == "pem":
        return "MIIEpAIBAAKCAQEAsyntheticKeyMaterialForRegressionTestOnly0123456"
    if key == "private_tag":
        return "synthetic-internal-note-secret-778899"
    if key == "url_cred":
        return "SynthUrlSecret991122"
    if key == "kv_secret":
        return "synth_kv_value_4455667788"
    return value


def test_redactor_scrubs_synthetic_credentials_and_preserves_git_shas_and_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS_DIR))
    redact_mod = importlib.import_module("execution_redact")
    secrets = synthetic_secrets()
    env = {"SYNTH_SERVICE_TOKEN": secrets["env_val"], "NORMAL_PATH": "/usr/local/bin"}
    sha40 = "58c02b8a99815d88aa0c0ac9fbaccfc8bf007cb1"
    sha64 = hashlib.sha256(b"control").hexdigest()
    sample = "\n".join(
        [
            f"commit {sha40} digest {sha64} PATH={env['NORMAL_PATH']}",
            "osv-scanner..............................................................Passed",
            "File /workspace/app/calc.py:42: AssertionError: expected 4, got 5",
            *secrets.values(),
        ]
    )

    cleaned = cast(str, redact_mod.redact_text(sample, environ=env))

    for key, value in secrets.items():
        assert raw_needle(key, value) not in cleaned, f"leaked {key}"
    assert "[REDACTED]" in cleaned
    assert sha40 in cleaned
    assert sha64 in cleaned
    assert (
        "osv-scanner..............................................................Passed" in cleaned
    )
    assert "File /workspace/app/calc.py:42: AssertionError: expected 4, got 5" in cleaned
    assert "/usr/local/bin" in cleaned


def test_execution_check_redacts_secrets_before_log_receipt_and_tail_persist(
    execution: Execution,
) -> None:
    secrets = synthetic_secrets()
    execution.env["CUSTOM_AUTH_SECRET"] = secrets["env_val"]
    payload_file = execution.root / "secret_payload.txt"
    payload_file.write_text(
        "\n".join(["diagnostic header", *secrets.values(), "diagnostic footer\n"])
    )
    request: Object = {
        "id": "redact-fail-check",
        "worktree": str(execution.repo),
        "command": f"cat '{payload_file}'; exit 1",
        "timeout_seconds": 10,
        "cache_context": None,
    }
    req_path = execution.request("redact-check", request)

    result = cast(Object, execution.run("check", "--request", req_path, "--compact", code=1))

    log_path = Path(str(result["log"]))
    log_bytes = log_path.read_bytes()
    log_text = log_bytes.decode("utf-8")
    sidecar_text = execution.sidecar.read_text()
    forwarded_text = json.dumps(result)

    for key, value in secrets.items():
        needle = raw_needle(key, value)
        assert needle not in log_text, f"log leaked {key}"
        assert needle not in sidecar_text, f"sidecar leaked {key}"
        assert needle not in forwarded_text, f"stdout receipt leaked {key}"

    assert hashlib.sha256(log_bytes).hexdigest() == result["log_sha256"]
    assert "diagnostic header" in log_text
    assert "diagnostic footer" in log_text
    assert "[REDACTED]" in log_text


def test_cacheable_redacted_check_preserves_hash_and_reuses_cleanly(
    execution: Execution,
) -> None:
    secrets = synthetic_secrets()
    execution.env["SERVICE_API_TOKEN"] = secrets["env_val"]
    request: Object = {
        "id": "redact-cache-check",
        "worktree": str(execution.repo),
        "command": f"printf 'ok %s %s\\n' '{secrets['gh']}' \"$SERVICE_API_TOKEN\"",
        "timeout_seconds": 10,
        "cache_context": {"complete": True, "toolchain": "redact-v1", "extra_inputs": []},
    }
    req_path = execution.request("redact-cache", request)

    first = cast(Object, execution.run("check", "--request", req_path))
    second = cast(Object, execution.run("check", "--request", req_path))

    assert first["reused"] is False
    assert second["reused"] is True
    log_text = Path(str(first["log"])).read_text()
    assert secrets["gh"] not in log_text
    assert secrets["env_val"] not in log_text
    assert "[REDACTED]" in log_text


def test_codex_wrapper_redacts_worker_summaries_and_disables_xtrace(tmp_path: Path) -> None:
    secrets = synthetic_secrets()
    repo = tmp_path / "app"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.txt").write_text("base\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "t@example.invalid"], check=True
    )
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_codex = bin_dir / "codex"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1 $2" = "plugin list" ]; then echo "mz-dev-pipe@m installed, enabled"; exit 0; fi\n'
        "dir= last=\n"
        "while [ $# -gt 0 ]; do\n"
        "  case $1 in -C) dir=$2; shift ;; -o) last=$2; shift ;; esac\n"
        "  shift\n"
        "done\n"
        'echo "updated" > "$dir/src/a.txt"\n'
        'mkdir -p "$dir/.mz/task/2026_12_19_build_a"\n'
        f'printf "Used token %s\\n" "{secrets["ant"]}" '
        '> "$dir/.mz/task/2026_12_19_build_a/decisions.md"\n'
        f'printf "Summary %s and %s\\nSTATUS: DONE\\n" "{secrets["gh"]}" '
        f'"{secrets["private_tag"]}" > "$last"\n'
    )
    fake_codex.chmod(0o755)

    envelope = tmp_path / "unit.envelope"
    envelope.write_text(
        "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
        "task: t1\nunit: WU-1_A\ntitle: unit a\nkind: change\nskill: mz-dev-pipe:build\n"
        f"repo: {repo}\nbase-commit: {base}\nbranch: orch/t1/WU-1_A\nowns: src/a.txt\n"
        f"verify: printf 'verify output %s\\n' '{secrets['aws']}'\n"
        "deadline: 2026-12-19T20:00:00Z\n--- spec ---\nUpdate a.txt.\nEND ORCH-UNIT\n"
    )

    out_dir = tmp_path / "out"
    env = os.environ | {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "MZ_ORCHESTRATE_CODEX_ARGS": f"-c api_key={secrets['kv_secret'].split('=', 1)[1]}",
        "WORKER_ENV_SECRET": secrets["env_val"],
    }
    proc = subprocess.run(
        [BASH, "-x", str(CODEX_SH), str(repo), "orch-t1-WU-1_A", str(envelope), str(out_dir)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

    combined = "\n".join(
        [
            proc.stdout,
            proc.stderr,
            (out_dir / "result.txt").read_text(),
            (out_dir / "verify.log").read_text(),
            (out_dir / "last.txt").read_text(),
        ]
    )
    for key in ("gh", "ant", "aws", "private_tag", "kv_secret"):
        assert raw_needle(key, secrets[key]) not in combined, f"codex leaked {key}"
    assert "STATUS: DONE" not in proc.stdout or "status: DONE" in proc.stdout
    assert "status: DONE" in proc.stdout
    assert "[REDACTED]" in proc.stdout


def test_session_result_redacts_worker_output_and_account_disables_xtrace(tmp_path: Path) -> None:
    secrets = synthetic_secrets()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = "auth" ]; then\n'
        '  printf \'{"loggedIn":true,"email":"sensitive-owner@example.invalid",'
        '"orgId":"org-secret-99","configDirectory":"/cfg","apiProvider":"firstParty",'
        '"authMethod":"oauth"}\'\n'
        "  exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    fake_claude.chmod(0o755)

    env = os.environ | {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "MZ_ORCHESTRATE_WORKER_ARGS": f"--header Authorization:{secrets['gh']}",
    }
    acct = subprocess.run(
        [BASH, "-x", str(SESSION_SH), "account"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert acct.returncode == 0, acct.stderr
    assert len(acct.stdout.strip()) == 64
    assert "sensitive-owner@example.invalid" not in acct.stderr
    assert secrets["gh"] not in acct.stderr

    session_json = tmp_path / "session-out.json"
    session_json.write_text(
        json.dumps(
            {
                "is_error": False,
                "result": (
                    f"ORCH-RESULT v1\nnotes: leaked {secrets['slack']} and "
                    f"{secrets['url_cred']}\nEND ORCH-RESULT"
                ),
            }
        )
    )
    res = subprocess.run(
        [BASH, str(SESSION_SH), "result", str(session_json)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert raw_needle("slack", secrets["slack"]) not in res.stdout
    assert raw_needle("url_cred", secrets["url_cred"]) not in res.stdout
    assert "[REDACTED]" in res.stdout


def test_dag_view_redacts_secrets_in_sidecars_and_tails(tmp_path: Path) -> None:
    secrets = synthetic_secrets()
    task_dir = tmp_path / "task"
    (task_dir / "units").mkdir(parents=True)
    (task_dir / "units" / "A_Unit.md").write_text(
        f"Worker summary with {secrets['gh']} and {secrets['pem']}\n"
    )
    log_file = task_dir / "check.log"
    log_file.write_text(f"Check failed with {secrets['url_cred']}\n")
    dag_path = task_dir / "dag.json"
    dag_path.write_text(
        json.dumps(
            {
                "task": "t_redact",
                "project": str(tmp_path),
                "delivery": "local",
                "shipments": [
                    {
                        "id": "S1_Main",
                        "title": "Main",
                        "repo": str(tmp_path),
                        "parent": None,
                        "shared": [],
                        "standalone": "works",
                    }
                ],
                "units": [
                    {
                        "id": "A_Unit",
                        "title": "Unit A",
                        "kind": "change",
                        "repo": str(tmp_path),
                        "skill": "mz-dev-pipe:build",
                        "spec": "Do A",
                        "owns": ["a.py"],
                        "verify": "pytest",
                        "depends_on": [],
                        "shipment": "S1_Main",
                        "estimate_minutes": 10,
                        "status": "failed",
                    }
                ],
            }
        )
    )
    exec_path = task_dir / "execution.json"
    exec_path.write_text(
        json.dumps(
            {
                "merges": {},
                "groups": {},
                "checks": {
                    "A_Unit-verify": {
                        "exit_code": 1,
                        "log": str(log_file),
                        "tail": [f"error: {secrets['ant']}"],
                    }
                },
            }
        )
    )
    out_html = task_dir / "dag.html"
    proc = subprocess.run(
        [
            sys.executable,
            str(DAG_VIEW_PY),
            "--dag",
            str(dag_path),
            "--execution",
            str(exec_path),
            "--out",
            str(out_html),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    rendered = out_html.read_text()
    sidecars = "\n".join(p.read_text() for p in (task_dir / "dag.files").glob("*.js"))
    for key in ("gh", "pem", "url_cred", "ant"):
        needle = raw_needle(key, secrets[key])
        assert needle not in rendered, f"dag.html leaked {key}"
        assert needle not in sidecars, f"dag.files leaked {key}"


def test_integrate_redacts_remote_url_credentials_and_disables_xtrace(tmp_path: Path) -> None:
    secrets = synthetic_secrets()
    repo = tmp_path / "repo"
    repo.mkdir()
    real_git = shutil.which("git") or "/usr/bin/git"
    subprocess.run([real_git, "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run([real_git, "-C", str(repo), "config", "user.name", "t"], check=True)
    subprocess.run(
        [real_git, "-C", str(repo), "config", "user.email", "t@example.invalid"], check=True
    )
    (repo / "f.txt").write_text("x\n")
    subprocess.run([real_git, "-C", str(repo), "add", "f.txt"], check=True)
    subprocess.run([real_git, "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    subprocess.run([real_git, "-C", str(repo), "branch", "orchestrate/t1/S1_Main"], check=True)
    subprocess.run(
        [real_git, "-C", str(repo), "remote", "add", "origin", secrets["url_cred"]],
        check=True,
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_git = bin_dir / "git"
    fake_git.write_text(
        "#!/usr/bin/env bash\n"
        'for arg in "$@"; do\n'
        '  if [ "$arg" = "push" ]; then\n'
        f"    echo \"fatal: Authentication failed for '{secrets['url_cred']}'\" >&2\n"
        "    exit 128\n"
        "  fi\n"
        "done\n"
        f'exec "{real_git}" "$@"\n'
    )
    fake_git.chmod(0o755)

    proc = subprocess.run(
        [BASH, "-x", str(INTEGRATE_SH), "push", str(repo), "origin", "orchestrate/t1/S1_Main"],
        env=os.environ | {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert raw_needle("url_cred", secrets["url_cred"]) not in proc.stderr
    assert raw_needle("url_cred", secrets["url_cred"]) not in proc.stdout
    assert "[REDACTED]" in proc.stderr
