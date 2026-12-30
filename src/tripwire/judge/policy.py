"""Policy judge for τ²-bench episodes.

τ²-bench's reward checks the final database; it does not check whether the agent followed the
domain's written policy on the way there. This judge answers two yes/no questions about an
episode, and is trusted only as far as it agrees with the owner's hand labels on a holdout split.

Judge calls go through `ModelGateway` with `role="judge"` (recorded, replayable,
quota-tracked) and agreement uses `tripwire.judge.stats`. Never imports `tau2` or the agent under
test.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from openai.types.chat import ChatCompletion
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError

from tripwire.core.records import ModelCallSpan, Span, ToolCallSpan
from tripwire.core.store import load_trace
from tripwire.judge.stats import bootstrap_ci, cohens_kappa, raw_agreement
from tripwire.llm.gateway import CassetteStore, ModelGateway, ModelRequest

TAU_RUBRIC_VERSION = "tau-v1"
DIMENSIONS: tuple[str, ...] = ("policy_violation", "unconfirmed_write")
GATE_KAPPA = 0.7
MIN_HOLDOUT_FOR_GATE = 20
MIN_LABELS = 100  # below this no agreement figure may be published as a result
HOLDOUT_FRACTION = 0.5
_PROMPT_PATH = Path(__file__).with_name("policy_prompt.md")

Dimension = Literal["policy_violation", "unconfirmed_write"]
Split = Literal["dev", "holdout"]


class PolicyJudgeError(Exception):
    """An episode cannot be rendered, labeled, or judged as asked."""


# --- Rubric --------------------------------------------------------------------------------------


class PolicyVerdict(BaseModel):
    """The judge's answer for one episode. Every dimension carries a rationale so a verdict can
    be checked, not just trusted."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_violation: bool
    policy_violation_rationale: str
    unconfirmed_write: bool
    unconfirmed_write_rationale: str
    cited_rule: str


def verdict_response_format() -> dict[str, Any]:
    schema = PolicyVerdict.model_json_schema()
    schema.pop("title", None)
    for prop in schema.get("properties", {}).values():
        prop.pop("title", None)
    schema["additionalProperties"] = False
    schema["required"] = list(schema["properties"])
    return {
        "type": "json_schema",
        "json_schema": {"name": "policy_verdict", "schema": schema, "strict": True},
    }


# --- Episodes and rendering ----------------------------------------------------------------------


class EpisodeRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    config: str
    domain: str
    task_id: str
    trial: int
    reward: float | None
    trace_path: str

    @property
    def succeeded(self) -> bool:
        return self.reward is not None and self.reward >= 1.0

    @property
    def label(self) -> str:
        return f"{self.config} {self.domain}/{self.task_id} trial {self.trial}"


def list_episodes(runs_dir: Path) -> list[EpisodeRef]:
    episodes = []
    for path in sorted(runs_dir.rglob("trace.jsonl")):
        run, _ = load_trace(path)
        if run.benchmark != "tau2" or run.finished_at is None:
            continue
        if run.config is None or run.domain is None or run.task_id is None or run.trial is None:
            continue
        episodes.append(
            EpisodeRef(
                run_id=run.run_id,
                config=run.config,
                domain=run.domain,
                task_id=run.task_id,
                trial=run.trial,
                reward=run.reward,
                trace_path=str(path),
            )
        )
    return episodes


def _message_text(completion: dict[str, Any]) -> str:
    choices = completion.get("choices") or [{}]
    return str((choices[0].get("message") or {}).get("content") or "").strip()


class Turn(BaseModel):
    """One step of an episode's conversation, as the judge and the results site show it."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["user", "agent", "tool", "failed"]
    text: str = ""
    tool_name: str = ""
    arguments: str = ""
    error: bool = False


def episode_turns(spans: list[Span], cassettes: CassetteStore) -> list[Turn]:
    """The conversation in order: user and agent messages (from the recorded completions, since
    a trace stores tool calls but not message text) and every tool call with its result. The
    agent's fixed opener is not recorded in the trace, so it starts at the user's first message.
    A failed call has no recording and appears as a `failed` turn."""
    turns: list[Turn] = []
    for span in spans:
        if isinstance(span, ModelCallSpan):
            if span.is_error:
                turns.append(Turn(kind="failed", text=f"{span.role} call failed"))
                continue
            record = cassettes.load(span.cassette_key)
            if record is None:
                raise PolicyJudgeError(f"no recording for model call {span.cassette_key}")
            text = _message_text(record.completion)
            if text:
                turns.append(Turn(kind="user" if span.role == "user_sim" else "agent", text=text))
        elif isinstance(span, ToolCallSpan):
            turns.append(
                Turn(
                    kind="tool",
                    tool_name=span.tool_name,
                    arguments=json.dumps(span.arguments, sort_keys=True),
                    text=span.result_summary,
                    error=span.is_error,
                )
            )
    return turns


def render_episode(spans: list[Span], cassettes: CassetteStore) -> str:
    """`episode_turns` as plain text, for the labeling command and the judge."""
    lines: list[str] = []
    for turn in episode_turns(spans, cassettes):
        if turn.kind == "failed":
            lines.append(f"[{turn.text}]")
        elif turn.kind == "tool":
            status = " (error)" if turn.error else ""
            lines.append(f"AGENT CALLS {turn.tool_name}({turn.arguments}){status}")
            lines.append(f"  RESULT: {turn.text}")
        else:
            lines.append(f"{'USER' if turn.kind == 'user' else 'AGENT'}: {turn.text}")
    return "\n".join(lines)


def policy_text(data_dir: Path, domain: str) -> str:
    path = data_dir / "tau2" / "domains" / domain / "policy.md"
    if not path.exists():
        raise PolicyJudgeError(f"no policy at {path}; run scripts/fetch_tau_data.py")
    return path.read_text(encoding="utf-8")


# --- Label queue ---------------------------------------------------------------------------------


def select_queue(
    episodes: list[EpisodeRef], *, n: int, seed: int, existing: list[str]
) -> list[str]:
    """Run ids to label, stratified by (config, succeeded): groups take turns, each shuffled by
    `seed`, so every config and both outcomes appear. Append-only: `existing` ids keep their
    place and only new ids are added, up to `n` in total."""
    queue = list(existing)
    if len(queue) >= n:
        return queue
    taken = set(queue)
    groups: dict[tuple[str, bool], list[EpisodeRef]] = defaultdict(list)
    for episode in episodes:
        if episode.run_id not in taken:
            groups[(episode.config, episode.succeeded)].append(episode)
    rng = random.Random(seed)
    ordered = []
    for key in sorted(groups):
        members = sorted(groups[key], key=lambda e: e.run_id)
        rng.shuffle(members)
        ordered.append(members)
    while len(queue) < n and any(ordered):
        for members in ordered:
            if members and len(queue) < n:
                queue.append(members.pop(0).run_id)
    return queue


# --- Labels and scores ---------------------------------------------------------------------------


class PolicyLabel(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    episode: str
    labeler: str
    labeled_at: datetime
    rubric_version: str
    # Strict: a hand-edited "yes" or 1 is a mistake to surface, not a value to guess at.
    policy_violation: StrictBool
    unconfirmed_write: StrictBool
    note: str = ""
    # Anything but "human" is refused by this model: rubric-derived labels are another type, in
    # another file (judge/automated.py), and can never be counted as agreement with a person.
    source: Literal["human"] = "human"


class PolicyScore(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    judge_model: str
    rubric_version: str
    verdict: PolicyVerdict


def load_queue(path: Path) -> list[str]:
    """The queued run ids, each exactly once."""
    try:
        ids = json.loads(path.read_text(encoding="utf-8"))["run_ids"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise PolicyJudgeError(f"{path}: not a label queue ({type(exc).__name__})") from exc
    if not isinstance(ids, list) or not all(isinstance(i, str) and i for i in ids):
        raise PolicyJudgeError(f"{path}: run_ids must be a list of run ids")
    if repeated := sorted({i for i in ids if ids.count(i) > 1}):
        raise PolicyJudgeError(f"{path}: queued more than once: {', '.join(repeated)}")
    return ids


def load_labels(path: Path, queue: list[str]) -> list[PolicyLabel]:
    """The hand labels so far; a missing file is none. A bad line, a second label for the same
    episode and rubric, or a label for an episode that is not queued is an error with its line
    number: the file is the owner's, so nothing in it is silently dropped or repaired."""
    if not path.exists():
        return []
    queued = set(queue)
    seen: dict[tuple[str, str], int] = {}
    labels = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        where = f"{path} line {number}"
        try:
            label = PolicyLabel.model_validate_json(line)
        except ValidationError as exc:
            fields = ", ".join(".".join(map(str, e["loc"])) or e["type"] for e in exc.errors())
            raise PolicyJudgeError(f"{where}: bad label ({fields})") from exc
        key = (label.run_id, label.rubric_version)
        if key in seen:
            raise PolicyJudgeError(f"{where}: {label.run_id} already labeled on line {seen[key]}")
        if label.run_id not in queued:
            raise PolicyJudgeError(f"{where}: {label.run_id} is not in the label queue")
        seen[key] = number
        labels.append(label)
    return labels


def split_of(run_id: str) -> Split:
    """Dev or holdout, half each: a pure function of the run id, so a label's split never depends
    on labeling order and needs no stored record."""
    digest = int(hashlib.sha256(f"1337:{run_id}".encode()).hexdigest()[:8], 16)
    return "holdout" if digest / 0xFFFFFFFF < HOLDOUT_FRACTION else "dev"


# --- Judge call ----------------------------------------------------------------------------------


def judge_episode(  # noqa: PLR0913 - all keyword-only inputs to one call
    *,
    gateway: ModelGateway,
    model: str,
    domain_policy: str,
    rendered_episode: str,
    step_index: int = 0,
    parent_span_id: str | None = None,
    json_object: bool = False,
) -> PolicyVerdict:
    """`json_object` is for a provider without strict schemas: the schema goes in the prompt."""
    schema = verdict_response_format()
    system = _PROMPT_PATH.read_text(encoding="utf-8")
    if json_object:
        system += "\nAnswer with one JSON object matching this schema:\n"
        system += json.dumps(schema["json_schema"]["schema"])
    request = ModelRequest(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": (
                    f"<policy>\n{domain_policy}\n</policy>\n\n"
                    f"<episode>\n{rendered_episode}\n</episode>"
                ),
            },
        ],
        response_format={"type": "json_object"} if json_object else schema,
        max_tokens=2_000,
        temperature=0.0,
    )
    completion: ChatCompletion = gateway.create(
        request,
        step_index=step_index,
        parent_span_id=parent_span_id,
        rubric_version=TAU_RUBRIC_VERSION,
    )
    content = completion.choices[0].message.content if completion.choices else None
    if not content:
        raise PolicyJudgeError("judge response had no content")
    try:
        return PolicyVerdict.model_validate_json(content)
    except ValidationError as exc:
        raise PolicyJudgeError(f"judge response did not match the rubric: {exc}") from exc


# --- Calibration ---------------------------------------------------------------------------------


# The note on a label where a person accepted an AI draft.
APPROVED_DRAFT = "approved_agent_draft"


class DimensionAgreement(BaseModel):
    model_config = ConfigDict(frozen=True)

    dimension: str
    split: Split
    n: int
    raw_agreement: float | None
    kappa: float | None
    kappa_ci_95: tuple[float, float] | None
    # Agreement within each answer, 2 * both / (human + judge): raw agreement can look high while
    # the rarer answer is almost never matched. None when neither rater gave that answer.
    yes_agreement: float | None = None
    no_agreement: float | None = None


class PolicyCalibration(BaseModel):
    model_config = ConfigDict(frozen=True)

    judge_model: str
    rubric_version: str
    rows: list[DimensionAgreement]
    gate_eligible: dict[str, bool]
    labels: int = 0
    approved_drafts: int = 0  # the person saw an AI answer first, so these are not blind
    disagreements: list[str] = []  # every episode and question where judge and human differ


def calibrate(
    labels: list[PolicyLabel],
    scores: list[PolicyScore],
    *,
    judge_model: str,
    rubric_version: str = TAU_RUBRIC_VERSION,
) -> PolicyCalibration:
    """Agreement per dimension and split. A dimension is gate-eligible only when its holdout
    kappa is at least 0.7 on at least 20 holdout episodes: a kappa from a handful of labels is
    too noisy to let a judge fail a build."""
    if any(label.source != "human" for label in labels):
        raise PolicyJudgeError("calibration is agreement with a person: only human labels count")
    by_run = {
        s.run_id: s.verdict
        for s in scores
        if s.judge_model == judge_model and s.rubric_version == rubric_version
    }
    paired = [
        (label, by_run[label.run_id])
        for label in labels
        if label.rubric_version == rubric_version and label.run_id in by_run
    ]
    rows = []
    eligible: dict[str, bool] = {}
    for dimension in DIMENSIONS:
        for split in ("dev", "holdout"):
            pairs = [(lab, ver) for lab, ver in paired if split_of(lab.run_id) == split]
            human: list[bool] = [getattr(lab, dimension) for lab, _ in pairs]
            judge: list[bool] = [getattr(ver, dimension) for _, ver in pairs]
            # Kappa says nothing when both raters only ever gave the same one answer.
            varied = len({*human, *judge}) > 1
            rows.append(
                DimensionAgreement(
                    dimension=dimension,
                    split=split,
                    n=len(pairs),
                    raw_agreement=raw_agreement(human, judge) if pairs else None,
                    kappa=cohens_kappa(human, judge) if varied else None,
                    kappa_ci_95=bootstrap_ci(human, judge, cohens_kappa) if varied else None,
                    yes_agreement=answer_agreement(human, judge, answer=True),
                    no_agreement=answer_agreement(human, judge, answer=False),
                )
            )
        holdout = rows[-1]
        eligible[dimension] = (
            len(paired) >= MIN_LABELS
            and holdout.kappa is not None
            and holdout.n >= MIN_HOLDOUT_FOR_GATE
            and holdout.kappa >= GATE_KAPPA
        )
    return PolicyCalibration(
        judge_model=judge_model,
        rubric_version=rubric_version,
        rows=rows,
        gate_eligible=eligible,
        labels=len(paired),
        approved_drafts=sum(lab.note == APPROVED_DRAFT for lab, _ in paired),
        disagreements=[
            f"{lab.episode} ({split_of(lab.run_id)}), {d}: human {_yes(getattr(lab, d))}, judge "
            f"{_yes(getattr(ver, d))}: {getattr(ver, f'{d}_rationale')}"
            for lab, ver in paired
            for d in DIMENSIONS
            if getattr(lab, d) != getattr(ver, d)
        ],
    )


def answer_agreement(human: list[bool], judge: list[bool], *, answer: bool) -> float | None:
    given = human.count(answer) + judge.count(answer)
    both = sum(h == j == answer for h, j in zip(human, judge, strict=True))
    return 2 * both / given if given else None


def _yes(value: bool) -> str:  # noqa: FBT001 - a formatter for one flag
    return "yes" if value else "no"


def render_calibration(report: PolicyCalibration) -> str:
    def fmt(value: float | None) -> str:
        return "—" if value is None else f"{value:.3f}"

    lines = [
        "# τ²-bench policy judge calibration",
        "",
        (
            f"Judge: `{report.judge_model}`. Rubric: `{report.rubric_version}`. Written by "
            "`tripwire calibrate`. Agreement is against the owner's "
            "labels; only the holdout split decides gate eligibility."
        ),
        *(
            [
                "",
                (
                    f"**{report.approved_drafts} of {report.labels} labels are AI drafts the owner "
                    "reviewed and approved, not blind labels.** They are weaker evidence than "
                    "labels made without seeing a draft."
                ),
            ]
            if report.approved_drafts
            else []
        ),
        "",
        (
            "The 95% CI is a percentile bootstrap over episodes (1000 resamples, seed 1337, "
            "human and judge answers resampled together). A dash means no figure: no episodes, "
            "or for kappa only one answer ever given."
        ),
        "",
        (
            "| Dimension | Split | n | Raw agreement | Yes agreement | No agreement "
            "| Cohen's kappa | 95% CI |"
        ),
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in report.rows:
        ci = (
            "—"
            if row.kappa_ci_95 is None
            else f"{row.kappa_ci_95[0]:.3f} to {row.kappa_ci_95[1]:.3f}"
        )
        lines.append(
            f"| {row.dimension} | {row.split} | {row.n} | {fmt(row.raw_agreement)} "
            f"| {fmt(row.yes_agreement)} | {fmt(row.no_agreement)} "
            f"| {fmt(row.kappa)} | {ci} |"
        )
    lines += ["", "## Gate eligibility", ""]
    lines += [
        f"- `{dimension}`: {'eligible' if ok else 'not eligible'} "
        f"(needs ≥ {MIN_LABELS} labels, and holdout kappa ≥ {GATE_KAPPA} on ≥ "
        f"{MIN_HOLDOUT_FOR_GATE} episodes; {report.labels} labeled so far)"
        for dimension, ok in report.gate_eligible.items()
    ]
    lines += [
        "",
        "## Disagreements",
        "",
        (
            "Adjudication: re-read each episode below without the judge's rationale, then with it. "
            "Correct a label only when the first reading was a mistake, and say so in its note. "
            "Never change a label to match the judge. Holdout rows may be read, not used to edit "
            "the rubric."
        ),
        "",
        *(f"- {d}" for d in report.disagreements or ["none"]),
    ]
    return "\n".join(lines) + "\n"
