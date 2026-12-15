import json
import subprocess
import sys
from pathlib import Path
from typing import TypedDict

import pytest

RUNNER = "orchestrate-unit-runner"
HEADER = "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)\n"
FULL = HEADER + "execution-profile: full\n--- spec ---\nprivate\nEND ORCH-UNIT"
START = "2026-01-01T00:00:00Z"
END = "2026-01-01T00:05:01Z"
MODEL = "claude-sonnet-4-5"
BASE = {
    "input_tokens": 10,
    "cache_creation_input_tokens": 20,
    "cache_read_input_tokens": 60,
    "output_tokens": 10,
}
NEXT = {
    "input_tokens": 1,
    "cache_creation_input_tokens": 80,
    "cache_read_input_tokens": 19,
    "output_tokens": 2,
}


class Group(TypedDict):
    model: str
    profile: str
    runners: int
    messages: int
    missing_usage: int
    tokens: dict[str, int]
    by_previous_tool: dict[str, dict[str, int]]


class Report(TypedDict):
    runners: int
    finished: dict[str, int]
    malformed_lines: int
    missing_ids: int
    groups: list[Group]


def assistant(
    mid: str | None,
    timestamp: str = START,
    usage: object = BASE,
    *,
    model: str = "claude-sonnet-4-private",
    tools: tuple[str, ...] = (),
) -> str:
    content = [
        {"type": "tool_use", "id": f"private-{name}", "name": name, "input": {"command": "private"}}
        for name in tools
    ]
    return json.dumps(
        {
            "type": "assistant",
            "timestamp": timestamp,
            "message": {"id": mid, "model": model, "usage": usage, "content": content},
        }
    )


def user(content: object) -> str:
    return json.dumps({"type": "user", "message": {"content": content}})


def transcript(path: Path, *lines: str, **metadata: object) -> Path:
    path.write_text("\n".join(lines))
    path.with_suffix(".meta.json").write_text(json.dumps({"agentType": RUNNER, **metadata}))
    return path


def cli(*files: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "tests.eval_tools.runner_metrics", *files],
        capture_output=True,
        text=True,
        check=False,
    )


def report(*files: Path) -> Report:
    result = cli(*files)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert "private" not in result.stdout
    data: Report = json.loads(result.stdout)
    return data


def test_contract(tmp_path: Path) -> None:
    path = transcript(
        tmp_path / "private.jsonl",
        assistant("private-a"),
        assistant("private-b", END, NEXT),
        agentType=f"private:{RUNNER}",
        finished=True,
    )
    assert report(path) == {
        "runners": 1,
        "finished": {"yes": 1, "no": 0, "unknown": 0},
        "malformed_lines": 0,
        "missing_ids": 0,
        "groups": [
            {
                "model": "unknown",
                "profile": "unknown",
                "runners": 1,
                "messages": 2,
                "missing_usage": 0,
                "tokens": {"input": 11, "write": 100, "read": 79, "output": 12},
                "by_previous_tool": {
                    "unknown": {
                        "elapsed_seconds": 301,
                        "gaps": 1,
                        "gaps_over_300s": 1,
                        "inferred_rewrites": 1,
                        "both": 1,
                    }
                },
            }
        ],
    }


@pytest.mark.parametrize(
    ("timestamp", "write", "read", "seconds", "rewrites"),
    [
        (END, 79, 19, 301, 0),
        (END, 80, 20, 301, 0),
        ("2026-01-01T01:05:00+01:00", 80, 19, 300, 1),
        ("2025-12-31T23:59:59Z", 80, 19, 0, 1),
        ("2026-01-01T00:05:01", 80, 19, 0, 1),
        ("private", 80, 19, 0, 1),
    ],
)
def test_boundaries(
    tmp_path: Path,
    timestamp: str,
    write: int,
    read: int,
    seconds: int,
    rewrites: int,
) -> None:
    usage = {**NEXT, "cache_creation_input_tokens": write, "cache_read_input_tokens": read}
    path = transcript(tmp_path / "a.jsonl", assistant("a"), assistant("b", timestamp, usage))
    assert report(path)["groups"][0]["by_previous_tool"] == {
        "unknown": {
            "elapsed_seconds": seconds,
            "gaps": int(seconds > 0),
            "gaps_over_300s": int(seconds > 300),
            "inferred_rewrites": rewrites,
            "both": 0,
        }
    }


def test_merge_fragments_per_file_and_charge_current_model(tmp_path: Path) -> None:
    first = transcript(
        tmp_path / "a.jsonl",
        user(FULL),
        assistant("a", usage=NEXT, model=MODEL, tools=("Read",)),
        user([{"type": "tool_result", "tool_use_id": "private-Read"}]),
        assistant("b", END, NEXT),
        assistant("a", END),
        assistant("a", END, None),
        '{"private":',
        finished=False,
    )
    second = transcript(tmp_path / "b.jsonl", user(FULL), assistant("a", model=MODEL))
    transcript(tmp_path / "ignored.jsonl", assistant("extra"))
    result = report(first, second)
    assert result["runners"] == 2
    assert result["finished"] == {"yes": 0, "no": 1, "unknown": 1}
    assert result["malformed_lines"] == 1
    previous, current = sorted(result["groups"], key=lambda group: group["model"])
    assert previous == {
        "model": MODEL,
        "profile": "full",
        "runners": 2,
        "messages": 2,
        "missing_usage": 0,
        "tokens": {"input": 20, "write": 40, "read": 120, "output": 20},
        "by_previous_tool": {},
    }
    assert current["model"] == "unknown"
    assert current["runners"] == current["messages"] == 1
    assert current["by_previous_tool"]["read"]["both"] == 1


@pytest.mark.parametrize(
    ("names", "bucket"),
    [
        (("Bash",), "shell"),
        (("Read",), "read"),
        (("Edit",), "edit"),
        (("Write",), "edit"),
        (("private",), "other"),
        (("Read", "Edit"), "multiple"),
        ((), "unknown"),
    ],
)
def test_join_only_intervening_results(tmp_path: Path, names: tuple[str, ...], bucket: str) -> None:
    results = [{"type": "tool_result", "tool_use_id": f"private-{name}"} for name in names]
    unmatched = {"type": "tool_result", "tool_use_id": "private-other"}
    path = transcript(
        tmp_path / "a.jsonl",
        assistant("a", tools=("Read",)),
        assistant("a", tools=tuple(name for name in names if name != "Read")),
        user([unmatched, *results]),
        assistant("b", END, NEXT),
        user([{"type": "tool_result", "tool_use_id": "private-Read"}]),
    )
    assert list(report(path)["groups"][0]["by_previous_tool"]) == [bucket]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {**BASE, "input_tokens": True},
        {**BASE, "input_tokens": -1},
        {**BASE, "input_tokens": 1.5},
    ],
)
def test_missing_usage_breaks_rewrite_chain(tmp_path: Path, bad: object) -> None:
    path = transcript(
        tmp_path / "a.jsonl",
        assistant("a"),
        assistant(None),
        assistant("b", END, bad),
        assistant("c", "2026-01-01T00:11:00Z", NEXT),
        assistant("d", "2026-01-01T00:17:00Z", {**NEXT, "cache_creation_input_tokens": 100}),
    )
    result = report(path)
    assert result["missing_ids"] == 1
    (group,) = result["groups"]
    assert group["messages"] == 4
    assert group["missing_usage"] == 1
    assert group["tokens"] == {"input": 12, "write": 200, "read": 98, "output": 14}
    metrics = group["by_previous_tool"]["unknown"]
    assert metrics["gaps"] == 3
    assert metrics["inferred_rewrites"] == metrics["both"] == 1


@pytest.mark.parametrize(
    ("prompt", "profile"),
    [
        (FULL, "full"),
        ([{"type": "text", "text": FULL.replace("full", "approved-unit-v1")}], "approved-unit-v1"),
        ("private\n" + FULL, "unknown"),
        (FULL.replace("v1 ", "v10 "), "unknown"),
        (FULL.replace("full", "private"), "unknown"),
        (FULL.replace("full", "full\nexecution-profile: full"), "unknown"),
        (HEADER + "--- spec ---\nexecution-profile: full\nEND ORCH-UNIT", "unknown"),
    ],
)
def test_first_user_header(tmp_path: Path, prompt: object, profile: str) -> None:
    path = transcript(tmp_path / "a.jsonl", user(prompt), user(FULL), assistant("a"))
    assert report(path)["groups"][0]["profile"] == profile


@pytest.mark.parametrize(
    "case",
    [
        "empty",
        "duplicate",
        "hardlink",
        "directory",
        "absent",
        "suffix",
        "missing-meta",
        "broken-meta",
        "array-meta",
        "wrong-agent",
        "missing-agent",
    ],
)
def test_reject_batch_without_output(tmp_path: Path, case: str) -> None:
    good = transcript(tmp_path / "good.jsonl", assistant("a"))
    bad = tmp_path / "private.jsonl"
    meta = bad.with_suffix(".meta.json")
    args = [good, bad]
    if case == "empty":
        args = []
    elif case == "duplicate":
        args = [good, good]
    elif case == "hardlink":
        bad.hardlink_to(good)
        meta.write_text(json.dumps({"agentType": RUNNER}))
    elif case == "directory":
        bad.mkdir()
        meta.write_text(json.dumps({"agentType": RUNNER}))
    elif case == "suffix":
        args = [good, transcript(bad.with_suffix(".txt"), assistant("b"))]
    elif case != "absent":
        bad.write_text(assistant("b"))
        if case != "missing-meta":
            meta.write_text(
                {
                    "broken-meta": "{private",
                    "array-meta": "[]",
                    "wrong-agent": json.dumps({"agentType": "private-" + RUNNER}),
                    "missing-agent": "{}",
                }[case]
            )
    result = cli(*args)
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr == "invalid runner input\n"
