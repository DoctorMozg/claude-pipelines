import json
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.mz_orchestrate.test_dag import BASH, DAG, REPO, Unit, diamond, ship, unit

VIEW = DAG.parent / "dag_view.py"

type Render = Callable[..., subprocess.CompletedProcess[str]]
type Dump = Callable[[list[Unit], list[Unit]], Path]


@pytest.fixture
def dump(tmp_path: Path) -> Dump:
    def _dump(units: list[Unit], shipments: list[Unit]) -> Path:
        path = tmp_path / "dag.json"
        dag = {
            "task": "t",
            "project": REPO,
            "delivery": "pr",
            "shipments": shipments,
            "units": units,
        }
        path.write_text(json.dumps(dag))
        return path

    return _dump


@pytest.fixture
def render(tmp_path: Path) -> Render:
    def _render(dag: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(VIEW),
                "--dag",
                str(dag),
                "--out",
                str(tmp_path / "out.html"),
                *extra,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    return _render


@pytest.fixture
def page(tmp_path: Path) -> Callable[[], str]:
    return lambda: (tmp_path / "out.html").read_text()


def summary(dag: Path) -> str:
    result = subprocess.run(
        [BASH, str(DAG), str(dag), "summary", "45", "3"], capture_output=True, text=True, check=True
    )
    return result.stdout


def shipments() -> list[Unit]:
    return [
        ship(
            "S1_Main",
            pr_number=12,
            pr_url="https://github.com/o/r/pull/12",
            base_branch="main",
            status="open",
        ),
        ship("S2_Child", parent="S1_Main", status="landed", landed="abcdef1234567890"),
        ship("S3_Other"),
    ]


def three_ship_units() -> list[Unit]:
    return [
        unit("A_Unit"),
        unit("B_Unit", "A_Unit", shipment="S2_Child"),
        unit("C_Unit", shipment="S3_Other"),
    ]


def test_every_unit_and_shipment_is_present_with_pr_link_and_base(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    dag = dump(three_ship_units(), shipments())

    result = render(dag)

    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()).is_absolute()
    html = page()
    for name in ("A_Unit", "B_Unit", "C_Unit", "S1_Main", "S2_Child", "S3_Other"):
        assert name in html
    assert '<a href="https://github.com/o/r/pull/12"' in html
    assert "#12 → main" in html
    assert "landed abcdef123456" in html
    assert "Planned PR → " in html
    assert html.index("S1_Main") < html.index("S2_Child")


def wave_heads(html: str) -> list[str]:
    return re.findall(r'class="col-head" x="\d+" y="20">([^<]+)<', html)


def node_boxes(html: str) -> dict[str, int]:
    found = re.findall(
        r'<g class="st-\w+"><title>([^:<]+):[^<]*</title><rect class="n-base" x="(\d+)"', html
    )
    return {name: int(x) for name, x in found}


FONT_HOSTS = ("https://fonts.googleapis.com", "https://fonts.gstatic.com")


def outbound(html: str) -> set[str]:
    """Every href and src on the page except the brand font links, the page's only stylesheets."""
    found = set(re.findall(r'(?:href|src)="([^"]*)"', html))
    return {url for url in found if not url.startswith(FONT_HOSTS)}


def order_section(html: str) -> str:
    return html[html.index("<h2>Order</h2>") :]


def test_plan_waves_follow_dependencies_not_status(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    fresh = dump(diamond(), [ship("S1_Main")])
    render(fresh)
    plan = wave_heads(page())
    fresh_summary = summary(fresh)
    done = [u | {"status": "merged"} for u in diamond()]
    done[3]["status"] = "pending"
    mostly_done = dump(done, [ship("S1_Main")])

    render(mostly_done)

    html = page()
    assert plan == ["Wave 1", "Wave 2", "Wave 3"]
    assert wave_heads(html) == plan
    assert "settled" not in html.lower()
    assert "3 waves left" in fresh_summary
    assert "1 wave left" in summary(mostly_done)
    assert "wave 3 of 3" in html


def test_every_unit_is_in_exactly_one_plan_wave(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    dag = dump(diamond(), [ship("S1_Main")])

    render(dag)

    section = order_section(page())
    for name in ("A_Unit", "B_Unit", "C_Unit", "D_Unit"):
        assert section.count(f'data-unit="{name}"') == 1
    for number in (1, 2, 3):
        assert f"<h3>Wave {number}</h3>" in section


def test_wave_states_and_current_marker(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    units = [
        unit("A_Unit", status="merged"),
        unit("B_Unit", "A_Unit", status="running"),
        unit("C_Unit", "B_Unit"),
    ]
    dag = dump(units, [ship("S1_Main")])

    render(dag)

    html = page()
    waves = re.findall(
        r'<h3>Wave (\d)</h3><span class="pill [^"]*">([^<]+)</span>( <span class="tag">current)?',
        html,
    )
    assert waves == [
        ("1", "complete", ""),
        ("2", "in progress", ' <span class="tag">current'),
        ("3", "not started", ""),
    ]
    assert "wave 2 of 3" in html


def test_graph_columns_follow_longest_path_depth(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    units = [
        unit("A_Unit"),
        unit("B_Unit", "A_Unit"),
        unit("C_Unit", "A_Unit", "B_Unit", shipment="S2_Child"),
        unit("D_Unit", shipment="S2_Child"),
    ]
    ships = [ship("S1_Main"), ship("S2_Child", parent="S1_Main")]
    dag = dump(units, ships)

    render(dag)

    xs = node_boxes(page())
    assert set(xs) == {"A_Unit", "B_Unit", "C_Unit", "D_Unit"}
    for name, dep in [("B_Unit", "A_Unit"), ("C_Unit", "A_Unit"), ("C_Unit", "B_Unit")]:
        assert xs[name] > xs[dep]
    assert xs["D_Unit"] == xs["A_Unit"]


def test_no_node_exceeds_the_svg_width(dump: Dump, render: Render, page: Callable[[], str]) -> None:
    dag = dump(diamond(), [ship("S1_Main")])

    render(dag)

    html = page()
    width = int(re.search(r'<svg xmlns="[^"]*" width="(\d+)"', html).group(1))  # type: ignore[union-attr]
    node_width = int(re.search(r'class="n-base" x="\d+" y="\d+" width="(\d+)"', html).group(1))  # type: ignore[union-attr]
    assert all(x + node_width <= width for x in node_boxes(html).values())


def test_shipment_without_pr_gets_a_planned_card_based_on_its_parent(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    dag = dump(three_ship_units(), shipments())

    render(dag)

    html = page()
    assert "Planned PR: S2_Child" in html
    assert "; base S1_Main;" in html
    assert "Planned PR: S3_Other" in html
    assert "; base main;" in html
    assert html.count('class="c-box planned"') == 2
    assert html.count('class="c-box"') == 1


def test_local_delivery_says_local_landing(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    ships = [ship("S1_Main", landed="abcdef1234567890", status="landed")]
    dag = dump([unit("A_Unit")], ships)
    path = dag.read_text().replace('"delivery": "pr"', '"delivery": "local"')
    dag.write_text(path)

    render(dag)

    html = page()
    assert "Local landing: S1_Main" in html
    assert "Planned PR" not in html
    assert "abcdef1" in html


def test_one_stack_connector_per_shipment_with_a_parent(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    names = ["S1_Main", "S2_Child", "S3_Grand", "S4_Root"]
    ships = [
        ship(names[0]),
        ship(names[1], parent=names[0]),
        ship(names[2], parent=names[1]),
        ship(names[3]),
    ]
    units = [unit(f"U{i}_Unit", shipment=name) for i, name in enumerate(names)]
    dag = dump(units, ships)

    render(dag)

    assert page().count('class="stack-link"') == 2


def minutes_to_go(text: str) -> str:
    match = re.search(r"about (\S+) to go", text)
    assert match
    return match.group(1)


def test_time_left_equals_dag_sh_for_all_pending(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    units = [
        unit("A_Unit", estimate_minutes=20),
        unit("B_Unit", "A_Unit", estimate_minutes=35),
        unit("C_Unit", estimate_minutes=5),
    ]
    dag = dump(units, [ship("S1_Main")])

    render(dag)

    assert f"<b>about {minutes_to_go(summary(dag))}</b>" in page()


def test_time_left_equals_dag_sh_with_finished_units(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    now = int(time.time())
    done = unit("A_Unit", status="merged", started_at=now - 4000, ended_at=now - 2200)
    units = [done, unit("B_Unit", "A_Unit"), unit("C_Unit", "A_Unit"), unit("D_Unit", "B_Unit")]
    dag = dump(units, [ship("S1_Main")])

    render(dag)

    expected = minutes_to_go(summary(dag))
    assert expected == "1h00m"
    assert f"<b>about {expected}</b>" in page()
    assert "a unit has taken 30m on average over 1" in page()
    assert "<b>30m</b>" in page()


def test_untrusted_strings_arrive_escaped(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    units = [unit("A_Unit", title='Say "hi" <b>', spec="<script>alert(1)</script>")]
    ships = [ship("S1_Main", title='"><img src=x onerror=1>')]
    dag = dump(units, ships)

    render(dag)

    html = page()
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "Say &quot;hi&quot; &lt;b&gt;" in html
    assert "<img" not in html
    assert html.count("<script") == 2, "only the page's own theme scripts"


def test_only_pr_links_leave_the_page(dump: Dump, render: Render, page: Callable[[], str]) -> None:
    dag = dump(three_ship_units(), shipments())

    render(dag)

    html = page()
    assert outbound(html) == {"https://github.com/o/r/pull/12"}
    assert "http://" not in html.replace("http://www.w3.org/2000/svg", "")
    assert "@import" not in html
    assert "url(http" not in html


def test_fonts_are_the_only_network_load(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    dag = dump(three_ship_units(), shipments())

    render(dag)

    html = page()
    links = re.findall(r'<link [^>]*href="([^"]*)"', html)
    assert links
    assert all(url.startswith(FONT_HOSTS) for url in links)
    assert "<script src" not in html


def test_theme_switch_overrides_the_system_theme(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    dag = dump(three_ship_units(), shipments())

    render(dag)

    html = page()
    assert '<html lang="en" data-theme="auto">' in html
    assert '<button class="theme" type="button" hidden>' in html
    assert ':root[data-theme="enamel"]{' in html
    assert ':root[data-theme="auto"]{' in html
    assert "localStorage.getItem('dag-view-theme')" in html


def test_javascript_pr_url_is_text_not_a_link(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    ships = [ship("S1_Main", pr_number=3, pr_url="javascript:alert(1)", base_branch="main")]
    dag = dump([unit("A_Unit")], ships)

    render(dag)

    html = page()
    assert outbound(html) == set()
    assert "#3 → main" in html


def test_renders_with_execution_and_state(
    dump: Dump, render: Render, page: Callable[[], str], tmp_path: Path
) -> None:
    dag = dump([unit("A_Unit", status="merged")], [ship("S1_Main")])
    execution = tmp_path / "execution.json"
    execution.write_text(
        json.dumps(
            {
                "merges": {"A_Unit": {"unit": "A_Unit"}},
                "groups": {
                    "review-0001": {
                        "units": ["A_Unit"],
                        "status": "passed",
                        "evidence": {"verdict": "PASS"},
                    }
                },
            }
        )
    )
    state = tmp_path / "state.md"
    state.write_text("schema_version: 2\nStatus: running\nPhase: dispatch\n")

    result = render(dag, "--execution", str(execution), "--state", str(state))

    assert result.returncode == 0, result.stderr
    html = page()
    assert "review-0001: PASS" in html
    assert "Recorded merges" in html
    assert "status: <b>running</b>" in html


def test_header_lists_providers_from_state(
    dump: Dump, render: Render, page: Callable[[], str], tmp_path: Path
) -> None:
    dag = dump([unit("A_Unit")], [ship("S1_Main")])
    state = tmp_path / "state.md"
    state.write_text(
        "Status: running\n\n## Providers\n"
        "- workers: codex/gpt-6.2-sol\n- workers.debug: antigravity/gemini-4-neon\n"
        "- reviews: codex/gpt-6.2-sol (reasoningEffort high), "
        "antigravity/gemini-4-neon (thought_level high)\n"
        "- fallback: codex -> claude-newo\n\n## Notes\n- reviews: not a provider line\n"
    )

    result = render(dag, "--state", str(state))

    assert result.returncode == 0, result.stderr
    html = page()
    assert 'workers <b class="mono">codex/gpt-6.2-sol</b>' in html
    assert 'workers.debug <b class="mono">antigravity/gemini-4-neon</b>' in html
    assert (
        'reviews <b class="mono">codex/gpt-6.2-sol (reasoningEffort high), '
        "antigravity/gemini-4-neon (thought_level high)</b>" in html
    )
    assert "codex -&gt; claude-newo" in html
    assert "not a provider line" not in html


def test_missing_optional_files_are_fine(dump: Dump, render: Render, tmp_path: Path) -> None:
    dag = dump([unit("A_Unit")], [ship("S1_Main")])

    result = render(
        dag, "--execution", str(tmp_path / "nope.json"), "--state", str(tmp_path / "nope.md")
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("not json", "not readable JSON"),
        ("[]", "must be a JSON object"),
        ('{"units": [], "shipments": []}', "no units"),
        ('{"units": [{"title": "x"}], "shipments": []}', "needs a string id"),
        ('{"units": [{"id": "A"}]}', "dag.shipments must be a list"),
    ],
)
def test_invalid_dag_fails_with_a_specific_message(
    render: Render, tmp_path: Path, body: str, message: str
) -> None:
    path = tmp_path / "bad.json"
    path.write_text(body)

    result = render(path)

    assert result.returncode != 0
    assert message in result.stderr


def test_missing_dag_fails(render: Render, tmp_path: Path) -> None:
    result = render(tmp_path / "absent.json")

    assert result.returncode != 0
    assert "dag not found" in result.stderr
