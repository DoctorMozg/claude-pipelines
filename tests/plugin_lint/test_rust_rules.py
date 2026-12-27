import re
from fnmatch import fnmatchcase

import pytest

from .conftest import PLUGINS_DIR

INIT_RULES = PLUGINS_DIR / "mz-rules/skills/init-rules"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (["Cargo.toml"], {"rust-conventions.md"}),
        (["lib.rs"], {"rust-conventions.md"}),
        (["Cargo.toml", "pyproject.toml"], {"rust-conventions.md", "python-conventions.md"}),
        (["pyproject.toml"], {"python-conventions.md"}),
    ],
)
def test_language_conventions(files: list[str], expected: set[str]) -> None:
    instructions = (INIT_RULES / "phases/run.md").read_text()
    detection, selection = instructions.split("## Step 3: Select rules")
    tags = {
        tag
        for signals, tag in re.findall(r"^\| ([^|]+)\| `(\w+)`", detection, re.M)
        if any(
            fnmatchcase(name, pattern)
            for pattern in re.findall(r"`([^`]+)`", signals)
            for name in files
        )
    }
    rules = re.findall(r"^\| `(\w+)` detected +\| `([\w-]+-conventions.md)`", selection, re.M)
    selected = {rule for tag, rule in rules if tag in tags}
    assert selected == expected
    for rule in selected:
        assert (INIT_RULES / "rules" / rule).is_file()
