#!/usr/bin/env python3
"""Redact secrets and <private> blocks before verification output persists or forwards."""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

REDACTED = "[REDACTED]"

PRIVATE_BLOCK_RE = re.compile(r"<private>.*?</private>", re.DOTALL | re.IGNORECASE)
PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
AUTH_HEADER_RE = re.compile(
    r"(?i)(\bAuthorization\s*:\s*(?:Bearer|Basic|Token)\s+)(?!\[REDACTED\])([^\s'\"`,;]{8,})"
)
BEARER_RE = re.compile(r"(\bBearer\s+)(?!\[REDACTED\])([A-Za-z0-9._~+/=-]{16,})")
URL_CRED_RE = re.compile(r"(https?://[^/\s:@'\"]+:)(?!\[REDACTED\])([^@\s/'\"]+)(@)")
KV_SECRET_RE = re.compile(
    r"(?i)(\b[A-Za-z0-9_]*(?:api[_-]?key|secret(?:[_-]?key)?|access[_-]?token|"
    r"auth[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd|"
    r"private[_-]?key|bearer[_-]?token|credential(?:s)?))"
    r"(\s*[:=]\s*['\"]?)(?!\[REDACTED\]|\[redacted\])([^\s'\"`,;]{6,})(['\"]?)"
)

TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\b(?:sk|pk)_(?:live|test)_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bsk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}\b"),
)

ENV_SECRET_KEY_RE = re.compile(
    r"(?i)(?:^|_)(?:SECRET|TOKEN|PASSWORD|PASSWD|API_?KEY|PRIVATE_?KEY|CREDENTIAL|CREDENTIALS)(?:$|_)"
)
SAFE_ENV_VALUES = frozenset(
    {
        "true",
        "false",
        "none",
        "null",
        "optional",
        "required",
        "disabled",
        "enabled",
        "[REDACTED]",
        "[redacted]",
    }
)


def _env_secret_values(environ: Mapping[str, str]) -> list[str]:
    found: set[str] = set()
    for key, raw_value in environ.items():
        if not ENV_SECRET_KEY_RE.search(key):
            continue
        value = raw_value.strip()
        if len(value) < 8 or value.lower() in SAFE_ENV_VALUES:
            continue
        # Skip plain local filesystem paths without embedded credentials.
        if value.startswith("/") and "://" not in value and "=" not in value and "@" not in value:
            continue
        found.add(value)
    return sorted(found, key=len, reverse=True)


def redact_text(value: str, *, environ: Mapping[str, str] | None = None) -> str:
    if not value:
        return value
    env = os.environ if environ is None else environ
    cleaned = PRIVATE_BLOCK_RE.sub(REDACTED, value)
    cleaned = PEM_BLOCK_RE.sub(REDACTED, cleaned)
    cleaned = AUTH_HEADER_RE.sub(rf"\1{REDACTED}", cleaned)
    cleaned = BEARER_RE.sub(rf"\1{REDACTED}", cleaned)
    cleaned = URL_CRED_RE.sub(rf"\1{REDACTED}\3", cleaned)
    for pattern in TOKEN_PATTERNS:
        cleaned = pattern.sub(REDACTED, cleaned)
    cleaned = KV_SECRET_RE.sub(rf"\1\2{REDACTED}\4", cleaned)
    for secret in _env_secret_values(env):
        if secret in cleaned:
            cleaned = cleaned.replace(secret, REDACTED)
    return cleaned


def redact_bytes(raw: bytes, *, environ: Mapping[str, str] | None = None) -> bytes:
    if not raw:
        return raw
    decoded = raw.decode("utf-8", errors="surrogateescape")
    return redact_text(decoded, environ=environ).encode("utf-8", errors="surrogateescape")


def redact_file_inplace(path: Path, *, environ: Mapping[str, str] | None = None) -> None:
    if not path.is_file() or path.is_symlink():
        return
    raw = path.read_bytes()
    cleaned = redact_bytes(raw, environ=environ)
    if cleaned == raw:
        return
    mode = path.stat().st_mode & 0o777
    descriptor, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(cleaned)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, mode)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def main(argv: list[str] | None = None) -> int:
    arg_parser = argparse.ArgumentParser(description="Redact secrets from verification streams")
    arg_parser.add_argument("--in-place", nargs="*", type=Path)
    args = arg_parser.parse_args(argv)
    if args.in_place is not None:
        for target in args.in_place:
            redact_file_inplace(target)
        return 0
    raw = sys.stdin.buffer.read()
    sys.stdout.buffer.write(redact_bytes(raw))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
