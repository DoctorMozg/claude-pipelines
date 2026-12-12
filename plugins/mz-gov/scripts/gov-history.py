#!/usr/bin/env python3
"""Read-only project inventory, git signal, and agent-history extractor for /gov-backfill.

Discovers project structure, git history signals, local .mz/ artifacts, and (unless
--no-history is given) project-matched Claude Code, Codex, and Antigravity session
transcripts. Redacts <private>...</private> blocks and common secret patterns before
writing chunked markdown digests into the task directory. Makes no network calls and
never modifies any source directory.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".mz",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",
        ".next",
        ".nuxt",
        "coverage",
        ".tox",
        ".gradle",
        "vendor",
    }
)

MANIFEST_NAMES = frozenset(
    {
        "package.json",
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "requirements.txt",
        "Cargo.toml",
        "go.mod",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "Gemfile",
        "composer.json",
        "Makefile",
        "CMakeLists.txt",
        "Dockerfile",
        "compose.yaml",
        "compose.yml",
        "docker-compose.yaml",
        "docker-compose.yml",
        "CLAUDE.md",
        "AGENTS.md",
        "README.md",
        "README.rst",
    }
)

MANIFEST_PATH_HINTS = (
    "package.json",
    "pyproject.toml",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "Dockerfile",
    "compose.y",
    "docker-compose",
    "terraform",
    ".github/workflows/",
    "migrations/",
    "schema",
    "openapi",
    "asyncapi",
    ".proto",
)

PRIVATE_BLOCK_RE = re.compile(r"<private>.*?</private>", re.DOTALL | re.IGNORECASE)
BOILERPLATE_BLOCK_RE = re.compile(
    r"<(?:t3_code_instructions|INSTRUCTIONS|environment_context|system-reminder|"
    r"ADDITIONAL_METADATA|runtime_info|USER_SETTINGS_CHANGE)>.*?"
    r"</(?:t3_code_instructions|INSTRUCTIONS|environment_context|system-reminder|"
    r"ADDITIONAL_METADATA|runtime_info|USER_SETTINGS_CHANGE)>",
    re.DOTALL | re.IGNORECASE,
)

# Common credential patterns redacted before any digest leaves the extractor.
SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
        re.DOTALL,
    ),
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{16,}\b"),
    re.compile(r"\b(?:sk|pk)_(?:live|test)_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"),
    re.compile(
        r"(?i)\b(api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|password|passwd)"
        r"(\s*[:=]\s*['\"]?)([^\s'\"`]{8,})(['\"]?)"
    ),
)

DECISION_KEYWORDS_RE = re.compile(
    r"\b(?:decid\w*|architect\w*|design\w*|trade[- ]?off|alternativ\w*|instead of|"
    r"rather than|migrat\w*|replac\w*|switch(?:ed|ing)? to|chose|chosen|pick(?:ed)?|"
    r"why we|constraint|invariant|schema|database|postgres|sqlite|redis|kafka|queue|"
    r"auth\w*|oauth|jwt|rbac|graphql|grpc|rest|webhook|deploy\w*|docker|k8s|kubernetes|"
    r"monorepo|microservice|caching|cache|retry|idempoten\w*|adr|rfc|rfd)\b",
    re.IGNORECASE,
)


@dataclass
class RedactionCounter:
    count: int = 0

    def redact(self, text: str) -> str:
        if not text:
            return text
        text, n = PRIVATE_BLOCK_RE.subn("[redacted]", text)
        self.count += n
        for idx, pat in enumerate(SECRET_PATTERNS):
            if idx == len(SECRET_PATTERNS) - 1:
                text, n = pat.subn(r"\1\2[redacted]\4", text)
            else:
                text, n = pat.subn("[redacted]", text)
            self.count += n
        return text


@dataclass
class SourceRecord:
    kind: str
    root: str
    matched: int = 0
    turns: int = 0
    chunks: list[str] = field(default_factory=list)
    redactions: int = 0
    note: str = ""


def strip_boilerplate(text: str) -> str:
    cleaned = BOILERPLATE_BLOCK_RE.sub("", text)
    cleaned = re.sub(r"</?(?:USER_REQUEST|user_request)>", "", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def normalize_repo_url(url: str) -> str:
    url = url.strip()
    if not url:
        return ""
    url = re.sub(r"\.git$", "", url)
    # git@github.com:org/repo -> github.com/org/repo
    m = re.match(r"^(?:ssh://)?[^@]+@([^:/]+)[:/](.+)$", url)
    if m:
        return f"{m.group(1)}/{m.group(2)}".lower().strip("/")
    m = re.match(r"^https?://([^/]+)/(.+)$", url)
    if m:
        return f"{m.group(1)}/{m.group(2)}".lower().strip("/")
    return url.lower().strip("/")


def run_git(project_root: Path, *args: str) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(project_root), *args],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def detect_git_meta(project_root: Path) -> tuple[bool, str, str]:
    top = run_git(project_root, "rev-parse", "--show-toplevel")
    if top is None:
        return False, "", ""
    branch = (run_git(project_root, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    remote = (run_git(project_root, "config", "--get", "remote.origin.url") or "").strip()
    return True, branch, normalize_repo_url(remote)


def write_chunks(
    out_dir: Path,
    prefix: str,
    header: str,
    sections: list[str],
    chunk_chars: int,
) -> list[str]:
    if not sections:
        return []
    written: list[str] = []
    buf: list[str] = []
    size = 0
    chunk_idx = 1

    def flush() -> None:
        nonlocal chunk_idx, buf, size
        if not buf:
            return
        name = f"{prefix}_{chunk_idx:02d}.md"
        body = f"# {header} (part {chunk_idx})\n\n" + "\n\n---\n\n".join(buf) + "\n"
        (out_dir / name).write_text(body, encoding="utf-8")
        written.append(name)
        chunk_idx += 1
        buf = []
        size = 0

    for sec in sections:
        if buf and size + len(sec) > chunk_chars:
            flush()
        buf.append(sec)
        size += len(sec)
    flush()
    return written


def build_inventory(project_root: Path, out_dir: Path) -> SourceRecord:
    is_git, branch, repo_slug = detect_git_meta(project_root)
    dir_counts: Counter[str] = Counter()
    dir_exts: dict[str, Counter[str]] = defaultdict(Counter)
    manifests: list[str] = []
    total_files = 0
    existing_records: dict[str, list[str]] = {"decisions": [], "design": [], "rfcs": []}

    for dirpath, dirnames, filenames in os.walk(project_root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".git"))
        rel_dir = Path(dirpath).relative_to(project_root)
        top_bucket = rel_dir.parts[0] if rel_dir.parts else "."
        for fname in sorted(filenames):
            total_files += 1
            rel_file = (rel_dir / fname).as_posix() if rel_dir.parts else fname
            dir_counts[top_bucket] += 1
            ext = Path(fname).suffix.lower() or "<no-ext>"
            dir_exts[top_bucket][ext] += 1
            if fname in MANIFEST_NAMES or rel_file.startswith(".github/workflows/"):
                manifests.append(rel_file)
            for kind in existing_records:
                if rel_file.startswith(f"docs/{kind}/") and re.match(r"^\d{4}-.+\.md$", fname):
                    existing_records[kind].append(rel_file)

    lines = [
        f"# Repository Inventory: {project_root.name}",
        "",
        f"- Root: `{project_root}`",
        f"- Git: {'yes' if is_git else 'no'}"
        + (
            f" (branch `{branch}`" + (f", remote `{repo_slug}`)" if repo_slug else ")")
            if is_git
            else ""
        ),
        f"- Non-ignored files: {total_files}",
        f"- Existing governance records: {len(existing_records['decisions'])} ADRs, "
        f"{len(existing_records['design'])} design docs, {len(existing_records['rfcs'])} RFDs",
        "",
        "## Top-Level Structure",
        "",
        "| Area | Files | Top Extensions |",
        "| --- | ---: | --- |",
    ]
    for area, count in dir_counts.most_common():
        exts = ", ".join(f"{ext} ({n})" for ext, n in dir_exts[area].most_common(4))
        lines.append(f"| `{area}` | {count} | {exts} |")

    lines.extend(["", "## Detected Manifests and Configs", ""])
    if manifests:
        for m in manifests[:80]:
            lines.append(f"- `{m}`")
        if len(manifests) > 80:
            lines.append(f"- ... ({len(manifests) - 80} more)")
    else:
        lines.append("- none detected")

    lines.extend(["", "## Existing Governance Records", ""])
    any_existing = False
    for kind, paths in existing_records.items():
        for p in sorted(paths):
            any_existing = True
            lines.append(f"- `{p}` ({kind})")
    if not any_existing:
        lines.append("- none (ungoverned repository)")

    (out_dir / "inventory.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return SourceRecord(
        kind="code-inventory",
        root=str(project_root),
        matched=total_files,
        chunks=["inventory.md"],
        note=f"{len(dir_counts)} top-level areas",
    )


def build_git_signals(project_root: Path, out_dir: Path, max_commits: int) -> SourceRecord:
    is_git, branch, _ = detect_git_meta(project_root)
    redactor = RedactionCounter()
    if not is_git:
        (out_dir / "git_signals.md").write_text(
            "# Git Signals\n\nRepository is not a git checkout; skipped.\n",
            encoding="utf-8",
        )
        return SourceRecord(kind="git", root=str(project_root), note="not a git repo")

    tags = (run_git(project_root, "tag", "--sort=-creatordate") or "").splitlines()[:20]
    raw_log = (
        run_git(
            project_root,
            "log",
            f"-n{max_commits}",
            "--no-color",
            "--date=short",
            "--format=<<<COMMIT>>>%n%h%x09%ad%x09%P%x09%s%n%b<<<FILES>>>",
            "--name-only",
        )
        or ""
    )

    merge_lines: list[str] = []
    manifest_commits: list[str] = []
    notable_commits: list[str] = []
    total_commits = 0

    for block in raw_log.split("<<<COMMIT>>>"):
        block = block.strip()
        if not block:
            continue
        total_commits += 1
        head_part, _, files_part = block.partition("<<<FILES>>>")
        head_lines = head_part.splitlines()
        if not head_lines:
            continue
        meta = head_lines[0].split("\t")
        if len(meta) < 4:
            continue
        sha, date_str, parents, subject = meta[0], meta[1], meta[2], meta[3]
        body = "\n".join(head_lines[1:]).strip()
        files = [f.strip() for f in files_part.splitlines() if f.strip()]
        is_merge = len(parents.split()) > 1
        touches_manifest = any(any(h in f for h in MANIFEST_PATH_HINTS) for f in files)
        has_decision_signal = bool(DECISION_KEYWORDS_RE.search(subject + "\n" + body))
        is_large = len(files) >= 8

        summary = redactor.redact(f"`{sha}` ({date_str}) — {subject}")
        if body:
            snippet = redactor.redact(" ".join(body.splitlines()[:4]))[:300]
            summary += f"\n  - Note: {snippet}"
        if files:
            shown = ", ".join(f"`{f}`" for f in files[:6])
            extra = f" (+{len(files) - 6} more)" if len(files) > 6 else ""
            summary += f"\n  - Files: {shown}{extra}"

        if is_merge and len(merge_lines) < 40:
            merge_lines.append(f"- {summary}")
        if touches_manifest and len(manifest_commits) < 60:
            manifest_commits.append(f"- {summary}")
        elif (has_decision_signal or is_large) and len(notable_commits) < 80:
            notable_commits.append(f"- {summary}")

    out_lines = [
        f"# Git Decision Signals (branch `{branch}`)",
        "",
        f"Scanned {total_commits} recent commits (cap {max_commits}).",
        "",
        "## Recent Tags",
        "",
        *([f"- `{t}`" for t in tags] if tags else ["- none"]),
        "",
        "## Merge Commits",
        "",
        *(merge_lines or ["- none"]),
        "",
        "## Manifest, Schema and Infrastructure Commits",
        "",
        *(manifest_commits or ["- none"]),
        "",
        "## Other Architectural or Large Commits",
        "",
        *(notable_commits or ["- none"]),
    ]
    (out_dir / "git_signals.md").write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return SourceRecord(
        kind="git",
        root=str(project_root),
        matched=total_commits,
        turns=len(merge_lines) + len(manifest_commits) + len(notable_commits),
        chunks=["git_signals.md"],
        redactions=redactor.count,
    )


def extract_markdown_section(text: str, heading: str) -> str:
    pat = re.compile(
        rf"^##\s+{re.escape(heading)}\s*$\n(.*?)(?=^##\s+|\Z)", re.MULTILINE | re.DOTALL
    )
    m = pat.search(text)
    return m.group(1).strip() if m else ""


def build_mz_signals(project_root: Path, out_dir: Path, chunk_chars: int) -> SourceRecord:
    mz_dir = project_root / ".mz"
    redactor = RedactionCounter()
    if not mz_dir.is_dir():
        (out_dir / "mz_signals.md").write_text(
            "# Local .mz Signals\n\nNo `.mz/` directory found in project root.\n",
            encoding="utf-8",
        )
        return SourceRecord(kind="mz-local", root=str(mz_dir), note="no .mz/ directory")

    sections: list[str] = []
    matched = 0

    for rel in ("memory/MEMORY.md", "memory/lessons.md"):
        p = mz_dir / rel
        if p.is_file():
            matched += 1
            text = redactor.redact(p.read_text(encoding="utf-8", errors="replace"))[:12000]
            sections.append(f"## `.mz/{rel}`\n\n{text}")

    journal = mz_dir / "journal.md"
    if journal.is_file():
        matched += 1
        text = redactor.redact(journal.read_text(encoding="utf-8", errors="replace"))
        if len(text) > 10000:
            text = "...[earlier entries omitted]...\n\n" + text[-10000:]
        sections.append(f"## `.mz/journal.md`\n\n{text}")

    task_dir = mz_dir / "task"
    if task_dir.is_dir():
        state_files = sorted(
            task_dir.glob("*/state.md"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[:60]
        task_bullets: list[str] = []
        for sf in state_files:
            raw = sf.read_text(encoding="utf-8", errors="replace")
            dec = extract_markdown_section(raw, "Decisions")
            notes = extract_markdown_section(raw, "Notes")
            if dec or notes:
                matched += 1
                entry = [f"### Task `{sf.parent.name}`"]
                if dec:
                    entry.append("**Decisions:**\n" + redactor.redact(dec)[:1500])
                if notes:
                    entry.append("**Notes:**\n" + redactor.redact(notes)[:800])
                task_bullets.append("\n\n".join(entry))
        if task_bullets:
            sections.append("## Task State Decisions\n\n" + "\n\n".join(task_bullets))

    handoff_dir = mz_dir / "handoff"
    if handoff_dir.is_dir():
        handoffs = sorted(
            handoff_dir.glob("*.md"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[:20]
        h_bullets: list[str] = []
        for hf in handoffs:
            raw = hf.read_text(encoding="utf-8", errors="replace")
            dec = extract_markdown_section(raw, "Decisions")
            goal = extract_markdown_section(raw, "Goal")
            if dec or goal:
                matched += 1
                entry = [f"### Handoff `{hf.name}`"]
                if goal:
                    entry.append("**Goal:** " + redactor.redact(goal)[:400])
                if dec:
                    entry.append("**Decisions:**\n" + redactor.redact(dec)[:1200])
                h_bullets.append("\n\n".join(entry))
        if h_bullets:
            sections.append("## Session Handoffs\n\n" + "\n\n".join(h_bullets))

    if not sections:
        (out_dir / "mz_signals.md").write_text(
            "# Local .mz Signals\n\n"
            "`.mz/` exists but holds no memory, journal, or task decisions.\n",
            encoding="utf-8",
        )
        return SourceRecord(kind="mz-local", root=str(mz_dir), note="empty")

    chunks = write_chunks(out_dir, "mz_signals", "Local .mz Signals", sections, chunk_chars)
    return SourceRecord(
        kind="mz-local",
        root=str(mz_dir),
        matched=matched,
        turns=len(sections),
        chunks=chunks,
        redactions=redactor.count,
    )


def encode_claude_project_slug(project_root: Path) -> str:
    # Claude Code encodes project paths by replacing path separators and dots with '-'.
    raw = str(project_root.resolve())
    return re.sub(r"[/\\._]", "-", raw)


def extract_text_from_content(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in (
                "text",
                "input_text",
                "output_text",
                None,
            ):
                txt = item.get("text")
                if isinstance(txt, str):
                    parts.append(txt)
        return "\n".join(parts)
    return ""


def summarize_session_turns(
    session_label: str,
    turns: list[tuple[str, str]],
    redactor: RedactionCounter,
    max_turns_per_session: int = 30,
    max_turn_chars: int = 1200,
) -> tuple[str | None, int]:
    kept: list[str] = []
    for role, raw_text in turns:
        cleaned = strip_boilerplate(raw_text)
        if not cleaned or len(cleaned) < 12:
            continue
        # Keep user turns and decision-bearing assistant turns; skip verbose tool chatter.
        if role == "assistant" and not DECISION_KEYWORDS_RE.search(cleaned):
            continue
        redacted = redactor.redact(cleaned)
        if len(redacted) > max_turn_chars:
            redacted = redacted[:max_turn_chars].rstrip() + " [...]"
        kept.append(f"- **{role}**: {redacted}")
        if len(kept) >= max_turns_per_session:
            break
    if not kept:
        return None, 0
    return f"## {session_label}\n\n" + "\n".join(kept), len(kept)


def discover_claude_history(
    project_root: Path,
    claude_projects_dir: Path,
    out_dir: Path,
    chunk_chars: int,
    max_sessions: int,
) -> SourceRecord:
    rec = SourceRecord(kind="claude", root=str(claude_projects_dir))
    if not claude_projects_dir.is_dir():
        rec.note = "directory not found"
        return rec

    slug = encode_claude_project_slug(project_root)
    resolved_root = str(project_root.resolve())
    matched_dirs: list[Path] = []
    for child in sorted(claude_projects_dir.iterdir()):
        if not child.is_dir():
            continue
        if child.name == slug or child.name.startswith(slug + "-"):
            matched_dirs.append(child)

    session_files: list[Path] = []
    for d in matched_dirs:
        session_files.extend(d.glob("*.jsonl"))

    # Also check sibling dirs if none matched by slug (e.g. symlinked path) via quick cwd peek.
    if not session_files:
        for child in sorted(claude_projects_dir.iterdir()):
            if not child.is_dir() or project_root.name not in child.name:
                continue
            for jf in child.glob("*.jsonl"):
                if claude_jsonl_matches_root(jf, resolved_root):
                    session_files.append(jf)

    session_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    session_files = session_files[:max_sessions]

    redactor = RedactionCounter()
    sections: list[str] = []
    for jf in session_files:
        turns: list[tuple[str, str]] = []
        session_ts = ""
        try:
            with jf.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if not session_ts and isinstance(obj.get("timestamp"), str):
                        session_ts = obj["timestamp"][:10]
                    if obj.get("isMeta"):
                        continue
                    kind = obj.get("type")
                    if kind not in ("user", "assistant"):
                        continue
                    msg = obj.get("message")
                    if isinstance(msg, dict):
                        txt = extract_text_from_content(msg.get("content"))
                    else:
                        txt = extract_text_from_content(obj.get("content"))
                    if txt:
                        turns.append((kind, txt))
        except OSError:
            continue

        label = f"Claude session `{jf.stem[:12]}`" + (f" ({session_ts})" if session_ts else "")
        sec, n_turns = summarize_session_turns(label, turns, redactor)
        if sec:
            rec.matched += 1
            rec.turns += n_turns
            sections.append(sec)

    rec.redactions = redactor.count
    rec.chunks = write_chunks(
        out_dir, "claude_history", "Claude Code History", sections, chunk_chars
    )
    if not rec.chunks:
        rec.note = "no decision-bearing sessions matched"
    return rec


def claude_jsonl_matches_root(jsonl_path: Path, resolved_root: str) -> bool:
    try:
        with jsonl_path.open("r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i >= 25:
                    break
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    cwd = obj.get("cwd")
                    if isinstance(cwd, str) and (
                        cwd == resolved_root or cwd.startswith(resolved_root + os.sep)
                    ):
                        return True
    except OSError:
        return False
    return False


def discover_codex_history(
    project_root: Path,
    repo_slug: str,
    codex_sessions_dir: Path,
    out_dir: Path,
    chunk_chars: int,
    max_sessions: int,
) -> SourceRecord:
    rec = SourceRecord(kind="codex", root=str(codex_sessions_dir))
    if not codex_sessions_dir.is_dir():
        rec.note = "directory not found"
        return rec

    resolved_root = str(project_root.resolve())
    all_files = sorted(
        codex_sessions_dir.rglob("*.jsonl"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    matched_files: list[tuple[Path, str]] = []
    for jf in all_files:
        if len(matched_files) >= max_sessions:
            break
        try:
            with jf.open("r", encoding="utf-8", errors="replace") as fh:
                first_line = fh.readline().strip()
        except OSError:
            continue
        if not first_line:
            continue
        try:
            meta = json.loads(first_line)
        except json.JSONDecodeError:
            continue
        if not isinstance(meta, dict) or meta.get("type") != "session_meta":
            continue
        payload = meta.get("payload")
        if not isinstance(payload, dict):
            continue
        if codex_meta_matches(payload, resolved_root, repo_slug):
            ts = str(payload.get("timestamp") or "")[:10]
            matched_files.append((jf, ts))

    redactor = RedactionCounter()
    sections: list[str] = []
    for jf, ts in matched_files:
        turns: list[tuple[str, str]] = []
        try:
            with jf.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict) or obj.get("type") != "response_item":
                        continue
                    payload = obj.get("payload")
                    if not isinstance(payload, dict):
                        continue
                    role = payload.get("role")
                    if role not in ("user", "assistant"):
                        continue
                    txt = extract_text_from_content(payload.get("content"))
                    if txt:
                        turns.append((role, txt))
        except OSError:
            continue

        label = f"Codex session `{jf.stem[:24]}`" + (f" ({ts})" if ts else "")
        sec, n_turns = summarize_session_turns(label, turns, redactor)
        if sec:
            rec.matched += 1
            rec.turns += n_turns
            sections.append(sec)

    rec.redactions = redactor.count
    rec.chunks = write_chunks(out_dir, "codex_history", "Codex History", sections, chunk_chars)
    if not rec.chunks:
        rec.note = "no decision-bearing sessions matched"
    return rec


def codex_meta_matches(payload: dict[str, object], resolved_root: str, repo_slug: str) -> bool:
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and (cwd == resolved_root or cwd.startswith(resolved_root + os.sep)):
        return True
    roots = payload.get("runtime_workspace_roots")
    if isinstance(roots, list):
        for r in roots:
            if isinstance(r, str) and (r == resolved_root or r.startswith(resolved_root + os.sep)):
                return True
    git_info = payload.get("git")
    if repo_slug and isinstance(git_info, dict):
        rurl = git_info.get("repository_url")
        if isinstance(rurl, str) and normalize_repo_url(rurl) == repo_slug:
            return True
    return False


def default_antigravity_dirs() -> list[Path]:
    home = Path.home()
    roots: list[Path] = []
    direct = home / ".gemini/antigravity/brain"
    if direct.is_dir():
        roots.append(direct)
    t3_ag = home / ".t3/userdata/providers/antigravity"
    if t3_ag.is_dir():
        for p in sorted(t3_ag.glob("*/antigravity-acp/brain")):
            if p.is_dir():
                roots.append(p)
    return roots


def antigravity_conv_matches(conv_dir: Path, resolved_root: str, repo_slug: str) -> bool:
    needles = [resolved_root]
    if repo_slug:
        needles.append(repo_slug)
    transcript = conv_dir / ".system_generated/logs/transcript.jsonl"
    if transcript.is_file():
        try:
            with transcript.open("r", encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    if i >= 60:
                        break
                    if any(n in line for n in needles):
                        return True
        except OSError:
            pass
    for md in conv_dir.glob("*.md"):
        try:
            head = md.read_text(encoding="utf-8", errors="replace")[:4000]
            if any(n in head for n in needles):
                return True
        except OSError:
            continue
    return False


def discover_antigravity_history(
    project_root: Path,
    repo_slug: str,
    brain_dirs: list[Path],
    out_dir: Path,
    chunk_chars: int,
    max_sessions: int,
) -> SourceRecord:
    root_label = ", ".join(str(p) for p in brain_dirs) if brain_dirs else "(none found)"
    rec = SourceRecord(kind="antigravity", root=root_label)
    existing_dirs = [p for p in brain_dirs if p.is_dir()]
    if not existing_dirs:
        rec.note = "directory not found"
        return rec

    resolved_root = str(project_root.resolve())
    conv_dirs: list[Path] = []
    for root in existing_dirs:
        for child in root.iterdir():
            if child.is_dir():
                conv_dirs.append(child)
    conv_dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    matched_convs: list[Path] = []
    for c in conv_dirs:
        if len(matched_convs) >= max_sessions:
            break
        if antigravity_conv_matches(c, resolved_root, repo_slug):
            matched_convs.append(c)

    redactor = RedactionCounter()
    sections: list[str] = []
    for c in matched_convs:
        turns: list[tuple[str, str]] = []
        ts = ""
        transcript = c / ".system_generated/logs/transcript.jsonl"
        if transcript.is_file():
            try:
                with transcript.open("r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(obj, dict):
                            continue
                        if not ts and isinstance(obj.get("created_at"), str):
                            ts = obj["created_at"][:10]
                        kind = obj.get("type")
                        content = obj.get("content")
                        if not isinstance(content, str) or not content.strip():
                            continue
                        if kind == "USER_INPUT":
                            turns.append(("user", content))
                        elif kind in ("GENERIC", "PLANNER_RESPONSE"):
                            turns.append(("assistant", content))
            except OSError:
                pass

        # Also include top-level markdown artifacts (e.g. plans, walkthroughs) in the conversation.
        for md in sorted(c.glob("*.md")):
            try:
                txt = md.read_text(encoding="utf-8", errors="replace")[:3000]
                if txt.strip():
                    turns.append(("assistant", f"[artifact `{md.name}`]\n{txt}"))
            except OSError:
                continue

        label = f"Antigravity conversation `{c.name[:12]}`" + (f" ({ts})" if ts else "")
        sec, n_turns = summarize_session_turns(label, turns, redactor)
        if sec:
            rec.matched += 1
            rec.turns += n_turns
            sections.append(sec)

    rec.redactions = redactor.count
    rec.chunks = write_chunks(
        out_dir, "antigravity_history", "Antigravity History", sections, chunk_chars
    )
    if not rec.chunks:
        rec.note = "no decision-bearing conversations matched"
    return rec


def write_sources_manifest(out_dir: Path, records: list[SourceRecord], no_history: bool) -> None:
    scan_mode = (
        "disabled (`no-history`)" if no_history else "enabled (auto-detected, read-only, redacted)"
    )
    lines = [
        "# Backfill Discovery Sources",
        "",
        f"External agent history scan: {scan_mode}",
        "",
        "| Source | Root | Matched | Turns/Signals | Files | Redactions | Notes |",
        "| --- | --- | ---: | ---: | --- | ---: | --- |",
    ]
    for r in records:
        files = ", ".join(f"`{c}`" for c in r.chunks) if r.chunks else "—"
        note = r.note or "ok"
        lines.append(
            f"| `{r.kind}` | `{r.root}` | {r.matched} | {r.turns} "
            f"| {files} | {r.redactions} | {note} |"
        )
    (out_dir / "sources.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def cmd_discover(args: argparse.Namespace) -> int:
    project_root = Path(args.project_root).resolve()
    if not project_root.is_dir():
        print(f"gov-history.py: project root does not exist: {project_root}", file=sys.stderr)
        return 1

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    _, _, repo_slug = detect_git_meta(project_root)

    records: list[SourceRecord] = [
        build_inventory(project_root, out_dir),
        build_git_signals(project_root, out_dir, args.max_git_commits),
        build_mz_signals(project_root, out_dir, args.chunk_chars),
    ]

    if args.no_history:
        records.append(
            SourceRecord(kind="claude", root="(skipped)", note="disabled by --no-history")
        )
        records.append(
            SourceRecord(kind="codex", root="(skipped)", note="disabled by --no-history")
        )
        records.append(
            SourceRecord(kind="antigravity", root="(skipped)", note="disabled by --no-history")
        )
    else:
        claude_dir = (
            Path(args.claude_dir)
            if args.claude_dir
            else Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
        )
        codex_dir = (
            Path(args.codex_dir)
            if args.codex_dir
            else Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
        )
        ag_dirs = (
            [Path(p) for p in args.antigravity_dir]
            if args.antigravity_dir
            else default_antigravity_dirs()
        )
        records.append(
            discover_claude_history(
                project_root, claude_dir, out_dir, args.chunk_chars, args.max_sessions
            )
        )
        records.append(
            discover_codex_history(
                project_root, repo_slug, codex_dir, out_dir, args.chunk_chars, args.max_sessions
            )
        )
        records.append(
            discover_antigravity_history(
                project_root, repo_slug, ag_dirs, out_dir, args.chunk_chars, args.max_sessions
            )
        )

    write_sources_manifest(out_dir, records, args.no_history)

    total_chunks = sum(len(r.chunks) for r in records)
    total_redactions = sum(r.redactions for r in records)
    history_chunks = [
        c for r in records if r.kind in ("claude", "codex", "antigravity") for c in r.chunks
    ]
    print(
        f"ok: out={out_dir} files={total_chunks} history_chunks={len(history_chunks)} "
        f"redactions={total_redactions}"
    )
    return 0


def parse_args(argv: Iterable[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="gov-history.py",
        description=(
            "Read-only project inventory, git signal, and agent history extractor "
            "for /gov-backfill."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    disc = sub.add_parser(
        "discover", help="Extract inventory, git, .mz, and agent history digests."
    )
    disc.add_argument("project_root", help="Path to the project root.")
    disc.add_argument("--out", required=True, help="Output directory for markdown digests.")
    disc.add_argument(
        "--no-history",
        action="store_true",
        help="Skip external Claude Code, Codex, and Antigravity session history directories.",
    )
    disc.add_argument("--claude-dir", help="Override Claude projects directory.")
    disc.add_argument("--codex-dir", help="Override Codex sessions directory.")
    disc.add_argument(
        "--antigravity-dir",
        action="append",
        help="Override Antigravity brain directory (repeatable).",
    )
    disc.add_argument("--max-git-commits", type=int, default=300, help="Max git commits to scan.")
    disc.add_argument(
        "--chunk-chars",
        type=int,
        default=24000,
        help="Approximate max characters per history digest chunk.",
    )
    disc.add_argument(
        "--max-sessions",
        type=int,
        default=80,
        help="Max sessions to inspect per agent history provider.",
    )
    return parser.parse_args(list(argv))


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.command == "discover":
        return cmd_discover(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
