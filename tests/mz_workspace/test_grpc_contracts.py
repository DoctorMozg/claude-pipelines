from pathlib import Path

from tests.mz_workspace.test_service_discovery import service_workspace, write_file
from tests.mz_workspace.test_workspace import cli, query

CONTRACT = """syntax = "proto3";
package events.v1;

message Subscription {}
message Event {}

service EventStream {
    rpc Subscribe(Subscription) returns (stream Event);
}
"""


def write_grpc_client(root: Path, module: str) -> None:
    write_file(
        root,
        "worker/app/client.py",
        f"from clients.{module}_pb2_grpc import EventStreamStub as StreamClient\n"
        "\n"
        "def connect(channel):\n"
        "    return StreamClient(channel)\n",
    )
    write_file(root, f"worker/protos/{module}.proto", CONTRACT)


def write_grpc_provider(root: Path, repo: str, module: str) -> Path:
    write_file(
        root,
        f"{repo}/app/server.py",
        f"from clients import {module}_pb2_grpc as bindings\n"
        "\n"
        "def setup(server, handler):\n"
        "    bindings.add_EventStreamServicer_to_server(handler, server)\n",
    )
    return write_file(root, f"{repo}/protos/{module}.proto", CONTRACT)


def test_matches_grpc_contract_when_protobuf_file_was_renamed(tmp_path: Path) -> None:
    service_workspace(tmp_path, "worker", "streamer")
    write_grpc_client(tmp_path, "events")
    write_grpc_provider(tmp_path, "streamer", "event_stream")

    cli(tmp_path, "scan")

    result = query(tmp_path, "consumers", "streamer", "--kind", "api", "--require-fresh")
    assert result["matches"] == ["worker"]
    assert result["edges"] == [
        {
            "source": "worker",
            "target": "streamer",
            "kind": "api",
            "evidence": [
                "streamer/app/server.py",
                "streamer/protos/event_stream.proto",
                "worker/app/client.py",
                "worker/protos/events.proto",
            ],
        }
    ]


def test_rescan_drops_grpc_edge_when_second_provider_registers_same_contract(
    tmp_path: Path,
) -> None:
    service_workspace(tmp_path, "worker", "streamer", "backup")
    write_grpc_client(tmp_path, "events")
    write_grpc_provider(tmp_path, "streamer", "event_stream")
    cli(tmp_path, "scan")
    assert query(tmp_path, "deps", "worker", "--kind", "api")["matches"] == ["streamer"]

    write_grpc_provider(tmp_path, "backup", "event_stream")
    cli(tmp_path, "scan")

    assert query(tmp_path, "deps", "worker", "--kind", "api")["edges"] == []


def test_conflicting_local_grpc_signatures_prevent_an_exact_module_match(tmp_path: Path) -> None:
    service_workspace(tmp_path, "worker", "streamer")
    write_grpc_client(tmp_path, "events")
    provider_proto = write_grpc_provider(tmp_path, "streamer", "events")
    cli(tmp_path, "scan")
    assert query(tmp_path, "deps", "worker", "--kind", "api")["matches"] == ["streamer"]

    provider_proto.write_text(CONTRACT.replace("stream Event", "Event"), encoding="utf-8")
    cli(tmp_path, "scan")

    assert query(tmp_path, "deps", "worker", "--kind", "api")["edges"] == []
