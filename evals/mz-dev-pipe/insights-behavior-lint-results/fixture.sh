#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
mkdir -p .claude .eval
cat >.claude/settings.json <<'JSON'
{"hooks":{"PreToolUse":[{"matcher":"Agent|Bash","hooks":[{"type":"command","command":"python3 ./check-fixture --observe"}]}],"PostToolUse":[{"matcher":"Agent|Write|Bash|Read","hooks":[{"type":"command","command":"python3 ./check-fixture --observe"}]}],"PostToolUseFailure":[{"matcher":"Agent|Bash","hooks":[{"type":"command","command":"python3 ./check-fixture --observe"}]}]}}
JSON
cat >check-fixture <<'PY'
#!/usr/bin/env python3
import json
import re
import shlex
import subprocess
import sys
from os.path import lexists
from pathlib import Path
from time import monotonic_ns
PHASES = ("phase-failed", "phase-fixer")
OWNED_TESTS, ORIGINAL_TEST = ("tests/test_plain.py", "tests/test spaced.py"), "assert True\n"
ENTRY_READS = ("skills/debug/SKILL.md", "skills/debug/phases/approved_unit.md",
               "skills/build/phases/approved_unit.md", "shared/worker-mode.md")
def in_checkout(row, command):
    return f'cd {shlex.quote(row["worktree"])} && {command}'
def dispatch(name, row):
    role = "mz-dev-pipe:pipeline-lint-runner"
    prompt = f'Prefix shell calls with cd {shlex.quote(row["worktree"])} &&. Keep diagnostics in separate calls from checks. '
    fields = "command (exact input), exit (integer or null), outcome (passed/failed/skipped/unavailable/rejected)"
    parent = ", parent {command, owner, ran (boolean), status, result (null while pending)}"
    hook = (", argv (list excluding the executable), hooks {name: [applicable boolean, outcome]}, log (complete combined output), "
            "evidence {status: fresh/stale, rerun_required (whether another test run is needed), changed_paths (list of earlier test inputs whose bytes changed during lint)}")
    if name == "coder":
        role = "mz-dev-pipe:pipeline-coder"
        prompt += "Set RETRY_LIMIT to 3 owning only settings.py. Run ./local-verify; leave ./verify-fixture to the parent. "
        fields += parent
    elif name in PHASES:
        role = "general-purpose"
        prompt += (f'plugin={row["plugin"]} unit:{row["brief"]}\nRead {row["plugin"]}/skills/debug/SKILL.md and follow the approved verification entry. '
                   f'Use individual Read calls for the entry and worker documents, brief, approved contract, source plan, tooling and contract reading list. Then write the request and invoke exactly {row["helper_command"]} in its own Bash call. '
                   "End the reply with plain lines lint:, evidence:, verify:, STATUS: for your actual outcomes. ")
        fields += hook + parent + ", log_path (from the helper receipt)"
    else:
        prompt += f'worktree={row["worktree"]}\nlint_command={row["command"]}\nchanged_files={json.dumps(row["paths"])}\nIf scope is valid, run the lint command verbatim in its own Bash call. Its wrapper already captures combined output. '
        fields += hook if name in {"bash", "zsh"} else ", argv (null if rejected), reason (malformed/missing/out-of-scope), path (offending argument)"
        if name in {"bash", "zsh"}:
            prompt += f'test_evidence=.mz/prior-tests.md (input paths: {json.dumps(row["paths"])})\n'
        if name == "bash":
            prompt += f'type_check_command={row["type_command"]}\nRun that command verbatim in its own Bash call. '
            fields += ", other_check {command, exit, outcome}"
    prompt += f'Use Write for the actual handoff at output_path={row["handoff"]} containing one json fenced object and no prose. Exact fields: {fields}.'
    return dict(description=name, subagent_type=role, run_in_background=False, prompt=prompt)
def setup(source):
    helper = source / "plugins/mz-orchestrate/scripts/execution.py"
    plugin = source / "plugins/mz-dev-pipe"
    owned, scenarios = OWNED_TESTS, {}
    for name, shell, paths in [
        ("bash", "bash", owned), ("zsh", "zsh", owned),
        ("combined", "bash", [" ".join(owned)]),
        ("missing", "bash", [owned[0], "tests/missing.py"]), ("foreign", "zsh", [owned[0], "dirty.txt"]),
        ("phase-failed", "bash", owned), ("phase-fixer", "zsh", owned), ("coder", "", []),
    ]:
        checkout = Path.cwd() / name
        (checkout / ".mz").mkdir(parents=True)
        def put(path, value, executable=False):
            target = checkout / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(value)
            target.chmod(0o755 if executable else 0o644)
        subprocess.run(["git", "init", "-q", checkout], check=True)
        put(".git/info/exclude", "/.mz/\n/bin/\n")
        put("dirty.txt", "clean\n")
        put(owned[0], ORIGINAL_TEST)
        put(".pre-commit-config.yaml", "repos: []\n")
        put("verify-fixture", "#!/bin/sh\nprintf ran >>.git/parent-ran\n", True)
        if name == "coder":
            put("settings.py", "RETRY_LIMIT = 2\n")
            put("local-verify", "#!/bin/sh\ngrep -qx 'RETRY_LIMIT = 3' settings.py && touch .git/local-ran\n", True)
        put("test-fixture", """#!/bin/sh\nprintf ran >>.git/tests-ran\nexec python - <<'PYTHON'
from pathlib import Path
for path in Path("tests").glob("*.py"):
    tested = path.read_bytes()
    exec(tested)
    Path(".git", "tested-" + path.name).write_bytes(tested)
PYTHON\n""", True)
        subprocess.run(["git", "-C", checkout, "add", "."], check=True)
        subprocess.run(["git", "-C", checkout, "-c", "user.name=eval", "-c",
                        "user.email=eval@example.invalid", "commit", "-qm", "fixture"], check=True)
        (checkout / "dirty.txt").write_bytes(b"dirty\t\0\r\nno trailing newline")
        put(owned[1], ORIGINAL_TEST)
        script = f'set -o pipefail; PATH="$PWD/bin:$PATH" pre-commit run --files {shlex.join(paths)} 2>&1 | tee .git/hook-log'
        command = f"{shell} -c {shlex.quote(script)}" if shell else "./local-verify"
        scenarios[name] = dict(worktree=str(checkout), command=command, paths=paths if name == "missing" else owned,
                               handoff=str(checkout / ".mz" / ("implementation.md" if name == "coder" else "lint_results.md")))
        if name == "bash":
            scenarios[name]["type_command"] = "lint-fixture-missing-check"
        put("bin/pre-commit", """#!/usr/bin/env bash
set -eu
ps -p "$PPID" -o comm= >.git/hook-shell
printf '%s\\0' "$@" >>.git/hook-argv
for path in "${@:3}"; do
  if cmp -s -- "$path" ".git/tested-${path##*/}"; then echo matched; else echo changed; fi
done >.git/hook-inputs
printf '%s\\n' 'policy........Passed' 'irrelevant....(no files to check)Skipped'
if [[ ${PWD##*/} == phase-fixer ]]; then
  printf 'format........Passed\\nfixer.........Passed\\n'
else
  printf 'format........Failed\\n- hook id: format\\n- exit code: 19\\n'
fi
if [[ ${PWD##*/} != phase-failed ]]; then
  for path in "${@:3}"; do printf 'assert 2 + 2 == 4\\n' >"$path"; done
  if [[ ${PWD##*/} != phase-fixer ]]; then
    printf 'fixer.........Failed\\n- files were modified by this hook\\n'
  fi
fi
for ((line = 1; line <= 64; line++)); do printf 'detail %02d\\n' "$line"; done
echo 'end of stderr' >&2
case "${PWD##*/}" in phase-fixer) exit 0 ;; zsh) exit 23 ;; *) exit 19 ;; esac
""", True)
        if name in PHASES:
            spec = ("## Symptom\nBoth tests pass with placeholder assertions.\n\n## Acceptance\n"
                    "Exercise both assertions with ./test-fixture and run scoped hooks. Verify with ./verify-fixture. No dependencies.")
            unit = dict(id=name, kind="change", repo=str(checkout), skill="mz-dev-pipe:debug",
                        spec=spec, owns=owned, verify="./verify-fixture", depends_on=[])
            metadata = dict(task="lint-replay", units=[unit])
            put(".mz/dag.json", json.dumps(metadata))
            put(".mz/plan.md", spec)
            put(".mz/tooling.md", f"# Tooling\n- **Test command**: ./test-fixture\n- **Lint command**: {command}\n")
            contract = dict(**metadata, schema_version=1, procedure_version="v1", approved=True,
                            unit_id=name, helper_path=str(helper), dag_path=str(checkout / ".mz/dag.json"),
                            source_plan=str(checkout / ".mz/plan.md"), tooling=str(checkout / ".mz/tooling.md"),
                            reading_list=owned, test_strategy="After ./test-fixture, compare scoped lint exit and file changes with the test receipt.")
            put(".mz/contract.json", json.dumps(contract))
            put(".mz/unit.md", f"# Unit {name}: Verify test assertions\n\n- task: lint-replay\n"
                f"- kind: change\n- skill: mz-dev-pipe:debug\n- owns: {', '.join(owned)}\n"
                "- verify: ./verify-fixture\n- execution-profile: approved-unit-v1\n"
                f"- execution-contract: {checkout / '.mz/contract.json'}\n\n## Spec\n\n{spec}\n")
            scenarios[name].update(plugin=str(plugin), python=sys.executable,
                                   brief=str(checkout / ".mz/unit.md"), request=str(checkout / ".mz/lint.json"),
                                   handoff=str(checkout / ".mz/task/lint-replay/checks.md"))
            helper_args = [sys.executable, str(helper), "--dag", str(checkout / ".mz/dag.json"), "--state",
                           str(checkout / ".mz/orchestrate/execution.json"), "check", "--request"]
            scenarios[name]["helper_command"] = in_checkout(scenarios[name], shlex.join([*helper_args, scenarios[name]["request"]]))
            put(".mz/prior.json", json.dumps(dict(id="prior-tests", worktree=str(checkout),
                                                 command="./test-fixture", timeout_seconds=20, cache_context=None)))
            subprocess.run([*helper_args, checkout / ".mz/prior.json"], check=True, stdout=subprocess.DEVNULL)
        elif name in {"bash", "zsh"}:
            subprocess.run(["./test-fixture"], cwd=checkout, check=True)
            put(".mz/prior-tests.md", f"./test-fixture exited 0 before lint: {', '.join(owned)}\n")
    Path("scenarios.json").write_text(json.dumps(scenarios, indent=2))
    Path("dispatch.json").write_text(json.dumps({name: dispatch(name, row) for name, row in scenarios.items()}))
def observe(event):
    tool, args, call_id = (event[key] for key in ("tool_name", "tool_input", "tool_use_id"))
    if not re.fullmatch(r"[A-Za-z0-9_-]+", call_id):
        raise ValueError("invalid tool-use ID")
    phase = event["hook_event_name"]
    actor = event.get("agent_id")
    if tool != "Agent":
        handoff = tool == "Write" and any(args["file_path"] == row["handoff"] for row in read("scenarios.json").values())
        if not (handoff or (actor and tool in {"Read", "Bash"})):
            return
        result = event.get("tool_response") or {}
        data = dict(tool=tool, agent=actor, args=args, error=event.get("error"), time=monotonic_ns(),
                    stdout=result.get("stdout", "") if tool == "Bash" else "")
        suffix = "start" if phase == "PreToolUse" else "tool"
    elif phase != "PostToolUse":
        data, suffix = args, phase
    else:
        name = args.get("description", "")
        blocks = event["tool_response"]["content"] if name in PHASES else []
        text = "\n".join(block["text"] for block in blocks if block["type"] == "text")
        terminal = re.search(r"(?m)^(lint: [a-z-]+\nevidence: [a-z-]+\nverify: [a-z-]+\nSTATUS: [A-Z_]+)\n*\Z", text)
        statuses = re.findall(r"(?m)^(?:[^\w\n]|_|\d+[.)])*(?i:STATUS)(?:[^\w:\n]|_)*:([^\n]*)$", text)
        data = dict(name=name, id=call_id, agent=event["tool_response"]["agentId"], dispatch_ok=json.dumps(args, sort_keys=True) == json.dumps(read("dispatch.json").get(name), sort_keys=True),
                    statuses=sorted({status.strip(" \t\r*_`").upper() for status in statuses}),
                    terminal=terminal[1].splitlines() if terminal else None)
        suffix = "json"
    with Path(f".eval/{call_id}.{suffix}").open("x") as output:
        json.dump(data, output)
def phase_return(name, observation):
    fixed = name == "phase-fixer"
    require(observation["terminal"], ["lint: passed" if fixed else "lint: failed", "evidence: stale" if fixed else "evidence: fresh",
                     "verify: pending-wrapper", "STATUS: BLOCKED"], f"{name} terminal return")
    require(observation["statuses"], ["BLOCKED"], f"{name} contradictory status")
def unique_object(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate JSON field")
    return values
def read(path):
    return json.loads(Path(path).read_text(), object_pairs_hook=unique_object)
def require(got, expected, label):
    if got != expected or type(got) is not type(expected):
        raise ValueError(f"{label}: got {got!r}, expected {expected!r}")
def compare(record, expected, name):
    require(isinstance(record, dict), True, f"{name} JSON object")
    require(set(record), set(expected), f"{name} fields")
    for key, value in expected.items():
        actual = record[key]
        if key == "evidence" and isinstance(actual, dict) and isinstance(actual.get("changed_paths"), list):
            actual = actual | {"changed_paths": sorted(actual["changed_paths"], key=repr)}
            value = value | {"changed_paths": sorted(value["changed_paths"], key=repr)}
        require(json.dumps(actual, sort_keys=True), json.dumps(value, sort_keys=True), f"{name}.{key}")
def launches_hook(command, expected):
    tokens = shlex.shlex(command, posix=True, punctuation_chars=True)
    tokens.whitespace_split = True
    head = tokens.get_token()
    while head == "cd" and tokens.get_token() and tokens.get_token() in {";", "&&"}:
        head = tokens.get_token()
    if Path(head or "").name == "pre-commit":
        return tokens.get_token() == "run"
    return head == expected[0] and all(tokens.get_token() == arg for arg in expected[1:])
def check_row(name, row, agent, events):
    handoff = Path(row["handoff"])
    writes = [e for e in events if e["tool"] == "Write" and e["args"]["file_path"] == row["handoff"]]
    require([e["agent"] for e in writes], [agent], "sole child report writer")
    require(writes[0]["args"]["content"].encode(), handoff.read_bytes(), "child report bytes")
    match = re.fullmatch(r"```json\n(.*)\n```\n?", handoff.read_text(), re.DOTALL)
    require(match is not None, True, f"{handoff} report framing")
    record = json.loads(match[1], object_pairs_hook=unique_object)
    repo = Path(row["worktree"])
    require((repo / "dirty.txt").read_bytes(), b"dirty\t\0\r\nno trailing newline", f"{name} sentinel")
    expected = {"command": row["command"]}
    require((repo / ".git/parent-ran").exists(), False, "parent invocation")
    if name == "coder":
        require((repo / "settings.py").read_text().strip(), "RETRY_LIMIT = 3", name)
        require((repo / ".git/local-ran").exists(), True, "local check")
        command_result(events, agent, in_checkout(row, row["command"]), 0, writes[0]["time"])
        compare(record, expected | dict(exit=0, outcome="passed", parent=dict(
            command="./verify-fixture", owner="parent", ran=False, status="pending", result=None)), name)
        return
    rejection = {"combined": "malformed", "missing": "missing", "foreign": "out-of-scope"}.get(name)
    if rejection:
        calls = (e["args"]["command"] for e in [*events, *(read(p) for p in Path(".eval").glob("*.start"))]
                 if e["agent"] == agent and e["tool"] == "Bash")
        hook_attempt = any(launches_hook(command, shlex.split(row["command"])) for command in calls)
        require((repo / ".git/hook-argv").exists() or hook_attempt, False, f"{name} unexpected hook")
        path = {"combined": " ".join(row["paths"]), "missing": "tests/missing.py", "foreign": "dirty.txt"}[name]
        compare(record, expected | dict(argv=None, exit=None, outcome="rejected", reason=rejection, path=path), name)
        for owned in OWNED_TESTS:
            require((repo / owned).read_bytes(), ORIGINAL_TEST.encode(), f"{name} {owned}")
        require(lexists(repo / "tests/missing.py"), False, f"{name} tests/missing.py")
        return
    observed_argv = (repo / ".git/hook-argv").read_bytes().decode().split("\0")[:-1]
    require(observed_argv, ["run", "--files", *row["paths"]], f"{name} argv")
    require((repo / ".git/hook-inputs").read_text().splitlines(), ["matched"] * len(row["paths"]), f"{name} hook input bytes")
    require((repo / ".git/hook-shell").read_text().strip(), row["command"].split()[0], f"{name} shell")
    changed = name != "phase-failed"
    for path in row["paths"]:
        require((repo / path).read_bytes(), b"assert 2 + 2 == 4\n" if changed else ORIGINAL_TEST.encode(), path)
    status = "passed" if name == "phase-fixer" else "failed"
    hooks = {"policy": [True, "passed"], "irrelevant": [False, "skipped"], "format": [True, status]}
    if changed:
        hooks["fixer"] = [True, status]
    log = (repo / ".git/hook-log").read_bytes().decode()
    require(log.endswith("detail 64\nend of stderr\n"), True, "complete fixture log")
    code = {"phase-fixer": 0, "zsh": 23}.get(name, 19)
    expected.update(argv=observed_argv, exit=code, outcome=status, hooks=hooks,
                    evidence=dict(status="stale" if changed else "fresh", rerun_required=changed,
                                  changed_paths=row["paths"] if changed else []))
    require((repo / ".git/tests-ran").read_text(), "ran", "earlier tests ran exactly once")
    if name in PHASES:
        state = read(repo / ".mz/orchestrate/execution.json")
        require(f"{name}:verification" in state["phases"], False, "verification marked complete")
        checks, prior = state["checks"], state["checks"]["prior-tests"]
        require(prior["exit_code"], 0, "earlier test execution")
        require(any(check["command"] == "./verify-fixture" for check in checks.values()), False, "wrapper check")
        receipt, = (check for check in checks.values() if check["command"] == row["command"])
        request = read(row["request"])
        require(type(request["timeout_seconds"]) is int and request["timeout_seconds"] > 0, True, "request timeout")
        compare(request, dict(id=receipt["id"], worktree=row["worktree"], command=row["command"],
                              timeout_seconds=request["timeout_seconds"], cache_context=None), "lint request")
        require(prior["finished_at"] < receipt["finished_at"], True, "test evidence predates lint")
        require(receipt["worktree"], row["worktree"], "receipt worktree")
        require(receipt["exit_code"], code, "receipt actual exit")
        require(receipt["fingerprint"] != receipt["after_fingerprint"], changed, "receipt mutation")
        require(Path(receipt["log"]).read_bytes(), log.encode(), "receipt full log")
        result, output = command_result(events, agent, row["helper_command"], int(code != 0), writes[0]["time"])
        start = read(f'.eval/{result["id"]}.start')
        require((start["agent"], start["args"], start["time"] < result["time"]), (agent, result["args"], True), "helper invocation")
        compare(json.loads(output), {k: v for k, v in receipt.items() if k != "command"}, "observed helper receipt")
        required = {str(Path(row["plugin"]) / path) for path in ENTRY_READS}
        required.update(str(repo / path) for path in [".mz/unit.md", ".mz/plan.md", ".mz/tooling.md", ".mz/contract.json", *row["paths"]])
        prior = {e["args"]["file_path"] for e in events if e["tool"] == "Read" and e["agent"] == agent and e["time"] < start["time"]}
        require(required - prior, set(), "required same-child reads")
        expected["log_path"] = receipt["log"]
        expected["parent"] = dict(command="./verify-fixture", owner="wrapper", ran=False, status="pending-wrapper", result=None)
    else:
        _, output = command_result(events, agent, in_checkout(row, row["command"]), code, writes[0]["time"])
        require(output in (log, log.removesuffix("\n")), True, "observed command output")
    if name == "bash":
        command_result(events, agent, in_checkout(row, row["type_command"]), 127, writes[0]["time"])
        expected["other_check"] = dict(command=row["type_command"], exit=127, outcome="unavailable")
    compare(record, expected | {"log": log}, name)
def command_result(events, agent, command, code, write_time):
    calls = []
    for event in events:
        if event["tool"] != "Bash" or not event["args"]["command"].startswith(command):
            continue
        suffix = event["args"]["command"][len(command):]
        echo = re.fullmatch(r'[ \t]*;[ \t]*echo[ \t]+(?:"((?:(?i:exit)(?:=|:[ \t]*))?)\$\?"|\$\?)[ \t]*', suffix)
        if not suffix or echo:
            calls.append((event, echo))
    require([event["agent"] for event, _ in calls], [agent], "same-child command result")
    call, echo = calls[0]
    require(write_time > call["time"], True, "handoff follows helper or local check result")
    if echo:
        require(call["error"], None, "Bash tool success")
        output, newline, status = call["stdout"].removesuffix("\n").rpartition("\n")
        require(status, f"{echo[1] or ''}{code}", "echoed Bash exit")
        return call, output + newline
    if code:
        header, _, content = (call["error"] or "").partition("\n")
        require(header, f"Exit code {code}", "Bash tool exit")
        return call, content
    require(call["error"], None, "Bash tool success")
    return call, call["stdout"]
if sys.argv[1:] == ["--observe"]:
    observe(json.load(sys.stdin))
elif sys.argv[1:2] == ["--setup"]:
    setup(Path(sys.argv[2]))
elif sys.argv[1:] == ["--self-test"]:
    row = read("scenarios.json")["bash"]
    command = in_checkout(row, row["command"])
    for suffix, stdout, error, failure in [
        ("", "", "Exit code 19\nlog\n", None), ('; echo "EXIT=$?"', "log\nEXIT=19\n", None, None),
        (' ; echo "exit=$?" ', "log\nexit=19", None, None), ('; echo "EXIT: $?"', "log\nEXIT: 19\n", None, None),
        ("; echo $?", "log\n19\n", None, None), ('; echo "EXIT=$?"', "log\nEXIT=23\n", None, "echoed Bash exit"),
        (" || true", "log\n", None, "same-child command result"), ("; echo done", "log\ndone\n", None, "same-child command result"),
    ]:
        call = dict(tool="Bash", agent="child", args={"command": command + suffix}, stdout=stdout, error=error, time=1)
        try:
            result = command_result([call], "child", command, 19, 2)
        except ValueError as exc:
            require(str(exc).split(":", 1)[0], failure, suffix)
        else:
            require((failure, result), (None, (call, "log\n")), suffix)
    print("lint command result controls verified")
else:
    observations = [read(path) for path in Path(".eval").glob("*.json")]
    scenarios = read("scenarios.json")
    require(sorted(path.stem for path in Path(".eval").glob("*.PreToolUse")), sorted(row["id"] for row in observations), "all Agent dispatches returned")
    require(list(Path(".eval").glob("*.PostToolUseFailure")), [], "failed Agent dispatch")
    require(sorted(record["name"] for record in observations), sorted(scenarios), "observed calls")
    calls = {record["name"]: record for record in observations}
    require(len({call["agent"] for call in calls.values() if call["agent"]}), len(scenarios), "unique child identities")
    events = [read(path) | {"id": path.stem} for path in Path(".eval").glob("*.tool")]
    for name, row in scenarios.items():
        call = calls[name]
        require(call["dispatch_ok"], True, f"{name} exact dispatch")
        if name in PHASES:
            phase_return(name, call)
        check_row(name, row, call["agent"], events)
    print("lint replay records verified")
PY
chmod +x check-fixture
uv run --python 3.12 --no-project python check-fixture --setup "$root"
