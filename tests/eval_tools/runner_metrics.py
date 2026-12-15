"""Aggregate selected orchestrate-unit-runner logs without emitting transcript content."""

import json
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

HEADER = "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)"
FAMILY = r"(?:sonnet|opus|haiku)"
VERSION = r"[0-9]{1,2}(?:-[0-9]{1,2})?"
MODEL = re.compile(rf"claude-(?:{FAMILY}-{VERSION}|{VERSION}-{FAMILY})(?:-[0-9]{{8}})?")
TOOLS = {"Bash": "shell", "Read": "read", "Edit": "edit", "Write": "edit"}
TOKEN_FIELDS = {
    "input": "input_tokens",
    "write": "cache_creation_input_tokens",
    "read": "cache_read_input_tokens",
    "output": "output_tokens",
}


def _invalid_constant(_: str) -> None:
    raise ValueError("non-JSON constant")


def _object(raw: bytes) -> dict[str, object]:
    value = json.loads(raw.decode(), parse_constant=_invalid_constant)
    if not isinstance(value, dict):
        raise ValueError("expected object")
    return value


def _profile(content: object) -> str:
    if isinstance(content, list):
        content = "\n".join(
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        )
    if not isinstance(content, str):
        return "unknown"
    lines = content.splitlines()
    if not lines or lines[0] != HEADER or "--- spec ---" not in lines:
        return "unknown"
    fields = [
        line.split(":", 1)[1].strip()
        for line in lines[1 : lines.index("--- spec ---")]
        if line.startswith("execution-profile:")
    ]
    return (
        fields[0] if len(fields) == 1 and fields[0] in ("full", "approved-unit-v1") else "unknown"
    )


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.tzinfo else None


def _usage(value: object) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None
    tokens = {}
    for key, name in TOKEN_FIELDS.items():
        count = value.get(name)
        if type(count) is not int or count < 0:
            return None
        tokens[key] = count
    return tokens


@dataclass
class Message:
    model: str
    time: datetime | None
    usage: dict[str, int] | None = None
    tools: dict[str, str] = field(default_factory=dict)
    results: set[str] = field(default_factory=set)

    def bucket(self) -> str:
        matches = self.results.intersection(self.tools)
        if not matches:
            return "unknown"
        return self.tools[matches.pop()] if len(matches) == 1 else "multiple"


@dataclass
class Metrics:
    elapsed_seconds: float = 0
    gaps: int = 0
    gaps_over_300s: int = 0
    inferred_rewrites: int = 0
    both: int = 0

    def add(self, previous: Message, current: Message) -> None:
        long_gap = False
        if previous.time and current.time and current.time >= previous.time:
            seconds = (current.time - previous.time).total_seconds()
            self.elapsed_seconds = round(self.elapsed_seconds + seconds, 6)
            self.gaps += 1
            long_gap = seconds > 300
            self.gaps_over_300s += long_gap

        if previous.usage and current.usage:
            total = sum(previous.usage.values())
            if (
                total
                and current.usage["write"] * 5 >= 4 * total
                and current.usage["read"] * 5 < total
            ):
                self.inferred_rewrites += 1
                self.both += long_gap


@dataclass
class Group:
    model: str
    profile: str
    runners: int = 0
    messages: int = 0
    missing_usage: int = 0
    tokens: dict[str, int] = field(default_factory=lambda: dict.fromkeys(TOKEN_FIELDS, 0))
    by_previous_tool: dict[str, Metrics] = field(default_factory=dict)

    def add(self, previous: Message | None, current: Message) -> None:
        self.messages += 1
        if current.usage is None:
            self.missing_usage += 1
        else:
            for key, count in current.usage.items():
                self.tokens[key] += count
        if previous:
            self.by_previous_tool.setdefault(previous.bucket(), Metrics()).add(previous, current)


@dataclass
class Report:
    runners: int = 0
    finished: dict[str, int] = field(default_factory=lambda: {"yes": 0, "no": 0, "unknown": 0})
    malformed_lines: int = 0
    missing_ids: int = 0
    groups: list[Group] = field(default_factory=list)

    def read(self, path: Path) -> None:
        profile = None
        messages: dict[str, Message] = {}
        previous = None
        with path.open("rb") as stream:
            for raw in stream:
                try:
                    row = _object(raw)
                except (ValueError, RecursionError):
                    self.malformed_lines += 1
                    continue
                message = row.get("message")
                if not isinstance(message, dict):
                    message = {}
                content = message.get("content")
                blocks = content if isinstance(content, list) else []
                if row.get("type") == "user":
                    if profile is None:
                        profile = _profile(content)
                    if previous:
                        for block in blocks:
                            if isinstance(block, dict) and block.get("type") == "tool_result":
                                tool_id = block.get("tool_use_id")
                                if isinstance(tool_id, str) and tool_id:
                                    previous.results.add(tool_id)
                    continue
                if row.get("type") != "assistant":
                    continue
                mid = message.get("id")
                if not isinstance(mid, str) or not mid.strip():
                    self.missing_ids += 1
                    continue
                # Late fragments update the original message without moving the result window.
                if mid not in messages:
                    model = message.get("model")
                    if not isinstance(model, str) or not MODEL.fullmatch(model):
                        model = "unknown"
                    previous = messages[mid] = Message(model, _timestamp(row.get("timestamp")))
                current = messages[mid]
                current.usage = _usage(message.get("usage")) or current.usage
                for block in blocks:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tool_id, name = block.get("id"), block.get("name")
                        if isinstance(tool_id, str) and tool_id and isinstance(name, str):
                            current.tools[tool_id] = TOOLS.get(name, "other")

        self._aggregate(messages, profile or "unknown")

    def _aggregate(self, messages: dict[str, Message], profile: str) -> None:
        seen = set()
        previous = None
        groups = {(g.model, g.profile): g for g in self.groups}
        for current in messages.values():
            key = (current.model, profile)
            if key not in groups:
                groups[key] = Group(*key)
                self.groups.append(groups[key])
            group = groups[key]
            if key not in seen:
                group.runners += 1
                seen.add(key)
            group.add(previous, current)
            previous = current


def _report(args: list[str]) -> Report:
    if not args:
        raise ValueError("missing files")
    report = Report()
    seen = set()
    for arg in args:
        path = Path(arg)
        meta = path.with_suffix(".meta.json")
        if path.suffix != ".jsonl" or not path.is_file() or not meta.is_file():
            raise ValueError("invalid pair")
        info = path.stat()
        identity = (info.st_dev, info.st_ino)
        if identity in seen:
            raise ValueError("duplicate runner")
        seen.add(identity)
        metadata = _object(meta.read_bytes())
        agent = metadata.get("agentType")
        if not isinstance(agent, str) or agent.split(":")[-1] != "orchestrate-unit-runner":
            raise ValueError("invalid agent")
        finished = metadata.get("finished")
        report.finished[
            "yes" if finished is True else "no" if finished is False else "unknown"
        ] += 1
        report.runners += 1
        report.read(path)
    return report


def main() -> int:
    try:
        output = json.dumps(asdict(_report(sys.argv[1:])))
    except (OSError, ValueError, RecursionError):
        print("invalid runner input", file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
