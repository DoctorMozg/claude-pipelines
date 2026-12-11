"""Atomically install, validate, and manage rendered Antigravity plugin bundles."""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from mozg_pipelines.manifest import ManifestLoadError, load_antigravity_manifest

logger = logging.getLogger(__name__)
_NAME = re.compile(r"[a-z0-9][a-z0-9-]*\Z")
_LEGACY_SKILLS_ENTRY = re.compile(r"/plugins/(?P<name>mz-[a-z0-9-]+)/skills/?\Z")


class AntigravityInstallError(RuntimeError):
    """The Antigravity plugin installer refused a change or could not commit it."""


class AntigravityConflictError(AntigravityInstallError):
    """Target plugin directory exists without managed ownership or was externally modified."""


@dataclass(frozen=True)
class AntigravityInstallResult:
    name: str
    version: str
    changed: bool
    plugin_dir: Path
    digest: str


@dataclass(frozen=True)
class AgyValidationResult:
    available: bool
    passed: bool
    package_root: Path
    findings: tuple[dict[str, object], ...] = ()
    error: str | None = None


class InstalledPluginInfo(TypedDict):
    version: str
    digest: str
    plugin_dir: str
    intact: bool


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: str
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    plugin_dir: str


def _encode(value: object) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()


def _atomic_write(path: Path, content: bytes) -> None:
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _read_json_object(path: Path) -> dict[str, JsonValue]:
    if path.is_symlink():
        raise AntigravityInstallError(f"Refusing symlink JSON file: {path}")
    try:
        value: JsonValue = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AntigravityInstallError(f"Cannot read JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise AntigravityInstallError(f"JSON must contain an object: {path}")
    return value


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise AntigravityInstallError(f"Rendered plugin contains symlink: {path}")
        if path.is_file():
            digest.update(
                _encode(
                    [
                        path.relative_to(root).as_posix(),
                        path.stat().st_mode & 0o777,
                        hashlib.sha256(path.read_bytes()).hexdigest(),
                    ]
                )
            )
        elif not path.is_dir():
            raise AntigravityInstallError(f"Rendered plugin contains special file: {path}")
    return digest.hexdigest()


def agy_version() -> str | None:
    if shutil.which("agy") is None:
        return None
    try:
        proc = subprocess.run(
            ["agy", "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    version = proc.stdout.strip()
    return version or None


def validate_with_agy(package_root: Path, *, strict: bool = True) -> AgyValidationResult:
    resolved = package_root.resolve()
    if shutil.which("agy") is None:
        return AgyValidationResult(
            available=False,
            passed=False,
            package_root=resolved,
            error="agy CLI not found on PATH",
        )
    cmd = ["agy", "plugin", "validate", "--json"]
    if strict:
        cmd.append("--strict")
    cmd.append(str(resolved))
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return AgyValidationResult(
            available=True,
            passed=False,
            package_root=resolved,
            error=str(exc),
        )
    findings: tuple[dict[str, object], ...] = ()
    error_message: str | None = None
    if proc.stdout.strip():
        try:
            payload: object = json.loads(proc.stdout)
            if isinstance(payload, dict) and isinstance(payload.get("findings"), list):
                findings = tuple(item for item in payload["findings"] if isinstance(item, dict))
        except json.JSONDecodeError as exc:
            error_message = f"Invalid agy validate JSON output: {exc}"
    if proc.returncode != 0 and error_message is None:
        error_message = proc.stderr.strip() or f"agy plugin validate exited {proc.returncode}"
    return AgyValidationResult(
        available=True,
        passed=proc.returncode == 0 and error_message is None,
        package_root=resolved,
        findings=findings,
        error=error_message,
    )


class AntigravityInstaller:
    def __init__(self, antigravity_home: Path) -> None:
        self.antigravity_home = antigravity_home.expanduser().resolve()
        self.plugins_dir = self.antigravity_home / "plugins"
        self.state_dir = self.antigravity_home / "mozg-plugins"
        self.registry_path = self.state_dir / "registry.json"
        self.skills_json_path = self.antigravity_home / "skills.json"

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        if self.state_dir.is_symlink() or self.plugins_dir.is_symlink():
            raise AntigravityInstallError("Refusing symlink Antigravity plugin or state directory")
        lock = self.state_dir / "install.lock"
        if lock.is_symlink():
            raise AntigravityInstallError("Refusing symlink installation lock")
        with lock.open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            yield

    def _registry(self) -> dict[str, _Record]:
        if not self.registry_path.exists():
            return {}
        try:
            raw = _read_json_object(self.registry_path)
            if any(not _NAME.fullmatch(name) for name in raw):
                raise AntigravityInstallError("Invalid plugin name in Antigravity registry")
            return {name: _Record.model_validate(value) for name, value in raw.items()}
        except ValidationError as exc:
            raise AntigravityInstallError(f"Invalid Antigravity registry: {exc}") from exc

    def _write_registry(self, records: dict[str, _Record]) -> None:
        _atomic_write(
            self.registry_path,
            _encode({name: rec.model_dump() for name, rec in sorted(records.items())}),
        )

    def install(self, package_root: Path) -> AntigravityInstallResult:
        source = package_root.resolve()
        manifest_path = source / "plugin.json"
        try:
            manifest = load_antigravity_manifest(manifest_path)
        except ManifestLoadError as exc:
            raise AntigravityInstallError(str(exc)) from exc

        name = manifest.name
        if not _NAME.fullmatch(name):
            raise AntigravityInstallError(f"Invalid Antigravity plugin name: {name!r}")
        version = manifest.version or "0.0.0"
        digest = _tree_digest(source)

        with self._locked():
            records = self._registry()
            target = self.plugins_dir / name
            if target.is_symlink():
                raise AntigravityConflictError(f"Refusing symlink plugin destination: {target}")
            previous = records.get(name)

            if target.exists():
                if previous is None:
                    raise AntigravityConflictError(
                        f"Plugin directory already exists without managed ownership: {target}"
                    )
                if not target.is_dir() or _tree_digest(target) != previous.digest:
                    raise AntigravityConflictError(
                        f"Managed plugin {name} was modified externally; refusing overwrite"
                    )
                if previous.digest == digest and previous.version == version:
                    return AntigravityInstallResult(
                        name=name,
                        version=version,
                        changed=False,
                        plugin_dir=target,
                        digest=digest,
                    )

            with tempfile.TemporaryDirectory(
                dir=self.plugins_dir, prefix=f".install-{name}-"
            ) as tmp:
                staged = Path(tmp) / name
                shutil.copytree(source, staged)
                if _tree_digest(staged) != digest:
                    raise AntigravityInstallError(
                        f"Rendered plugin {name} changed during installation; retry"
                    )
                backup: Path | None = None
                if target.exists():
                    backup = Path(tmp) / f"{name}.backup"
                    target.rename(backup)
                try:
                    staged.rename(target)
                    records[name] = _Record(
                        version=version,
                        digest=digest,
                        plugin_dir=str(target),
                    )
                    self._write_registry(records)
                except OSError as exc:
                    if target.exists():
                        shutil.rmtree(target, ignore_errors=True)
                    if backup is not None and backup.exists():
                        backup.rename(target)
                    raise AntigravityInstallError(
                        f"Cannot install Antigravity plugin {name}: {exc}"
                    ) from exc

            logger.info("Installed Antigravity plugin %s (%s) to %s", name, version, target)
            return AntigravityInstallResult(
                name=name,
                version=version,
                changed=True,
                plugin_dir=target,
                digest=digest,
            )

    def uninstall(self, name: str) -> bool:
        if not _NAME.fullmatch(name):
            raise AntigravityInstallError(f"Invalid Antigravity plugin name: {name!r}")
        if not self.registry_path.exists():
            return False
        with self._locked():
            records = self._registry()
            record = records.get(name)
            if record is None:
                return False
            target = self.plugins_dir / name
            if target.is_symlink():
                raise AntigravityConflictError(f"Refusing symlink plugin destination: {target}")
            if target.exists():
                if not target.is_dir() or _tree_digest(target) != record.digest:
                    raise AntigravityConflictError(
                        f"Managed plugin {name} was modified externally; remove it manually"
                    )
                shutil.rmtree(target)
            del records[name]
            self._write_registry(records)
            logger.info("Uninstalled Antigravity plugin %s", name)
            return True

    def legacy_skills_json_entries(
        self, plugin_names: Iterable[str] | None = None
    ) -> tuple[str, ...]:
        if not self.skills_json_path.is_file():
            return ()
        data = _read_json_object(self.skills_json_path)
        entries = data.get("entries")
        if not isinstance(entries, list):
            return ()
        allowed = set(plugin_names) if plugin_names is not None else None
        matched: list[str] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            path_value = entry.get("path")
            if not isinstance(path_value, str):
                continue
            match = _LEGACY_SKILLS_ENTRY.search(path_value)
            if match is None:
                continue
            if allowed is None or match.group("name") in allowed:
                matched.append(path_value)
        return tuple(matched)

    def prune_skills_json(self, plugin_names: Iterable[str] | None = None) -> tuple[str, ...]:
        if not self.skills_json_path.is_file():
            return ()
        with self._locked():
            data = _read_json_object(self.skills_json_path)
            entries = data.get("entries")
            if not isinstance(entries, list):
                return ()
            target_names = (
                set(plugin_names) if plugin_names is not None else set(self._registry().keys())
            )
            kept: list[JsonValue] = []
            removed: list[str] = []
            for entry in entries:
                if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                    path_str = entry["path"]
                    assert isinstance(path_str, str)
                    match = _LEGACY_SKILLS_ENTRY.search(path_str)
                    if match is not None and match.group("name") in target_names:
                        removed.append(path_str)
                        continue
                kept.append(entry)
            if removed:
                updated = dict(data)
                updated["entries"] = kept
                _atomic_write(self.skills_json_path, _encode(updated))
            return tuple(removed)

    def status(self) -> dict[str, InstalledPluginInfo]:
        result: dict[str, InstalledPluginInfo] = {}
        for name, record in self._registry().items():
            target = Path(record.plugin_dir)
            intact = False
            if target.is_dir() and not target.is_symlink():
                try:
                    intact = _tree_digest(target) == record.digest
                except AntigravityInstallError:
                    intact = False
            result[name] = InstalledPluginInfo(
                version=record.version,
                digest=record.digest,
                plugin_dir=record.plugin_dir,
                intact=intact,
            )
        return result
