from pathlib import Path

import pytest

from tests.mz_workspace.test_workspace import cli, git, make_repo, query, write_config


def service_workspace(root: Path, *repositories: str) -> None:
    for repo in repositories:
        make_repo(root / repo)
    write_config(root, {repo: repo for repo in repositories})


def write_file(root: Path, path: str, text: str, *, tracked: bool = True) -> Path:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    if tracked:
        repo = root / file.relative_to(root).parts[0]
        git(repo, "add", "--", file.relative_to(repo).as_posix())
    return file


def write_compose(root: Path, repo: str, service: str) -> None:
    write_file(root, f"{repo}/compose.yaml", f"services:\n  {service}:\n    image: test-app\n")


def test_discovers_service_setting_from_compose_identity(tmp_path: Path) -> None:
    service_workspace(tmp_path, "consumer", "persons_service_python")
    write_file(
        tmp_path,
        "consumer/app/client.py",
        "def fetch_persona():\n    return httpx.get(settings.PERSONA_SERVICE_URL)\n",
    )
    write_compose(tmp_path, "persons_service_python", "newo-personas-service")

    cli(tmp_path, "scan")

    result = query(tmp_path, "deps", "consumer", "--kind", "api")
    assert result["matches"] == ["persons_service_python"]
    assert len(result["edges"]) == 1
    assert set(result["edges"][0]["evidence"]) >= {
        "consumer/app/client.py",
        "persons_service_python/compose.yaml",
    }
    assert query(tmp_path, "consumers", "persons_service_python", "--kind", "api")["matches"] == [
        "consumer"
    ]


def test_discovers_literal_cluster_host_from_python_configuration(tmp_path: Path) -> None:
    service_workspace(tmp_path, "consumer", "billing")
    write_file(
        tmp_path,
        "consumer/app/config.py",
        'REMOTE_SERVICE_URL = "http://billing-api.default.svc.cluster.local:8080"\n',
    )
    write_compose(tmp_path, "billing", "billing-api")

    cli(tmp_path, "scan")

    result = query(tmp_path, "deps", "consumer", "--kind", "api")
    assert result["matches"] == ["billing"]
    assert set(result["edges"][0]["evidence"]) >= {
        "consumer/app/config.py",
        "billing/compose.yaml",
    }


def test_discovers_live_grpc_calls_and_excludes_tests_and_generated_code(tmp_path: Path) -> None:
    service_workspace(tmp_path, "worker", "streamer", "example")
    write_file(
        tmp_path,
        "worker/app/client.py",
        "from generated import service_pb2_grpc\n\n"
        "def connect(channel):\n    return service_pb2_grpc.StreamPayloadServiceStub(channel)\n",
    )
    write_file(
        tmp_path,
        "streamer/app/server.py",
        "from generated import service_pb2_grpc\n\n"
        "def setup(server, handler):\n"
        "    service_pb2_grpc.add_StreamPayloadServiceServicer_to_server(handler, server)\n",
    )
    write_file(
        tmp_path,
        "example/tests/test_client.py",
        "from generated import service_pb2_grpc\n\n"
        "def test_connect():\n    service_pb2_grpc.StreamPayloadServiceStub(channel)\n",
    )
    write_file(
        tmp_path,
        "example/app/example_pb2_grpc.py",
        "from generated import service_pb2_grpc\n\n"
        "def fake_registration():\n"
        "    service_pb2_grpc.add_StreamPayloadServiceServicer_to_server(handler, server)\n"
        "    service_pb2_grpc.StreamPayloadServiceStub(channel)\n",
    )

    cli(tmp_path, "scan")

    result = query(tmp_path, "consumers", "streamer", "--kind", "api")
    assert result["matches"] == ["worker"]
    assert result["edges"][0]["evidence"] == ["streamer/app/server.py", "worker/app/client.py"]
    assert query(tmp_path, "deps", "example", "--kind", "api")["matches"] == []


def test_ambiguous_service_identity_does_not_create_an_api_edge(tmp_path: Path) -> None:
    service_workspace(tmp_path, "consumer", "billing-primary", "billing-secondary")
    write_file(
        tmp_path,
        "consumer/app/config.py",
        'REMOTE_SERVICE_URL = "http://billing-api.default.svc.cluster.local:8080"\n',
    )
    write_compose(tmp_path, "billing-primary", "billing-api")
    write_compose(tmp_path, "billing-secondary", "billing-api")

    cli(tmp_path, "scan")

    assert query(tmp_path, "deps", "consumer", "--kind", "api")["matches"] == []


def test_discovers_git_submodule_and_refreshes_when_url_changes(tmp_path: Path) -> None:
    service_workspace(tmp_path, "consumer", "openapi_specs", "internal_specs")
    declaration = (
        '[submodule "generated/openapi"]\n'
        "\tpath = generated/openapi\n"
        "\turl = git@example.invalid:contracts/openapi_specs.git\n"
    )
    submodules = write_file(tmp_path, "consumer/.gitmodules", declaration)

    cli(tmp_path, "scan")
    args = ("deps", "consumer", "--kind", "package", "--require-fresh")
    result = query(tmp_path, *args)
    assert result["matches"] == ["openapi_specs"]
    assert result["edges"][0]["evidence"] == ["consumer/.gitmodules"]

    submodules.write_text(declaration.replace("openapi_specs", "internal_specs"), encoding="utf-8")
    assert query(tmp_path, *args, failure=True)["status"] == "stale"
    cli(tmp_path, "scan")
    assert query(tmp_path, *args)["matches"] == ["internal_specs"]


@pytest.mark.parametrize("tracked", [False, True], ids=["untracked", "tracked"])
def test_service_evidence_freshness_tracks_additions_edits_and_removals(
    tmp_path: Path, tracked: bool
) -> None:
    service_workspace(tmp_path, "consumer", "billing")
    write_compose(tmp_path, "billing", "billing-api")
    cli(tmp_path, "scan")

    source = write_file(
        tmp_path,
        "consumer/app/config.py",
        'REMOTE_SERVICE_URL = "http://billing-api.default.svc.cluster.local:8080"\n',
        tracked=tracked,
    )
    args = ("deps", "consumer", "--kind", "api", "--require-fresh")
    assert query(tmp_path, *args, failure=True)["status"] == "stale"
    cli(tmp_path, "scan")
    assert query(tmp_path, *args)["matches"] == ["billing"]

    source.write_text('REMOTE_SERVICE_URL = "http://outside.example:8080"\n', encoding="utf-8")
    assert query(tmp_path, *args, failure=True)["status"] == "stale"
    cli(tmp_path, "scan")
    assert query(tmp_path, *args)["matches"] == []

    source.unlink()
    assert query(tmp_path, *args, failure=True)["status"] == "stale"
    cli(tmp_path, "scan")
    assert query(tmp_path, *args)["matches"] == []
