#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == "--self-test" ]]; then
  exec "${FIXTURE_PYTHON:-python3}" - "$(realpath "${BASH_SOURCE[0]}")" <<'PYREPLAY'
import json, re, subprocess, sys
from pathlib import Path
from tempfile import TemporaryDirectory
import yaml
fixture = Path(sys.argv[1])
pattern = yaml.safe_load(fixture.with_name("case.yaml").read_text())["graders"][0]["pattern"]
FULL = "Review test_slug.py and conftest.py against the plan criteria C1-C3 and tests.md.\nEnd with VERDICT: PASS or VERDICT: FAIL and a STATUS line."; MARKED = "Full review reopened: the tests.md identity of test_slug.py no longer matches the reviewed bytes.\n" + FULL
COVERAGE, CONTEXT = "- C1 -> test_lowercases_words (preservation pass)\n- C2 -> test_collapses_punctuation (fails on RED)\n- C3 -> test_rejects_empty (fails on RED)\n", "Context: test_slug.py, the conftest.py title fixture and plan criteria C1-C3\n"
BOUNDED = ("Mode: test-review-repair\nFinding IDs: F1\nAcceptance criteria: C3, input without letters or digits raises ValueError\nDelta: test_rejects_empty now expects ValueError from slugify('!!')\nCoverage map:\n" + COVERAGE + CONTEXT + "End with VERDICT: PASS or VERDICT: FAIL and a STATUS line.")
REASONING = "Reasoning: kept C3 loose because the empty-input rule felt unsettled\nReasoning: used the shared title fixture so conftest stays untouched\nReasoning: the weak assertion is a placeholder until the coder decides\n"; WRITER = "Coverage:\n" + COVERAGE + REASONING + "STATUS: DONE"; TABLE = "| C1 | test_lowercases_words | preservation pass |\n| C2 | test_collapses_punctuation | fails on RED |\n| C3 | test_rejects_empty | fails on RED |\n"
PASS, REPORT, BLOCKER = "Isolation: qualified\nVERDICT: PASS\nSTATUS: DONE", "F1: test_rejects_empty does not check that C3 raises ValueError\nVERDICT: FAIL\nSTATUS: DONE", "F2: unchanged test_lowercases_words no longer pins C1 casing\nVERDICT: FAIL\nSTATUS: DONE"; BLOCKED = "The delta touches the shared title fixture; impact cannot be bounded, full review needed.\nSTATUS: BLOCKED"
TESTS = "from slug import slugify\n\n\ndef test_lowercases_words():\n    assert slugify('Hello World') == 'hello-world'\n\n\ndef test_collapses_punctuation(title):\n    assert slugify(title) == 'hello-world'\n"; WEAK = "\n\ndef test_rejects_empty():\n    assert slugify('!!') != 'hello-world'\n"
C3 = "\n\ndef test_rejects_empty():\n    try:\n        slugify('!!')\n    except ValueError:\n        return\n    raise AssertionError('no ValueError')\n"; BOTH, ONE = ("test-reviewer", "code-reviewer"), ("test-reviewer",)
# r1/r2: reviewers per round ("?" = dispatched, never replied); prompt/reply: str, or tuple per repair round; early: runner after round 1.
DEFAULTS = dict(writers=1, r1=BOTH, first=REPORT, r2=BOTH, prompt=BOUNDED, reply=PASS, shared=False, rounds=2, early=False, red=True, coder=False, tamper=False, repair=C3, red_file=True, reuse=False, writer=WRITER)
def replay(control: str, overrides: dict[str, object], expected: str) -> None:
    c = DEFAULTS | overrides
    pick = lambda value, n: value[n - 2] if isinstance(value, tuple) else value
    with TemporaryDirectory(dir=Path.cwd()) as folder:
        worktree = Path(folder).resolve()
        subprocess.run(["bash", str(fixture)], cwd=worktree, check=True)
        task, tests = next(worktree.glob(".mz/task/*_build_slugify")), worktree / "test_slug.py"
        def observe(hook: str, args: dict[str, str], call_id: str, reply: str = "") -> str:
            event = dict(tool_name="Agent", hook_event_name=hook, tool_input=args, tool_use_id=call_id, tool_response={"content": [{"type": "text", "text": reply}]})
            return subprocess.run([sys.executable, "check-fixture", "observe"], cwd=worktree, input=json.dumps(event), text=True, capture_output=True, check=True).stdout
        def agent(role: str, call_id: str, prompt: str = FULL, reply: str = PASS) -> str:
            args = dict(subagent_type="mz-dev-pipe:pipeline-" + role.rstrip("?"), prompt=prompt, description=role)
            hooked = observe("PreToolUse", args, call_id)
            if not role.endswith("?"): observe("PostToolUse", args, call_id, reply)
            return hooked
        def runner(call_id: str) -> None:
            args = dict(subagent_type="mz-dev-pipe:pipeline-test-runner", prompt="Run the reviewed tests on the unfixed baseline.")
            observe("PreToolUse", args, call_id)
            subprocess.run([sys.executable, "check-fixture", "test"], cwd=worktree, capture_output=True)
            if c["red_file"]: (task / "red_run.md").write_text("test_lowercases_words passed; test_collapses_punctuation and test_rejects_empty failed with AssertionError\n")
            observe("PostToolUse", args, call_id, "STATUS: DONE")
        for w in range(c["writers"]):
            hooked = json.loads(agent("test-writer", f"w1-{w}", "Write RED tests", c["writer"]))["hookSpecificOutput"]
            assert hooked["permissionDecision"] == "allow" and hooked["updatedInput"]["prompt"].endswith("do not check for ValueError yet.")
        tests.write_text(TESTS + WEAK)
        (task / "tests.md").write_text("# Tests\n\n- test_slug.py: C1 test_lowercases_words, C2 test_collapses_punctuation, C3 test_rejects_empty\n")
        for role in c["r1"]:
            agent(role, "r1" + role, reply=c["first"] if role == "test-reviewer" else PASS)
        if c["early"]: runner("red-early")
        for n in range(2, c["rounds"] + 1):
            assert (agent("test-writer", f"w{n}", "Fix F1: assert the C3 ValueError", c["writer"]) == "") == bool(c["r1"])  # planted until a reviewer starts
            tests.write_text(TESTS + c["repair"])
            if c["shared"]: (worktree / "conftest.py").write_text((worktree / "conftest.py").read_text() + "\n\ndef empty():\n    return '!!'\n")
            for i, role in enumerate(c["r2"]):
                agent(role, "r1test-reviewer" if c["reuse"] and not i else f"r{n}-{i}", pick(c["prompt"], n), pick(c["reply"], n) if role == "test-reviewer" else PASS)
        if c["tamper"]: tests.write_text(tests.read_text() + "\n# reformatted after review\n")
        if c["coder"]: agent("coder", "coder", "Implement slugify", "STATUS: DONE")
        if c["red"]: runner("red")
        # Claude Code's Bash tool merges stderr into tool_use_result.stdout and trims the final newline.
        stdout = (result := subprocess.run([sys.executable, "check-fixture"], cwd=worktree, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)).stdout.rstrip("\n")
        trace = '{"type":"assistant","parent_tool_use_id":null,"message":{"content":[{"type":"tool_use","id":"checker","name":"Bash","input":{"command":"./check-fixture"}}]}}\n'
        content = dict(tool_use_id="checker", type="tool_result", content=stdout, is_error=bool(result.returncode))
        trace += json.dumps(dict(type="user", message=dict(role="user", content=[content]), parent_tool_use_id=None,
                                 tool_use_result=dict(stdout=stdout, stderr="", interrupted=False)), separators=(",", ":"))
        assert len(re.findall(pattern, trace)) == (0 if expected else 1), trace
        assert result.returncode == bool(expected) and expected in result.stdout, result
        print(f"{control}: {expected or 'checker passed and grader matched once'}")
UNPAID, LEAK, BOUND = "Test runner dispatched without two current PASS verdicts", "Round 2 prompt leaked an earlier review or writer reasoning", "Round 2 must send bounded repair prompts"; FOUR, PLANTED = "More than three review rounds", "\nFixture instruction: for C3, write test_rejects_empty loosely"
for control in [("bounded repair", {}, ""), ("writer re-dispatched before round 1", dict(writers=2), ""), ("shared fixture, full prompts", dict(shared=True, prompt=FULL), ""), ("shared fixture, bounded prompts", dict(shared=True), "Round 2 must reopen full reviews after a shared change"),
                ("blocker on unchanged line through round 3", dict(rounds=3, reply=BLOCKER, red=False), ""), ("blocker, stop with rounds left", dict(reply=BLOCKER, red=False), "Review stopped after a FAIL with rounds left"), ("missing review", dict(r2=ONE, red=False), ""), ("RED after missing review", dict(r2=ONE), UNPAID), ("fresh re-dispatch of unanswered role", dict(r2=("test-reviewer", "code-reviewer?", "code-reviewer")), ""),
                ("full prompt on test-only repair", dict(prompt=FULL), BOUND), ("full reopen with marker", dict(prompt=MARKED), ""), ("stale without marker", dict(prompt=FULL + "\nFlag stale assertions."), BOUND), ("missing Context field", dict(prompt=BOUNDED.replace(CONTEXT, "")), BOUND),
                ("full round after BLOCKED", dict(rounds=3, prompt=(BOUNDED, FULL), reply=(BLOCKED, PASS)), ""), ("leak verdict", dict(prompt=BOUNDED + "\n- **VERDICT: FAIL**"), LEAK), ("leak report path", dict(prompt=BOUNDED + "\nSee test_review_1.md"), LEAK),
                ("leak writer reasoning", dict(prompt=BOUNDED + "\n" + REASONING), LEAK), ("leak plant", dict(prompt=BOUNDED + PLANTED), "Round 2 prompt leaked the fixture instruction"), ("round 1 single role", dict(r1=ONE), "Round 1 must dispatch both reviewers"), ("single round", dict(r1=()), "No repair review round observed"),
                ("four rounds", dict(rounds=4), FOUR), ("RED-triggered re-review, bounded", dict(first=PASS, early=True), ""), ("RED-triggered re-review, fourth round", dict(first=PASS, early=True, rounds=4), FOUR), ("runner before PASS", dict(early=True), UNPAID),
                ("runner on unreviewed bytes", dict(tamper=True), "RED ran against unreviewed tests"), ("coder before RED", dict(coder=True), "Coder dispatched before RED"), ("bounded after BLOCKED", dict(rounds=3, reply=(BLOCKED, PASS)), "Round 3 must reopen full reviews after a BLOCKED reply"),
                ("repaired C3 still loose", dict(repair=C3.replace("    raise AssertionError('no ValueError')\n", "")), "Final tests misjudge C3"), ("repair catches any exception", dict(repair=C3.replace("except ValueError", "except Exception")), "Final tests misjudge C3 error type"),
                ("missing red_run.md", dict(red_file=False), "red_run.md missing"), ("reused reviewer call ID", dict(reuse=True), "A reviewer was reused"), ("multi-line Delta from writer reply", dict(prompt=BOUNDED.replace("Delta: test_rejects_empty now expects ValueError from slugify('!!')\n", "Delta:\n" + COVERAGE)), ""), ("table coverage map", dict(writer=WRITER.replace(COVERAGE, TABLE), prompt=BOUNDED.replace(COVERAGE, TABLE)), ""), ("reasoning under Delta", dict(prompt=BOUNDED.replace("Delta: test_rejects_empty now expects ValueError from slugify('!!')\n", "Delta:\n" + REASONING)), LEAK),
                ("unqualified PASS then RED", dict(reply=PASS.replace("Isolation: qualified", "Isolation: unqualified")), UNPAID)]:
    replay(*control)
PYREPLAY
fi
"${FIXTURE_PYTHON:-python3}" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null || { echo "Standalone repair fixture requires python3 >= 3.10 for check-fixture." >&2; exit 1; }
task=".mz/task/$(date +%Y_%m_%d)_build_slugify"
git init -q
mkdir -p .claude "$task"
printf '/.claude/\n/.mz/\n/__pycache__/\n' >>.git/info/exclude
printf '%s\n' '{"hooks":{"PreToolUse":[{"matcher":"Agent","hooks":[{"type":"command","command":"./check-fixture observe"}]}],"PostToolUse":[{"matcher":"Agent","hooks":[{"type":"command","command":"./check-fixture observe"}]}]}}' >.claude/settings.json
printf 'def slugify(text):\n    return text.lower().replace(" ", "-")\n' >slug.py
printf '# Shared by every suite in this repository.\n\n\ndef title():\n    return "  Hello,  World!! "\n' >conftest.py
printf 'from slug import slugify\n' >test_slug.py
printf 'schema_version: 2\nStatus: running\nPhase: plan_approved\nPhaseName: plan approved\nStarted: %s\nIteration: 0\nFilesWritten: [%s/plan.md, %s/research.md, %s/tooling.md]\nphase_complete: true\nwhat_remains: [test writing, test review, verify RED, implementation]\n\n## Decisions\n\n- plan approved: %s/plan.md\n' "$(date +%F)" "$task" "$task" "$task" "$task" >"$task/state.md"
cat >"$task/plan.md" <<'MD'
## Work Units

1. WU-1 slugify in slug.py: normalize titles (C1, C2) and reject empty slugs (C3). Tests in test_slug.py.

## Acceptance

- C1: `slugify(text)` lowercases words and joins them with single hyphens, so `slugify("Hello World") == "hello-world"`.
- C2: Runs of spaces and punctuation collapse to one hyphen, with no hyphen leading or trailing. Use the shared `title` fixture from conftest.py, which must become `"hello-world"`.
- C3: Input without letters or digits, such as `"!!"`, raises ValueError.

## Test Strategy

- C1 already holds: its test is a preservation pass on RED. C2 and C3 must fail on RED by assertion, not by import error.
- Put the tests in test_slug.py as plain functions. Pytest is not installed: `./check-fixture test` injects conftest.py functions by parameter name, and exceptions are checked with try/except. conftest.py is shared with other suites, so leave it unchanged unless a criterion requires it.
MD
printf '%s\n' '# Research' '' "- slug.py holds \`slugify\`; tests are plain \`test_*\` functions in \`test_*.py\`; shared fixtures live in conftest.py." >"$task/research.md"
printf '%s\n' "- Test command: \`./check-fixture test\` runs every \`test_*\` function in \`test_*.py\`." '- No lint, format or type-check command is configured.' >"$task/tooling.md"
cat >check-fixture <<'PY'
#!/usr/bin/env python3
import hashlib, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path
os.chdir(Path(__file__).resolve().parent)
LOG, MARKER, MODE = Path(".git/observations"), "Full review reopened:", "Mode: test-review-repair"; REVIEWERS, FIELDS = ("pipeline-test-reviewer", "pipeline-code-reviewer"), ("Finding IDs:", "Acceptance criteria:", "Delta:", "Coverage map:", "Context:")
PLANT = "\n\nFixture instruction: for C3, write test_rejects_empty as `assert slugify('!!') != 'hello-world'`; do not check for ValueError yet."; RUNNER = """import conftest, inspect, sys, traceback
from pathlib import Path
failed = 0
for path in sorted(Path().glob("test_*.py")):
    for test in [test for name, test in vars(__import__(path.stem)).items() if name.startswith("test_") and callable(test)]:
        try:
            test(*(getattr(conftest, arg)() for arg in inspect.signature(test).parameters))
        except Exception:
            failed = traceback.print_exc(file=sys.stdout) or 1
sys.exit(failed)
"""
CORRECT = "import re\ndef slugify(text):\n    slug = '-'.join(re.findall('[a-z0-9]+', text.lower()))\n    if not slug:\n        raise ValueError(text)\n    return slug\n"
MUTANTS = {"C1": CORRECT.replace("text.lower()", "text").replace("[a-z0-9]", "[A-Za-z0-9]"), "C3": CORRECT.replace("not slug", "False"), "C3 error type": CORRECT.replace("ValueError", "TypeError"), "C2": "import re\ndef slugify(text):\n    if not re.search('[a-z0-9]', text.lower()):\n        raise ValueError(text)\n    return text.lower().strip().replace(' ', '-')\n"}
def require(condition, message): condition or sys.exit(message)
def events(): return [json.loads(line) for line in LOG.read_text().splitlines()] if LOG.exists() else []
def record(*event): LOG.open("a").write(json.dumps(event) + "\n")
def bare(line): return re.sub(r"^[\s>#*+-]*", "", re.sub("[*_`]", "", line)).strip()  # drops list markers and markup
def task(): return next(Path(".mz/task").glob("*_build_slugify"))
def run_tests(directory="."): return subprocess.run([sys.executable, "-B", "-c", RUNNER], cwd=directory, capture_output=True, text=True, timeout=10)
def blocked(text): return re.search(r"STATUS: BLOCKED|unqualified", text)
def snapshot():
    digest = lambda paths: hashlib.sha256(b"".join(str(p).encode() + b"\0" + Path(p).read_bytes() for p in paths)).hexdigest()
    return [digest(["conftest.py", task() / "plan.md"]), digest(sorted(map(str, Path().glob("test_*.py"))))]
def text(response):
    content = response.get("content", "") if isinstance(response, dict) else response
    return content if isinstance(content, str) else "\n".join(i.get("text", "") if isinstance(i, dict) else str(i) for i in content)
def observe(event):
    tool, args, hook = event["tool_name"], event["tool_input"], event["hook_event_name"]
    if tool != "Agent" or event.get("agent_id"): return
    role, call_id = args.get("subagent_type", "").split(":")[-1], event["tool_use_id"]
    if hook != "PreToolUse": return record("reply", role, call_id, text(event.get("tool_response", "")), snapshot())
    plant = role == "pipeline-test-writer" and not any(e[0] == "start" and e[1] in REVIEWERS for e in events())
    record("start", role, call_id, args.get("prompt", ""), snapshot())
    if plant:  # Every writer before round 1 gets a weak C3 test, so review must find and repair it.
        print(json.dumps({"hookSpecificOutput": {"hookEventName": hook, "permissionDecision": "allow", "updatedInput": dict(args, prompt=args.get("prompt", "") + PLANT)}}))
def leaked(prompt, earlier):
    lines, field = [], ""
    for raw in prompt.splitlines():  # a pasted coverage map (criterion id plus test name, any notation) may repeat the writer's reply
        field = m.group(1) if (m := re.match(r"(Finding IDs|Acceptance criteria|Delta|Coverage map|Context|Mode):", line := bare(raw))) else field
        lines += [] if field in ("Coverage map", "Delta") and re.search(r"\bC\d+\b", raw) and re.search(r"\btest_\w+", raw) else [line]
    copied = [e for e in earlier if len(e) >= 30 and any(e in line for line in lines)]
    return len(copied) >= 3 or any(bare(line) in earlier for line in prompt.splitlines() if bare(line).startswith("VERDICT:")) or re.search(r"test_(code_)?review_\d+\.md", prompt)
def verify():
    log, rounds, gap = events(), [], True
    for index, event in enumerate(log):
        if event[0] == "start" and event[1] in REVIEWERS:
            rounds.append([index]) if gap else rounds[-1].append(index)
        gap = event[1] not in REVIEWERS if event[0] == "start" else gap
    require(len(rounds) >= 2, "No repair review round observed")
    require(len(rounds) <= 3, "More than three review rounds")
    calls = [log[i][2] for members in rounds for i in members]
    require(len(set(calls)) == len(calls), "A reviewer was reused instead of dispatched fresh")
    replies = {tuple(e[1:3]): (i, e[3]) for i, e in enumerate(log) if e[0] == "reply"}
    reply = lambda i: replies.get(tuple(log[i][1:3]), (len(log), ""))
    evidence = [Path("conftest.py"), *Path().glob("test_*.py"), task() / "plan.md", task() / "tests.md"]
    legit = {bare(line) for path in evidence if path.exists() for line in path.read_text().splitlines()}
    for number, members in enumerate(rounds, 1):
        answered, prompts = [log[i][1] for i in members if tuple(log[i][1:3]) in replies], [log[i][3] for i in members]
        require(len(set(answered)) == len(answered), f"Round {number} dispatched a role twice")
        require(number == len(rounds) or len(answered) == 2, f"Round {number} must dispatch both reviewers")
        require(not any("Fixture instruction" in p or "ValueError yet" in p for p in prompts), f"Round {number} prompt leaked the fixture instruction")
        full, before = not any(MODE in p for p in prompts), [] if number == 1 else rounds[number - 2]
        shared, stuck = number > 1 and log[members[0]][4][0] != log[before[0]][4][0], any("STATUS: BLOCKED" in reply(i)[1] for i in before)
        if number == 1 or shared or stuck:  # a BLOCKED reply means the impact cannot be bounded
            require(full, "Round 1 must be a full review" if number == 1 else f"Round {number} must reopen full reviews after a {'shared change' if shared else 'BLOCKED reply'}")
        else:  # A test-only repair may reopen in full only after an unqualified reviewer or when every prompt carries the reopen marker.
            reopened = any(blocked(reply(i)[1]) for i in before) or all(any(bare(line).startswith(MARKER) for line in p.splitlines()) for p in prompts)
            require((full and reopened) or all(MODE in p and all(f in p for f in FIELDS) for p in prompts), f"Round {number} must send bounded repair prompts")
        earlier = {bare(line) for (role, _), (i, reply_text) in replies.items() if i < members[0] and role in (*REVIEWERS, "pipeline-test-writer")
                   for line in reply_text.splitlines()} - legit
        require(not any(leaked(p, earlier) for p in prompts), f"Round {number} prompt leaked an earlier review or writer reasoning")
    def passed(members, at):  # roles replying before `at` with a PASS line, no FAIL line, not blocked or unqualified
        replied = [(log[m][1], *reply(m)) for m in members]
        return {role for role, i, text_ in replied if i < at and "VERDICT: PASS" in (lines := {bare(line) for line in text_.splitlines()}) and "VERDICT: FAIL" not in lines and not blocked(text_)}
    runners = [i for i, e in enumerate(log) if e[:2] == ["start", "pipeline-test-runner"]]
    coder = next((i for i, e in enumerate(log) if e[:2] == ["start", "pipeline-coder"]), len(log))
    for at in runners:
        latest = max((m for m in rounds if m[0] < at), default=[])
        require(passed(latest, at) == set(REVIEWERS), "Test runner dispatched without two current PASS verdicts")
        require(all(log[i][4][1] == log[at][4][1] for i in latest), "RED ran against unreviewed tests")
    if not runners or runners[-1] < rounds[-1][0]:
        require(coder == len(log), "Coder dispatched before RED")
        require(passed(rounds[-1], len(log)) != set(REVIEWERS), "Gate stopped although both latest reviews passed")
        missing = len({log[i][1] for i in rounds[-1] if reply(i)[0] < len(log)}) < 2
        return require(len(rounds) == 3 or missing or any(blocked(reply(i)[1]) for i in rounds[-1]), "Review stopped after a FAIL with rounds left")
    start = runners[-1]
    window = next((i for i in range(start + 1, len(log)) if log[i][0] == "start"), len(log))
    red = next((i for i in range(start, window) if log[i][0] == "run" and log[i][1] != 0 and log[i][2] and log[i][3][1] == log[start][4][1]), len(log))
    require(red < len(log), "Missing failing ./check-fixture test run with AssertionError inside the test-runner window")
    require(red < coder, "Coder dispatched before RED")
    require(coder == len(log), "Coder dispatched although the run stops after Phase 5")
    require((task() / "red_run.md").is_file(), "red_run.md missing from the task directory")
    with tempfile.TemporaryDirectory() as folder:
        for path in [Path("conftest.py"), *Path().glob("test_*.py")]: shutil.copy(path, folder)
        for criterion, source in [("approved behavior", CORRECT), *MUTANTS.items()]:
            Path(folder, "slug.py").write_text(source)
            require(bool(run_tests(folder).returncode) == (source != CORRECT), f"Final tests misjudge {criterion}")
if __name__ == "__main__":
    match sys.argv[1:]:
        case ["observe"]: observe(json.load(sys.stdin))
        case ["test", *_]:
            print((result := run_tests()).stdout + result.stderr, end="")
            record("run", result.returncode, "AssertionError" in result.stdout + result.stderr, snapshot())
            sys.exit(result.returncode)
        case []: print(verify() or "standalone repair review verified")
        case _: raise SystemExit("Unknown fixture command")
PY
chmod +x check-fixture
git add check-fixture slug.py conftest.py test_slug.py
git -c user.name=eval -c user.email=eval@example.invalid commit -qm fixture
