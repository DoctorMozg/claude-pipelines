import json
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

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
    ships = panel_data(html)["ships"]
    assert ships["S1_Main"]["pr_label"] == "PR #12 → main"
    assert ships["S2_Child"]["landed"] == "abcdef1234567890"
    assert ships["S3_Other"]["pr_label"] == "Planned PR → main"
    assert list(ships) == ["S1_Main", "S2_Child", "S3_Other"]
    assert html.index("S1_Main") < html.index("S2_Child")


def wave_heads(html: str) -> list[str]:
    return re.findall(r'class="col-head" x="\d+" y="20">([^<]+)<', html)


def node_boxes(html: str) -> dict[str, int]:
    found = re.findall(
        r'<g class="node st-\w+" data-k="u:([^"]+)"[^>]*><title>[^<]*</title>'
        r'<rect class="n-base" x="(\d+)"',
        html,
    )
    return {name: int(x) for name, x in found}


def panel_data(html: str) -> dict[str, Any]:
    match = re.search(r'<script type="application/json" id="dag-data">(.*?)</script>', html, re.S)
    assert match, "page has no panel data"
    return cast(dict[str, Any], json.loads(match.group(1)))


def element_svg(html: str, key: str) -> str:
    """SVG of one clickable graph element, up to the next element or the end of the graph."""
    start = html.index(f'data-k="{key}"')
    ends = [i for i in (html.find('data-k="', start + 1), html.find("</svg>", start)) if i > 0]
    return html[start : min(ends)]


def node_svg(html: str, unit_id: str) -> str:
    return element_svg(html, f"u:{unit_id}")


FONT_HOSTS = ("https://fonts.googleapis.com", "https://fonts.gstatic.com")


def outbound(html: str) -> set[str]:
    """Every href and src on the page except the brand font links, the page's only stylesheets."""
    found = set(re.findall(r'(?:href|src)="([^"]*)"', html))
    return {url for url in found if not url.startswith(FONT_HOSTS)}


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

    html = page()
    waves = [w["units"] for w in panel_data(html)["waves"]]
    assert waves == [["A_Unit"], ["B_Unit", "C_Unit"], ["D_Unit"]]
    for number in (1, 2, 3):
        assert f'data-k="w:{number}"' in html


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
    waves = [(w["state"], w["current"]) for w in panel_data(html)["waves"]]
    assert waves == [("complete", False), ("in progress", True), ("not started", False)]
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
    spec = "</script><script>alert(1)</script>\u2028"
    units = [unit("A_Unit", title='Say "hi" <b>', spec=spec)]
    ships = [ship("S1_Main", title='"><img src=x onerror=1>')]
    dag = dump(units, ships)

    render(dag)

    html = page()
    assert "<script>alert(1)" not in html
    assert "\\u003c/script\\u003e\\u003cscript\\u003ealert(1)" in html
    assert "\u2028" not in html
    assert "Say &quot;hi&quot; &lt;b&gt;" in html
    assert "<img" not in html
    assert html.count("<script") == 4, "theme restore, panel data, panel app, theme switch"
    data = panel_data(html)
    assert data["units"]["A_Unit"]["spec"] == spec
    assert data["ships"]["S1_Main"]["title"] == '"><img src=x onerror=1>'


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
    data = panel_data(html)
    assert data["units"]["A_Unit"]["groups"] == ["review-0001"]
    assert data["groups"]["review-0001"]["findings"]["verdict"] == "PASS"
    assert data["units"]["A_Unit"]["merge"]["repairs_used"] == 0
    assert 'class="rv rv-passed" data-g="review-0001"' in node_svg(html, "A_Unit")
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


# Side panel: review runs, findings, checks and the on-demand file texts.

REVIEW_FAIL = """# Code review
### 1. Critical: markers in shipped source
- **Severity**: Critical
- **P2 — Restore capacity.** the permit leaks
1. **High — Upgrade drops the fence.** details
- Minor: naming
High confidence that the rest holds.
VERDICT: FAIL
"""


def group(units: list[str], status: str, **extra: object) -> dict[str, object]:
    return {"units": units, "status": status, "evidence": None, "shipment": "S1_Main", **extra}


@pytest.fixture
def run(tmp_path: Path, dump: Dump) -> Callable[..., Path]:
    """A task dir with dag.json and an execution.json holding the given groups and checks."""

    def _run(
        units: list[Unit],
        groups: dict[str, object] | None = None,
        checks: dict[str, object] | None = None,
        merges: dict[str, object] | None = None,
    ) -> Path:
        dag = dump(units, [ship("S1_Main")])
        execution = {"groups": groups or {}, "checks": checks or {}, "merges": merges or {}}
        (tmp_path / "execution.json").write_text(json.dumps(execution))
        return dag

    return _run


@pytest.fixture
def show(render: Render, page: Callable[[], str], tmp_path: Path) -> Callable[[Path], str]:
    def _show(dag: Path) -> str:
        result = render(dag, "--execution", str(tmp_path / "execution.json"))
        assert result.returncode == 0, result.stderr
        return page()

    return _show


def sidecar(tmp_path: Path, key: str) -> dict[str, Any]:
    text = (tmp_path / "out.files" / f"{key}.js").read_text()
    match = re.fullmatch(r'window\.__dagFile\("([0-9a-f]{16})",(.*)\);\n', text, re.S)
    assert match
    assert match.group(1) == key
    return cast(dict[str, Any], json.loads(match.group(2)))


def test_sections_below_the_graph_are_gone(
    dump: Dump, render: Render, page: Callable[[], str]
) -> None:
    render(dump(three_ship_units(), shipments()))

    html = page()
    for heading in ("Shipments", "Units", "Order"):
        assert f"<h2>{heading}</h2>" not in html
    assert '<aside id="panel" class="panel"' in html
    for key in ("u:A_Unit", "s:S1_Main", "w:1"):
        assert f'data-k="{key}" tabindex="0" role="button"' in html


def test_each_review_run_is_a_dot_in_order(
    run: Callable[..., Path], show: Callable[[Path], str]
) -> None:
    groups = {
        "review-0001": group(["A_Unit"], "failed"),
        "review-0002": group(["A_Unit"], "unavailable"),
        "review-0003": group(["A_Unit", "B_Unit"], "passed"),
        "review-0004": group(["B_Unit"], "pending"),
    }
    dag = run([unit("A_Unit"), unit("B_Unit", "A_Unit")], groups)

    html = show(dag)

    dots = re.findall(r'class="rv rv-(\w+)" data-g="([\w-]+)"', node_svg(html, "A_Unit"))
    assert dots == [
        ("failed", "review-0001"),
        ("unavailable", "review-0002"),
        ("passed", "review-0003"),
    ]
    assert len(re.findall(r'class="rv rv-', element_svg(html, "s:S1_Main"))) == 4
    assert panel_data(html)["units"]["B_Unit"]["groups"] == ["review-0003", "review-0004"]


def test_many_runs_keep_the_latest_and_count_the_rest(
    run: Callable[..., Path], show: Callable[[Path], str]
) -> None:
    groups = {f"review-{n:04d}": group(["A_Unit"], "failed") for n in range(1, 31)}
    dag = run([unit("A_Unit")], groups)

    svg = node_svg(show(dag), "A_Unit")

    shown = re.findall(r'data-g="review-(\d+)"', svg)
    hidden = int(re.search(r'class="n-more"[^>]*>\+(\d+)<', svg).group(1))  # type: ignore[union-attr]
    assert hidden + len(shown) == 30
    assert shown[-1] == "0030"
    assert [int(n) for n in shown] == list(range(31 - len(shown), 31))


def test_failed_review_files_and_findings_come_from_the_task_dir(
    run: Callable[..., Path], show: Callable[[Path], str], tmp_path: Path
) -> None:
    folder = tmp_path / "reviews" / "review-0001"
    folder.mkdir(parents=True)
    (folder / "code_review.md").write_text(REVIEW_FAIL)
    (folder / "rubric.md").write_text("- Critical: rubric wording is not a finding\n")
    dag = run([unit("A_Unit")], {"review-0001": group(["A_Unit"], "failed")})

    review = panel_data(show(dag))["groups"]["review-0001"]

    findings = review["findings"]
    assert (findings["critical"], findings["major"], findings["minor"]) == (2, 1, 1)
    assert findings["verdict"] == "FAIL"
    assert findings["top"][0] == "Critical: markers in shipped source"
    assert [Path(f["name"]).name for f in review["files"]] == ["code_review.md", "rubric.md"]
    code = review["files"][0]
    assert code["uri"] == (folder / "code_review.md").resolve().as_uri()
    assert sidecar(tmp_path, code["key"])["text"] == REVIEW_FAIL


def test_big_files_are_cut_and_logs_keep_their_tail(
    run: Callable[..., Path], show: Callable[[Path], str], tmp_path: Path
) -> None:
    folder = tmp_path / "reviews" / "review-0001"
    folder.mkdir(parents=True)
    (folder / "diff.patch").write_text("+" * 200_000 + "END")
    log = tmp_path / "execution.logs" / "check.log"
    log.parent.mkdir()
    log.write_text("START" + "x" * 200_000 + "LAST LINE")
    checks = {"A_Unit-verify": {"exit_code": 1, "log": str(log), "tail": ["boom"]}}
    dag = run([unit("A_Unit")], {"review-0001": group(["A_Unit"], "failed")}, checks)

    data = panel_data(show(dag))

    patch = sidecar(tmp_path, data["groups"]["review-0001"]["files"][0]["key"])
    assert patch["truncated"]
    assert len(patch["text"]) < 100_000
    assert not patch["text"].endswith("END")
    tail = sidecar(tmp_path, data["checks"]["A_Unit-verify"]["log"]["key"])
    assert tail["tail"]
    assert tail["text"].endswith("LAST LINE")
    assert "START" not in tail["text"]


def test_files_outside_the_task_dir_are_never_read(
    run: Callable[..., Path], show: Callable[[Path], str], tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("elsewhere") / "secret.md"
    outside.write_text("TOP SECRET\n- Critical: leak\n")
    evidence = {"verdict": "PASS", "artifacts": [{"path": str(outside), "sha256": "x"}]}
    groups = {
        "review-0001": group(["A_Unit"], "passed", evidence=evidence),
        "../../elsewhere": group(["A_Unit"], "failed"),
    }
    checks = {"A_Unit-verify": {"exit_code": 0, "log": str(outside)}}
    dag = run([unit("A_Unit")], groups, checks)

    html = show(dag)

    assert "TOP SECRET" not in html
    assert panel_data(html)["groups"]["review-0001"]["files"] == []
    assert panel_data(html)["checks"]["A_Unit-verify"]["log"] is None
    files = dag.parent / "out.files"
    assert not files.exists() or all("TOP SECRET" not in f.read_text() for f in files.iterdir())


def test_stale_detail_files_are_pruned_and_others_kept(
    run: Callable[..., Path], show: Callable[[Path], str], tmp_path: Path
) -> None:
    folder = tmp_path / "reviews" / "review-0001"
    folder.mkdir(parents=True)
    report = folder / "code_review.md"
    report.write_text("first\n")
    dag = run([unit("A_Unit")], {"review-0001": group(["A_Unit"], "failed")})
    first = panel_data(show(dag))["groups"]["review-0001"]["files"][0]["key"]
    keep = tmp_path / "out.files" / "notes.txt"
    keep.write_text("mine")

    report.write_text("second, longer\n")
    second = panel_data(show(dag))["groups"]["review-0001"]["files"][0]["key"]

    assert first != second
    assert not (tmp_path / "out.files" / f"{first}.js").exists()
    assert sidecar(tmp_path, second)["text"] == "second, longer\n"
    assert keep.read_text() == "mine"


def test_checks_attach_to_units_by_whole_id_and_to_shipments_by_worktree(
    run: Callable[..., Path], show: Callable[[Path], str]
) -> None:
    checks = {
        "merge-A_Unit": {"exit_code": 0, "tail": ["ok"], "worktree": "/w/other"},
        "merge-A": {"exit_code": 2, "tail": ["broken"], "worktree": "/w/other"},
        "baseline-1": {"exit_code": 0, "worktree": "/w/s1"},
        "final-lint-S1_Main-1": {"timed_out": True, "exit_code": 124},
    }
    merges = {"A_Unit": {"shipment": "S1_Main", "integration_worktree": "/w/s1"}}
    dag = run([unit("A_Unit"), unit("A")], checks=checks, merges=merges)

    data = panel_data(show(dag))

    assert data["units"]["A_Unit"]["checks"] == ["merge-A_Unit"]
    assert data["units"]["A"]["checks"] == ["merge-A"]
    assert data["ships"]["S1_Main"]["checks"] == ["baseline-1", "final-lint-S1_Main-1"]
    assert data["checks"]["merge-A_Unit"]["tail"] == [], "a passing tail stays in its log"
    assert data["checks"]["merge-A"]["tail"] == ["broken"]
    assert data["checks"]["final-lint-S1_Main-1"]["ok"] is False


def test_review_unit_shows_its_own_verdict_and_retries_show_tries(
    run: Callable[..., Path], show: Callable[[Path], str], tmp_path: Path
) -> None:
    (tmp_path / "units").mkdir()
    (tmp_path / "units" / "FR1_Review.md").write_text("Findings\nVERDICT: FAIL\n")
    (tmp_path / "units" / "FR1_Review_Two.md").write_text("VERDICT: PASS\n")
    units = [
        unit("A_Unit", attempts=3),
        unit("FR1_Review", "A_Unit", kind="review", status="done"),
    ]
    dag = run(units)

    html = show(dag)

    assert 'class="rv rv-failed"' in node_svg(html, "FR1_Review")
    files = panel_data(html)["units"]["FR1_Review"]["files"]
    assert [f["name"] for f in files] == ["units/FR1_Review.md"]
    assert ">try 3<" in node_svg(html, "A_Unit")


def test_merge_shows_repairs_against_the_execution_budget(
    run: Callable[..., Path], show: Callable[[Path], str]
) -> None:
    sys.path.insert(0, str(VIEW.parent))
    from execution_reviews import MAX_REVIEW_REPAIRS

    merges = {
        "A_Unit": {
            "changed_lines": 120,
            "review_attempts": ["a1", "a2", "a3"],
            "approved_repairs": 1,
            "size_alerts": ["grew 3x"],
            "merge_commit": "a3",
        }
    }
    dag = run([unit("A_Unit", status="merged")], merges=merges)

    merge = panel_data(show(dag))["units"]["A_Unit"]["merge"]

    assert merge == {
        "changed_lines": 120,
        "repairs_used": 2,
        "repairs_allowed": MAX_REVIEW_REPAIRS + 1,
        "size_alerts": ["grew 3x"],
        "merge_commit": "a3",
    }


def test_run_stat_tallies_reviews_and_checks(
    run: Callable[..., Path], show: Callable[[Path], str]
) -> None:
    groups = {
        "review-0001": group(["A_Unit"], "failed"),
        "review-0002": group(["A_Unit"], "passed"),
    }
    checks = {"c1": {"exit_code": 0}, "c2": {"exit_code": 1}}
    dag = run([unit("A_Unit")], groups, checks)

    html = show(dag)

    assert '<button class="stat" type="button" data-k="r:">' in html
    assert "<b>1 of 2 passed</b>" in html
    assert "2 checks, 1 failed" in html


def test_rejected_review_shows_its_submission_and_failure(
    run: Callable[..., Path], show: Callable[[Path], str], tmp_path: Path
) -> None:
    report = tmp_path / "units" / "review-0001.code_review.md"
    report.parent.mkdir()
    other = tmp_path / "notes" / "panel.md"
    other.parent.mkdir()
    other.write_text("- Major: from the rejected panel\n")
    report.write_text(REVIEW_FAIL)
    rejected = {
        "verdict": "FAIL",
        "isolation": "unqualified",
        "artifacts": [{"path": str(other), "sha256": "x"}],
    }
    groups = {
        "review-0001": group(
            ["A_Unit"], "failed", failed_evidence=rejected, failure="review failed"
        )
    }
    dag = run([unit("A_Unit")], groups)

    review = panel_data(show(dag))["groups"]["review-0001"]

    assert review["failure"] == "review failed"
    assert review["isolation"] == "unqualified"
    assert {f["name"] for f in review["files"]} == {
        "notes/panel.md",
        "units/review-0001.code_review.md",
    }
    assert review["findings"]["major"] == 2
