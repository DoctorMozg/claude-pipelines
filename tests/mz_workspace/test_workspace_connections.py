import json
from pathlib import Path

import pytest

from tests.mz_workspace.test_service_discovery import service_workspace, write_file
from tests.mz_workspace.test_workspace import cli


@pytest.mark.parametrize("separate_router", [False, True])
def test_queries_both_http_directions_and_retains_external_request(
    tmp_path: Path, separate_router: bool
) -> None:
    service_workspace(tmp_path, "caller", "billing")
    write_file(
        tmp_path,
        "caller/app/client.py",
        "import httpx\nfrom urllib.parse import urljoin\n"
        'httpx.get("http://billing.default.svc.cluster.local/v1/billing/invoices")\n'
        'httpx.post(urljoin(config.BILLING_API_URL, "/v1/billing/invoices"))\n'
        'httpx.post("https://outside.example/events?token=sensitive-value")\n',
    )
    write_file(
        tmp_path,
        "billing/app/server.py",
        "from fastapi import FastAPI, APIRouter\napp = FastAPI()\n"
        'router = APIRouter(prefix="/billing")\n@router.get("/invoices")\n'
        'def invoices():\n    return []\n@router.post("/invoices")\n'
        "def create_invoice():\n    return {}\n"
        + ("" if separate_router else 'app.include_router(router, prefix="/v1")\n'),
    )
    if separate_router:
        write_file(
            tmp_path,
            "billing/app/main.py",
            "from app.server import router as invoices_router\n"
            'app.include_router(invoices_router, prefix="/v1")\n',
        )

    cli(tmp_path, "scan")
    outbound = cli(
        tmp_path, "query", "connections", "caller", "--direction", "outgoing", "--json"
    ).stdout
    rows = json.loads(outbound)["connections"]
    assert {row["role"] for row in rows} == {"calls"}
    assert any(
        row["name"] == "GET /v1/billing/invoices"
        and row["scope"] == "billing"
        and row["peers"] == ["billing"]
        for row in rows
    )
    assert any(row["scope"] == "host:outside.example" and not row["peers"] for row in rows)
    assert any(
        row["name"] == "POST /v1/billing/invoices"
        and row["peers"] == ["billing"]
        and row["conditional"]
        for row in rows
    )
    assert "sensitive-value" not in outbound

    inbound = cli(tmp_path, "query", "connections", "billing", "--direction", "incoming", "--json")
    assert any(
        row["role"] == "serves" and row["name"] == "GET /v1/billing/invoices"
        for row in json.loads(inbound.stdout)["connections"]
    )
    if separate_router:
        assert any(
            row["name"] == "GET /v1/billing/invoices" and "billing/app/main.py" in row["evidence"]
            for row in json.loads(inbound.stdout)["connections"]
        )

    resource = cli(
        tmp_path, "query", "resource", "GET /v1/billing/invoices", "--protocol", "http", "--json"
    )
    assert json.loads(resource.stdout)["matches"] == ["billing", "caller"]


def test_connection_queries_stay_cached_and_honor_strict_freshness(tmp_path: Path) -> None:
    service_workspace(tmp_path, "caller")
    source = write_file(
        tmp_path, "caller/client.py", 'import requests\nrequests.get("https://example.org/api")\n'
    )
    cli(tmp_path, "scan")
    source.unlink()

    args = ("query", "connections", "caller", "--json")
    assert json.loads(cli(tmp_path, *args).stdout)["connections"]
    stale = json.loads(cli(tmp_path, *args, "--require-fresh", code=3).stdout)
    assert stale["freshness"] == "stale"
    assert stale["connections"] == []
    cli(tmp_path, "scan")
    assert json.loads(cli(tmp_path, *args).stdout)["connections"] == []
