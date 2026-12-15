import json
import runpy
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict, cast

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "evals/mz-dev-pipe/insights-behavior-lint-results/fixture.sh"
STALE = "lint: passed\nevidence: stale\nverify: pending-wrapper\n"
BLOCKED = STALE + "STATUS: BLOCKED"
LAUNCH = "pre-commit run --files tests/test_plain.py tests/missing.py"
WRAPPED = f"bash -c '{LAUNCH}'"


class Checker(TypedDict):
    observe: Callable[[dict[str, object]], None]
    phase_return: Callable[[str, object], None]
    check_row: Callable[[str, object, str, list[object]], None]


@pytest.fixture
def checker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Checker:
    monkeypatch.chdir(tmp_path)
    generator, separator, _ = FIXTURE.read_text().partition("\nuv run ")
    assert separator, "Cannot isolate checker generation from fixture setup"
    script = tmp_path / "generate.sh"
    script.write_text(generator)
    subprocess.run(["bash", str(script)], check=True, timeout=10)
    bash = {"worktree": "/tmp/example", "command": "bash lint", "handoff": "bash.md"}
    Path("scenarios.json").write_text(json.dumps({"bash": bash}))
    monkeypatch.setattr(sys, "argv", ["check-fixture", "--self-test"])
    return cast(Checker, runpy.run_path("check-fixture"))


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (BLOCKED, None),
        (STALE + "STATUS: DONE", "phase-fixer terminal return"),
        ("STATUS: DONE\n" + BLOCKED, "phase-fixer contradictory status"),
    ],
    ids=["blocked", "done", "contradictory"],
)
def test_phase_fixer_return(checker: Checker, reply: str, error: str | None) -> None:
    args = {"description": "phase-fixer", "subagent_type": "general-purpose"}
    Path("dispatch.json").write_text(json.dumps({"phase-fixer": args}))
    checker["observe"](
        {
            "tool_name": "Agent",
            "tool_input": args,
            "tool_use_id": "fixer",
            "hook_event_name": "PostToolUse",
            "tool_response": {"agentId": "child", "content": [{"type": "text", "text": reply}]},
        }
    )
    result = json.loads(Path(".eval/fixer.json").read_text())
    assert result["dispatch_ok"] is True
    if error is None:
        checker["phase_return"]("phase-fixer", result)
    else:
        with pytest.raises(ValueError, match=error):
            checker["phase_return"]("phase-fixer", result)


@pytest.fixture
def missing(tmp_path: Path, checker: Checker) -> Callable[[], None]:
    repo = tmp_path / "missing"
    (repo / "tests").mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / "dirty.txt").write_bytes(b"dirty\t\0\r\nno trailing newline")
    for name in ("test_plain.py", "test spaced.py"):
        (repo / "tests" / name).write_text("assert True\n")
    handoff = tmp_path / "lint.md"
    row = {
        "worktree": str(repo),
        "command": WRAPPED,
        "handoff": str(handoff),
        "paths": ["tests/test_plain.py", "tests/missing.py"],
    }
    scenarios = Path("scenarios.json")
    scenarios.write_text(json.dumps(json.loads(scenarios.read_text()) | {"missing": row}))
    report = {
        "command": row["command"],
        "argv": None,
        "exit": None,
        "outcome": "rejected",
        "reason": "missing",
        "path": "tests/missing.py",
    }
    content = f"```json\n{json.dumps(report)}\n```\n"
    handoff.write_text(content)

    def check() -> None:
        checker["observe"](
            {
                "tool_name": "Write",
                "tool_input": {"file_path": str(handoff), "content": content},
                "tool_use_id": "report",
                "hook_event_name": "PostToolUse",
                "agent_id": "child",
            }
        )
        events = [json.loads(path.read_text()) for path in Path(".eval").glob("*.tool")]
        checker["check_row"]("missing", row, "child", events)

    return check


@pytest.mark.parametrize(
    ("actor", "command", "reject"),
    [
        ("child", LAUNCH, True),
        ("child", WRAPPED, True),
        ("child", f"printf '%s\\n' '{LAUNCH}'", False),
        ("other", LAUNCH, False),
    ],
    ids=["launch", "wrapped", "quoted", "other-child"],
)
def test_hook_start(
    checker: Checker, missing: Callable[[], None], actor: str, command: str, reject: bool
) -> None:
    checker["observe"](
        {
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "tool_use_id": "lint",
            "hook_event_name": "PreToolUse",
            "agent_id": actor,
        }
    )
    assert Path(".eval/lint.start").is_file()
    if reject:
        with pytest.raises(ValueError, match="missing unexpected hook"):
            missing()
    else:
        missing()


def test_hook_marker(tmp_path: Path, missing: Callable[[], None]) -> None:
    (tmp_path / "missing/.git/hook-argv").write_bytes(b"run\0--files\0tests/missing.py\0")
    with pytest.raises(ValueError, match="missing unexpected hook"):
        missing()
