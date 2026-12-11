import json
from pathlib import Path

import pytest

from mozg_pipelines.antigravity import main
from mozg_pipelines.antigravity_install import (
    AntigravityConflictError,
    AntigravityInstaller,
)
from mozg_pipelines.antigravity_rendering import render_antigravity_package
from mozg_pipelines.inventory import (
    build_antigravity_package_spec,
    discover_packages,
    load_migration_plan,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PLAN_PATH = REPO_ROOT / "data/antigravity_migration.toml"


def _render_one(name: str, dest: Path) -> Path:
    plan = load_migration_plan(PLAN_PATH)
    by_name = {pkg.plan.name: pkg for pkg in discover_packages(plan, REPO_ROOT)}
    render_antigravity_package(build_antigravity_package_spec(by_name[name], REPO_ROOT, dest))
    return dest


def test_install_idempotent_conflict_and_uninstall(tmp_path: Path) -> None:
    home = tmp_path / "agy-home"
    rendered = _render_one("mz-funny", tmp_path / "staged/mz-funny")
    installer = AntigravityInstaller(home)

    first = installer.install(rendered)
    assert first.changed is True
    assert first.name == "mz-funny"
    assert (home / "plugins/mz-funny/plugin.json").is_file()

    # Idempotent reinstall.
    second = installer.install(rendered)
    assert second.changed is False

    # External modification triggers conflict on reinstall or uninstall.
    (home / "plugins/mz-funny/tampered.txt").write_text("edited\n", encoding="utf-8")
    assert installer.status()["mz-funny"]["intact"] is False
    with pytest.raises(AntigravityConflictError, match="modified externally"):
        installer.install(rendered)
    with pytest.raises(AntigravityConflictError, match="modified externally"):
        installer.uninstall("mz-funny")

    # Restore integrity and cleanly uninstall.
    (home / "plugins/mz-funny/tampered.txt").unlink()
    assert installer.status()["mz-funny"]["intact"] is True
    assert installer.uninstall("mz-funny") is True
    assert not (home / "plugins/mz-funny").exists()
    assert installer.uninstall("mz-funny") is False


def test_refuses_unmanaged_existing_plugin_dir(tmp_path: Path) -> None:
    home = tmp_path / "agy-home"
    (home / "plugins/mz-funny").mkdir(parents=True)
    (home / "plugins/mz-funny/plugin.json").write_text('{"name":"mz-funny"}\n', encoding="utf-8")
    rendered = _render_one("mz-funny", tmp_path / "staged/mz-funny")

    installer = AntigravityInstaller(home)
    with pytest.raises(AntigravityConflictError, match="without managed ownership"):
        installer.install(rendered)


def test_prune_skills_json_preserves_unrelated_entries(tmp_path: Path) -> None:
    home = tmp_path / "agy-home"
    home.mkdir(parents=True)
    skills_json = home / "skills.json"
    base = "/home/user/.claude/plugins/marketplaces/mozg-pipelines/plugins"
    skills_json.write_text(
        json.dumps(
            {
                "entries": [
                    {"path": "/home/user/.claude/skills", "exclude": [".trash"]},
                    {"path": f"{base}/mz-funny/skills"},
                    {"path": f"{base}/mz-orchestrate/skills"},
                    {"path": "/home/user/.claude/plugins/marketplaces/impeccable/.gemini/skills"},
                ]
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    installer = AntigravityInstaller(home)
    rendered = _render_one("mz-funny", tmp_path / "staged/mz-funny")
    installer.install(rendered)

    removed = installer.prune_skills_json(["mz-funny"])
    assert removed == (
        "/home/user/.claude/plugins/marketplaces/mozg-pipelines/plugins/mz-funny/skills",
    )
    remaining = json.loads(skills_json.read_text(encoding="utf-8"))["entries"]
    paths = [entry["path"] for entry in remaining]
    assert "/home/user/.claude/skills" in paths
    assert "/home/user/.claude/plugins/marketplaces/impeccable/.gemini/skills" in paths
    # Unmanaged/blocked plugin entry wasn't in the pruned set.
    assert (
        "/home/user/.claude/plugins/marketplaces/mozg-pipelines/plugins/mz-orchestrate/skills"
        in paths
    )


def test_cli_render_install_doctor_uninstall_smoke(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "agy-home"
    out_dir = tmp_path / "rendered"

    assert (
        main(
            [
                "--antigravity-home",
                str(home),
                "render",
                "mz-funny",
                "--repo",
                str(REPO_ROOT),
                "--output",
                str(out_dir / "mz-funny"),
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert main(["--antigravity-home", str(home), "install", str(out_dir / "mz-funny")]) == 0
    capsys.readouterr()

    assert main(["--antigravity-home", str(home), "doctor"]) == 0
    doctor_payload = json.loads(capsys.readouterr().out)
    assert doctor_payload["healthy"] is True
    assert doctor_payload["installed"]["mz-funny"]["intact"] is True

    assert main(["--antigravity-home", str(home), "uninstall", "--all"]) == 0
    uninstall_payload = json.loads(capsys.readouterr().out)
    assert uninstall_payload["removed"] == {"mz-funny": True}
