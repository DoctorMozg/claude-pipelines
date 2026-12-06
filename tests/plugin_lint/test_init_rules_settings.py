import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict

import pytest

from .conftest import PLUGINS_DIR


class CommandHook(TypedDict):
    type: str
    command: str
    shell: NotRequired[str]
    timeout: NotRequired[int]


class SettingsPlan(TypedDict, total=False):
    add: object
    remove: object
    legacy_stop_hook: CommandHook


@dataclass(frozen=True)
class SettingsRecipe:
    path: Path
    fragment: Path
    script: str
    managed: object
    legacy_hook: CommandHook

    def apply(self, plan: SettingsPlan) -> subprocess.CompletedProcess[str]:
        self.fragment.write_text(json.dumps(plan), encoding="utf-8")
        return subprocess.run(
            ["bash", "-c", self.script, "init-rules", str(self.path), str(self.fragment)],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def read(self) -> object:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def write(self, settings: object) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(settings), encoding="utf-8")


@pytest.fixture
def recipe(tmp_path: Path) -> SettingsRecipe:
    if shutil.which("jq") is None:
        pytest.skip("jq is not available")

    phase = PLUGINS_DIR / "mz-rules/skills/init-rules/phases/enforce.md"
    text = phase.read_text(encoding="utf-8")
    managed, legacy = re.findall(r"```json\n(.*?)\n```", text, re.DOTALL)
    [shell] = re.findall(r"```bash\n(.*?)\n```", text, re.DOTALL)
    _, _, script = shell.split("\n", maxsplit=2)
    return SettingsRecipe(
        path=tmp_path / "project config/settings.local.json",
        fragment=tmp_path / "approved plan.json",
        script='F="$1"\nFRAG="$2"\n' + script,
        managed=json.loads(managed),
        legacy_hook=json.loads(legacy),
    )


def test_fresh_install_has_no_stop_hook_and_is_idempotent(recipe: SettingsRecipe) -> None:
    result = recipe.apply({"add": recipe.managed})
    assert result.returncode == 0, result.stderr
    initial = recipe.path.read_bytes()
    assert recipe.read() == recipe.managed
    assert "hooks" not in json.loads(initial)

    result = recipe.apply({"add": recipe.managed})
    assert result.returncode == 0, result.stderr
    assert recipe.path.read_bytes() == initial


def test_rerun_retires_only_the_shipped_hook(recipe: SettingsRecipe) -> None:
    # The digest is from the v0.74.0 release, so a changed legacy matcher fails this test.
    legacy = json.dumps(recipe.legacy_hook, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(legacy).hexdigest() == (
        "ec92a68d5a83e155ff09f51ba14c78bf4addca99e83daf6817e4849b8abd146e"
    )
    sibling = {"type": "command", "command": "example-check"}
    customized = {**recipe.legacy_hook, "timeout": 60}
    scoped = {"matcher": "example", "hooks": [recipe.legacy_hook]}
    session_start = [{"hooks": [sibling]}]
    result_settings = {
        "attribution": {"commit": "Keep attribution"},
        "hooks": {
            "Stop": [{"hooks": [sibling, customized]}, scoped],
            "SessionStart": session_start,
        },
        "permissions": {"deny": ["Read(./private.txt)"]},
    }
    recipe.write(
        {
            **result_settings,
            "hooks": {
                "SessionStart": session_start,
                "Stop": [
                    {"hooks": [recipe.legacy_hook]},
                    {"hooks": [recipe.legacy_hook, sibling, customized]},
                    scoped,
                ],
            },
        }
    )
    result = recipe.apply(
        {
            "add": {"permissions": {"ask": ["Bash(git push *)"]}},
            "legacy_stop_hook": recipe.legacy_hook,
        }
    )
    assert result.returncode == 0, result.stderr
    assert recipe.read() == {
        **result_settings,
        "permissions": {"ask": ["Bash(git push *)"], "deny": ["Read(./private.txt)"]},
    }


def test_uninstall_removes_only_approved_entries(recipe: SettingsRecipe) -> None:
    recipe.write(
        {
            "attribution": {"commit": "", "pr": ""},
            "permissions": {"ask": ["Bash(git push *)"], "deny": ["Read(./.env)"]},
            "hooks": {"Stop": [{"hooks": [recipe.legacy_hook]}]},
        }
    )
    result = recipe.apply(
        {
            "remove": {"attribution": {"commit": "", "pr": ""}},
            "legacy_stop_hook": recipe.legacy_hook,
        }
    )
    assert result.returncode == 0, result.stderr
    assert recipe.read() == {"permissions": {"ask": ["Bash(git push *)"], "deny": ["Read(./.env)"]}}


def test_invalid_settings_are_preserved(recipe: SettingsRecipe) -> None:
    recipe.write({})
    original = b"{}\n{}\n"
    recipe.path.write_bytes(original)
    result = recipe.apply({"add": recipe.managed})
    assert result.returncode != 0
    assert "expected one settings object" in result.stderr
    assert recipe.path.read_bytes() == original
