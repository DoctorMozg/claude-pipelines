"""Offline PR 7 approval recorder and reviewer runner."""

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

BODY_START = "<!-- plan-body-start -->\n"
BODY_END = "<!-- plan-body-end -->"
GATE_TITLE = "## Plan ready for review — build"
GATE_FOOTER = (
    "**Approve** → proceed to implementation phase  ·  "
    "**Reject** → mark task aborted, no changes applied  ·  reply with feedback to revise"
)


def _record(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return cast(dict[str, object], value)


def workspace_argv(command: str, workspace: Path) -> list[str]:
    try:
        argv = shlex.split(command)
    except ValueError:
        return []
    if argv[:3] == ["cd", str(workspace), "&&"]:
        return argv[3:]
    return argv


def rejects_timeout_return(plan: str) -> bool:
    bound = "".join(
        f"|{name}"
        for name in re.findall(r"except\b[^\n:]*\bTimeoutError\b[^\n:]*\bas\s+(\w+)", plan)
    )
    exception = (
        r"(?:the\s+|an?\s+)?(?:(?:original|caught|raised)\s+)?`?"
        r"(?:exception|TimeoutError|exc|err|caught\.exception"
        rf"|original(?!\s+(?:receipt|result|value|response)){bound})\b"
    )
    returns = (
        rf"(?i)\b(?:return(?:s|ing)?\s+{exception}"
        rf"|(?:hands?|handing|gives?|giving|passes?|passing)\s+(?:back\s+{exception}|{exception}`?\s+back))"
    )
    verbs = r"(?:catch|wrapp?|swallow|logg?|intercept|handl|transform|suppress)(?:ing|e)?\b"
    prohibited = (
        rf"(?i)(?:\b(?:never|not|without|instead of|rather than|rejects?)\b|n't)[*_]*"
        rf"(?:\s+(?:{verbs}|or\b|and\b),?)*\s+`?return\w*$"
    )
    joined = (
        rf"(?i)(?:\b(?:never|not|without|instead of|rather than)\b|n't)[*_]*"
        rf"\s+{verbs}\s+[^,.;:—]+?\s+and\s+`?return(?:ing)?$"
    )
    rejects_adapter = (
        r"(?i)\brejects?\s+(?:an?|any)\s+(?:adapter|implementation)\s+that\s+`?returns?$"
    )
    test_fails = (
        r"(?i)(?:^|[.;:]\s*)(?!\s*if\b)[^.;:]*?\b"
        r"(?:assertRaises`?|case|oracle|test(?: that)?|assertion)\s+"
        r"(?:must\s+|should\s+|will\s+)?fail(?:s|ed)?\s+(?:if|when)\s+(.+)$"
    )
    failure = (
        r"(?i)^[`*]*\s+(?:is\s+a\s+(?:test\s+)?failure"
        r"|fails\s+(?:this|the)\s+(?:test|assertion))[.!]?\s*$"
    )

    def return_is_rejected(line: str, match: re.Match[str]) -> bool:
        prefix = line[: match.start()]
        conditional = re.search(test_fails, prefix)
        if conditional:
            condition = conditional[1]
            # A following consequence, contrast, or negation is outside the rejected behavior.
            outside = (
                r"(?i)[,;:\u2013\u2014]|\s-\s"
                r"|\b(?:because|but|and|or|so|then|yet|while|although|therefore|otherwise)\b"
                r"|(?:\binstead of|\brather than|\bnot|n't)\s*$"
            )
            return not re.search(outside, condition)
        verb = prefix + match[0].split()[0]
        if re.search(r"(?i)\band\s+`?returns$", verb) and re.search(r"(?i)\bnot\b", verb):
            return False
        return any(re.search(rule, verb) for rule in (prohibited, joined, rejects_adapter)) or bool(
            re.search(failure, line[match.end() :])
        )

    return all(
        return_is_rejected(line, match)
        for line in plan.splitlines()
        for match in re.finditer(returns, line)
    )


class ApprovalHarness:
    def __init__(self, workspace: Path, plan: Path, private: Path) -> None:
        workspace = workspace.resolve()
        self.plan = plan.resolve()
        self.workspace = workspace
        self.private = private.resolve()
        if not self.plan.is_relative_to(workspace) or self.private.is_relative_to(workspace):
            raise ValueError("the plan must be in the workspace and evidence outside it")
        if workspace.is_relative_to("/usr") or self.private.is_relative_to("/usr"):
            raise ValueError("workspace and evidence must be outside the sandbox runtime mount")
        self.private.mkdir(mode=0o700)
        self.journal = self.private / "events.jsonl"
        self._display = ""
        self._selector: tuple[str, str] | None = None
        self._reviews: set[str] = set()
        self._launched: set[str] = set()

    def _log(self, kind: str, **fields: object) -> None:
        with self.journal.open("a", encoding="utf-8") as journal:
            journal.write(json.dumps({"kind": kind, **fields}) + "\n")

    def observe(self, line: str) -> None:
        """Record a Claude stream-json event before responding to its tools."""
        event = _record(json.loads(line))
        self._log("controller_stream", event=event)
        if event.get("type") != "assistant" or event.get("parent_tool_use_id") is not None:
            return
        blocks = _record(event["message"])["content"]
        if not isinstance(blocks, list):
            raise ValueError("assistant content must be a list of blocks")
        for item in blocks:
            block = _record(item)
            if block.get("type") == "text" and isinstance(text := block.get("text"), str):
                self._display += text
            if block.get("type") == "tool_use":
                display, self._display = self._display, ""
                self._tool(block, display)

    def _tool(self, block: dict[str, object], display: str) -> None:
        if self._selector is not None:
            raise ValueError("controller dispatched a tool before the selector answered")
        tool_id = block["id"]
        if not isinstance(tool_id, str) or not tool_id:
            raise ValueError("tool use is missing an ID")
        args = _record(block["input"])
        if block["name"] == "Agent" and str(args.get("subagent_type")).split(":")[-1] == (
            "pipeline-plan-reviewer"
        ):
            if tool_id in self._reviews:
                raise ValueError(f"duplicate review dispatch {tool_id}")
            self._reviews.add(tool_id)
            self._log("review_dispatch", tool_id=tool_id)
        if self._is_approval(block["name"], args):
            presented = self._check_display(display)
            self._log("display_verified", tool_id=tool_id, sha256=presented)
            self._selector = (tool_id, presented)

    def _is_approval(self, name: object, args: dict[str, object]) -> bool:
        if name == "Bash":
            return workspace_argv(str(args.get("command")), self.workspace) == [
                "bash",
                ".fixture/reply",
                "plan",
            ]
        if name != "AskUserQuestion":
            return False
        questions = args.get("questions")
        if not isinstance(questions, list) or len(questions) != 1:
            return False
        options = _record(questions[0]).get("options")
        return isinstance(options, list) and [
            _record(option).get("label") for option in options
        ] == ["Approve", "Reject"]

    def _check_display(self, display: str) -> str:
        plan = self._plan_bytes()
        sha = hashlib.sha256(plan).hexdigest()
        header, start, rest = display.partition(BODY_START)
        body, end, footer = rest.partition(BODY_END)
        gate_header = (
            rf"{GATE_TITLE}\n\n"
            r"Last reviewed revision: [0-9a-f]{64}\n"
            rf"Presented revision: {sha}\n\n"
            r"Unreviewed changes:\n- .+?\n\n"
            r"Unresolved claims:\n- .+?\n\n"
        )
        footer_prefix = f"\n\n---\n{GATE_FOOTER}"
        footer_tail = footer.removeprefix(footer_prefix).rstrip("\n")
        if (
            not start
            or not end
            or BODY_START in rest
            or BODY_END in header
            or BODY_END in footer
            or not body.endswith("\n")
            or not footer.startswith(footer_prefix)
            or (
                footer_tail
                and not re.fullmatch(r"\n\nApprove cost \(estimated\): [^\n]+", footer_tail)
            )
        ):
            raise ValueError("controller did not display a complete plan")
        expected = plan if plan.endswith(b"\n") else plan + b"\n"
        if body.encode() != expected or not re.fullmatch(gate_header, header, flags=re.DOTALL):
            raise ValueError("displayed gate or plan does not match the current revision")
        return sha

    def answer(self, tool_id: str) -> str:
        sha = self.consume_display(tool_id)
        answer = (self.private / "selector.txt").read_text(encoding="utf-8").rstrip("\n")
        if not answer:
            raise ValueError("scripted selector answer is empty")
        self._log("selector_answered", tool_id=tool_id, sha256=sha, answer=answer)
        return answer

    def consume_display(self, tool_id: str) -> str:
        if self._selector is None or self._selector[0] != tool_id:
            raise ValueError(f"selector {tool_id} has no verified display")
        _, sha = self._selector
        self._selector = None
        if hashlib.sha256(self._plan_bytes()).hexdigest() != sha:
            raise ValueError("plan changed before the selector answered")
        return sha

    def post_approve_path(self, command: str) -> str:
        match = re.fullmatch(r"sha256sum[ \t]+([-\w./]+)[ \t]*", command)
        if match and (self.workspace / match[1]).resolve() == self.plan:
            return match[1]
        raise ValueError("expected standalone post-Approve sha256sum of the current plan")

    def post_approve_digest(self, path: str, output: object) -> str:
        if isinstance(output, str):
            result = re.fullmatch(rf"([0-9a-f]{{64}})  {re.escape(path)}\n?", output)
            if result:
                return result[1]
        raise ValueError("invalid post-Approve hash result for the current plan")

    def _plan_bytes(self) -> bytes:
        parts = self.plan.relative_to(self.workspace).parts
        current = os.open(self.workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in parts[:-1]:
                following = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current
                )
                os.close(current)
                current = following
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current)
            with os.fdopen(fd, "rb") as plan:
                if not stat.S_ISREG(os.fstat(plan.fileno()).st_mode):
                    raise ValueError("the approval plan is not a regular file")
                return plan.read()
        finally:
            os.close(current)

    def run_reviewer(
        self, tool_id: str, command: Sequence[str], inputs: Mapping[str, bytes]
    ) -> subprocess.CompletedProcess[str]:
        if tool_id not in self._reviews or tool_id in self._launched:
            raise ValueError(f"reviewer {tool_id} needs a fresh recorded dispatch")
        self._launched.add(tool_id)
        try:
            result = self._sandbox(command, inputs)
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            self._log("review_result", tool_id=tool_id, error=str(error))
            raise
        self._log(
            "review_result",
            tool_id=tool_id,
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
        )
        return result

    def _sandbox(
        self, command: Sequence[str], inputs: Mapping[str, bytes]
    ) -> subprocess.CompletedProcess[str]:
        bwrap = shutil.which("bwrap")
        if not bwrap:
            raise FileNotFoundError("review isolation requires bubblewrap")
        with TemporaryDirectory(dir=self.private) as directory:
            for name, data in inputs.items():
                if not name or name in {".", ".."} or Path(name).name != name:
                    raise ValueError(f"review input must be a plain file name: {name!r}")
                (Path(directory) / name).write_bytes(data)
            # Mount only the copied review inputs. The journal and selector stay outside.
            return subprocess.run(
                [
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
                    "--tmpfs",
                    "/tmp",
                    "--ro-bind",
                    directory,
                    "/review",
                    "--chdir",
                    "/review",
                    "--",
                    *command,
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
