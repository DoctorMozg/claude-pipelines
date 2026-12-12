import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "plugins/mz-gov/scripts/gov-history.py"


def run_history(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def init_sample_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "src").mkdir()
    (repo / "src/app.py").write_text("print('ok')\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:acme/demo.git"],
        check=True,
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "commit",
            "-q",
            "-m",
            "feat: choose Postgres over SQLite for storage",
        ],
        check=True,
    )


def test_discover_extracts_inventory_git_mz_and_all_agent_histories(tmp_path: Path) -> None:
    repo = tmp_path / "demo"
    init_sample_repo(repo)

    # Local .mz/ memory and task state
    (repo / ".mz/memory").mkdir(parents=True)
    (repo / ".mz/memory/MEMORY.md").write_text(
        "## Pinned\n- Use Redis streams instead of RabbitMQ <private>secret-pin</private>\n",
        encoding="utf-8",
    )
    (repo / ".mz/task/2026_01_01_build_auth").mkdir(parents=True)
    (repo / ".mz/task/2026_01_01_build_auth/state.md").write_text(
        "schema_version: 2\nStatus: complete\n\n## Decisions\n- Adopted JWT with RS256 rotation\n",
        encoding="utf-8",
    )

    # Fake Claude Code projects directory
    claude_dir = tmp_path / "claude-projects"
    slug = str(repo.resolve()).replace("/", "-").replace(".", "-").replace("_", "-")
    claude_proj = claude_dir / slug
    claude_proj.mkdir(parents=True)
    claude_lines = [
        json.dumps(
            {
                "type": "user",
                "timestamp": "2026-06-01T10:00:00Z",
                "cwd": str(repo.resolve()),
                "message": {
                    "content": "Should we use Postgres or MongoDB? Also api_key=supersecretvalue123"
                },
            }
        ),
        json.dumps(
            {
                "type": "assistant",
                "timestamp": "2026-06-01T10:01:00Z",
                "message": {
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "We decided to use Postgres rather than MongoDB "
                                "for transactional invariants."
                            ),
                        }
                    ]
                },
            }
        ),
        "{not valid json",
    ]
    (claude_proj / "sess-abc.jsonl").write_text("\n".join(claude_lines) + "\n", encoding="utf-8")

    # Fake Codex sessions directory (matched by git repository_url across a worktree path)
    codex_dir = tmp_path / "codex-sessions/2026/06/01"
    codex_dir.mkdir(parents=True)
    codex_lines = [
        json.dumps(
            {
                "type": "session_meta",
                "payload": {
                    "cwd": "/some/other/worktree",
                    "timestamp": "2026-06-02T12:00:00Z",
                    "git": {"repository_url": "https://github.com/acme/demo.git"},
                },
            }
        ),
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": (
                                "Let us switch the job queue from Celery to Dramatiq. "
                                "Bearer tok_abcdefghijklmnop123"
                            ),
                        }
                    ],
                },
            }
        ),
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "output_text",
                            "text": (
                                "Migrated queue architecture to Dramatiq instead of Celery "
                                "to cut broker latency."
                            ),
                        }
                    ],
                },
            }
        ),
    ]
    (codex_dir / "rollout-1.jsonl").write_text("\n".join(codex_lines) + "\n", encoding="utf-8")

    # Unrelated Codex session that must NOT be matched
    unrelated_lines = [
        json.dumps(
            {
                "type": "session_meta",
                "payload": {
                    "cwd": "/unrelated/other-project",
                    "git": {"repository_url": "https://github.com/acme/other.git"},
                },
            }
        ),
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "role": "user",
                    "content": [{"type": "input_text", "text": "UNRELATED_MARKER_DO_NOT_INCLUDE"}],
                },
            }
        ),
    ]
    (codex_dir / "rollout-unrelated.jsonl").write_text(
        "\n".join(unrelated_lines) + "\n", encoding="utf-8"
    )

    # Fake Antigravity brain directory
    ag_brain = tmp_path / "ag-brain"
    conv = ag_brain / "conv-1234567890"
    (conv / ".system_generated/logs").mkdir(parents=True)
    ag_lines = [
        json.dumps(
            {
                "type": "USER_INPUT",
                "created_at": "2026-06-03T09:00:00Z",
                "content": (
                    "<t3_code_instructions>boilerplate</t3_code_instructions>\n"
                    f"Working in {repo.resolve()}: keep gRPC internal only, expose REST publicly."
                ),
            }
        ),
        json.dumps(
            {
                "type": "GENERIC",
                "created_at": "2026-06-03T09:01:00Z",
                "content": (
                    "Architecture trade-off recorded: gRPC for internal RPC, REST for external "
                    "API clients. ghp_1234567890abcdefghijklmnop"
                ),
            }
        ),
    ]
    (conv / ".system_generated/logs/transcript.jsonl").write_text(
        "\n".join(ag_lines) + "\n", encoding="utf-8"
    )

    out_dir = tmp_path / "out"
    res = run_history(
        "discover",
        str(repo),
        "--out",
        str(out_dir),
        "--claude-dir",
        str(claude_dir),
        "--codex-dir",
        str(tmp_path / "codex-sessions"),
        "--antigravity-dir",
        str(ag_brain),
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.startswith("ok:")
    assert "history_chunks=3" in res.stdout

    inventory = (out_dir / "inventory.md").read_text(encoding="utf-8")
    assert "`pyproject.toml`" in inventory
    assert "ungoverned repository" in inventory

    git_sig = (out_dir / "git_signals.md").read_text(encoding="utf-8")
    assert "choose Postgres over SQLite" in git_sig

    mz_sig = (out_dir / "mz_signals_01.md").read_text(encoding="utf-8")
    assert "Redis streams" in mz_sig
    assert "JWT with RS256" in mz_sig
    assert "secret-pin" not in mz_sig
    assert "[redacted]" in mz_sig

    claude_md = (out_dir / "claude_history_01.md").read_text(encoding="utf-8")
    assert "Postgres rather than MongoDB" in claude_md
    assert "supersecretvalue123" not in claude_md

    codex_md = (out_dir / "codex_history_01.md").read_text(encoding="utf-8")
    assert "Dramatiq" in codex_md
    assert "tok_abcdefghijklmnop123" not in codex_md
    assert "UNRELATED_MARKER_DO_NOT_INCLUDE" not in codex_md

    ag_md = (out_dir / "antigravity_history_01.md").read_text(encoding="utf-8")
    assert "gRPC for internal RPC" in ag_md
    assert "boilerplate" not in ag_md
    assert "ghp_1234567890abcdefghijklmnop" not in ag_md

    sources = (out_dir / "sources.md").read_text(encoding="utf-8")
    assert "`claude`" in sources
    assert "`codex`" in sources
    assert "`antigravity`" in sources


def test_discover_no_history_skips_external_dirs(tmp_path: Path) -> None:
    repo = tmp_path / "plain"
    repo.mkdir()
    (repo / "main.py").write_text("x = 1\n", encoding="utf-8")

    out_dir = tmp_path / "out"
    res = run_history("discover", str(repo), "--out", str(out_dir), "--no-history")
    assert res.returncode == 0, res.stderr
    assert "history_chunks=0" in res.stdout
    assert not list(out_dir.glob("claude_history_*.md"))
    assert not list(out_dir.glob("codex_history_*.md"))
    assert not list(out_dir.glob("antigravity_history_*.md"))
    sources = (out_dir / "sources.md").read_text(encoding="utf-8")
    assert "disabled (`no-history`)" in sources


def test_discover_chunks_large_history_and_handles_missing_root(tmp_path: Path) -> None:
    missing = run_history("discover", str(tmp_path / "nope"), "--out", str(tmp_path / "out"))
    assert missing.returncode == 1

    repo = tmp_path / "big"
    repo.mkdir()
    (repo / "app.ts").write_text("export const a = 1;\n", encoding="utf-8")

    claude_dir = tmp_path / "claude"
    slug = str(repo.resolve()).replace("/", "-").replace(".", "-").replace("_", "-")
    proj = claude_dir / slug
    proj.mkdir(parents=True)
    for i in range(4):
        line = json.dumps(
            {
                "type": "user",
                "timestamp": f"2026-06-0{i + 1}T00:00:00Z",
                "message": {
                    "content": f"Architecture decision {i}: "
                    + ("choose Postgres for schema invariants. " * 20)
                },
            }
        )
        (proj / f"s{i}.jsonl").write_text(line + "\n", encoding="utf-8")

    out_dir = tmp_path / "out-chunked"
    res = run_history(
        "discover",
        str(repo),
        "--out",
        str(out_dir),
        "--claude-dir",
        str(claude_dir),
        "--codex-dir",
        str(tmp_path / "empty-codex"),
        "--antigravity-dir",
        str(tmp_path / "empty-ag"),
        "--chunk-chars",
        "800",
    )
    assert res.returncode == 0, res.stderr
    chunks = sorted(out_dir.glob("claude_history_*.md"))
    assert len(chunks) >= 2
