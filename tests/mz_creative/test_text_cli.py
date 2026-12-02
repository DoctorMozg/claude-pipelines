import ast
from pathlib import Path

import pytest

from tests.mz_creative.conftest import SCRIPTS_DIR, TextChecks, WriteText

MODULES = {
    "text_checks.py",
    "text_prose.py",
    "text_metrics.py",
    "text_facts.py",
    "text_patterns.py",
    "text_scan.py",
    "text_voice.py",
}
# Stdlib names added after 3.10; the scripts must still run on a 3.10 python3.
POST_310_NAMES = {
    ("tomllib", None),
    ("typing", "Self"),
    ("typing", "NotRequired"),
    ("enum", "StrEnum"),
}


def post_310_uses(tree: ast.AST) -> list[str]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names if (alias.name, None) in POST_310_NAMES]
        elif isinstance(node, ast.ImportFrom) and node.module:
            if (node.module, None) in POST_310_NAMES:
                found.append(node.module)
            found += [
                f"{node.module}.{alias.name}"
                for alias in node.names
                if (node.module, alias.name) in POST_310_NAMES
            ]
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and (node.value.id, node.attr) in POST_310_NAMES
        ):
            found.append(f"{node.value.id}.{node.attr}")
    return found


class TestUsage:
    def test_no_arguments_is_a_usage_error(self, text_checks: TextChecks) -> None:
        result = text_checks()
        assert result.returncode == 2
        assert "usage:" in result.stderr

    def test_unknown_subcommand_is_a_usage_error(self, text_checks: TextChecks) -> None:
        result = text_checks("metrics", "doc.md")
        assert result.returncode == 2
        assert "usage:" in result.stderr

    def test_scan_needs_out(self, text_checks: TextChecks, write_text: WriteText) -> None:
        write_text("A plain sentence about the river.\n")
        result = text_checks("scan", "doc.md")
        assert result.returncode == 2
        assert "usage:" in result.stderr

    def test_copy_needs_against(self, text_checks: TextChecks, write_text: WriteText) -> None:
        write_text("A plain sentence about the river.\n")
        result = text_checks("copy", "doc.md")
        assert result.returncode == 2
        assert "usage:" in result.stderr


class TestInputErrors:
    @pytest.mark.parametrize(
        "args",
        [
            ("facts", "missing.md"),
            ("facts", "present.md", "missing.md"),
            ("scan", "missing.md", "--out", "f.json"),
            ("copy", "missing.md", "--against", "present.md"),
            ("profile", "--sample", "client=missing.md", "--out", "p.json"),
        ],
    )
    def test_missing_file_exits_2_with_one_stderr_line(
        self, text_checks: TextChecks, write_text: WriteText, args: tuple[str, ...]
    ) -> None:
        write_text("A plain sentence about the river.\n", "present.md")
        result = text_checks(*args)
        assert result.returncode == 2
        assert result.stderr.splitlines() == ["text_checks.py: cannot read missing.md"]

    def test_non_utf8_file_exits_2(self, text_checks: TextChecks, tmp_path: Path) -> None:
        (tmp_path / "bad.md").write_bytes(b"\xff\xfe\x00")
        result = text_checks("facts", "bad.md")
        assert result.returncode == 2
        assert result.stderr.splitlines() == ["text_checks.py: bad.md is not UTF-8 text"]

    def test_bad_sample_exits_2(self, text_checks: TextChecks) -> None:
        result = text_checks("profile", "--sample", "nope", "--out", "p.json")
        assert result.returncode == 2
        assert result.stderr.splitlines() == [
            "text_checks.py: bad --sample 'nope' (expected REGISTER=PATH)"
        ]

    def test_profile_unwritable_out_exits_2(
        self, text_checks: TextChecks, write_text: WriteText
    ) -> None:
        write_text("A plain sentence about the river.\n", "present.md")
        result = text_checks("profile", "--sample", "client=present.md", "--out", "nowhere/p.json")
        assert result.returncode == 2
        assert result.stderr.splitlines() == ["text_checks.py: cannot write nowhere/p.json"]

    def test_deeply_nested_baseline_exits_2_with_one_stderr_line(
        self, text_checks: TextChecks, write_text: WriteText
    ) -> None:
        write_text("A plain sentence about the river.\n", "present.md")
        write_text("[" * 100000, "base.json")
        result = text_checks("scan", "present.md", "--out", "f.json", "--baseline", "base.json")
        assert result.returncode == 2
        [line] = result.stderr.splitlines()
        assert line.startswith("text_checks.py: ")

    def test_unexpected_error_exits_2_not_1(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import text_checks as cli

        def crash(_args: object) -> int:
            raise ValueError("boom")

        monkeypatch.setattr(cli, "dispatch", crash)
        monkeypatch.setattr("sys.argv", ["text_checks.py", "facts", "any.md"])
        assert cli.main() == 2

    def test_empty_file_has_zero_units(
        self, text_checks: TextChecks, write_text: WriteText
    ) -> None:
        write_text("", "empty.md")
        result = text_checks("facts", "empty.md")
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[0].split(" (")[0] == "Units: 0"


class TestPortability:
    def test_every_module_ships(self) -> None:
        assert {path.name for path in SCRIPTS_DIR.glob("text_*.py")} >= MODULES

    @pytest.mark.parametrize("name", sorted(MODULES))
    def test_py310_syntax(self, name: str) -> None:
        source = (SCRIPTS_DIR / name).read_text(encoding="utf-8")
        # feature_version rejects `type` statements, PEP 695 generics and `except*`.
        tree = ast.parse(source, filename=name, feature_version=(3, 10))
        assert post_310_uses(tree) == []
