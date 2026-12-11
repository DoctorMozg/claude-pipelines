"""Render, validate, and install canonical mozg-pipelines plugins for Antigravity.

Examples (from the repository):
  PYTHONPATH=src python -m mozg_pipelines.antigravity render --all --output /tmp/agy-plugins
  PYTHONPATH=src python -m mozg_pipelines.antigravity validate --all
  PYTHONPATH=src python -m mozg_pipelines.antigravity install --all --prune-skills-json
  PYTHONPATH=src python -m mozg_pipelines.antigravity doctor
  PYTHONPATH=src python -m mozg_pipelines.antigravity uninstall --all
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from mozg_pipelines.antigravity_install import (
    AntigravityInstaller,
    AntigravityInstallError,
    agy_version,
    validate_with_agy,
)
from mozg_pipelines.antigravity_rendering import render_antigravity_package
from mozg_pipelines.inventory import (
    PackageInventory,
    build_antigravity_package_spec,
    discover_packages,
    load_migration_plan,
)
from mozg_pipelines.models import PackageDisposition

LOGGER = logging.getLogger(__name__)
DEFAULT_PLAN = "data/antigravity_migration.toml"


def _emit(value: object) -> None:
    print(json.dumps(value, indent=2, default=str))


def _load_target_packages(
    repository: Path, plugin_name: str | None, *, all_plugins: bool
) -> list[PackageInventory]:
    plan = load_migration_plan(repository / DEFAULT_PLAN)
    packages = discover_packages(plan, repository)
    if all_plugins:
        return [pkg for pkg in packages if pkg.plan.disposition is not PackageDisposition.BLOCKED]
    matched = next((pkg for pkg in packages if pkg.plan.name == plugin_name), None)
    if matched is None:
        raise ValueError(f"Unknown canonical plugin: {plugin_name}")
    return [matched]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--antigravity-home",
        type=Path,
        default=Path(
            os.environ.get("ANTIGRAVITY_CONFIG_DIR", str(Path.home() / ".gemini" / "config"))
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)

    render_cmd = commands.add_parser("render", help="Render one or all Antigravity plugins")
    render_cmd.add_argument("plugin", nargs="?", help="Canonical plugin name")
    render_cmd.add_argument("--all", action="store_true", help="Render all non-blocked plugins")
    render_cmd.add_argument("--repo", type=Path, default=Path.cwd())
    render_cmd.add_argument("--output", type=Path, required=True)
    render_cmd.add_argument(
        "--validate-agy", action="store_true", help="Run agy plugin validate --strict on output"
    )

    validate_cmd = commands.add_parser("validate", help="Validate rendered plugin(s) with agy")
    validate_cmd.add_argument("package", nargs="?", type=Path, help="Rendered plugin directory")
    validate_cmd.add_argument("--all", action="store_true", help="Render and validate all plugins")
    validate_cmd.add_argument("--repo", type=Path, default=Path.cwd())
    validate_cmd.add_argument("--no-strict", action="store_true", help="Allow warnings")

    install_cmd = commands.add_parser("install", help="Install rendered plugin(s) into Antigravity")
    install_cmd.add_argument("package", nargs="?", type=Path, help="Rendered plugin directory")
    install_cmd.add_argument(
        "--all", action="store_true", help="Render and install all non-blocked plugins from --repo"
    )
    install_cmd.add_argument("--repo", type=Path, default=Path.cwd())
    install_cmd.add_argument(
        "--prune-skills-json",
        action="store_true",
        help="Remove duplicate raw mozg-pipelines entries from skills.json",
    )

    uninstall_cmd = commands.add_parser("uninstall", help="Uninstall managed plugin(s)")
    uninstall_cmd.add_argument("plugin", nargs="?", help="Plugin name")
    uninstall_cmd.add_argument("--all", action="store_true", help="Uninstall all managed plugins")

    doctor_cmd = commands.add_parser("doctor", help="Inspect Antigravity plugin installation state")
    doctor_cmd.add_argument("--repo", type=Path, default=Path.cwd())

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    home = args.antigravity_home.expanduser().resolve()
    installer = AntigravityInstaller(home)

    try:
        if args.command == "render":
            if bool(args.all) == bool(args.plugin):
                parser.error("render requires either a plugin name or --all")
            repository = args.repo.resolve()
            targets = _load_target_packages(repository, args.plugin, all_plugins=args.all)
            output_root = args.output.resolve()
            results: list[dict[str, object]] = []
            all_valid = True
            for pkg in targets:
                dest = output_root / pkg.plan.name if args.all else output_root
                rendered = render_antigravity_package(
                    build_antigravity_package_spec(pkg, repository, dest)
                )
                entry: dict[str, object] = {
                    "plugin": pkg.plan.name,
                    "package": rendered.package_root,
                    "skills": len(rendered.skill_paths),
                    "agents": len(rendered.agent_paths),
                    "hooks": list(rendered.hook_paths),
                }
                if args.validate_agy:
                    check = validate_with_agy(rendered.package_root, strict=True)
                    entry["agy_validation"] = asdict(check)
                    all_valid = all_valid and check.passed
                results.append(entry)
            _emit({"rendered": results})
            return 0 if all_valid else 1

        if args.command == "validate":
            if bool(args.all) == bool(args.package):
                parser.error("validate requires either a package path or --all")
            strict = not args.no_strict
            if args.all:
                repository = args.repo.resolve()
                targets = _load_target_packages(repository, None, all_plugins=True)
                checks: list[dict[str, object]] = []
                all_passed = True
                with tempfile.TemporaryDirectory(prefix="agy-validate-") as tmp:
                    tmp_root = Path(tmp)
                    for pkg in targets:
                        dest = tmp_root / pkg.plan.name
                        render_antigravity_package(
                            build_antigravity_package_spec(pkg, repository, dest)
                        )
                        check = validate_with_agy(dest, strict=strict)
                        checks.append({"plugin": pkg.plan.name, **asdict(check)})
                        all_passed = all_passed and check.passed
                _emit({"agy_version": agy_version(), "results": checks})
                return 0 if all_passed else 1
            check = validate_with_agy(args.package.resolve(), strict=strict)
            _emit({"agy_version": agy_version(), "result": asdict(check)})
            return 0 if check.passed else 1

        if args.command == "install":
            if bool(args.all) == bool(args.package):
                parser.error("install requires either a package path or --all")
            installed: list[dict[str, object]] = []
            installed_names: list[str] = []
            if args.all:
                repository = args.repo.resolve()
                targets = _load_target_packages(repository, None, all_plugins=True)
                with tempfile.TemporaryDirectory(prefix="agy-install-") as tmp:
                    tmp_root = Path(tmp)
                    for pkg in targets:
                        dest = tmp_root / pkg.plan.name
                        render_antigravity_package(
                            build_antigravity_package_spec(pkg, repository, dest)
                        )
                        res = installer.install(dest)
                        installed.append(asdict(res))
                        installed_names.append(res.name)
            else:
                res = installer.install(args.package.resolve())
                installed.append(asdict(res))
                installed_names.append(res.name)

            pruned: tuple[str, ...] = ()
            if args.prune_skills_json:
                pruned = installer.prune_skills_json(installed_names)
            _emit({"installed": installed, "pruned_skills_json": list(pruned)})
            return 0

        if args.command == "uninstall":
            if bool(args.all) == bool(args.plugin):
                parser.error("uninstall requires either a plugin name or --all")
            names = sorted(installer.status().keys()) if args.all else [args.plugin]
            removed = {name: installer.uninstall(name) for name in names}
            _emit({"removed": removed})
            return 0

        # doctor
        status = installer.status()
        legacy = list(installer.legacy_skills_json_entries())
        intact = all(info["intact"] for info in status.values())
        _emit(
            {
                "agy_version": agy_version(),
                "antigravity_home": home,
                "installed": status,
                "legacy_skills_json_entries": legacy,
                "healthy": intact and not legacy,
            }
        )
        return 0 if intact else 1
    except (AntigravityInstallError, OSError, RuntimeError, ValueError) as error:
        LOGGER.error("Antigravity %s failed: %s", args.command, error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
