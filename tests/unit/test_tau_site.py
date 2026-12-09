"""The τ²-bench results site and README block (SPEC-results-site.md § Testing strategy)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from tau_fakes import completion, happy_path_scripts, record_fake_episode

from tripwire.assertions.tau import ExpectedAction, TauExpectations, build_assertion_report
from tripwire.judge.policy import list_episodes
from tripwire.metrics.passk import build_report
from tripwire.report.tau_site import (
    README_END,
    README_START,
    build_site,
    readme_block,
    update_readme,
)


def _page_data(page: Path) -> dict[str, Any]:
    """The JSON a page embeds for the Astryx bundle to render."""
    html = page.read_text(encoding="utf-8")
    match = re.search(
        r'<script id="tripwire-data" type="application/json">(.*?)</script>', html, re.DOTALL
    )
    assert match, f"{page} embeds no page data"
    data: dict[str, Any] = json.loads(match.group(1))
    return data


def _record_two(tmp_path: Path):  # type: ignore[no-untyped-def]
    record_fake_episode(tmp_path, run_id="run_pass", task_id="0")
    agent, _ = happy_path_scripts()
    # Trial that never cancels, with an HTML-looking user message that must be escaped.
    user = [
        completion(content="<script>alert(1)</script> cancel W1", model="user-model"),
        completion(content="###STOP###", model="user-model"),
    ]
    agent = [completion(content="I can't do that.")]
    return record_fake_episode(
        tmp_path, run_id="run_fail", task_id="0", trial=2, agent_script=agent, user_script=user
    )


def test_site_has_summary_grid_and_escaped_episode_pages(tmp_path: Path) -> None:
    _, cassettes = _record_two(tmp_path)
    runs = tmp_path / "runs"
    metrics = build_report(runs)
    expectations = TauExpectations(
        tau2_commit="x",
        domains={
            "retail": {  # type: ignore[dict-item]
                "write_tools": ["cancel_order"],
                "tasks": {
                    "0": [
                        ExpectedAction(
                            name="cancel_order", kind="write", arguments={"order_id": "W1"}
                        )
                    ]
                },
            }
        },
    )
    written = build_site(
        out_dir=tmp_path / "site",
        metrics=metrics,
        episodes=list_episodes(runs),
        cassettes=cassettes,
        assertions=build_assertion_report(runs, expectations),
    )
    assert sorted(p.name for p in written) == ["index.html", "run_fail.html", "run_pass.html"]
    site = tmp_path / "site"
    assert (site / "assets" / "tau-site.js").is_file()
    assert (site / "assets" / "tau-site.css").is_file()

    index_html = (site / "index.html").read_text()
    assert 'src="assets/tau-site.js"' in index_html and 'href="assets/tau-site.css"' in index_html
    index = _page_data(site / "index.html")
    assert index["page"] == "index"
    assert [g["config"] for g in index["groups"]] == ["baseline"]
    assert index["groups"][0]["gate"] is None and not index["has_gates"]  # no baseline given
    hrefs = [t["href"] for t in index["sections"][0]["tasks"][0]["trials"]]
    assert hrefs == ["episodes/run_pass.html", "episodes/run_fail.html"]

    failed_html = (site / "episodes" / "run_fail.html").read_text()
    # Recorded model output is data, never markup: the raw tag must not reach the page.
    assert "<script>alert(1)</script>" not in failed_html
    assert 'src="../assets/tau-site.js"' in failed_html
    failed = _page_data(site / "episodes" / "run_fail.html")
    assert failed["index_href"] == "../index.html"
    assert "<script>alert(1)</script> cancel W1" in [t["text"] for t in failed["turns"]]
    assert "tool_args:cancel_order" in [c["assertion_id"] for c in failed["checks"]["failed"]]

    passed = _page_data(site / "episodes" / "run_pass.html")
    texts = [t["tool_name"] if t["kind"] == "tool" else t["text"] for t in passed["turns"]]
    assert texts.index("Please cancel order W1.") < texts.index("cancel_order")
    assert passed["checks"] == {"total": 2, "failed": []}
    assert passed["episode"]["succeeded"] is True


def test_gate_column_appears_with_a_baseline(tmp_path: Path) -> None:
    _, cassettes = _record_two(tmp_path)
    metrics = build_report(tmp_path / "runs")
    build_site(
        out_dir=tmp_path / "site",
        metrics=metrics,
        episodes=list_episodes(tmp_path / "runs"),
        cassettes=cassettes,
        baseline=metrics,
    )
    index = _page_data(tmp_path / "site" / "index.html")
    # 2 trials only, so coverage (4 trials) fails: the column shows it rather than hiding it.
    assert index["has_gates"]
    gate = index["groups"][0]["gate"]
    assert gate["passed"] is False
    assert "coverage" in [v["check"] for v in gate["violations"]]


def test_readme_block_replaces_only_the_marked_region_and_is_idempotent(tmp_path: Path) -> None:
    _record_two(tmp_path)
    block = readme_block(build_report(tmp_path / "runs"))
    assert block.startswith(README_START) and block.endswith(README_END)
    assert "| baseline | `agent-model` | 1 | 2 | 0.50 |" in block
    readme = tmp_path / "README.md"
    readme.write_text(f"# Title\n\n{README_START}\nold\n{README_END}\n\nAfter.\n")
    assert update_readme(readme, block)
    text = readme.read_text()
    assert text.startswith("# Title\n\n") and text.endswith("\n\nAfter.\n") and "old" not in text
    assert not update_readme(readme, block)


def test_readme_without_markers_is_an_error(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    readme.write_text("# Title\n")
    with pytest.raises(ValueError, match="tau-results:start"):
        update_readme(readme, "x")
