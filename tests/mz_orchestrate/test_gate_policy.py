from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import ClassVar, cast

import pytest

from tests.mz_orchestrate.test_execution import Execution, Json, Object, Unit
from tests.mz_orchestrate.test_execution import execution as execution_fixture

execution = execution_fixture

SCRIPTS = Path(__file__).resolve().parents[2] / "plugins/mz-orchestrate/scripts"


def decide(execution: Execution, **request: Json) -> Object:
    path = execution.request("gate-request", request)
    return cast(Object, execution.run("gate-policy", "--request", path))


def amendments(execution: Execution) -> list[Object]:
    return cast(list[Object], execution.state().get("amendments", []))


def auto_log(execution: Execution) -> list[Object]:
    return cast(list[Object], execution.state().get("auto_decisions", []))


class TestReplanOwnsOnly:
    base: ClassVar[Object] = {
        "kind": "replan_owns_only",
        "added_paths": ["src/a/extra.py"],
        "lint_ok": True,
        "review_critical": 0,
    }

    def test_an_owns_only_replan_is_approved_and_logged(self, execution: Execution) -> None:
        out = decide(execution, **self.base)
        assert (out["decision"], out["rule"]) == ("auto", "replan_owns_only")
        assert out["action"] == "approve_replan"
        assert auto_log(execution)[0]["rule"] == "replan_owns_only"

    @pytest.mark.parametrize(
        "change",
        [
            {"units_added": 1},
            {"units_removed": 1},
            {"depends_on_added": 1},
            {"owns_removed": 1},
            {"provider_changed": True},
            {"size_grown": True},
            {"lint_ok": False},
            {"review_critical": 1},
        ],
    )
    def test_anything_beyond_owns_additions_asks(
        self, execution: Execution, change: Object
    ) -> None:
        out = decide(execution, **(self.base | change))
        assert out["decision"] == "ask"
        assert auto_log(execution) == []

    def test_a_replan_that_adds_no_path_is_invalid(self, execution: Execution) -> None:
        path = execution.request("bad", self.base | {"added_paths": []})
        execution.run("gate-policy", "--request", path, code=2)


class TestOwnsExtension:
    @pytest.fixture(autouse=True)
    def units(self, execution: Execution) -> None:
        execution.unit("A_Unit")
        execution.unit("B_Unit")

    def extend(self, execution: Execution, *paths: str, **facts: Json) -> Object:
        return decide(
            execution,
            kind="owns_extension",
            unit="A_Unit",
            paths=list(paths),
            verify_green=True,
            revision="rev1",
            **facts,
        )

    @pytest.mark.parametrize(
        "path",
        [
            "tests/test_a.py",
            "src/a/widget_test.go",
            "src/a/__snapshots__/widget.snap",
            "web/fixtures/users.json",
            "internal/testdata/in.txt",
            "app/golden/out.golden",
        ],
    )
    def test_test_fixture_and_snapshot_paths_are_granted(
        self, execution: Execution, path: str
    ) -> None:
        out = self.extend(execution, path)
        assert (out["decision"], out["action"]) == ("auto", "extend_owns")
        assert cast(Object, out["owns_patch"])["owns"] == ["src/A_Unit/*", path]

    def test_the_grant_is_recorded_as_an_amendment(self, execution: Execution) -> None:
        self.extend(execution, "tests/test_a.py")
        (amendment,) = amendments(execution)
        assert amendment["affected_unit"] == "A_Unit"
        assert amendment["paths"] == ["tests/test_a.py"]
        assert amendment["approval"] == "auto:owns_extension"
        assert auto_log(execution)[0]["amendment"] == amendment["id"]

    @pytest.mark.parametrize(
        "path",
        [
            "src/a/widget.py",
            "tests/data/blob.png",
            "tests/migrations/0002_add.py",
            "tests/fixtures/uv.lock",
            "../outside/tests/test_x.py",
            "/etc/tests/test_x.py",
            "tests/*",
        ],
    )
    def test_other_paths_ask(self, execution: Execution, path: str) -> None:
        assert self.extend(execution, "tests/test_a.py", path)["decision"] == "ask"
        assert amendments(execution) == []

    def test_a_mixed_request_asks_as_a_whole(self, execution: Execution) -> None:
        assert self.extend(execution, "tests/test_a.py", "src/a/real.py")["decision"] == "ask"

    def test_red_verify_asks(self, execution: Execution) -> None:
        out = decide(
            execution,
            kind="owns_extension",
            unit="A_Unit",
            paths=["tests/test_a.py"],
            verify_green=False,
        )
        assert out["decision"] == "ask"

    def test_a_path_another_unmerged_unit_owns_asks(self, execution: Execution) -> None:
        execution.unit("C_Unit")["owns"] = ["tests/shared/*"]
        execution.write_dag()
        assert self.extend(execution, "tests/shared/test_x.py")["decision"] == "ask"

    def test_a_merged_owner_no_longer_blocks(self, execution: Execution) -> None:
        owner = execution.unit("C_Unit")
        owner["owns"] = ["tests/shared/*"]
        owner["status"] = "merged"
        execution.write_dag()
        assert self.extend(execution, "tests/shared/test_x.py")["decision"] == "auto"


class TestTestReviewCap:
    def cap(self, execution: Execution, kinds: list[str], **facts: Json) -> Object:
        findings: list[Json] = [{"severity": "major", "kind": kind} for kind in kinds]
        return decide(
            execution, kind="test_review_cap", unit="A_Unit", open_findings=findings, **facts
        )

    def test_first_cap_with_only_coverage_findings_retries(self, execution: Execution) -> None:
        out = self.cap(execution, ["test_coverage", "test_coverage"])
        assert (out["decision"], out["action"]) == ("auto", "retry_test_review")

    def test_the_second_cap_for_the_unit_asks(self, execution: Execution) -> None:
        assert self.cap(execution, ["test_coverage"])["decision"] == "auto"
        assert self.cap(execution, ["test_coverage"])["decision"] == "ask"

    def test_another_unit_still_gets_its_first_retry(self, execution: Execution) -> None:
        self.cap(execution, ["test_coverage"])
        other = decide(
            execution,
            kind="test_review_cap",
            unit="B_Unit",
            open_findings=[{"severity": "major", "kind": "test_coverage"}],
        )
        assert other["decision"] == "auto"

    def test_a_production_finding_asks(self, execution: Execution) -> None:
        assert self.cap(execution, ["test_coverage", "production"])["decision"] == "ask"

    def test_a_spent_coverage_cap_asks(self, execution: Execution) -> None:
        assert self.cap(execution, ["test_coverage"], coverage_cap_hit=True)["decision"] == "ask"


class TestNarrowRepair:
    base: ClassVar[Object] = {
        "kind": "narrow_repair",
        "unit": "A_Unit",
        "attempt": 3,
        "blocking_files": ["src/A_Unit/core.py"],
        "critical_recurring": False,
    }

    @pytest.fixture(autouse=True)
    def unit(self, execution: Execution) -> Unit:
        return execution.unit("A_Unit")

    def test_a_narrow_repair_gets_one_extra_attempt(self, execution: Execution) -> None:
        out = decide(execution, **self.base)
        assert (out["decision"], out["action"]) == ("auto", "approve_extra_repair")
        assert out["approved_repair_reason"] == "auto:narrow_repair"

    def test_the_unit_gets_only_one_extra_repair(self, execution: Execution) -> None:
        decide(execution, **self.base)
        assert decide(execution, **self.base)["decision"] == "ask"

    @pytest.mark.parametrize(
        "change",
        [
            {"attempt": 4},
            {"blocking_files": ["src/A_Unit/core.py", "src/other/leak.py"]},
            {"critical_recurring": True},
            {"family_capped": True},
            {"blocking_files": []},
        ],
    )
    def test_anything_wider_asks(self, execution: Execution, change: Object) -> None:
        assert decide(execution, **(self.base | change))["decision"] == "ask"
        assert auto_log(execution) == []


class TestDeadlineExtension:
    @pytest.fixture(autouse=True)
    def unit(self, execution: Execution) -> Unit:
        return execution.unit("A_Unit")

    def test_one_extension_of_an_active_session_is_automatic(self, execution: Execution) -> None:
        out = decide(execution, kind="deadline_extension", unit="A_Unit", session_active=True)
        assert (out["decision"], out["action"]) == ("auto", "extend_deadline")

    def test_a_second_extension_asks(self, execution: Execution) -> None:
        decide(execution, kind="deadline_extension", unit="A_Unit", session_active=True)
        again = decide(execution, kind="deadline_extension", unit="A_Unit", session_active=True)
        assert again["decision"] == "ask"

    def test_a_unit_already_extended_in_the_dag_asks(
        self, execution: Execution, unit: Unit
    ) -> None:
        unit["extended"] = "true"  # type: ignore[typeddict-unknown-key]
        execution.write_dag()
        out = decide(execution, kind="deadline_extension", unit="A_Unit", session_active=True)
        assert out["decision"] == "ask"

    def test_a_dead_session_asks(self, execution: Execution) -> None:
        out = decide(execution, kind="deadline_extension", unit="A_Unit", session_active=False)
        assert out["decision"] == "ask"


class TestFinalLand:
    base: ClassVar[Object] = {
        "kind": "final_land",
        "push": False,
        "fast_forward": True,
        "checks_green": True,
        "critical_open": 0,
    }

    def test_a_green_local_fast_forward_lands(self, execution: Execution) -> None:
        assert decide(execution, **self.base)["action"] == "land_local"

    @pytest.mark.parametrize(
        "change",
        [
            {"push": True},
            {"fast_forward": False},
            {"checks_green": False},
            {"critical_open": 1},
        ],
    )
    def test_a_push_or_unclean_land_asks(self, execution: Execution, change: Object) -> None:
        assert decide(execution, **(self.base | change))["decision"] == "ask"


class TestProviderFallback:
    def fallback(self, execution: Execution, choice: Object | None, **facts: Json) -> Object:
        return decide(
            execution, kind="provider_fallback", from_family="claude-a", choice=choice, **facts
        )

    def test_the_owners_earlier_choice_in_the_same_family_is_reused(
        self, execution: Execution
    ) -> None:
        out = self.fallback(execution, {"to_target": "claude/opus", "to_family": "claude-a"})
        assert (out["decision"], out["target"]) == ("auto", "claude/opus")

    def test_a_cross_account_choice_asks(self, execution: Execution) -> None:
        out = self.fallback(execution, {"to_target": "codex/gpt", "to_family": "codex-b"})
        assert out["decision"] == "ask"

    def test_no_earlier_choice_asks(self, execution: Execution) -> None:
        assert self.fallback(execution, None)["decision"] == "ask"


class TestAlwaysAsk:
    @pytest.mark.parametrize("kind", ["protected_retry", "dag_replan", "shipment_delivery"])
    def test_protected_confirmations_never_auto(self, execution: Execution, kind: str) -> None:
        assert decide(execution, kind=kind)["rule"] == "protected_confirmation"

    def test_a_protected_approval_kind_overrides_an_auto_kind(self, execution: Execution) -> None:
        out = decide(
            execution,
            kind="final_land",
            approval_kind="shipment_delivery",
            push=False,
            fast_forward=True,
            checks_green=True,
            critical_open=0,
        )
        assert out["decision"] == "ask"

    @pytest.mark.parametrize("kind", ["plan_approval", "shipment_push", "scope_choice", "defer"])
    def test_owner_decisions_are_never_auto(self, execution: Execution, kind: str) -> None:
        assert decide(execution, kind=kind)["rule"] == "not_auto_eligible"

    def test_ask_all_turns_the_policy_off(self, execution: Execution) -> None:
        out = decide(
            execution,
            kind="final_land",
            gates="ask-all",
            push=False,
            fast_forward=True,
            checks_green=True,
            critical_open=0,
        )
        assert (out["decision"], out["rule"]) == ("ask", "gates_ask_all")

    def test_an_unknown_mode_is_rejected(self, execution: Execution) -> None:
        path = execution.request("bad", {"kind": "final_land", "gates": "sometimes"})
        execution.run("gate-policy", "--request", path, code=2)

    def test_record_false_leaves_no_trace(self, execution: Execution) -> None:
        decide(
            execution,
            kind="final_land",
            record=False,
            push=False,
            fast_forward=True,
            checks_green=True,
            critical_open=0,
        )
        assert auto_log(execution) == []


class TestClassifyPaths:
    def test_only_test_paths_are_stageable(self, execution: Execution) -> None:
        out = decide(
            execution,
            op="classify",
            paths=["tests/test_a.py", "src/a.py", "tests/img.png", ".cache/x"],
        )
        assert out == {
            "test_paths": ["tests/test_a.py"],
            "other": ["src/a.py", "tests/img.png", ".cache/x"],
        }


class TestPendingGates:
    @pytest.fixture(autouse=True)
    def units(self, execution: Execution) -> None:
        # Context unit R is done; B and C need it; D stands alone.
        execution.unit("R_Root", kind="context")["status"] = "done"
        execution.unit("B_Unit", "R_Root")
        execution.unit("C_Unit", "R_Root")
        execution.unit("D_Unit")
        execution.write_dag()

    def ready(self, execution: Execution) -> list[str]:
        out = cast(Object, execution.run("ready", "--include-held"))
        return sorted(str(u["id"]) for u in cast(list[Object], out["ready"]))

    def open_gate(self, execution: Execution, unit: str, **extra: Json) -> Object:
        return decide(execution, op="open", gate_kind="out_of_plan", unit=unit, **extra)

    def test_without_a_gate_everything_ready_dispatches(self, execution: Execution) -> None:
        assert self.ready(execution) == ["B_Unit", "C_Unit", "D_Unit"]

    def test_a_gate_holds_only_its_unit_and_dependents(self, execution: Execution) -> None:
        gate = cast(Object, self.open_gate(execution, "B_Unit")["gate"])
        assert gate["blocks"] == []
        assert self.ready(execution) == ["C_Unit", "D_Unit"]

    def test_a_gate_on_a_unit_holds_everything_behind_it(self, execution: Execution) -> None:
        gate = cast(Object, self.open_gate(execution, "R_Root")["gate"])
        assert gate["blocks"] == ["B_Unit", "C_Unit"]
        assert self.ready(execution) == ["D_Unit"]

    def test_explicit_blocks_are_honored(self, execution: Execution) -> None:
        self.open_gate(execution, "B_Unit", blocks=["D_Unit"])
        assert self.ready(execution) == ["C_Unit"]

    def test_ready_reports_the_open_gates(self, execution: Execution) -> None:
        self.open_gate(execution, "B_Unit")
        out = cast(Object, execution.run("ready", "--include-held"))
        (gate,) = cast(list[Object], out["pending_gates"])
        assert (gate["unit"], gate["kind"]) == ("B_Unit", "out_of_plan")
        assert out["gated"] == ["B_Unit"]

    def test_the_plain_ready_list_also_skips_gated_units(self, execution: Execution) -> None:
        self.open_gate(execution, "B_Unit")
        ids = [str(u["id"]) for u in cast(list[Object], execution.run("ready"))]
        assert ids == ["C_Unit", "D_Unit"]

    def test_closing_the_gate_releases_the_units(self, execution: Execution) -> None:
        gate = cast(Object, self.open_gate(execution, "R_Root")["gate"])
        decide(execution, op="close", id=gate["id"])
        assert self.ready(execution) == ["B_Unit", "C_Unit", "D_Unit"]

    def test_opening_the_same_gate_twice_keeps_one(self, execution: Execution) -> None:
        self.open_gate(execution, "B_Unit")
        assert self.open_gate(execution, "B_Unit")["deduplicated"] is True
        assert len(cast(list[Json], execution.state()["pending_gates"])) == 1

    def test_closing_an_unknown_gate_fails(self, execution: Execution) -> None:
        path = execution.request("close", {"op": "close", "id": "GATE-9999"})
        execution.run("gate-policy", "--request", path, code=2)

    def test_gating_an_unknown_unit_fails(self, execution: Execution) -> None:
        path = execution.request("open", {"op": "open", "gate_kind": "x", "unit": "Nope"})
        execution.run("gate-policy", "--request", path, code=2)


class TestStrayPatternsMatchDagSh:
    @pytest.mark.parametrize(
        ("variable", "attribute"),
        [("STRAY_TEST_PATHS", "TEST_PATH"), ("STRAY_PROTECTED_PATHS", "PROTECTED_PATH")],
    )
    def test_dag_sh_uses_the_same_pattern_as_the_policy(
        self, variable: str, attribute: str
    ) -> None:
        sys.path.insert(0, str(SCRIPTS))
        try:
            import execution_gates
        finally:
            sys.path.remove(str(SCRIPTS))
        shell = re.search(rf"^{variable}='(.*)'$", (SCRIPTS / "dag.sh").read_text(), re.M)
        assert shell is not None
        assert shell.group(1) == getattr(execution_gates, attribute).pattern
