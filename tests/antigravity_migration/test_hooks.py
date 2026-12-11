import json
import os
import subprocess
from pathlib import Path

from mozg_pipelines.antigravity_rendering import render_antigravity_package
from mozg_pipelines.inventory import (
    build_antigravity_package_spec,
    discover_packages,
    load_migration_plan,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PLAN_PATH = REPO_ROOT / "data/antigravity_migration.toml"


def _render_plugin(name: str, target: Path) -> Path:
    plan = load_migration_plan(PLAN_PATH)
    by_name = {pkg.plan.name: pkg for pkg in discover_packages(plan, REPO_ROOT)}
    render_antigravity_package(build_antigravity_package_spec(by_name[name], REPO_ROOT, target))
    return target


def _init_git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--quiet", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.com"], check=True)
    (path / "README.md").write_text("# Test\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "--quiet", "-m", "init"], check=True)
    return path


def _run_hook(
    plugin_root: Path,
    command: str,
    payload: dict[str, object],
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PLUGIN_ROOT"] = str(plugin_root)
    env.pop("CLAUDE_PLUGIN_ROOT", None)
    env.pop("CLAUDE_PROJECT_DIR", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", "-c", command],
        cwd=plugin_root,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def test_memory_hooks_run_with_antigravity_camel_case_contracts(tmp_path: Path) -> None:
    plugin_root = _render_plugin("mz-memory", tmp_path / "plugins/mz-memory")
    project = _init_git_repo(tmp_path / "workspace")
    memory_dir = project / ".mz/memory"
    memory_dir.mkdir(parents=True)
    (memory_dir / "MEMORY.md").write_text(
        "# Project Memory\n\n"
        "<!-- Pinned -->\n- Always run pytest before pushing.\n<!-- /Pinned -->\n\n"
        "<!-- Digest -->\n- OAuth token refresh uses PKCE.\n<!-- /Digest -->\n\n"
        "<!-- Log -->\n<!-- /Log -->\n",
        encoding="utf-8",
    )

    # 1. SessionStart -> memory-inject.sh resolves project from stdin .cwd and emits injectSteps.
    res = _run_hook(
        plugin_root,
        "./scripts/memory-inject.sh",
        {"conversationId": "conv-1", "cwd": str(project), "hookEventName": "SessionStart"},
    )
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert "injectSteps" in data
    text = data["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Always run pytest before pushing." in text

    # 2. PreInvocation (invocationNum == 0) -> memory-prompt-inject.sh matches lastUserInput.
    res_p0 = _run_hook(
        plugin_root,
        "./scripts/memory-prompt-inject.sh",
        {
            "conversationId": "conv-1",
            "cwd": str(project),
            "invocationNum": 0,
            "lastUserInput": "Please check the OAuth token refresh logic",
        },
    )
    assert res_p0.returncode == 0, res_p0.stderr
    p0_data = json.loads(res_p0.stdout)
    p0_text = p0_data["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "OAuth token refresh uses PKCE." in p0_text

    # PreInvocation (invocationNum == 1) -> no-op {}.
    res_p1 = _run_hook(
        plugin_root,
        "./scripts/memory-prompt-inject.sh",
        {
            "conversationId": "conv-1",
            "cwd": str(project),
            "invocationNum": 1,
            "lastUserInput": "Please check the OAuth token refresh logic",
        },
    )
    assert res_p1.returncode == 0
    assert json.loads(res_p1.stdout) == {}

    # 3. PreInvocation (invocationNum == 0) -> journal-capture.sh records prompt; inv 1 skips.
    res_j0 = _run_hook(
        plugin_root,
        "./scripts/journal-capture.sh",
        {
            "conversationId": "conv-42",
            "cwd": str(project),
            "invocationNum": 0,
            "lastUserInput": "Ship the Antigravity converter",
        },
    )
    assert res_j0.returncode == 0, res_j0.stderr
    assert json.loads(res_j0.stdout) == {}
    journal = (project / ".mz/journal.md").read_text(encoding="utf-8")
    assert "session conv-42 · PreInvocation" in journal
    assert "Ship the Antigravity converter" in journal

    res_j1 = _run_hook(
        plugin_root,
        "./scripts/journal-capture.sh",
        {
            "conversationId": "conv-42",
            "cwd": str(project),
            "invocationNum": 1,
            "lastUserInput": "Should not be journaled again",
        },
    )
    assert res_j1.returncode == 0
    assert "Should not be journaled again" not in (project / ".mz/journal.md").read_text(
        encoding="utf-8"
    )

    # 4. Stop -> memory-capture.sh harvests completed task into MEMORY.md and emits {}.
    task_dir = project / ".mz/task/2026_12_12_build_demo"
    task_dir.mkdir(parents=True)
    (task_dir / "state.md").write_text(
        "schema_version: 2\nStatus: complete\nTask: build demo\n\n## Decisions\n- Used protojson\n",
        encoding="utf-8",
    )
    res_stop = _run_hook(
        plugin_root,
        "./scripts/memory-capture.sh",
        {"conversationId": "conv-42", "cwd": str(project), "continuationActive": False},
        extra_env={"MZ_MEMORY_COMPRESS": "0"},
    )
    assert res_stop.returncode == 0, res_stop.stderr
    assert json.loads(res_stop.stdout) == {}
    assert "build_demo" in (memory_dir / "MEMORY.md").read_text(encoding="utf-8")


def test_memory_curator_agy_backend_parses_structured_output(tmp_path: Path) -> None:
    plugin_root = _render_plugin("mz-memory", tmp_path / "plugins/mz-memory")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_agy = fake_bin / "agy"
    fake_agy.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'{"status":"SUCCESS","structured_output":{"operations":[{"op":"DROP",'
        '"inbox":["I-0001"],"lessons":[],"text":"","tags":[],"reason":"one-off"}]}}\\n\'\n',
        encoding="utf-8",
    )
    fake_agy.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    env["PLUGIN_ROOT"] = str(plugin_root)
    env["MZ_MEMORY_CURATOR_BACKEND"] = "agy"
    env["MZ_MEMORY_COMPRESS"] = "1"
    env.pop("MZ_MEMORY_CURATOR", None)

    proc = subprocess.run(
        [
            "bash",
            "-c",
            'source "${PLUGIN_ROOT}/scripts/lib/common.sh" && '
            'source "${PLUGIN_ROOT}/scripts/lib/lessons.sh" && '
            'source "${PLUGIN_ROOT}/scripts/lib/curator.sh" && '
            'curator_call "$(curator_schema)" "System" <<< "Prompt"',
        ],
        cwd=plugin_root,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(proc.stdout)
    assert parsed["operations"][0]["op"] == "DROP"


def test_knowledge_hooks_run_with_antigravity_contracts(tmp_path: Path) -> None:
    plugin_root = _render_plugin("mz-knowledge", tmp_path / "plugins/mz-knowledge")
    vault = tmp_path / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / "00 - MOCs").mkdir(parents=True)
    (vault / "00 - MOCs/Engineering.md").write_text("# Engineering\n", encoding="utf-8")

    # SessionStart -> vault-context.sh emits injectSteps.
    res_start = _run_hook(
        plugin_root,
        "./scripts/vault-context.sh",
        {"conversationId": "conv-1", "cwd": str(vault)},
        extra_env={"OBSIDIAN_VAULT_PATH": str(vault)},
    )
    assert res_start.returncode == 0, res_start.stderr
    data = json.loads(res_start.stdout)
    assert "Vault MOCs: Engineering" in data["injectSteps"][0]["systemMessage"]["systemMessage"]

    # PostToolUse -> frontmatter-normalize.sh reads toolCall.args.Path and emits {}.
    note = vault / "note.md"
    note.write_text("---\ntags: [Alpha, Beta]\n---\nBody\n", encoding="utf-8")
    res_post = _run_hook(
        plugin_root,
        "./scripts/frontmatter-normalize.sh",
        {
            "conversationId": "conv-1",
            "cwd": str(vault),
            "toolCall": {"id": "t1", "name": "write_file", "args": {"Path": str(note)}},
        },
        extra_env={"OBSIDIAN_VAULT_PATH": str(vault)},
    )
    assert res_post.returncode == 0, res_post.stderr
    assert json.loads(res_post.stdout) == {}
    normalized = note.read_text(encoding="utf-8")
    assert "created:" in normalized


def test_handoff_hooks_and_facts_antigravity_support(tmp_path: Path) -> None:
    plugin_root = _render_plugin("mz-handoff", tmp_path / "plugins/mz-handoff")
    project = _init_git_repo(tmp_path / "repo")
    handoff_dir = project / ".mz/handoff"
    handoff_dir.mkdir(parents=True)
    (handoff_dir / "2026_12_12_0100_demo.md").write_text(
        "---\nstatus: open\nbranch: main\ncreated: 2026-12-12T01:00:00Z\n---\n"
        "# Antigravity migration\n\nNext step.\n",
        encoding="utf-8",
    )

    # SessionStart -> handoff-session.sh lists open handoff via injectSteps.
    res_start = _run_hook(
        plugin_root,
        "./scripts/handoff-session.sh",
        {"conversationId": "conv-9", "cwd": str(project)},
    )
    assert res_start.returncode == 0, res_start.stderr
    data = json.loads(res_start.stdout)
    handoff_msg = data["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "2026_12_12_0100_demo.md" in handoff_msg
    assert "branch main" in handoff_msg

    # handoff-facts.sh parses Antigravity transcript.jsonl AND works without CLAUDE_CODE_SESSION_ID.
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "step_index": 0,
                "type": "USER_INPUT",
                "created_at": "2026-12-12T00:00:00Z",
                "content": "Build Antigravity plugin renderer",
            }
        )
        + "\n"
        + json.dumps(
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-12T00:01:00Z",
                "tool_calls": [{"name": "write_file", "args": {"Path": '"/tmp/foo.py"'}}],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env.pop("CLAUDE_CODE_SESSION_ID", None)
    facts = subprocess.run(
        [str(plugin_root / "scripts/handoff-facts.sh"), str(transcript)],
        cwd=project,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert facts.returncode == 0, facts.stderr
    assert "Build Antigravity plugin renderer" in facts.stdout
    assert "/tmp/foo.py" in facts.stdout

    # Git-only graceful fallback with no transcript arg and no session ID.
    fallback = subprocess.run(
        [str(plugin_root / "scripts/handoff-facts.sh")],
        cwd=project,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert fallback.returncode == 0, fallback.stderr
    assert "branch:" in fallback.stdout
    assert "## Git status" in fallback.stdout
