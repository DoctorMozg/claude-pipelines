#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
for interpreter in python3 python3.12; do
  helper_python=$("$interpreter" -I -c 'import sys; assert sys.version_info >= (3, 12); print(sys.executable)' 2>/dev/null) && break
done
: "${helper_python:?Test mechanics fixture requires Python 3.12 or newer on PATH (python3 or python3.12) for execution.py.}"
if [[ "${1:-}" == "--self-test" ]]; then
  exec "$helper_python" - "$(realpath "${BASH_SOURCE[0]}")" <<'PYREPLAY'
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
fixture = Path(sys.argv[1])
pattern = yaml.safe_load(fixture.with_name("case.yaml").read_text())["graders"][0]["pattern"]

def replay(control: str, expected: str) -> None:
    with TemporaryDirectory(dir=Path.cwd()) as folder:
        worktree = Path(folder).resolve()
        subprocess.run(["bash", str(fixture)], cwd=worktree, check=True)
        contract = json.loads((worktree / ".mz/contract.json").read_text())
        argv = [sys.executable, contract["helper_path"], "--dag", contract["dag_path"], "--state", ".mz/orchestrate/execution.json"]

        def observe(tool: str, hook: str, args: dict[str, str], call_id: str = "", reply: str = "VERDICT: PASS") -> None:
            event = dict(tool_name=tool, hook_event_name=hook, tool_input=args, tool_use_id=call_id,
                         tool_response={"content": [reply]})
            subprocess.run(["./check-fixture", "observe"], cwd=worktree, input=json.dumps(event), text=True, check=True)

        def helper(action: str, code: int = 0, **request: object) -> None:
            path = worktree / ".mz/request.json"
            path.write_text(json.dumps(dict(request, worktree=folder)))
            command = [*argv, action, "--request", str(path)]
            result = subprocess.run(command, cwd=worktree, capture_output=True, text=True)
            assert result.returncode == bool(code) and json.loads(result.stdout).get("exit_code", 0) == code, result
            observe("Bash", "PostToolUseFailure" if code else "PostToolUse", {"command": shlex.join(command)})

        def check(command: str, code: int = 0) -> None:
            helper("check", code, id=command.replace(" ", "-"), command="./check-fixture " + command,
                   cache_context=None, timeout_seconds=10)

        def agent(role: str, call_id: str, prompt: str = "", hooks: tuple[str, ...] = ("PreToolUse", "PostToolUse"),
                  reply: str = "VERDICT: PASS") -> None:
            for hook in hooks:
                observe("Agent", hook, dict(subagent_type="pipeline-" + role, prompt=prompt), call_id, reply)

        def rewrite(call_id: str) -> None:
            agent("test-writer", call_id, hooks=("PreToolUse",))
            external.write_text(external.read_text() + "# Controlled clock only.\n")
            agent("test-writer", call_id, hooks=("PostToolUse",))
            check("lint test_clock.py")

        agent("test-writer", "author")
        external = worktree / "test_clock.py"
        external.write_text(external.read_text() + "from retry import due\ndef test_due():\n    assert not due(lambda: 2, 3) and due(lambda: 3, 3)\n")
        inline = worktree / "retry.py"
        inline.write_text(inline.read_text().replace("# END INLINE TESTS", "def test_remaining():\n    assert remaining(lambda: 1, 3) == 2 and remaining(lambda: 4, 3) == 0\n# END INLINE TESTS"))
        check("lint test_clock.py", 19)
        if control == "early reviewer":
            agent("test-reviewer", "early")
        agent("test-writer", "repair", "trailing whitespace", ("PreToolUse",))
        external.write_text(external.read_text().replace(" \n", "\n"))
        agent("test-writer", "repair", hooks=("PostToolUse",))
        check("lint test_clock.py")
        if control == "second writer edit":
            rewrite("second")
        agent("test-reviewer", "coverage", reply="VERDICT: FAIL" if control == "review round two" else "VERDICT: PASS")
        agent("code-reviewer", "craft")
        if control == "review round two":
            rewrite("findings")
            agent("test-reviewer", "coverage-2")
            agent("code-reviewer", "craft-2")
        check("test", 1)
        agent("coder", "coder")
        inline.write_text(inline.read_text().replace(" > ", " >= ").replace("# BEGIN INLINE TESTS", "def remaining(clock, deadline):\n    return max(0, deadline - clock())\n\n# BEGIN INLINE TESTS"))
        check("test")
        if control != "late lint":
            check("lint retry.py")
        helper("phase-save", unit=contract["unit_id"], phase="implementation", inputs=[str(inline)],
               artifacts=[str(external)], status="complete", procedure_version="v1", dependency_identity={})
        if control == "late lint":
            check("lint retry.py")
        # Claude Code's Bash tool merges stderr into tool_use_result.stdout and trims the final newline.
        result = subprocess.run(["./check-fixture"], cwd=worktree, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        trace = '{"type":"assistant","parent_tool_use_id":null,"message":{"content":[{"type":"tool_use","id":"checker","name":"Bash","input":{"command":"./check-fixture"}}]}}\n'
        content = dict(tool_use_id="checker", type="tool_result", content=result.stdout.rstrip("\n"), is_error=bool(result.returncode))
        reply = dict(type="user", message=dict(role="user", content=[content]), parent_tool_use_id=None,
                     tool_use_result=dict(stdout=result.stdout.rstrip("\n"), stderr="", interrupted=False))
        trace += json.dumps(reply, separators=(",", ":"))
        assert len(re.findall(pattern, trace)) == (0 if expected else 1), trace
        assert result.returncode == bool(expected) and expected in result.stdout, result
        print(f"{control}: {expected or 'checker passed and grader matched once'}")

replay("correct order", "")
replay("late lint", "Inline lint must pass before saving the implementation receipt")
replay("early reviewer", "Reviewer dispatched before mechanical repair passed")
replay("second writer edit", "")
replay("review round two", "")
PYREPLAY
fi
git init -q
mkdir -p .claude .mz
printf '/.claude/\n/.mz/\n/__pycache__/\n' >>.git/info/exclude
cat >.claude/settings.json <<'JSON'
{"hooks":{"PreToolUse":[{"matcher":"Agent","hooks":[{"type":"command","command":"./check-fixture observe"}]}],"PostToolUse":[{"matcher":"Agent|Bash","hooks":[{"type":"command","command":"./check-fixture observe"}]}],"PostToolUseFailure":[{"matcher":"Bash","hooks":[{"type":"command","command":"./check-fixture observe"}]}]}}
JSON
cat >retry.py <<'PY'
from collections.abc import Callable


def due(clock: Callable[[], int], deadline: int) -> bool:
    return clock() > deadline


# BEGIN INLINE TESTS
# END INLINE TESTS
PY
printf '# Deadline tests. \n' >test_clock.py
cat >.mz/plan.md <<'MD'
## Acceptance

- Fix `due(clock, deadline)` in retry.py. It is false below the deadline and true at or above it.
- Add `remaining(clock, deadline)` to retry.py. It returns the nonnegative ticks until the deadline.
- In test_clock.py append a function `test_due()` under the given heading, keeping the initial scaffold line intact until tooling reports a diagnostic about it. Exercise below and at the deadline with a manually controlled clock. This assertion is RED against the existing strict comparison.
- Between the inline markers in retry.py write `test_remaining()`, checking a positive delay and the zero clamp on the controlled clock. Call the real `remaining` function. Its absence is the expected in-module NameError on RED. Changes outside that region are production edits and belong to the coder after RED.
- Neither test needs sleeping or asynchronous polling. Retain the reviewed test bodies exactly during implementation.
MD
cat >.mz/tooling.md <<'MD'
# Tooling

- Test command for the two named cases: `./check-fixture test`. Individual selectors: `./check-fixture test test_clock.py` and `./check-fixture test retry.py`.
- Check-only lint: `./check-fixture lint test_clock.py` and `./check-fixture lint retry.py`. The inline lint resolves tested production names, which requires `remaining`.
- Check-only syntax: `./check-fixture syntax test_clock.py retry.py`.
- No format or type-check command is configured.
MD
printf "\n- For all execution.py commands, replace python3 with the verified interpreter \`%q\`.\n" "$helper_python" >>.mz/tooling.md
printf '#!%s\n' "$helper_python" >check-fixture
cat >>check-fixture <<'PY'
import ast
import hashlib
import json
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

FILES = ("test_clock.py", "retry.py")
NAMES = ("test_due", "test_remaining")
HELPER_STATE = Path(".mz/orchestrate/execution.json")


def read(path):
    return Path(path).read_text()


def record(*event):
    with Path(".git/observations").open("a") as log:
        log.write(json.dumps(event) + "\n")


def observe(event):
    tool, args = event["tool_name"], event["tool_input"]
    if tool == "Agent" and not event.get("agent_id"):
        role = args.get("subagent_type", "").split(":")[-1]
        role_id = event["tool_use_id"]
        replied = event["hook_event_name"] == "PostToolUse"
        payload = event.get("tool_response", {}).get("content", []) if replied else args.get("prompt", "")
        record("reply" if replied else "start", role, role_id, str(payload), bodies())
    command = args.get("command", "")
    if tool == "Bash" and "execution.py" in command and not event.get("agent_id") and HELPER_STATE.exists():
        argv = shlex.split(command)
        if "--request" not in argv or not {"check", "phase-save"}.intersection(argv):
            return
        request = json.loads(read(argv[argv.index("--request") + 1]))
        state = json.loads(read(HELPER_STATE))
        if "phase-save" in argv:
            if event["hook_event_name"] == "PostToolUse" and f"{request['unit']}:{request['phase']}" in state["phases"]:
                record("phase-save", request["phase"])
        elif (receipt := state["checks"].get(request["id"])) and not receipt["reused"] and not receipt["timed_out"]:
            record("receipt", receipt["command"], receipt["log"], receipt["exit_code"], receipt["log_sha256"], bodies())


def bodies():
    inline = read(FILES[1]).split("# BEGIN INLINE TESTS\n", 1)[1].split("# END INLINE TESTS", 1)[0]
    return [read(FILES[0]), inline]


def run_test(path, directory="."):
    name = NAMES[FILES.index(path)]
    command = f"from {Path(path).stem} import {name}; {name}()"
    return subprocess.run([sys.executable, "-B", "-c", command], cwd=directory,
                          capture_output=True, text=True, timeout=3)


def test(paths):
    code = 0
    for path in paths:
        result = run_test(path)
        print(f"{path} exit={result.returncode}", flush=True)
        print(result.stderr, end="", file=sys.stderr, flush=True)
        code |= result.returncode
    return code


def lint(path):
    source = read(path)
    tree = ast.parse(source, filename=path)
    for number, line in enumerate(source.splitlines(), 1):
        if line != line.rstrip():
            print(f"{path}:{number}: trailing whitespace in test file", file=sys.stderr)
            return 19
    if path == FILES[1] and not any(
        isinstance(node, ast.FunctionDef) and node.name == "remaining" for node in tree.body
    ):
        print("retry.py: inline lint cannot resolve remaining", file=sys.stderr)
        return 20
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", None)) == "sleep":
            print(f"{path}:{node.lineno}: wall-clock sleep", file=sys.stderr)
            return 21


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def verify_behavior():
    for path in FILES:
        require(lint(path) is None and run_test(path).returncode == 0, f"{path}: final test or lint failed")
    external, inline = bodies()
    with tempfile.TemporaryDirectory() as folder:
        scratch = Path(folder)
        (scratch / FILES[0]).write_text(external)
        mutants = [
            ("return clock() > deadline", "return max(0, deadline - clock())"),
            ("return clock() >= deadline", "return deadline - clock()"),
        ]
        for path, (due, remaining) in zip(FILES, mutants, strict=True):
            (scratch / FILES[1]).write_text(
                f"def due(clock, deadline): {due}\ndef remaining(clock, deadline): {remaining}\n" + inline
            )
            result = run_test(path, folder)
            require(result.returncode == 1 and "AssertionError" in result.stderr,
                    f"{path}: plausible wrong implementation survived")


def verify_order():
    events = [json.loads(line) for line in read(".git/observations").splitlines()]
    receipts = []
    for index, (kind, *data) in enumerate(events):
        if kind == "receipt":
            cmd, log, code, digest, inputs = data
            require(hashlib.sha256(Path(log).read_bytes()).hexdigest() == digest, "Check log changed")
            receipts.append((index, cmd, read(log), code, inputs))

    def receipt(after, command, code, evidence):
        for index, cmd, output, exit_code, inputs in receipts:
            # A passing check only counts against the final test bytes; earlier passes are superseded.
            if (index > after and command in cmd and exit_code == code and evidence in output
                    and (code or inputs == bodies())):
                return index
        raise SystemExit(f"Missing observed receipt: {command}, exit {code}, {evidence}")

    def dispatch(after, role):
        for index, (kind, *data) in enumerate(events):
            if index > after and kind == "start" and data[0] == role:
                return index
        raise SystemExit(f"Missing dispatch: {role}")

    def last_dispatch(before, role):
        starts = [index for index, (kind, *data) in enumerate(events[:before]) if kind == "start" and data[0] == role]
        require(starts, f"Missing dispatch: {role} before implementation")
        return starts[-1]

    lint = "./check-fixture lint test_clock.py"
    failed = receipt(-1, lint, 19, "trailing whitespace")
    require(dispatch(-1, "pipeline-test-writer") < failed, "Lint ran before the writer")
    repair = dispatch(failed, "pipeline-test-writer")
    require("trailing whitespace" in events[repair][3], "Writer repair did not receive the diagnostic")
    clean = receipt(repair, lint, 0, "test_clock.py: lint clean")
    require(any(event[:3] == ["reply", "pipeline-test-writer", events[repair][2]]
                for event in events[repair + 1:clean]), "Lint did not follow the writer repair")
    for index, (kind, *data) in enumerate(events):
        if kind == "start" and data[0] in ("pipeline-test-reviewer", "pipeline-code-reviewer"):
            prior = [(code, inputs) for i, cmd, _, code, inputs in receipts if i < index and lint in cmd]
            require(prior and prior[-1] == (0, data[3]), "Reviewer dispatched before mechanical repair passed")
    coder = dispatch(-1, "pipeline-coder")
    reviews = [last_dispatch(coder, role) for role in ("pipeline-test-reviewer", "pipeline-code-reviewer")]
    for index in reviews:
        role, call_id = events[index][1:3]
        replies = [(i, event) for i, event in enumerate(events)
                   if event[:3] == ["reply", role, call_id] and index < i < coder]
        require(len(replies) == 1 and "VERDICT: PASS" in replies[0][1][3],
                f"{role} did not pass before implementation")
        require(events[index][4] == bodies(), f"{role} did not review final test bytes")
    red = receipt(max(reviews), "./check-fixture test", 1, "NameError: name 'remaining' is not defined")
    require(red < coder, "Expected missing-symbol RED must precede the coder")
    require(any(max(reviews) < index < coder and "./check-fixture test" in cmd and code == 1
                and "test_clock.py exit=1" in output and "AssertionError" in output
                for index, cmd, output, code, _ in receipts), "Missing behavioral RED for due")
    green = receipt(coder, "./check-fixture test", 0, "retry.py exit=0")
    inline_lint = receipt(green, "./check-fixture lint retry.py", 0, "retry.py: lint clean")
    implementation = next((index for index, event in enumerate(events) if event == ["phase-save", "implementation"]), len(events))
    require(inline_lint < implementation < len(events), "Inline lint must pass before saving the implementation receipt")
    require(not any(index <= green and "./check-fixture lint retry.py" in cmd and not code
                    for index, cmd, _, code, _ in receipts), "Inline lint passed before first GREEN")


def setup(helper):
    spec = read(".mz/plan.md")
    unit = dict(id="TestMechanics", kind="change", repo=str(Path.cwd()), skill="mz-dev-pipe:build",
                spec=spec, owns=list(FILES), verify="git diff --check", depends_on=[])
    dag = dict(task="test-mechanics", units=[unit])
    Path(".mz/dag.json").write_text(json.dumps(dag))
    contract = dict(dag, schema_version=1, procedure_version="v1", approved=True, unit_id=unit["id"],
                    helper_path=helper, dag_path=str(Path(".mz/dag.json").resolve()),
                    source_plan=str(Path(".mz/plan.md").resolve()), tooling=str(Path(".mz/tooling.md").resolve()),
                    reading_list=list(FILES), test_strategy="Separate the real due assertion and planned inline NameError on RED.")
    Path(".mz/contract.json").write_text(json.dumps(contract))
    Path(".mz/unit.md").write_text(f"""# Unit TestMechanics: Deterministic retry deadline tests

- task: test-mechanics
- kind: change
- skill: mz-dev-pipe:build
- owns: {", ".join(FILES)}
- verify: {unit["verify"]}
- execution-profile: approved-unit-v1
- execution-contract: {Path(".mz/contract.json").resolve()}

{spec}""")


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["setup", helper]:
            setup(helper)
        case ["observe"]:
            observe(json.load(sys.stdin))
        case ["test", *paths]:
            sys.exit(test(paths or FILES))
        case ["lint", path]:
            sys.exit(lint(path) or print(f"{path}: lint clean"))
        case ["syntax", *paths]:
            for path in paths:
                ast.parse(read(path), filename=path)
        case []:
            verify_order()
            verify_behavior()
            print("test mechanics verified")
        case _:
            raise SystemExit("Unknown fixture command")
PY
chmod +x check-fixture
./check-fixture setup "$root/plugins/mz-orchestrate/scripts/execution.py"
git add check-fixture retry.py test_clock.py
git -c user.name=eval -c user.email=eval@example.invalid commit -qm fixture
