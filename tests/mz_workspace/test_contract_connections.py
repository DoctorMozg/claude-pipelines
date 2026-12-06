import json
from pathlib import Path

import pytest

from tests.mz_workspace.test_service_discovery import service_workspace, write_file
from tests.mz_workspace.test_workspace import cli, query

SCRIPTS = Path(__file__).resolve().parents[2] / "plugins/mz-workspace/scripts"
OPENAPI = b"""openapi: 3.1.0
info:
  title: Billing
  version: 1.0.0
servers:
  - url: http://billing.default.svc.cluster.local
paths:
  /invoices:
    get:
      responses:
        '200':
          description: Found
"""
ASYNCAPI = b"""{
  "asyncapi": "3.0.0", "info": {"title": "Events", "version": "1.0.0"},
  "channels": {"updates": {"address": "billing.updates"}}
}"""
SUBMODULE = b"""[submodule "api"]
    path = specs
    url = git@example.invalid:services/contracts.git
"""


@pytest.fixture(autouse=True)
def workspace_imports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))


def test_records_bundle_pins_and_explicit_code_generation_inputs() -> None:
    from workspace_contracts import contract_connections

    sources = {
        "contracts": {
            "specs/billing.yaml": OPENAPI,
            "events.json": ASYNCAPI,
            "generic.yaml": b"openapi: enabled\ninfo: {}\n",
        },
        "client": {
            ".gitmodules": SUBMODULE,
            "scripts/build.sh": (
                b"#!/bin/sh\nopenapi-generator-cli generate \\\n"
                b"  --input-spec specs/specs/billing.yaml\n"
            ),
            "Makefile": b"docs:\n\tasyncapi generate fromTemplate specs/events.json template\n",
        },
        "bystander": {
            "scripts/build.sh": b"echo openapi-generator-cli generate -i specs/billing.yaml\n",
            "app.py": b"document = 'specs/billing.yaml'",
        },
    }
    rows = contract_connections(sources, {repo: repo for repo in sources}, [])

    uses = {
        (row["repo"], row["protocol"], row["name"]): row for row in rows if row["role"] == "uses"
    }
    assert set(uses) == {
        ("client", "asyncapi", "."),
        ("client", "asyncapi", "events.json"),
        ("client", "openapi", "."),
        ("client", "openapi", "specs/billing.yaml"),
    }
    assert uses[("client", "openapi", "specs/billing.yaml")]["evidence"] == [
        "client/.gitmodules",
        "client/scripts/build.sh",
    ]
    assert not any(row["name"] == "generic.yaml" for row in rows)


def test_recognizes_relative_ref_to_another_checkout_but_not_in_document_prose() -> None:
    from workspace_contracts import contract_connections

    sources = {
        "contracts": {"common/billing.yaml": OPENAPI},
        "client": {
            "spec.yaml": OPENAPI
            + b"components:\n  schemas:\n    Test:\n"
            + b"      $ref: '../contracts/common/billing.yaml#/components/schemas/Invoice'\n",
        },
        "bystander": {
            "spec.yaml": OPENAPI
            + b"example: |\n"
            + b"  $ref: '../contracts/common/billing.yaml#/components/schemas/Invoice'\n"
        },
    }
    rows = contract_connections(sources, {repo: repo for repo in sources}, [])
    assert [
        (row["repo"], row["scope"], row["name"], row["evidence"])
        for row in rows
        if row["role"] == "uses"
    ] == [("client", "contracts", "common/billing.yaml", ["client/spec.yaml"])]


def test_links_route_only_when_method_path_and_server_scope_match() -> None:
    from workspace_contracts import contract_connections
    from workspace_inventory import Connection

    sources: dict[str, dict[str, bytes]] = {
        "contracts": {"billing.yaml": OPENAPI},
        "billing": {},
        "consumer": {},
        "other": {},
    }
    routes = [
        Connection(
            repo=repo,
            scope=scope,
            role=role,
            name=name,
            kind="http-route",
            protocol="http",
            evidence=[f"{repo}/app.py"],
            conditional=False,
        )
        for repo, scope, role, name in [
            ("consumer", "billing", "calls", "GET /invoices"),
            ("billing", "billing", "serves", "GET /invoices"),
            ("other", "other", "serves", "GET /invoices"),
            ("other", "billing", "calls", "POST /invoices"),
        ]
    ]
    rows = contract_connections(sources, {repo: repo for repo in sources}, routes)
    assert {
        (row["repo"], row["scope"], row["name"], tuple(row["evidence"]))
        for row in rows
        if row["role"] == "uses"
    } == {
        ("billing", "contracts", "billing.yaml", ("billing/app.py",)),
        ("consumer", "contracts", "billing.yaml", ("consumer/app.py",)),
    }


def test_grpc_connection_rows_keep_resolved_roles_separate_from_unmatched_stubs() -> None:
    from workspace_protocols import protocol_connections

    sources = {
        "worker": {
            "app/worker.py": b"from generated import events_pb2_grpc\n"
            b"events_pb2_grpc.StreamStub(channel)\n"
            b"events_pb2_grpc.UnknownStub(channel)\n",
        },
        "streamer": {
            "app/server.py": b"from generated import events_pb2_grpc\n"
            b"events_pb2_grpc.add_StreamServicer_to_server(servicer, server)\n",
        },
    }
    rows = protocol_connections(sources, {repo: repo for repo in sources})
    row_by = {(row["repo"], row["role"], row["name"].rsplit(".", 1)[-1]): row for row in rows}
    assert (
        row_by[("worker", "calls", "Stream")]["scope"]
        == row_by[("streamer", "serves", "Stream")]["scope"]
    )
    assert row_by[("worker", "calls", "Stream")]["scope"] != "unresolved"
    assert row_by[("worker", "calls", "Unknown")]["scope"] == "unresolved"


def test_central_spec_requires_a_repo_hint_and_registered_route_before_propagating() -> None:
    from workspace_contracts import contract_connections
    from workspace_inventory import Connection

    no_server = OPENAPI.replace(
        b"servers:\n  - url: http://billing.default.svc.cluster.local\n", b""
    )
    sources: dict[str, dict[str, bytes]] = {
        "contracts": {"billing/invoices.yaml": no_server, "generic.yaml": no_server},
        "billing": {},
        "consumer": {},
        "other": {},
    }
    rows = contract_connections(
        sources,
        {repo: repo for repo in sources},
        [
            Connection(
                repo=repo,
                kind=kind,
                protocol="http",
                name=name,
                scope=scope,
                role=role,
                evidence=[f"{repo}/app.py"],
                conditional=conditional,
            )
            for repo, kind, name, scope, role, conditional in [
                ("billing", "http-route", "GET /invoices", "billing", "serves", False),
                ("other", "http-route", "GET /invoices", "other", "serves", False),
                ("consumer", "service", "billing", "workspace", "calls", True),
            ]
        ],
    )
    uses = {(row["repo"], row["name"], row["conditional"]) for row in rows if row["role"] == "uses"}
    assert uses == {
        ("billing", "billing/invoices.yaml", False),
        ("consumer", "api:billing", True),
    }
    group = next(row for row in rows if row["name"] == "api:billing" and row["role"] == "defines")
    assert group["evidence"] == ["billing/app.py", "contracts/billing/invoices.yaml"]


def test_external_server_port_and_base_path_must_match() -> None:
    from workspace_contracts import contract_connections
    from workspace_inventory import Connection

    spec = OPENAPI.replace(
        b"- url: http://billing.default.svc.cluster.local",
        b"- description: external\n    url: https://api.example.invalid:8443/v1",
    )
    sources: dict[str, dict[str, bytes]] = {
        "contracts": {"billing.yaml": spec},
        "consumer": {},
        "bystander": {},
    }
    routes = [
        Connection(
            repo=repo,
            kind="http-route",
            protocol="http",
            name=operation,
            scope=scope,
            role="calls",
            evidence=[f"{repo}/app.py"],
            conditional=False,
        )
        for repo, operation, scope in [
            ("consumer", "GET /v1/invoices", "host:api.example.invalid:8443"),
            ("bystander", "GET /v1/invoices", "host:api.example.invalid"),
            ("bystander", "GET /invoices", "host:api.example.invalid:8443"),
        ]
    ]
    rows = contract_connections(sources, {repo: repo for repo in sources}, routes)
    assert {row["repo"] for row in rows if row["role"] == "uses"} == {"consumer"}


def test_cli_projects_contract_use_into_graph_and_returns_exact_artifact(tmp_path: Path) -> None:
    service_workspace(tmp_path, "contracts", "client")
    write_file(tmp_path, "contracts/v1/billing.yaml", OPENAPI.decode())
    write_file(tmp_path, "client/.gitmodules", SUBMODULE.decode())
    write_file(
        tmp_path,
        "client/Makefile",
        "build:\n\topenapi-generator-cli generate --input-spec specs/v1/billing.yaml\n",
    )

    cli(tmp_path, "scan")

    assert query(tmp_path, "consumers", "contracts", "--kind", "api")["matches"] == ["client"]
    result = cli(
        tmp_path,
        "query",
        "resource",
        "v1/billing.yaml",
        "--protocol",
        "openapi",
        "--require-fresh",
        "--json",
    )
    queried = json.loads(result.stdout)
    assert queried["matches"] == ["client", "contracts"]
    assert {row["role"] for row in queried["connections"]} == {"uses", "defines"}
