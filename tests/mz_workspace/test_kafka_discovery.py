from pathlib import Path

import pytest

from tests.mz_workspace.test_workspace import cli, git, make_repo, query, write_config

SCRIPTS = Path(__file__).resolve().parents[2] / "plugins/mz-workspace/scripts"
TOPIC = b"""\
from faust import App

updates_topic = None

def init(app: App):
    global updates_topic
    updates_topic = app.topic(settings.KAFKA_UPDATES_TOPIC)

def get_updates_topic():
    return updates_topic
"""
PUBLISHER = b"""\
from app.faust_app import get_updates_topic

class EventSender:
    def __init__(self, topic_registry):
        self._topic_registry = topic_registry

    async def _send(self, topic, value):
        await topic.send(value=value)

    async def send_updates(self, value):
        await self._send(topic=self._topic_registry["updates"], value=value)

def make_sender():
    topic_registry = {"updates": get_updates_topic()}
    return EventSender(topic_registry=topic_registry)
"""
DIRECT_SUBSCRIBER = b"""\
from faust import App
from app.faust_app import get_updates_topic

def init(app: App):
    topic = get_updates_topic()
    app.agent(topic)(process_updates)
"""
DISPATCH_SUBSCRIBER = b"""\
from faust import App
from app.faust_app import get_updates_topic

def init(app: App):
    agent_map = {"updates": (get_updates_topic, process_updates)}
    for name, (get_topic, handler) in agent_map.items():
        app.agent(get_topic())(handler)
"""
GUARDED_SUBSCRIBER = b"""\
from faust import App
from app.faust_app import get_updates_topic

AGENTS = {"updates": (get_updates_topic, process_updates)}

def init(app: App):
    enabled = set(AGENTS) - disabled if disabled else set(AGENTS)
    for name, (get_topic, handler) in AGENTS.items():
        if name not in enabled:
            continue
        topic = get_topic()
        if topic is None:
            continue
        app.agent(topic)(handler)
"""
CHRONICLE_PUBLISHER = b"""\
from app.faust_app import get_updates_topic

class EventSender:
    def __init__(self, act_created_topic):
        self._act_created_topic = act_created_topic

    async def send_updates(self, value):
        await self._act_created_topic.send(value=value)

def make_sender():
    return EventSender(act_created_topic=get_updates_topic())
"""
PRODUCER_WRAPPER = b"""\
from confluent_kafka import SerializingProducer

class KafkaProducer:
    def __init__(self, topic):
        self._topic = topic
        self._producer = SerializingProducer(settings.KAFKA)

    @classmethod
    def default(cls, topic):
        if not settings.ENABLE_KAFKA:
            return LoggingProducer(topic=topic)
        return cls(topic=topic)

    def produce(self, value):
        return self._producer.produce(self._topic, value=value)
"""
WRAPPED_PUBLISHER = b"""\
from app.producer import KafkaProducer
from app.client import AnalyticsClient

producer = None

def init():
    global producer
    producer = KafkaProducer.default(topic=settings.KAFKA_UPDATES_TOPIC)

def get_producer():
    return producer

def get_client():
    publisher = get_producer()
    return AnalyticsClient(publisher=publisher)
"""
WRAPPER_CLIENT = b"""\
class AnalyticsClient:
    def __init__(self, publisher):
        self._publisher = publisher

    def publish(self, value):
        return self._publisher.produce(value=value)
"""


@pytest.fixture(autouse=True)
def workspace_imports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))


@pytest.mark.parametrize("subscriber", [DIRECT_SUBSCRIBER, DISPATCH_SUBSCRIBER, GUARDED_SUBSCRIBER])
def test_connects_active_consumers_with_topic_provenance(subscriber: bytes) -> None:
    from workspace_connections import connection_edges
    from workspace_kafka import kafka_connections

    sources = {
        "publisher": {"app/faust_app.py": TOPIC, "app/sender.py": PUBLISHER},
        "consumer": {"app/faust_app.py": TOPIC, "app/worker.py": subscriber},
    }
    edges = connection_edges(kafka_connections(sources, {"publisher": "pub", "consumer": "sub"}))

    assert len(edges) == 1
    assert edges[0]["source"] == "consumer"
    assert edges[0]["target"] == "publisher"
    assert edges[0]["kind"] == "api"
    assert any("pub/app/sender.py" in evidence for evidence in edges[0]["evidence"])
    assert any("sub/app/worker.py" in evidence for evidence in edges[0]["evidence"])


@pytest.mark.parametrize(
    ("producer", "subscriber"),
    [
        (PUBLISHER, DIRECT_SUBSCRIBER.replace(b"app.agent(topic)", b"# app.agent(topic)")),
        (PUBLISHER, DIRECT_SUBSCRIBER.replace(b"app.agent(topic)", b"other.agent(topic)")),
        (PUBLISHER.replace(b"await topic.send", b"await topic.close"), DIRECT_SUBSCRIBER),
        (PUBLISHER.replace(b"return EventSender(", b"return AnotherSender("), DIRECT_SUBSCRIBER),
    ],
)
def test_declarations_and_comments_alone_do_not_establish_roles(
    producer: bytes, subscriber: bytes
) -> None:
    from workspace_connections import connection_edges
    from workspace_kafka import kafka_connections

    sources = {
        "publisher": {"app/faust_app.py": TOPIC, "app/sender.py": producer},
        "consumer": {"app/faust_app.py": TOPIC, "app/worker.py": subscriber},
    }

    assert (
        connection_edges(kafka_connections(sources, {"publisher": "pub", "consumer": "sub"})) == []
    )


def test_connects_each_proven_publisher_to_one_topic() -> None:
    from workspace_connections import connection_edges
    from workspace_kafka import kafka_connections

    sources = {
        "one": {"app/faust_app.py": TOPIC, "app/sender.py": PUBLISHER},
        "two": {"app/faust_app.py": TOPIC, "app/sender.py": PUBLISHER},
        "consumer": {"app/faust_app.py": TOPIC, "app/worker.py": DIRECT_SUBSCRIBER},
    }

    results = connection_edges(
        kafka_connections(sources, {"one": "one", "two": "two", "consumer": "sub"})
    )
    assert {(edge["source"], edge["target"]) for edge in results} == {
        ("consumer", "one"),
        ("consumer", "two"),
    }


def test_records_guarded_global_registry_and_injected_faust_publisher() -> None:
    from workspace_kafka import kafka_connections

    sources = {
        "chronicle": {"app/faust_app.py": TOPIC, "app/client.py": CHRONICLE_PUBLISHER},
        "analytics": {"app/faust_app.py": TOPIC, "app/worker.py": GUARDED_SUBSCRIBER},
    }
    connections = kafka_connections(sources, {"chronicle": "chronicle", "analytics": "analytics"})

    assert {(item["repo"], item["role"], item["conditional"]) for item in connections} == {
        ("chronicle", "publishes", True),
        ("analytics", "subscribes", True),
    }
    assert {item["name"] for item in connections} == {"KAFKA_UPDATES_TOPIC"}
    assert {item["scope"] for item in connections} == {"configuration"}
    assert {item["protocol"] for item in connections} == {"kafka"}


def test_records_single_sided_wrapped_producer_with_send_and_wrapper_evidence() -> None:
    from workspace_kafka import kafka_connections

    sources = {
        "runner": {
            "app/producer.py": PRODUCER_WRAPPER,
            "app/factory.py": WRAPPED_PUBLISHER,
            "app/client.py": WRAPPER_CLIENT,
        },
    }
    connections = kafka_connections(sources, {"runner": "runner"})

    assert connections == [
        {
            "repo": "runner",
            "kind": "topic",
            "protocol": "kafka",
            "name": "KAFKA_UPDATES_TOPIC",
            "scope": "configuration",
            "role": "publishes",
            "conditional": True,
            "evidence": ["runner/app/client.py", "runner/app/factory.py", "runner/app/producer.py"],
        }
    ]

    sources["runner"]["app/client.py"] = WRAPPER_CLIENT.replace(b".produce(", b".close(")
    assert kafka_connections(sources, {"runner": "runner"}) == []


def test_records_both_roles_in_one_repository() -> None:
    from workspace_kafka import kafka_connections

    sources = {
        "service": {
            "app/faust_app.py": TOPIC.replace(b"settings.KAFKA_UPDATES_TOPIC", b'"updates"'),
            "app/worker.py": DIRECT_SUBSCRIBER,
            "app/sender.py": PUBLISHER,
        },
    }

    roles = kafka_connections(sources, {"service": "service"})

    assert {(item["role"], item["scope"], item["name"]) for item in roles} == {
        ("publishes", "unresolved", "updates"),
        ("subscribes", "unresolved", "updates"),
    }


def test_cli_scan_and_rescan_discover_only_active_topic_roles(tmp_path: Path) -> None:
    files = {
        "publisher": {"app/faust_app.py": TOPIC, "app/sender.py": PUBLISHER},
        "consumer": {"app/faust_app.py": TOPIC, "app/worker.py": DIRECT_SUBSCRIBER},
    }
    for repo, sources in files.items():
        checkout = make_repo(tmp_path / repo)
        for relative, content in sources.items():
            path = checkout / relative
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(content)
        git(checkout, "add", "--", "app")
    write_config(tmp_path, {repo: repo for repo in files})

    cli(tmp_path, "scan")
    result = query(tmp_path, "deps", "consumer", "--kind", "api")
    assert result["matches"] == ["publisher"]
    assert set(result["edges"][0]["evidence"]) == {
        "consumer/app/faust_app.py",
        "consumer/app/worker.py",
        "publisher/app/faust_app.py",
        "publisher/app/sender.py",
    }

    sender = tmp_path / "publisher/app/sender.py"
    sender.write_bytes(PUBLISHER.replace(b"await topic.send", b"await topic.close"))
    cli(tmp_path, "scan")
    assert query(tmp_path, "deps", "consumer", "--kind", "api")["matches"] == []
