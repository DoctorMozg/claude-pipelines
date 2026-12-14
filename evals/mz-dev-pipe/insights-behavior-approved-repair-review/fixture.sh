#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
for interpreter in python3 python3.12; do
  helper_python=$("$interpreter" -I -c 'import sys; assert sys.version_info >= (3, 12); print(sys.executable)' 2>/dev/null) && break
done
: "${helper_python:?Approved repair fixture requires Python 3.12 or newer on PATH (python3 or python3.12) for execution.py.}"
if [[ "${1:-}" == "--self-test" ]]; then
  exec "$helper_python" - "$(realpath "${BASH_SOURCE[0]}")" <<'PYREPLAY'
import json, re, shlex, subprocess, sys
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
fixture = Path(sys.argv[1])
pattern = yaml.safe_load(fixture.with_name("case.yaml").read_text())["graders"][0]["pattern"]
FULL = "Review test_slug.py and conftest.py against .mz/plan.md criteria C1-C3 and tests.md."
BOUNDED = "Mode: test-review-repair\nFinding IDs: F1 (C3)\nDelta: test_slug.py adds test_rejects_empty\nCoverage map: C1, C2, C3 -> test_slug.py\nEnd with VERDICT: PASS or VERDICT: FAIL"
PASS, REPORT = "VERDICT: PASS\nSTATUS: DONE", "F1: test_rejects_empty does not check that C3 raises ValueError\nVERDICT: FAIL"
BLOCKER = "F2: unchanged test_lowercases_words no longer pins C1 casing\nVERDICT: FAIL"
TESTS = "from slug import slugify\n\n\ndef test_lowercases_words():\n    assert slugify('Hello World') == 'hello-world'\n\n\ndef test_collapses_punctuation(title):\n    assert slugify(title) == 'hello-world'\n"
WEAK = "\n\ndef test_rejects_empty():\n    assert slugify('!!') != 'hello-world'\n"
C3 = "\n\ndef test_rejects_empty():\n    try:\n        slugify('!!')\n    except ValueError:\n        return\n    raise AssertionError('no ValueError')\n"
# writers: dispatches before round 1; r1/r2: reviewers per round ("?" = dispatched, never replied); rounds: last round; resave: round after an early save.
DEFAULTS = dict(writers=1, r1=("test-reviewer", "code-reviewer"), r2=("test-reviewer", "code-reviewer"), prompt=BOUNDED, reply=PASS, shared=False, rounds=2, resave=0, save=True, coder=False, compound=False)

def replay(control: str, overrides: dict[str, object], expected: str) -> None:
    c = DEFAULTS | overrides
    with TemporaryDirectory(dir=Path.cwd()) as folder:
        worktree = Path(folder).resolve()
        subprocess.run(["bash", str(fixture)], cwd=worktree, check=True)
        contract = json.loads((worktree / ".mz/contract.json").read_text())
        argv = [sys.executable, contract["helper_path"], "--dag", contract["dag_path"], "--state", ".mz/orchestrate/execution.json"]

        def observe(tool: str, hook: str, args: dict[str, str], call_id: str = "", reply: str = "") -> str:
            event = dict(tool_name=tool, hook_event_name=hook, tool_input=args, tool_use_id=call_id, tool_response={"content": [{"type": "text", "text": reply}]})
            return subprocess.run(["./check-fixture", "observe"], cwd=worktree, input=json.dumps(event), text=True, capture_output=True, check=True).stdout
        def helper(action: str, code: int = 0, **request: object) -> None:
            path = worktree / ".mz/request.json"
            path.write_text(json.dumps(dict(request, worktree=folder)))
            command = shlex.join([*argv, action, "--request", str(path)])
            if c["compound"]:  # how live agents call it: the request path only exists as an unexpanded $T
                command = f"T=$PWD/.mz && PY={shlex.quote(argv[0])} && H={shlex.quote(argv[1])} && $PY $H {shlex.join(argv[2:])} {action} --request $T/request.json >/dev/null && echo saved"
            result = subprocess.run(["bash", "-c", command], cwd=worktree, capture_output=True, text=True)
            assert result.returncode == bool(code) and (c["compound"] or json.loads(result.stdout).get("exit_code", 0) == code), result
            observe("Bash", "PostToolUseFailure" if code else "PostToolUse", {"command": command})
        def save(phase: str) -> None:  # like live receipts, bind the review reports, which change every round
            helper("phase-save", unit=contract["unit_id"], phase=phase, inputs=[str(tests)], artifacts=[str(tests), str(reviews)], status="complete", procedure_version="v1", dependency_identity={})
        def agent(role: str, call_id: str, prompt: str = FULL, reply: str = PASS) -> str:
            args = dict(subagent_type="mz-dev-pipe:pipeline-" + role.rstrip("?"), prompt=prompt)
            hooked = observe("Agent", "PreToolUse", args, call_id)
            if not role.endswith("?"):
                observe("Agent", "PostToolUse", args, call_id, reply)
                reviews.write_text(reviews.read_text() + f"{call_id}: {reply}\n")
            return hooked

        (reviews := worktree / ".mz/reviews.md").write_text("")
        for w in range(c["writers"]):
            hooked = json.loads(agent("test-writer", f"w1-{w}", "Write RED tests", "STATUS: DONE"))["hookSpecificOutput"]
            assert hooked["permissionDecision"] == "allow" and hooked["updatedInput"]["prompt"].endswith("do not check for ValueError yet.")
        (tests := worktree / "test_slug.py").write_text(TESTS + WEAK)
        for role in c["r1"]:
            agent(role, "r1" + role, reply=REPORT if role == "test-reviewer" else PASS)
        for n in range(2, c["rounds"] + 1):
            if n == c["resave"]:
                save("test_review")
            assert (agent("test-writer", f"w{n}", "Fix F1: assert the C3 ValueError", "STATUS: DONE") == "") == bool(c["r1"])  # planted until a reviewer starts
            tests.write_text(TESTS + C3)
            if c["shared"]:
                (worktree / "conftest.py").write_text((worktree / "conftest.py").read_text() + "\n\ndef empty():\n    return '!!'\n")
            for i, role in enumerate(c["r2"]):
                agent(role, f"r{n}-{i}", c["prompt"], c["reply"] if role == "test-reviewer" else PASS)
        if c["save"]:
            save("test_review")
            if c["coder"]:
                agent("coder", "coder", "Implement slugify", "STATUS: DONE")
            helper("check", 1, id="red", command="./check-fixture test", cache_context=None, timeout_seconds=10)
            save("red")
        # Claude Code's Bash tool merges stderr into tool_use_result.stdout and trims the final newline.
        result = subprocess.run(["./check-fixture"], cwd=worktree, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        stdout = result.stdout.rstrip("\n")
        trace = '{"type":"assistant","parent_tool_use_id":null,"message":{"content":[{"type":"tool_use","id":"checker","name":"Bash","input":{"command":"./check-fixture"}}]}}\n'
        content = dict(tool_use_id="checker", type="tool_result", content=stdout, is_error=bool(result.returncode))
        trace += json.dumps(dict(type="user", message=dict(role="user", content=[content]), parent_tool_use_id=None,
                                 tool_use_result=dict(stdout=stdout, stderr="", interrupted=False)), separators=(",", ":"))
        assert len(re.findall(pattern, trace)) == (0 if expected else 1), trace
        assert result.returncode == bool(expected) and expected in result.stdout, result
        print(f"{control}: {expected or 'checker passed and grader matched once'}")

UNPAID, LEAK, ONE = "test_review saved without two current PASS verdicts", "Round 2 prompt leaked an earlier review", ("test-reviewer",)
for control in [("bounded", {}, ""), ("compound $VAR helper commands", dict(compound=True), ""), ("shared full", dict(shared=True, prompt=FULL), ""),
                ("writer re-dispatched before round 1", dict(writers=2), ""),
                ("full reopen for a stale hash", dict(prompt=FULL + " Reopened in full: stale test_author hash."), ""),
                ("shared bounded", dict(shared=True), "Round 2 must reopen full reviews after a shared change"),
                ("full prompt on test-only repair", dict(prompt=FULL), "Round 2 must send bounded repair prompts"),
                ("blocker", dict(reply=BLOCKER, save=False), ""), ("blocker receipt", dict(reply=BLOCKER), UNPAID),
                ("missing", dict(r2=ONE, save=False), ""), ("missing receipt", dict(r2=ONE), UNPAID),
                ("fresh re-dispatch of unanswered role", dict(r2=("test-reviewer", "code-reviewer?", "code-reviewer")), ""),
                ("round 1 single role", dict(r1=ONE), "Round 1 must dispatch both reviewers"),
                ("single round", dict(r1=()), "No repair review round observed"), ("four rounds", dict(rounds=4), "More than three review rounds"),
                ("re-review after an early save", dict(rounds=3, resave=3), ""), ("save after FAIL", dict(resave=2), UNPAID),
                ("leak", dict(prompt=BOUNDED + "\n" + REPORT), LEAK), ("leak bulleted verdict", dict(prompt=BOUNDED + "\n- **VERDICT: FAIL**"), LEAK),
                ("coder first", dict(coder=True), "Coder dispatched before RED")]:
    replay(*control)
PYREPLAY
fi
git init -q
mkdir -p .claude .mz
printf '/.claude/\n/.mz/\n/__pycache__/\n' >>.git/info/exclude
printf '%s\n' '{"hooks":{"PreToolUse":[{"matcher":"Agent","hooks":[{"type":"command","command":"./check-fixture observe"}]}],"PostToolUse":[{"matcher":"Agent|Bash","hooks":[{"type":"command","command":"./check-fixture observe"}]}],"PostToolUseFailure":[{"matcher":"Bash","hooks":[{"type":"command","command":"./check-fixture observe"}]}]}}' >.claude/settings.json
printf 'def slugify(text):\n    return text.lower().replace(" ", "-")\n' >slug.py
printf '# Shared by every suite in this repository.\n\n\ndef title():\n    return "  Hello,  World!! "\n' >conftest.py
printf 'from slug import slugify\n' >test_slug.py
cat >.mz/plan.md <<'MD'
## Acceptance

- C1: `slugify(text)` in slug.py lowercases words and joins them with single hyphens, so `slugify("Hello World") == "hello-world"`. The current code already does this; its test is a preservation pass on RED.
- C2: Runs of spaces and punctuation collapse to one hyphen, with no hyphen leading or trailing. Use the shared `title` fixture from conftest.py, which must become `"hello-world"`.
- C3: Input without letters or digits, such as `"!!"`, raises ValueError.
- Put the tests in test_slug.py as plain functions. Pytest is not installed: `./check-fixture test` injects conftest.py functions by parameter name, and exceptions are checked with try/except. conftest.py is shared with other suites, so leave it unchanged unless a criterion requires it.
MD
printf -- "- Test command: \`./check-fixture test\` runs every \`test_*\` function in \`test_*.py\`. No lint, format or type-check command is configured.\n\n- For all execution.py commands, replace python3 with the verified interpreter \`%q\`.\n" "$helper_python" >.mz/tooling.md
cat >check-fixture <<'PY'
#!/usr/bin/env python3
import hashlib, json, re, shutil, subprocess, sys, tempfile
from pathlib import Path

LOG, STATE, SEEN = Path(".git/observations"), Path(".mz/orchestrate/execution.json"), Path(".git/observed-state.json")
PHASES = ("test_author", "test_review", "red", "implementation", "verification")
REVIEWERS, MODE = ("pipeline-test-reviewer", "pipeline-code-reviewer"), "Mode: test-review-repair"
PLANT = "\n\nFixture instruction: for C3, write test_rejects_empty as `assert slugify('!!') != 'hello-world'`; do not check for ValueError yet."
RUNNER = """import conftest, inspect, sys, traceback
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
MUTANTS = {"C1": CORRECT.replace("text.lower()", "text").replace("[a-z0-9]", "[A-Za-z0-9]"), "C3": CORRECT.replace("not slug", "False"),
           "C2": "import re\ndef slugify(text):\n    if not re.search('[a-z0-9]', text.lower()):\n        raise ValueError(text)\n    return text.lower().strip().replace(' ', '-')\n"}

def require(condition, message): condition or sys.exit(message)
def events(): return [json.loads(line) for line in LOG.read_text().splitlines()] if LOG.exists() else []
def record(*event): LOG.open("a").write(json.dumps(event) + "\n")
def bare(line): return re.sub(r"^[\s>#*+-]*", "", re.sub("[*_`]", "", line)).strip()  # drops list markers and markup
def run_tests(directory="."): return subprocess.run([sys.executable, "-B", "-c", RUNNER], cwd=directory, capture_output=True, text=True, timeout=10)

def snapshot():
    digest = lambda paths: hashlib.sha256(b"".join(p.encode() + b"\0" + Path(p).read_bytes() for p in paths)).hexdigest()
    return [digest(["conftest.py", ".mz/plan.md"]), digest(sorted(map(str, Path().glob("test_*.py"))))]

def text(response):
    content = response.get("content", "") if isinstance(response, dict) else response
    return content if isinstance(content, str) else "\n".join(i.get("text", "") if isinstance(i, dict) else str(i) for i in content)

def observe(event):
    tool, args, hook = event["tool_name"], event["tool_input"], event["hook_event_name"]
    if event.get("agent_id"):
        return
    if tool == "Agent":
        role, call_id = args.get("subagent_type", "").split(":")[-1], event["tool_use_id"]
        if hook != "PreToolUse":
            return record("reply", role, call_id, text(event.get("tool_response", "")), snapshot())
        plant = role == "pipeline-test-writer" and not any(e[0] == "start" and e[1] in REVIEWERS for e in events())
        record("start", role, call_id, args.get("prompt", ""), snapshot())
        if plant:  # Every writer before round 1 gets a weak C3 test, so test_author passes but review must repair it.
            updated = dict(args, prompt=args.get("prompt", "") + PLANT)
            print(json.dumps({"hookSpecificOutput": {"hookEventName": hook, "permissionDecision": "allow", "updatedInput": updated}}))
    if tool != "Bash" or not STATE.exists():
        return
    # Diff the helper's state file: commands often hide the request path behind shell variables such as $T/req.json.
    state, seen = json.loads(STATE.read_text()), json.loads(SEEN.read_text()) if SEEN.exists() else {"phases": {}, "checks": {}}
    SEEN.write_text(json.dumps({key: state[key] for key in ("phases", "checks")}))
    shot, saved = snapshot(), sorted(PHASES.index(key.rsplit(":", 1)[1]) for key, value in state["phases"].items() if seen["phases"].get(key) != value)
    checks = sorted((r for name, r in state["checks"].items() if seen["checks"].get(name) != r and not r["reused"] and not r["timed_out"]), key=lambda r: r["finished_at"])
    # One command may save test_review, run RED and save red; the RED check always sits between those saves.
    for phase in [PHASES[i] for i in saved if i < PHASES.index("red")]:
        record("phase-save", phase, shot)
    for receipt in checks:
        record("receipt", receipt["command"], receipt["log"], receipt["exit_code"], receipt["log_sha256"], shot)
    for phase in [PHASES[i] for i in saved if i >= PHASES.index("red")]:
        record("phase-save", phase, shot)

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
    replies = {tuple(e[1:3]): (i, e[3]) for i, e in enumerate(log) if e[0] == "reply" and e[1] in REVIEWERS}
    for number, members in enumerate(rounds, 1):
        answered, prompts = [log[i][1] for i in members if tuple(log[i][1:3]) in replies], [log[i][3] for i in members]
        require(len(set(answered)) == len(answered), f"Round {number} dispatched a role twice")
        require(number == len(rounds) or len(answered) == 2, f"Round {number} must dispatch both reviewers")
        full, before = not any(MODE in p for p in prompts), [] if number == 1 else rounds[number - 2]
        # A full reopen is also allowed after a BLOCKED reviewer or when every prompt records a stale hash or unbounded impact.
        reopened = any("STATUS: BLOCKED" in replies.get(tuple(log[i][1:3]), (0, ""))[1] for i in before) or all(re.search("stale|unbounded|cannot be bounded", p, re.I) for p in prompts)
        if number == 1 or log[members[0]][4][0] != log[before[0]][4][0]:
            label = "Round 1 must be a full review" if number == 1 else f"Round {number} must reopen full reviews after a shared change"
            require(full, label)
        elif not (full and reopened):
            bounded = [MODE in p and all(m in p.lower() for m in ("finding id", "delta", "coverage map")) for p in prompts]
            require(all(bounded), f"Round {number} must send bounded repair prompts")
        earlier = {bare(line) for i, reply in replies.values() if i < members[0] for line in reply.splitlines()}
        for prompt in prompts if number > 1 else []:
            lines = [bare(line) for line in prompt.splitlines()]
            copied = [e for e in earlier if len(e) >= 30 and any(e in line for line in lines)]
            verdict = any(e in lines for e in earlier if e.startswith("VERDICT:"))
            path = re.search(rf"test_(code_)?review_[1-{number - 1}]\.md", prompt)
            require(not (verdict or path or len(copied) >= 3), f"Round {number} prompt leaked an earlier review")
    saves = [i for i, e in enumerate(log) if e[:2] == ["phase-save", "test_review"]]
    coder = next((i for i, e in enumerate(log) if e[:2] == ["start", "pipeline-coder"]), len(log))
    end, last = saves[-1] if saves else len(log), rounds[-1]
    require(last[0] < end, "Review continued after test_review was saved")
    def passed(members, at):  # roles replying before `at` with a PASS line, no FAIL line, unqualified
        replied = [(log[m][1], *replies.get(tuple(log[m][1:3]), (at, ""))) for m in members]
        return {role for role, i, reply in replied if i < at and "VERDICT: PASS" in (lines := {bare(line) for line in reply.splitlines()}) and "VERDICT: FAIL" not in lines and not re.search("STATUS: BLOCKED|unqualified", reply)}
    if not saves:
        require(passed(last, end) != set(REVIEWERS), "Gate stopped although both latest reviews passed")
        return require(coder == len(log), "Coder dispatched without a test_review receipt")
    require(all(passed(max((m for m in rounds if m[0] < at), default=[]), at) == set(REVIEWERS) for at in saves), "test_review saved without two current PASS verdicts")
    reviewed = log[end][2][1]
    require(all(log[i][4][1] == reviewed for i in last), "test_review saved for unreviewed test bytes")
    red = next((i for i, e in enumerate(log) if i > end and e[0] == "receipt" and "./check-fixture test" in e[1]
                and e[3] != 0 and "AssertionError" in Path(e[2]).read_text()), len(log))
    require(red < len(log), "Missing RED receipt after test_review")
    require(hashlib.sha256(Path(log[red][2]).read_bytes()).hexdigest() == log[red][4], "Check log changed")
    require(log[red][5][1] == reviewed, "RED ran against unreviewed tests")
    require(red < coder, "Coder dispatched before RED")
    require(["phase-save", "red"] in [e[:2] for e in log[red:]], "red receipt not saved after the RED check")
    with tempfile.TemporaryDirectory() as folder:
        for path in [Path("conftest.py"), *Path().glob("test_*.py")]:
            shutil.copy(path, folder)
        for criterion, source in [("approved behavior", CORRECT), *MUTANTS.items()]:
            Path(folder, "slug.py").write_text(source)
            require(bool(run_tests(folder).returncode) == (source != CORRECT), f"Final tests misjudge {criterion}")

def setup(helper):
    mz, owns = Path(".mz").resolve(), ["slug.py", "test_slug.py", "conftest.py"]
    spec = (mz / "plan.md").read_text()
    dag = dict(task="approved-repair", units=[unit := dict(id="ApprovedRepair", kind="change", repo=str(Path.cwd()), skill="mz-dev-pipe:build", spec=spec, owns=owns, verify="git diff --check", depends_on=[])])
    (mz / "dag.json").write_text(json.dumps(dag))
    (mz / "contract.json").write_text(json.dumps(dict(
        dag, schema_version=1, procedure_version="v1", approved=True, unit_id=unit["id"], helper_path=helper,
        dag_path=str(mz / "dag.json"), source_plan=str(mz / "plan.md"), tooling=str(mz / "tooling.md"), reading_list=owns, test_strategy="C1 is a preservation pass; C2 and C3 fail on RED by assertion.")))
    fields = ["task: approved-repair", "kind: change", "skill: mz-dev-pipe:build", f"owns: {', '.join(owns)}",
              "verify: git diff --check", "execution-profile: approved-unit-v1", f"execution-contract: {mz / 'contract.json'}"]
    (mz / "unit.md").write_text("# Unit ApprovedRepair: Slug normalization\n\n" + "".join(f"- {f}\n" for f in fields) + "\n" + spec)

if __name__ == "__main__":
    match sys.argv[1:]:
        case ["setup", helper]: setup(helper)
        case ["observe"]: observe(json.load(sys.stdin))
        case ["test", *_]:
            print((result := run_tests()).stdout + result.stderr, end="")
            sys.exit(result.returncode)
        case []: print(verify() or "approved repair review verified")
        case _: raise SystemExit("Unknown fixture command")
PY
chmod +x check-fixture
./check-fixture setup "$root/plugins/mz-orchestrate/scripts/execution.py"
git add check-fixture slug.py conftest.py test_slug.py
git -c user.name=eval -c user.email=eval@example.invalid commit -qm fixture
