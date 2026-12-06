import json
import shlex
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tests.mz_workspace.test_workspace import cli, make_repo, write_config, write_package


def test_init_teaches_automatic_lookup_and_memo_lifecycle(tmp_path: Path) -> None:
    make_repo(tmp_path / "api")
    (tmp_path / "CLAUDE.md").write_text("# Existing Claude rules\n")
    cli(tmp_path, "init")
    agents = (tmp_path / "AGENTS.md").read_text()
    assert "without waiting for the user" in agents
    assert "query connections REPO --with-memos --json" in agents
    assert "memo put REPO" in agents
    assert "memo remove REPO" in agents
    command = next(
        line.strip() for line in agents.splitlines() if line.strip().startswith("python3 ")
    )
    assert Path(shlex.split(command)[1]).is_file()
    assert (tmp_path / "CLAUDE.md").read_text() == "@AGENTS.md\n\n# Existing Claude rules\n"
    cli(tmp_path, "init")
    assert (tmp_path / "AGENTS.md").read_text() == agents


def test_agent_memo_is_visible_in_queries_and_survives_rescan(tmp_path: Path) -> None:
    api = make_repo(tmp_path / "api")
    web = make_repo(tmp_path / "web")
    write_config(tmp_path, {"api": "api", "web": "web"})
    write_package(api, "billing-api")
    write_package(web, "billing-web", "billing-api")

    args = ("memo", "put", "api", "route-alias", "--evidence", "package.json:1")
    cli(web, *args, "--finding", "Original note")
    cli(web, *args, "--finding", "Updated evidence", "--status", "verified")
    cli(web, "scan")
    command = ("query", "connections", "api", "--with-memos", "--json")
    response = json.loads(cli(web, *command).stdout)
    assert len(response["memos"]) == 1
    assert response["memos"][0]["finding"] == "Updated evidence"
    assert response["memos"][0]["status"] == "verified"
    assert len(response["memos"][0]["revision"]) >= 40
    cli(web, "scan")
    assert json.loads(cli(web, *command).stdout)["memos"] == response["memos"]

    cli(web, *args, "--finding", "Fixed", "--status", "resolved")
    assert json.loads(cli(web, *command).stdout)["memos"] == []
    assert len(json.loads(cli(web, "memo", "list", "api", "--all").stdout)) == 1
    cli(web, "memo", "remove", "api", "route-alias")
    assert json.loads(cli(web, "memo", "list", "api", "--all").stdout) == []


def test_concurrent_memos_and_invalid_evidence(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "api")
    write_config(tmp_path, {"api": "api"})
    write_package(repo, "billing-api")
    args = ("memo", "put", "api")
    cli(tmp_path, *args, "bad", "--finding", "Escapes repo", "--evidence", "../note", code=2)

    def write_memo(index: int) -> None:
        cli(tmp_path, *args, f"note-{index}", "--finding", "Finding", "--evidence", "package.json")

    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(write_memo, range(8)))
    result = json.loads(cli(tmp_path, "memo", "list", "api").stdout)
    assert {note["id"] for note in result} == {f"note-{index}" for index in range(8)}
