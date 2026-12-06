import fcntl
import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypedDict, cast

import pytest

WORKSPACE_CLI = Path(__file__).resolve().parents[2] / "plugins/mz-workspace/scripts/workspace.py"
CONFIG = ".mz/workspace.json"
SNAPSHOT = ".mz/workspace-graph.json"


class Relationship(TypedDict):
    source: str
    target: str
    kind: str
    evidence: str


class QueryEdge(TypedDict):
    source: str
    target: str
    kind: str
    evidence: list[str]


class QueryResult(TypedDict):
    status: str
    freshness: str
    matches: list[str]
    edges: list[QueryEdge]
    issues: list[str]
    snapshot_id: str


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "--quiet", "--initial-branch=main")
    git(
        path,
        "-c",
        "user.name=Workspace Tests",
        "-c",
        "user.email=workspace@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
        "commit",
        "--quiet",
        "--allow-empty",
        "-m",
        "Initial",
    )
    return path


def write_package(repo: Path, name: str, *deps: str) -> None:
    (repo / "package.json").write_text(
        json.dumps({"name": name, "dependencies": dict.fromkeys(deps, "^1.0.0")}),
        encoding="utf-8",
    )


def write_config(
    root: Path,
    repositories: dict[str, str],
    relationships: tuple[Relationship, ...] = (),
) -> None:
    config = root / CONFIG
    config.parent.mkdir(exist_ok=True)
    config.write_text(
        json.dumps(
            {"version": 1, "repositories": repositories, "relationships": list(relationships)}
        ),
        encoding="utf-8",
    )


def cli(cwd: Path, *args: str, code: int | None = 0) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [sys.executable, str(WORKSPACE_CLI), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if code is not None:
        assert result.returncode == code, result.stdout + result.stderr
    return result


def query(cwd: Path, *args: str, failure: bool = False) -> QueryResult:
    result = cli(cwd, "query", *args, "--json", code=None if failure else 0)
    if failure:
        assert result.returncode != 0
    return cast("QueryResult", json.loads(result.stdout))


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    repos = {name: make_repo(tmp_path / name) for name in ("api", "sdk", "web")}
    write_package(repos["web"], "@local/web", "@local/sdk")
    write_package(repos["sdk"], "@local/sdk")
    write_package(repos["api"], "@local/api")
    (repos["sdk"] / "openapi-client.json").write_text('{"schema":"billing"}', encoding="utf-8")
    write_config(
        tmp_path,
        {name: name for name in repos},
        ({"source": "sdk", "target": "api", "kind": "api", "evidence": "openapi-client.json"},),
    )
    return tmp_path


def test_init_discovers_repos_and_preserves_existing_guidance(tmp_path: Path) -> None:
    root = tmp_path / "company workspace"
    web = make_repo(root / "product" / "web")
    make_repo(root / "api")
    git(web, "worktree", "add", "--detach", str(root / "another-web"))
    agents = root / "AGENTS.md"
    claude = root / "CLAUDE.md"
    agents.write_text("# Workspace rules\n\nExisting workspace instructions.\n", encoding="utf-8")
    claude.write_text("# Claude\n\nExisting Claude instructions.\n", encoding="utf-8")

    cli(tmp_path, "--root", str(root), "init")
    outputs = (root / CONFIG, agents, claude)
    first_contents = [path.read_bytes() for path in outputs]
    config = json.loads(first_contents[0])

    assert set(config["repositories"].values()) == {"api", "product/web"}
    assert "Existing workspace instructions." in agents.read_text(encoding="utf-8")
    assert "query" in agents.read_text(encoding="utf-8")
    assert "Existing Claude instructions." in claude.read_text(encoding="utf-8")
    assert "@AGENTS.md" in claude.read_text(encoding="utf-8")

    cli(root, "init")
    assert [path.read_bytes() for path in outputs] == first_contents


def test_queries_work_from_workspace_and_child_and_include_evidence(workspace: Path) -> None:
    cli(workspace, "scan")
    assert (workspace / SNAPSHOT).is_file()

    result = query(workspace, "path", "web", "api")
    assert result["status"] == "ok"
    assert result["freshness"] == "unchecked"
    assert result["snapshot_id"]
    assert result["matches"] == ["web", "sdk", "api"]
    assert [(edge["source"], edge["target"], edge["kind"]) for edge in result["edges"]] == [
        ("web", "sdk", "package"),
        ("sdk", "api", "api"),
    ]
    assert {Path(item).name for edge in result["edges"] for item in edge["evidence"]} >= {
        "package.json",
        "openapi-client.json",
    }
    assert query(workspace / "web", "path", "web", "api") == result

    assert query(workspace, "deps", "web")["matches"] == ["sdk"]
    assert set(query(workspace, "deps", "web", "--transitive")["matches"]) == {"api", "sdk"}
    assert query(workspace, "consumers", "api", "--kind", "api")["matches"] == ["sdk"]
    assert query(workspace, "consumers", "api", "--kind", "package")["matches"] == []
    assert set(query(workspace, "consumers", "api", "--transitive")["matches"]) == {"sdk", "web"}


def test_freshness_detects_repeated_edits_while_checkout_remains_dirty(workspace: Path) -> None:
    web = workspace / "web"
    revision = git(web, "rev-parse", "HEAD")
    original_status = git(web, "status", "--porcelain")
    assert original_status
    cli(workspace, "scan")
    initial = query(web, "deps", "web", "--require-fresh")
    assert initial["freshness"] == "verified"

    write_package(web, "@local/web", "@local/api")
    stale = query(web, "deps", "web", "--require-fresh", failure=True)
    assert stale["status"] == "stale"
    assert stale["freshness"] == "stale"
    assert any("web" in issue for issue in stale["issues"])
    assert query(web, "deps", "web")["matches"] == ["sdk"]
    cli(workspace, "scan")
    rescanned = query(web, "deps", "web", "--require-fresh")
    assert rescanned["matches"] == ["api"]
    assert rescanned["snapshot_id"] != initial["snapshot_id"]

    write_package(web, "@local/web", "@local/sdk", "@local/api")
    assert git(web, "rev-parse", "HEAD") == revision
    assert git(web, "status", "--porcelain") == original_status
    assert query(web, "deps", "web", "--require-fresh", failure=True)["status"] == "stale"


def test_freshness_detects_manifest_removal_and_addition(workspace: Path) -> None:
    web = workspace / "web"
    cli(workspace, "scan")
    (web / "package.json").unlink()
    assert query(web, "deps", "web", "--require-fresh", failure=True)["status"] == "stale"
    cli(workspace, "scan")
    assert query(web, "deps", "web", "--require-fresh")["matches"] == []

    write_package(web, "@local/web", "@local/api")
    assert query(web, "deps", "web", "--require-fresh", failure=True)["status"] == "stale"
    cli(workspace, "scan")
    assert query(web, "deps", "web", "--require-fresh")["matches"] == ["api"]


def test_snapshot_query_does_not_need_git(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cli(workspace, "scan")
    monkeypatch.setenv("PATH", str(workspace / "empty-path"))
    assert query(workspace / "web", "deps", "web")["matches"] == ["sdk"]


def test_readers_get_complete_snapshot_during_repeated_scans(workspace: Path) -> None:
    cli(workspace, "scan")
    initial = query(workspace, "deps", "web")

    def rescan() -> None:
        for dependency in ("@local/api", "@local/sdk", "@local/api"):
            write_package(workspace / "web", "@local/web", dependency)
            cli(workspace, "scan")

    with ThreadPoolExecutor(max_workers=1) as executor:
        refresh = executor.submit(rescan)
        observed = [query(workspace, "deps", "web") for _ in range(8)]
        refresh.result()

    final = query(workspace, "deps", "web")
    assert final["matches"] == ["api"]
    assert final["snapshot_id"] != initial["snapshot_id"]
    for response in observed:
        assert response["status"] == "ok"
        assert response["snapshot_id"]
        assert response["matches"] in (["api"], ["sdk"])
        assert [edge["target"] for edge in response["edges"]] == response["matches"]


def test_competing_scan_leaves_saved_snapshot_intact(workspace: Path) -> None:
    cli(workspace, "scan")
    snapshot_path = workspace / SNAPSHOT
    original = snapshot_path.read_bytes()
    write_package(workspace / "web", "@local/web", "@local/api")

    with snapshot_path.with_suffix(".lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        competing = cli(workspace, "scan", code=3)
        assert "Another scan" in competing.stderr
        assert snapshot_path.read_bytes() == original
        assert query(workspace, "deps", "web")["matches"] == ["sdk"]

    cli(workspace, "scan")
    assert query(workspace, "deps", "web", "--require-fresh")["matches"] == ["api"]


def test_query_rejects_snapshot_with_missing_edges_and_unchanged_digest(workspace: Path) -> None:
    cli(workspace, "scan")
    snapshot_path = workspace / SNAPSHOT
    snapshot = json.loads(snapshot_path.read_bytes())
    assert snapshot["edges"]
    snapshot["edges"] = []
    snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")

    failed = cli(workspace, "query", "deps", "web", "--require-fresh", "--json", code=2)

    assert "integrity check failed" in failed.stderr
    assert "workspace scan" in failed.stderr


def test_incomplete_scan_preserves_coverage_gap(workspace: Path) -> None:
    shutil.rmtree(workspace / "sdk")
    cli(workspace, "scan", code=None)
    result = query(workspace, "consumers", "api", "--require-fresh", failure=True)

    assert result["status"] == "incomplete"
    assert any("sdk" in issue for issue in result["issues"])


def test_transitive_query_terminates_on_cycle_and_excludes_start(workspace: Path) -> None:
    write_package(workspace / "api", "@local/api", "@local/web")
    cli(workspace, "scan")

    result = query(workspace, "deps", "web", "--transitive", "--require-fresh")
    assert result["status"] == "ok"
    assert set(result["matches"]) == {"api", "sdk"}


def test_python_distribution_names_normalize_separators(tmp_path: Path) -> None:
    api = make_repo(tmp_path / "api")
    web = make_repo(tmp_path / "web")
    (api / "pyproject.toml").write_text(
        '[project]\nname = "Billing.SDK"\nversion = "0.1"\n',
        encoding="utf-8",
    )
    (web / "pyproject.toml").write_text(
        '[project]\nname = "billing-web"\nversion = "0.1"\ndependencies = ["billing_sdk>=0.1"]\n',
        encoding="utf-8",
    )
    write_config(tmp_path, {"api": "api", "web": "web"})
    cli(tmp_path, "scan")

    result = query(tmp_path, "deps", "web", "--kind", "package", "--require-fresh")
    assert result["matches"] == ["api"]
    assert {"pyproject.toml"} <= {Path(item).name for item in result["edges"][0]["evidence"]}


def test_legacy_poetry_package_dependencies_and_groups(workspace: Path) -> None:
    (workspace / "api" / "pyproject.toml").write_text(
        '[tool.poetry]\nname = "Billing.API"\nversion = "0.1"\n',
        encoding="utf-8",
    )
    (workspace / "sdk" / "pyproject.toml").write_text(
        '[project]\nname = "billing-sdk"\nversion = "0.1"\n',
        encoding="utf-8",
    )
    (workspace / "web" / "pyproject.toml").write_text(
        '[tool.poetry]\nname = "billing-web"\nversion = "0.1"\n'
        '[tool.poetry.dependencies]\npython = "^3.11"\nbilling_api = "^0.1"\n'
        '[tool.poetry.group.dev.dependencies]\n"billing.sdk" = { version = "^0.1" }\n',
        encoding="utf-8",
    )
    (workspace / "web" / "package.json").unlink()
    cli(workspace, "scan")

    result = query(workspace, "deps", "web", "--kind", "package", "--require-fresh")
    assert set(result["matches"]) == {"api", "sdk"}


def test_linked_worktrees_in_inventory_do_not_create_duplicate_repos(workspace: Path) -> None:
    git(workspace / "api", "worktree", "add", "--detach", str(workspace / "api-linked"))
    write_config(workspace, {"api": "api", "api-linked": "api-linked", "web": "web"})

    cli(workspace, "scan", code=None)
    result = query(workspace, "deps", "web", "--require-fresh", failure=True)

    assert result["status"] == "incomplete"
    assert any("api-linked" in issue for issue in result["issues"])
