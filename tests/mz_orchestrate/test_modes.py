from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2] / "plugins/mz-orchestrate"
RUN = PLUGIN / "skills/orchestrate"
PLAN = PLUGIN / "skills/orchestrate-plan"


def test_startup_modes_survive_plan_handoff_and_resume() -> None:
    for skill in (RUN, PLAN):
        startup = (skill / "SKILL.md").read_text()
        assert "mode:manual" in startup
        assert "mode:auto" in startup
        assert "automation.md" in startup

    policy = (RUN / "references/automation.md").read_text()
    assert "MZ_DEV_PIPE_AUTO_APPROVE=1" in policy
    assert "saved mode" in policy
    assert "mode:auto pr" in policy
    handoff = (PLAN / "phases/gate_handoff.md").read_text()
    assert "mode:auto" in handoff
    assert "plan_sha256" in handoff
    assert "dag_sha256" in handoff


def test_automatic_replans_and_shipping_keep_review_gates() -> None:
    run = (RUN / "phases/run.md").read_text()
    ship = (RUN / "phases/ship.md").read_text()
    policy = (RUN / "references/automation.md").read_text()
    assert "apply-replan" in run
    assert "fresh qualified DAG review" in policy
    assert "zero open critical findings" in ship
    assert "MAX_FINAL_ROUNDS" in ship
    assert "automatic" in (RUN / "phases/providers.md").read_text()


def test_automatic_delivery_reconciles_prior_side_effects() -> None:
    ship = (RUN / "phases/ship.md").read_text()
    delivery = ship.split("## Step 7: The shipment gate and delivery\n", 1)[1]
    assert "delivery intent in state before any side effect" in delivery
    assert "Only create or fall through to another create tool after confirming absence" in delivery
    assert "if the target branch already contains the intended verified SHA" in delivery
