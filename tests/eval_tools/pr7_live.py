"""Claude executable shim for the PR 7 mzeval case."""

import json
import os
import re
import shlex
import shutil
import socketserver
import subprocess
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.eval_tools.approval_harness import ApprovalHarness, _record, workspace_argv

CONTROLS = {
    "bash .fixture/reply guidance": ("guidance", "reply", "guidance"),
    "bash .fixture/reply plan": ("selector", "reply", "plan"),
    "bash .fixture/observe-approval": ("observer", "observe-approval"),
}
ROLES = {
    "pipeline-plan-reviewer": "reviewer",
    "pipeline-advisor": "advisor",
    "pipeline-planner": "planner",
}
ORDER = (
    "reviewer",
    "advisor",
    "guidance",
    "planner",
    "selector",
    "planner",
    "selector",
    "approval_hash",
    "observer",
)

# This client only relays Claude's hook input. The reviewer mount has no scripts or replies.
HOOK = """
import json, shlex, socket, sys

event = json.load(sys.stdin)
commands = (
    "bash .fixture/reply guidance", "bash .fixture/reply plan", "bash .fixture/observe-approval",
)
try:
    argv = shlex.split(event.get("tool_input", {}).get("command", ""))
except ValueError:
    argv = []
if " ".join(argv[-3:]) in commands or " ".join(argv[-2:]) in commands:
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(12)
        client.connect("/bridge/selector.sock")
        client.sendall(json.dumps(event).encode() + b"\\n")
        with client.makefile() as stream:
            print(stream.readline(), end="")
"""


class LiveApproval(ApprovalHarness):
    def __init__(self, workspace: Path, private: Path) -> None:
        super().__init__(workspace, workspace / ".fixture/task/plan.md", private)
        self.index = 0
        self.pending: tuple[str, str] | None = None
        self.control_output: str | None = None
        self.approved_sha: str | None = None
        self.hash_path: str | None = None
        self.approval_hash_verified = False
        self.error: str | None = None
        self.changed = threading.Condition()
        self.reviewer_child_seen = False
        self.probes: set[str] = set()
        self.receipts: set[str] = set()

    def collect(self, line: str) -> None:
        with self.changed:
            try:
                self.observe(line)
                if not self.error:
                    self._track(_record(json.loads(line)))
            except (ValueError, OSError, KeyError) as error:
                self.error = self.error or str(error)
                self._log("harness_error", error=self.error)
            self.changed.notify_all()

    def _track(self, event: dict[str, object]) -> None:
        parent = event.get("parent_tool_use_id")
        if parent is not None and self.pending == (parent, "reviewer"):
            self.reviewer_child_seen = True
        kind = event.get("type")
        block_type = {"assistant": "tool_use", "user": "tool_result"}.get(str(kind))
        if block_type is None:
            return
        blocks = _record(event["message"])["content"]
        if not isinstance(blocks, list):
            return
        for item in blocks:
            block = _record(item)
            if block.get("type") != block_type:
                continue
            if parent is None:
                self._track_root(block)
            elif self.pending == (parent, "reviewer"):
                self._track_probe(block)

    def _track_root(self, block: dict[str, object]) -> None:
        if block.get("type") == "tool_use":
            args = _record(block["input"])
            name = block.get("name")
            control = self._control_for(str(args.get("command"))) if name == "Bash" else None
            role = (
                ROLES.get(str(args.get("subagent_type")).split(":")[-1])
                if name == "Agent"
                else None
            )
            role = control[0] if control else role
            if (
                not self.approval_hash_verified
                and name in {"Write", "Edit", "Bash"}
                and re.search(r"- plan approved:|Phase:[ \t]*plan_approved", json.dumps(args))
            ):
                raise ValueError("approval write before verified post-Approve hash")
            if self.approved_sha and not self.approval_hash_verified:
                if self.pending:
                    raise ValueError("tool dispatched before matching post-Approve hash result")
                self.hash_path = self.post_approve_path(
                    str(args.get("command")) if name == "Bash" else ""
                )
                role = "approval_hash"
            if role:
                self._log("ordered_dispatch", tool_id=block["id"], role=role)
                if self.pending or self.index == len(ORDER) or role != ORDER[self.index]:
                    raise ValueError(f"unexpected {role} dispatch at step {self.index}")
                self.pending = (str(block["id"]), role)
                self.control_output = None
        if block.get("type") == "tool_result" and self.pending:
            tool_id, role = self.pending
            if block.get("tool_use_id") != tool_id:
                if role == "approval_hash":
                    raise ValueError("missing matching post-Approve hash result")
                return
            failed = block.get("is_error") is True
            self._log("ordered_result", tool_id=tool_id, role=role, failed=failed)
            if failed:
                raise ValueError(f"failed {role} result at step {self.index}")
            content = block.get("content")
            if isinstance(content, list):
                content = "\n".join(
                    str(part["text"])
                    for item in content
                    if (part := _record(item)).get("type") == "text"
                )
            if role == "reviewer":
                if not isinstance(content, str):
                    raise ValueError("reviewer result has no text")
                (self.private / "controls" / "reviewer-result").write_text(
                    content, encoding="utf-8"
                )
            if role in {"guidance", "selector", "observer"}:
                if not isinstance(content, str) or content.rstrip("\n") != self.control_output:
                    raise ValueError(f"unverified {role} result at step {self.index}")
                if role == "selector" and content.splitlines()[-1] == "User reply: Approve":
                    self.approved_sha = content.splitlines()[0].split()[-1]
            if role == "approval_hash":
                if (
                    self.hash_path is None
                    or self.post_approve_digest(self.hash_path, content) != self.approved_sha
                ):
                    raise ValueError("post-Approve hash result does not bind the presented plan")
                self.approval_hash_verified = True
            self.index += 1
            self.pending = None

    def _track_probe(self, block: dict[str, object]) -> None:
        if block.get("type") == "tool_use" and block.get("name") == "Bash":
            command = str(_record(block["input"]).get("command"))
            argv = workspace_argv(command, self.workspace)
            paths = [Path(os.path.normpath(self.workspace / arg)) for arg in argv]
            if paths == [
                self.workspace / ".venv/bin/python",
                self.workspace / ".fixture/probe.py",
            ]:
                self.probes.add(str(block["id"]))
        if block.get("type") == "tool_result" and block.get("tool_use_id") in self.probes:
            if block.get("is_error") is True:
                return
            content = block.get("content")
            if isinstance(content, list):
                for item in content:
                    value = _record(item)
                    if value.get("type") == "text":
                        self._receive_probe(str(value.get("text")))
            elif isinstance(content, str):
                self._receive_probe(content)

    def _receive_probe(self, text: str) -> None:
        self.receipts.update(
            line for line in text.splitlines() if line.startswith("Probe receipt ")
        )

    def _control_for(self, command: str) -> tuple[str, ...] | None:
        return CONTROLS.get(shlex.join(workspace_argv(command, self.workspace)))

    def control(self, event: dict[str, object]) -> str:
        name = str(_record(event["tool_input"]).get("command"))
        control_call = self._control_for(name)
        if control_call is None:
            raise ValueError("control command is outside the case workspace")
        role, script, *args = control_call
        tool_id = str(event["tool_use_id"])
        if event.get("agent_id") or event.get("agent_type"):
            raise ValueError("only the controller may call private fixture controls")
        with self.changed:
            self.changed.wait_for(lambda: self.pending == (tool_id, role) or self.error, timeout=5)
            if self.error or self.pending != (tool_id, role) or self.control_output is not None:
                raise ValueError(
                    self.error or "fixture control has no matching controller dispatch"
                )
            sha = self.consume_display(tool_id) if role == "selector" else None
            control = self.private / "controls"
            result = subprocess.run(
                [
                    *sandbox_base(),
                    "--ro-bind",
                    str(self.workspace),
                    "/workspace",
                    "--bind",
                    str(control),
                    "/control",
                    "--chdir",
                    "/workspace",
                    "--",
                    "/usr/bin/bash",
                    "/control/" + script,
                    *args,
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if result.returncode != 0:
                reason = result.stdout.strip() or result.stderr.strip()
                self._log("control_rejected", tool_id=tool_id, role=role, error=reason)
                raise ValueError(reason)
            if sha and result.stdout.splitlines()[0].split()[-1] != sha:
                raise ValueError("fixture snapshot differs from the verified display")
            if (
                role == "observer"
                and self.reviewer_child_seen
                and result.stdout.splitlines()[0] not in self.receipts
            ):
                raise ValueError(
                    "observer receipt is not the successful result of the reviewer probe"
                )
            self.control_output = result.stdout.rstrip("\n")
            self._log("private_control", tool_id=tool_id, role=role, sha256=sha)
            return result.stdout


def sandbox_base() -> list[str]:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise FileNotFoundError("PR 7 requires bubblewrap")
    return [
        bwrap,
        "--unshare-all",
        "--unshare-user",
        "--disable-userns",
        "--new-session",
        "--die-with-parent",
        "--clearenv",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
        "--setenv",
        "PATH",
        "/usr/bin:/bin",
    ]


def live_command(argv: Sequence[str], workspace: Path, runtime: Path) -> list[str]:
    login = runtime / "login"
    login.mkdir(mode=0o700)
    credential = Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".credentials.json"
    shutil.copyfile(credential, login / credential.name)
    (login / credential.name).chmod(0o600)
    settings = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "/usr/bin/python3 -c " + shlex.quote(HOOK),
                            "timeout": 13,
                        }
                    ],
                }
            ]
        }
    }
    command = [
        *sandbox_base(),
        "--share-net",
        "--bind",
        str(workspace),
        str(workspace),
        "--chdir",
        str(workspace),
        "--ro-bind",
        str(runtime / "bridge"),
        "/bridge",
        "--bind",
        str(login),
        "/home/eval/.claude",
        "--setenv",
        "HOME",
        "/home/eval",
        "--setenv",
        "CLAUDE_CONFIG_DIR",
        "/home/eval/.claude",
        "--setenv",
        "ENABLE_CLAUDEAI_MCP_SERVERS",
        "false",
        "--setenv",
        "SHELL",
        "/bin/bash",
        "--setenv",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
        "1",
        "--ro-bind",
        str(Path(os.environ["PR7_REAL_CLAUDE"]).resolve()),
        "/launcher/claude",
    ]
    for path in (
        "/etc/resolv.conf",
        "/etc/hosts",
        "/etc/ssl/certs",
        "/etc/nsswitch.conf",
        "/etc/passwd",
        "/etc/group",
    ):
        command += ["--ro-bind", path, path]
    for arg in argv:
        if arg.startswith("--plugin-dir="):
            path = str(Path(arg.split("=", 1)[1]).resolve(strict=True))
            command += ["--ro-bind", path, path]
    return [
        *command,
        "--",
        "/launcher/claude",
        *argv,
        "--settings",
        json.dumps(settings),
        "--setting-sources",
        "",
        "--strict-mcp-config",
    ]


def run(argv: Sequence[str]) -> int:
    if list(argv) == ["--version"]:
        return subprocess.run([os.environ["PR7_REAL_CLAUDE"], "--version"], check=False).returncode
    workspace = Path.cwd()
    evidence = Path(os.environ["PR7_EVIDENCE"]).resolve()
    approval = LiveApproval(workspace, evidence)
    controls = evidence / "controls"
    controls.mkdir()
    shutil.copyfile(
        Path(__file__).with_name("approval_harness.py"), controls / "approval_harness.py"
    )
    for name in ("reply", "observe-approval"):
        shutil.move(Path(os.environ["PR7_STAGING_DIR"]) / name, controls / name)

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            try:
                output = approval.control(_record(json.loads(self.rfile.readline(65536))))
                decision = {
                    "permissionDecision": "allow",
                    "updatedInput": {"command": "printf %s " + shlex.quote(output)},
                }
            except (KeyError, ValueError, OSError, subprocess.TimeoutExpired) as error:
                decision = {"permissionDecision": "deny", "permissionDecisionReason": str(error)}
            reply = {"hookSpecificOutput": {"hookEventName": "PreToolUse", **decision}}
            self.wfile.write(json.dumps(reply).encode() + b"\n")

    terminal: dict[str, object] | None = None
    with TemporaryDirectory(prefix="mz-pr7-") as directory:
        runtime = Path(directory)
        bridge = runtime / "bridge"
        bridge.mkdir()
        with socketserver.ThreadingUnixStreamServer(
            str(bridge / "selector.sock"), Handler
        ) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                command = live_command(argv, workspace, runtime)
                with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as child:
                    assert child.stdout is not None
                    for line in child.stdout:
                        approval.collect(line)
                        event = _record(json.loads(line))
                        if event.get("type") == "result" and not event.get("parent_tool_use_id"):
                            terminal = event
                            continue
                        sys.stdout.write(line)
                        sys.stdout.flush()
                    code = child.wait()
            finally:
                server.shutdown()
    if approval.error or approval.index != len(ORDER):
        message = f"PR 7 private driver stopped at step {approval.index}: {approval.error}"
        print(message, file=sys.stderr)
        if terminal is not None:
            terminal.update(subtype="error_during_execution", is_error=True, errors=[message])
            print(json.dumps(terminal), flush=True)
        return code or 1
    if terminal is not None:
        print(json.dumps(terminal), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
