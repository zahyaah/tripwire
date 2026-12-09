"""The τ²-bench results site and README block (SPEC-results-site.md § Testing strategy)."""

from __future__ import annotations

from pathlib import Path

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

    index = (tmp_path / "site" / "index.html").read_text()
    assert "<td>baseline</td>" in index
    assert 'href="episodes/run_pass.html"' in index and 'href="episodes/run_fail.html"' in index
    assert "Gate vs baseline" not in index  # no baseline given

    failed = (tmp_path / "site" / "episodes" / "run_fail.html").read_text()
    assert "<script>alert(1)</script>" not in failed
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in failed
    assert "tool_args:cancel_order" in failed

    passed = (tmp_path / "site" / "episodes" / "run_pass.html").read_text()
    assert passed.index("Please cancel order W1.") < passed.index("cancel_order")
    assert "All 2 checks passed." in passed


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
    index = (tmp_path / "site" / "index.html").read_text()
    # 2 trials only, so coverage (4 trials) fails: the column shows it rather than hiding it.
    assert "Gate vs baseline" in index and "coverage" in index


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
