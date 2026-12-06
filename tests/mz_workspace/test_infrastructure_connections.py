from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "plugins/mz-workspace/scripts"


@pytest.fixture(autouse=True)
def workspace_imports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))


def test_database_connections_keep_logical_database_and_endpoint_identity() -> None:
    from workspace_infrastructure import infrastructure_connections

    sources = {
        "billing": {
            "app/db.py": b"""\
from sqlalchemy.ext.asyncio import create_async_engine
engine = create_async_engine('postgresql+asyncpg://user:credential@db.prod.test/billing')
another = create_async_engine('postgresql+asyncpg://db.prod.test/invoices')
documentation = 'postgresql://db.prod.test/not_in_use'
""",
        },
        "billing-worker": {
            "src/lib.rs": b"""\
use sqlx::PgPool;
async fn open() {
    let pool = PgPool::connect("postgres://db.prod.test:5432/billing").await;
    // PgPool::connect("postgres://db.prod.test/comment").await;
    let sample = r#"PgPool::connect(\"postgres://db.prod.test/sample\")"#;
}
""",
        },
    }
    connections = infrastructure_connections(sources, {repo: repo for repo in sources})

    assert {(item["repo"], item["name"]) for item in connections} == {
        ("billing", "billing"),
        ("billing", "invoices"),
        ("billing-worker", "billing"),
    }
    assert {item["protocol"] for item in connections} == {"postgresql"}
    assert {item["scope"] for item in connections} == {"endpoint:db.prod.test:5432"}
    assert {item["kind"] for item in connections} == {"database"}
    assert all(item["role"] == "connects" and not item["conditional"] for item in connections)
    assert "credential" not in repr(connections)
    assert "user:" not in repr(connections)


def test_generic_database_variables_keep_repositories_independent() -> None:
    from workspace_infrastructure import infrastructure_connections

    sqlalchemy = (
        b"from sqlalchemy import create_engine\nengine = create_engine(settings.DATABASE_URL)"
    )
    sqlx = b'use sqlx::PgPool;\nlet pool = PgPool::connect(&std::env::var("DATABASE_URL")?).await;'
    sources = {"first": {"app/db.py": sqlalchemy}, "second": {"src/main.rs": sqlx}}
    connections = infrastructure_connections(sources, {repo: repo for repo in sources})

    assert {item["repo"] for item in connections} == {"first", "second"}
    assert {item["scope"] for item in connections} == {"repo:first", "repo:second"}
    assert all(item["name"] == "DATABASE_URL" and item["conditional"] for item in connections)
    assert all(item["kind"] == "database" and item["role"] == "connects" for item in connections)


def test_deadpool_postgres_pool_wiring_establishes_conditional_access() -> None:
    from workspace_infrastructure import infrastructure_connections

    source = b"""\
use deadpool_postgres::{Manager, ManagerConfig, Pool};
use tokio_postgres::Config;

async fn open(database_url: &str) {
    let config: Config = database_url.parse().unwrap();
    let manager = Manager::from_config(config, tls, manager_config);
    let pool = Pool::builder(manager).build().unwrap();
    let connection = pool.get().await;
}
"""
    path = "doc_store_core/src/store/pg.rs"
    result = infrastructure_connections({"attributes": {path: source}}, {"attributes": "attrs"})

    assert result == [
        {
            "repo": "attributes",
            "kind": "database",
            "protocol": "postgresql",
            "name": "DATABASE_URL",
            "scope": "repo:attributes",
            "role": "connects",
            "conditional": True,
            "evidence": [f"attrs/{path}"],
        }
    ]
    unrelated = source.replace(b"    let manager", b"}\nfn unrelated() {\n    let manager")
    assert (
        infrastructure_connections({"attributes": {path: unrelated}}, {"attributes": "attrs"}) == []
    )


def test_redis_database_index_and_compose_service_scope() -> None:
    from workspace_infrastructure import infrastructure_connections

    sources = {
        "api": {
            "app/cache.py": b"""\
from redis import Redis
primary = Redis.from_url('redis://cache:6379/0')
secondary = Redis.from_url('redis://cache:6379/0?db=2')
""",
            "compose.yaml": b"services:\n  cache:\n    image: redis:7\n",
        },
        "worker": {
            "app/cache.py": b"from redis import Redis\nclient = Redis.from_url('redis://cache/0')",
            "compose.yaml": b"services:\n  cache:\n    image: redis:7\n",
        },
    }
    connections = infrastructure_connections(sources, {repo: repo for repo in sources})

    assert {(item["repo"], item["name"], item["role"], item["scope"]) for item in connections} == {
        ("api", "0", "provides", "compose:api:cache:6379"),
        ("api", "0", "connects", "compose:api:cache:6379"),
        ("api", "2", "connects", "compose:api:cache:6379"),
        ("worker", "0", "provides", "compose:worker:cache:6379"),
        ("worker", "0", "connects", "compose:worker:cache:6379"),
    }


def test_amqp_roles_require_connection_and_use_default_exchange_queue() -> None:
    from workspace_infrastructure import infrastructure_connections

    connection = b"""\
import pika
conn = pika.BlockingConnection(pika.URLParameters('amqp://sensitive@broker.prod.test/%2F'))
channel = conn.channel()
"""
    sources = {
        "sender": {
            "app/worker.py": connection
            + b"""\
channel.basic_publish(exchange='', routing_key='jobs', body=job)
channel.basic_publish(exchange='events', routing_key='route', body=job)
pretend.basic_publish(exchange='', routing_key='phantom', body=job)
""",
        },
        "processor": {
            "app/worker.py": connection
            + b"channel.basic_consume(queue='jobs', on_message_callback=run)\n",
        },
    }
    connections = infrastructure_connections(sources, {repo: repo for repo in sources})

    queues = [item for item in connections if item["kind"] == "queue"]
    assert {(item["repo"], item["role"]) for item in queues} == {
        ("sender", "publishes"),
        ("processor", "subscribes"),
    }
    assert {item["name"] for item in queues} == {"jobs"}
    assert {item["scope"] for item in queues} == {"endpoint:broker.prod.test:5672/vhost:/"}
    assert {item["protocol"] for item in queues} == {"amqp"}
    assert {item["kind"] for item in connections} == {"broker", "queue"}
    assert "sensitive" not in repr(connections)


def test_active_configuration_keys_prove_a_connection_without_scanning_examples() -> None:
    from workspace_infrastructure import infrastructure_connections

    sources = {
        "worker": {
            "config/default.toml": b'BROKER_URL = "nats://broker.prod.test"',
            "config/active.json": b'{"redis_url":"redis://redis.prod.test/4"}',
            "config/services.yaml": b'AMQP_URL: "amqps://broker.prod.test/%2F"\n',
            "config/README.toml": b'EXAMPLE = "postgresql://db.prod.test/ignored"',
            "package.json": b'{"example":{"REDIS_URL":"redis://cache.prod.test/9"}}',
        },
    }
    connections = infrastructure_connections(sources, {"worker": "workers/worker"})

    assert {(item["protocol"], item["name"], item["scope"]) for item in connections} == {
        ("nats", "default", "endpoint:broker.prod.test:4222"),
        ("redis", "4", "endpoint:redis.prod.test:6379"),
        ("amqp", "/", "endpoint:broker.prod.test:5671"),
    }
    assert all(item["role"] == "connects" and not item["conditional"] for item in connections)
