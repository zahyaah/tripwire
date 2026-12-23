"""Write baselines/tau.json: the baseline config's trials 1-8, nothing else.

Trials 9-12 are the held-out clean run and trials 101 and up are gate re-runs, so a plain
`tripwire metrics` report is not a valid baseline once those exist.
"""

from __future__ import annotations

from pathlib import Path

from tripwire.report.tau_demos import BASELINE, BASELINE_TRIALS, load_trials, report_from_trials

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    trials = [
        t
        for t in load_trials(ROOT / "runs" / "tau" / "recorded")
        if t.config == BASELINE and t.trial in BASELINE_TRIALS
    ]
    report = report_from_trials(trials)
    out = ROOT / "baselines" / "tau.json"
    out.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}: {len(report.tasks)} tasks, {len(trials)} trials")


if __name__ == "__main__":
    main()
