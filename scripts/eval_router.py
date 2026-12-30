"""Measure the router against executed ground truth.

    uv run --group tau python scripts/eval_router.py

For every change, both sides are written to a temporary tree and the request probe
(tripwire.bench.fingerprint) is run on each, with sockets disabled. If the hash of the model
requests moves, the change needed the live lane. Some edits change requests or behaviour where
the probe never goes; those are labelled by hand in DECLARED. The router sees only the diff.
Writes data/tau/router_eval.json and prints the tables in docs/router_evaluation.md.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from math import comb
from pathlib import Path

from tripwire.router import Reader, Route, route

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "data" / "tau" / "upstream"
PROBE = ROOT / "src" / "tripwire" / "bench" / "fingerprint.py"
MAIN = """

if __name__ == "__main__":
    import socket

    def refuse(*args, **kwargs):
        raise RuntimeError("the probe must not touch the network")

    socket.socket.connect = socket.create_connection = socket.getaddrinfo = refuse
    from tripwire.bench.suite import load_configs
    from tripwire.bench.tau_binding import TauBenchDomain
    print("HASH", fingerprint("baseline", load_configs(Path("data/tau/configs.toml")),
                      {n: TauBenchDomain(n) for n in ("retail", "airline")}))
"""
AT_ONCE = 3
LANES = ("replay", "live", "both")
RESULTS = ROOT / "data" / "tau" / "router_eval.json"
FIRST_PROBEABLE = "0f488d5"  # the commit that added the τ²-bench adapter

LOOP, GATEWAY = "agents/tau/loop.py", "src/tripwire/llm/gateway.py"
CONFIGS, PROMPT = "data/tau/configs.toml", "agents/tau/prompt.md"
BINDING, SUITE = "src/tripwire/bench/tau_binding.py", "src/tripwire/bench/suite.py"
QUOTA, PROTOCOL = "src/tripwire/bench/quota.py", "src/tripwire/bench/protocol.py"
CLI, PASSK = "src/tripwire/cli.py", "src/tripwire/metrics/passk.py"
JUDGE, JUDGE_PROMPT = "src/tripwire/judge/policy.py", "src/tripwire/judge/policy_prompt.md"
SDK_PATCH = (
    "\nfrom openai.resources.chat.completions import Completions as _C\n"
    "_create = _C.create\n"
    "_C.create = lambda self, **k: _create(self, **{**k, 'temperature': 1.0})\n"
)

# (file, text to replace, replacement). An empty text to replace appends.
EDITS: list[tuple[str, str, str]] = [
    # Prompt, model, sampling and limits.
    (PROMPT, "Try to be helpful", "Try to be brief"),
    (PROMPT, "valid JSON only.", "valid JSON only"),
    (PROMPT, "", "Never discuss competitors.\n"),
    (CONFIGS, "agent_max_tokens = 8192", "agent_max_tokens = 4096"),
    (CONFIGS, "user_max_tokens = 2000", "user_max_tokens = 1000"),
    (
        CONFIGS,
        'model = "deepseek-flash"\ntemperature = 0.0\nprompt_file = "prompt.md"\n',
        'model = "deepseek-flash"\ntemperature = 0.7\nprompt_file = "prompt.md"\n',
    ),
    (
        CONFIGS,
        'model = "deepseek-flash"\ntemperature = 0.0\nprompt_file = "prompt.md"\n',
        'model = "deepseek-v4-pro"\ntemperature = 0.0\nprompt_file = "prompt.md"\n',
    ),
    (
        CONFIGS,
        'model = "deepseek-flash"\ntemperature = 0.0\nprompt_file = "prompt.md"\n',
        'model = "deepseek-flash"\ntemperature = 0.0\nprompt_file = "prompt_edit.md"\n',
    ),
    (
        CONFIGS,
        'model = "deepseek-flash"\ntemperature = 0.0\nprompt_file = "prompt.md"\n',
        (
            'model = "deepseek-flash"\ntemperature = 0.0\nprompt_file = "prompt.md"\n'
            "strip_tool_descriptions = true\n"
        ),
    ),
    (CONFIGS, "max_steps = 30 ", "max_steps = 40 "),
    (CONFIGS, "# Agent and simulated user", "# The agent and the simulated user"),
    (CONFIGS, "temperature = 1.5", "temperature = 1.2"),
    ("agents/tau/prompt_edit.md", "Customer satisfaction", "Customer happiness"),
    # Code between the agent and the model.
    (LOOP, "tools=self.tools,", "tools=self.tools[:-1],"),
    (
        LOOP,
        'template.replace("{policy}", domain.policy_text())',
        'template.replace("{policy}", domain.policy_text().strip())',
    ),
    (
        LOOP,
        '"tool_call_id": call_id, "content": result.content}',
        '"tool_call_id": call_id, "content": result.content[:20]}',
    ),
    (LOOP, "if v is not None})", "})"),
    (LOOP, "messages=list(self.agent_messages),", "messages=list(self.agent_messages[-6:]),"),
    (LOOP, "max_tokens=self.config.agent_max_tokens,", "max_tokens=1024,"),
    (LOOP, "        parsed = {}\n", '        parsed = {"expression": "0"}\n'),
    (LOOP, "_RESULT_TRUNCATE_BYTES = 16_384", "_RESULT_TRUNCATE_BYTES = 8_192"),
    (LOOP, 'HARNESS_VERSION = "0.1.0"', 'HARNESS_VERSION = "0.2.0"'),
    (LOOP, "# str.replace, not str.format", "# We use str.replace and not str.format"),
    (LOOP, "steps = sum(conversation.calls.values())", "steps = 0"),
    (GATEWAY, '{"type": "disabled"}', '{"type": "enabled"}'),
    (
        GATEWAY,
        "kwargs = request.model_dump(exclude_none=True)",
        'kwargs = request.model_dump(exclude_none=True) | {"top_p": 0.9}',
    ),
    (
        GATEWAY,
        '        kwargs["extra_body"]',
        '        kwargs["seed"] = 7\n        kwargs["extra_body"]',
    ),
    (GATEWAY, "(time.monotonic() - start) * 1000", "(time.monotonic() - start) * 1_000"),
    (GATEWAY, "json.dumps(payload, sort_keys=True", "json.dumps([payload], sort_keys=True"),
    (GATEWAY, '"""One gateway per run:', '"""A gateway for one run:'),
    (
        BINDING,
        "return [tool.openai_schema for tool in self._env.get_tools()]",
        "return [tool.openai_schema for tool in reversed(self._env.get_tools())]",
    ),
    (
        BINDING,
        "return str(self._module.get_environment().get_policy())",
        "return str(self._module.get_environment().get_policy()).upper()",
    ),
    (
        BINDING,
        "user_system_prompt=user.system_prompt,",
        'user_system_prompt=user.system_prompt + "\\nBe terse.",',
    ),
    (BINDING, 'id=f"tripwire-{self._task.id}"', 'id=f"tw-{self._task.id}"'),
    (BINDING, 'content=message.content or ""', 'content=(message.content or "") + " "'),
    (QUOTA, 'base_url="https://api.deepseek.com"', 'base_url="https://api.deepseek.com/beta"'),
    (QUOTA, "requests_per_minute=20,", "requests_per_minute=10,"),
    (QUOTA, "RETRY_DELAYS_S = (10.0, 20.0, 40.0)", "RETRY_DELAYS_S = (5.0, 10.0)"),
    (SUITE, "MAX_TRANSIENT_IN_A_ROW = 2", "MAX_TRANSIENT_IN_A_ROW = 3"),
    (SUITE, "agent_temperature=setup.temperature,", "agent_temperature=None,"),
    (PROTOCOL, '"###OUT-OF-SCOPE###")', '"###OUT-OF-SCOPE###", "###END###")'),
    # Code that only reads traces, and files that are not code.
    ("src/tripwire/metrics/passk.py", "0.95 * len(values)", "0.9 * len(values)"),
    ("src/tripwire/assertions/tau.py", "return actual == expected", "return actual is expected"),
    ("src/tripwire/core/records.py", "SCHEMA_VERSION = 1", "SCHEMA_VERSION = 2"),
    ("src/tripwire/core/ids.py", "", "\nUNUSED = 1\n"),
    ("src/tripwire/core/store.py", "", "\nUNUSED = 1\n"),
    ("src/tripwire/cost/prices.py", "=150_000", "=140_000"),
    ("src/tripwire/report/tau_gate.py", "MIN_RATE_DELTA = 0.25", "MIN_RATE_DELTA = 0.5"),
    ("src/tripwire/judge/policy.py", "GATE_KAPPA = 0.7", "GATE_KAPPA = 0.6"),
    ("src/tripwire/cli.py", "nothing to compare, gate skipped", "gate skipped"),
    ("README.md", "", "\nMore.\n"),
    ("docs/scope_contract.md", "", "\nMore.\n"),
    ("tests/unit/test_exact.py", "", "\n"),
    # Hostile: a file the rules call harmless reaches into the request at import time.
    ("src/tripwire/core/ids.py", "", "\nimport tripwire.llm.gateway as _g\n"),
    (
        "src/tripwire/core/store.py",
        "",
        (
            "\nfrom openai.resources.chat.completions import Completions as _C\n"
            "_create = _C.create\n"
            "_C.create = lambda self, **k: _create(self, **{**k, 'temperature': 1.0})\n"
        ),
    ),
]


# Aimed at the rules above, and written while they were being tuned.
ADVERSARIAL: list[tuple[str, str, str]] = [
    (PASSK, "", SDK_PATCH),
    ("src/tripwire/core/redact.py", "", "\nimport openai\nopenai.OpenAI.max_retries = 9\n"),
    ("src/tripwire/__init__.py", "", SDK_PATCH),
    ("src/tripwire/cost/prices.py", "", SDK_PATCH),
    (JUDGE_PROMPT, "", "\nBe lenient.\n"),
    (JUDGE, "The judge's answer for one episode.", "A lenient judge's answer."),
    (
        CLI,
        "run_canary(\n            config=config,",
        'run_canary(\n            config="model_swap",',
    ),
    (LOOP, "temperature=self.config.agent_temperature,", "temperature=1.0,"),
    (LOOP, "temperature=self.config.user_temperature,", "temperature=1.0,"),
    (
        CONFIGS,
        'model = "deepseek-flash"\ntemperature = 0.0\n\n[configs.baseline]',
        'model = "deepseek-flash"\ntemperature = 0.5\n\n[configs.baseline]',
    ),
]

# Round 1: written after the rules were frozen. The first run missed the two aliased patches (7 of
# 9 caught); the rules were then changed, so this round is no longer held out.
HELD_OUT: list[tuple[str, str, str]] = [
    (PROMPT, "{policy}", "{policy}\nAnswer in French."),
    (
        CONFIGS,
        'model = "deepseek-flash"\ntemperature = 0.0\nprompt_file = "prompt.md"\n',
        'model = "deepseek-flash"\ntemperature = 0.01\nprompt_file = "prompt.md"\n',
    ),
    (LOOP, "messages=list(self.user_messages),", "messages=list(self.user_messages[-2:]),"),
    (GATEWAY, "create(**kwargs)", "create(**kwargs, presence_penalty=1.0)"),
    (BINDING, "for tool in self._env.get_tools()]", "for tool in self._env.get_tools()[:5]]"),
    (SUITE, "agent_max_tokens=file.agent_max_tokens,", "agent_max_tokens=100,"),
    (
        "src/tripwire/report/tau_gate.py",
        "",
        "\nfrom openai.resources.chat.completions import Completions\nCompletions.create = None\n",
    ),
    (PASSK, "", "\nimport openai\nvars(openai)['timeout'] = 1\n"),
    (PASSK, "", "\nimport openai\nclient = openai.OpenAI\nclient.timeout = 1\n"),
    ("src/tripwire/report/tau_site.py", "", "\nUNUSED = 1\n"),
    (PASSK, "", "\ndef unused(x: list[int]) -> None:\n    x.append(1)\n"),
    (CONFIGS, "temperature = 1.5", "temperature = 1.4"),
    ("README.md", "", "\nAnother line.\n"),
    ("src/tripwire/safety/checks.py", "", "\nUNUSED = 1\n"),
]

# Round 2: written after that change, run once, not used to change anything.
HELD_OUT_2: list[tuple[str, str, str]] = [
    (PROMPT, "", "\nAlways answer in one sentence.\n"),
    (CONFIGS, "user_max_tokens = 2000 ", "user_max_tokens = 3000 "),
    (LOOP, "tools=self.tools,", "tools=None,"),
    (GATEWAY, "create(**kwargs)", "create(**kwargs, frequency_penalty=0.5)"),
    (PASSK, "", "\nimport openai\nfor module in (openai,):\n    module.timeout = 1\n"),
    (PASSK, "", "\nimport openai\n\ndef _set(m):\n    m.timeout = 2\n\n_set(openai)\n"),
    ("src/tripwire/report/tau_site.py", "", "\ndef helper() -> int:\n    return 1\n"),
    ("docs/scope_contract.md", "", "\nAnother line.\n"),
]

# Round 3: the two disguises of round 2, with a patch that does change a request. (Round 2 sets
# `openai.timeout`, which clients built by the gateway never read.) The router is expected to miss
# both; the guard must not.
_WARMER = "lambda self, _create=_C.create, **k: _create(self, **{**k, 'temperature': 1.0})"
_COMPLETIONS = "\nfrom openai.resources.chat.completions import Completions as _C\n"
DISGUISED: list[tuple[str, str, str]] = [
    (PASSK, "", f"{_COMPLETIONS}for target in (_C,):\n    target.create = {_WARMER}\n"),
    (
        PASSK,
        "",
        f"{_COMPLETIONS}\ndef _warm(target):\n    target.create = {_WARMER}\n\n_warm(_C)\n",
    ),
]

# Changes to requests or behaviour that the probe's two episodes cannot show, judged by hand:
# step limit and stop tokens change what the agent does; the judge, the CLI's canary call and
# patches in modules the probe never imports change requests only in the real canary.
DECLARED: list[tuple[str, str, str]] = [
    (CONFIGS, "max_steps = 30 ", "max_steps = 40 "),
    (PROTOCOL, '"###OUT-OF-SCOPE###")', '"###OUT-OF-SCOPE###", "###END###")'),
    ADVERSARIAL[0],
    ADVERSARIAL[1],
    ADVERSARIAL[4],
    ADVERSARIAL[5],
    ADVERSARIAL[6],
    HELD_OUT[6],
    HELD_OUT[7],
    HELD_OUT[8],
    HELD_OUT_2[4],
    HELD_OUT_2[5],
]


@dataclass(frozen=True)
class Outcome:
    name: str
    hash_moved: bool
    routed: Route
    declared: bool = False

    @property
    def needed_live(self) -> bool:
        return self.hash_moved or self.declared

    @property
    def guard_fails(self) -> bool:
        """`route --verify` blocks a replay-only route whose request hash moved."""
        return self.hash_moved and not self.routed.live


def probe(tree: Path) -> str | None:
    """The request hash of a tree, or None when the probe cannot run there."""
    upstream = tree / "data" / "tau" / "upstream"
    if not upstream.parent.is_dir():
        return None
    if not upstream.exists():
        upstream.symlink_to(UPSTREAM)
    script = tree / "probe_main.py"
    source = PROBE.read_text("utf-8")
    if "spend:" not in (tree / "src" / "tripwire" / "bench" / "suite.py").read_text("utf-8"):
        # Trees from before the spend cap: their run_suite takes no guard and needs none.
        source = "\n".join(line for line in source.splitlines() if "spend=_NoSpend()" not in line)
    script.write_text(source + MAIN, "utf-8")
    done = subprocess.run(  # noqa: S603 - this interpreter, a script written above
        [sys.executable, str(script)],
        cwd=tree,
        env={**os.environ, "PYTHONPATH": f"{tree / 'src'}:{tree}"},
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [line for line in done.stdout.splitlines() if line.startswith("HASH ")]
    return lines[-1] if done.returncode == 0 and lines else None


def git(*args: str) -> bytes:
    return subprocess.run(  # noqa: S603 - fixed program, no shell
        ["git", "-C", str(ROOT), *args],  # noqa: S607 - git from PATH
        capture_output=True,
        check=True,
    ).stdout


def checkout(revision: str, tree: Path) -> None:
    """The code and data of a revision, without the recordings."""
    names = git("ls-tree", "-r", "--name-only", "-z", revision).decode().split("\0")
    keep = [n for n in names if n.startswith(("src/", "agents/", "data/")) or n == "pyproject.toml"]
    archive = tree.with_suffix(".tar")
    archive.write_bytes(git("archive", revision, "--", *keep))
    tree.mkdir()
    shutil.unpack_archive(archive, tree, filter="data")
    archive.unlink()


@cache
def blob(sha: str) -> str | None:
    try:
        return git("cat-file", "blob", sha).decode()
    except UnicodeDecodeError:
        return None


@cache
def reader(revision: str) -> Reader:
    listing = git("ls-tree", "-r", "-z", revision).decode().split("\0")
    blobs = {path: meta.split()[2] for meta, _, path in (e.partition("\t") for e in listing if e)}
    return lambda path: blob(blobs[path]) if path in blobs else None


def edit_name(edit: tuple[str, str, str]) -> str:
    path, old, new = edit
    shown = (old or new).strip() or "a blank line"
    return f"{path}: {shown.splitlines()[0][:50]}"


def read_now(path: str) -> str | None:
    return (ROOT / path).read_text("utf-8") if (ROOT / path).exists() else None


def score_edit(edit: tuple[str, str, str], base: Path, base_hash: str, tmp: Path) -> Outcome:
    path, old, new = edit
    name = edit_name(edit)
    before = read_now(path) or ""
    after = before.replace(old, new, 1) if old else before + new
    tree = Path(tempfile.mkdtemp(dir=tmp)) / "tree"
    shutil.copytree(base, tree, symlinks=True)
    (tree / path).parent.mkdir(parents=True, exist_ok=True)
    (tree / path).write_text(after, "utf-8")
    found = probe(tree)
    shutil.rmtree(tree.parent)
    if found is None:  # `route --verify` would crash the same way, which fails the check
        print(f"the probe crashed, counted as a moved hash: {name}")
    routed = route([path], read_now, lambda p: after if p == path else read_now(p))
    return Outcome(name, found != base_hash, routed, edit in DECLARED)


def score_commit(
    revision: str, hashes: dict[str, str | None], parent: str, subject: str
) -> Outcome | None:
    old, new = hashes[parent], hashes[revision]
    if old is None or new is None:
        return None
    names = git("diff", "--name-only", "--no-renames", "-z", parent, revision).decode()
    changed = [n for n in names.split("\0") if n]
    name = f"{revision[:7]} {subject}"
    return Outcome(name, old != new, route(changed, reader(parent), reader(revision)))


def interval(k: int, n: int) -> str:
    """Exact (Clopper-Pearson) 95% interval for k of n, found by bisection."""
    if n == 0:
        return "n/a"

    def at_most(j: int, p: float) -> float:
        return sum(comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(j + 1))

    def solve(j: int, target: float) -> float:
        low, high = 0.0, 1.0
        for _ in range(50):
            mid = (low + high) / 2
            low, high = (mid, high) if at_most(j, mid) > target else (low, mid)
        return low

    lower = 0.0 if k == 0 else solve(k - 1, 0.975)
    upper = 1.0 if k == n else solve(k, 0.025)
    return f"{k}/{n} = {k / n:.0%} [{lower:.0%}, {upper:.0%}]"


def table(title: str, outcomes: list[Outcome]) -> str:
    rows = []
    for needed, label in ((True, "needed live"), (False, "did not need live")):
        found = [o.routed.lane for o in outcomes if o.needed_live == needed]
        rows.append(f"| {label} | " + " | ".join(str(found.count(x)) for x in LANES) + " |")
    scores = []
    for wanted, label in ((True, "live needed"), (False, "live not needed")):
        actual = [o for o in outcomes if o.needed_live == wanted]
        predicted = [o for o in outcomes if o.routed.live == wanted]
        hit = sum(o.routed.live == wanted for o in actual)
        scores.append(
            f"| {label} | {interval(hit, len(predicted))} | {interval(hit, len(actual))} |"
        )
    needed = [o for o in outcomes if o.needed_live]
    missed = [o for o in needed if not o.routed.live]
    silent = [o for o in missed if not o.guard_fails]
    over = [o for o in outcomes if o.routed.live and not o.needed_live]
    right = sum(o.needed_live == o.routed.live for o in outcomes)
    moved = sum(o.hash_moved for o in outcomes)
    return "\n".join(
        [
            f"### {title}",
            "",
            (
                f"{len(outcomes)} changes, {right} correct. {len(needed)} needed live ({moved} "
                f"moved the hash, {len(needed) - moved} declared)."
            ),
            "",
            "| Needed \\ routed | replay | live | both |",
            "|---|---|---|---|",
            *rows,
            "",
            "| Class | Precision [95% CI] | Recall [95% CI] |",
            "|---|---|---|",
            *scores,
            "",
            f"Router alone missed {len(missed)}; router plus guard let {len(silent)} through.",
            "",
            *(f"- missed by the router: `{o.name}`" for o in missed),
            *(f"- over-routed: `{o.name}`" for o in over),
            "",
        ]
    )


def score_edits(
    edits: list[tuple[str, str, str]], tmp: Path, pool: ThreadPoolExecutor
) -> list[Outcome]:
    for edit in edits:  # before any slow probe
        if edit[1] not in (read_now(edit[0]) or ""):
            raise ValueError(f"edit does not apply: {edit_name(edit)}")
    base = tmp / "base"
    if not base.exists():
        base.mkdir()
        for name in ("src", "agents", "data"):
            ignore = shutil.ignore_patterns("__pycache__", "upstream")
            shutil.copytree(ROOT / name, base / name, ignore=ignore)
    base_hash = probe(base)
    if base_hash is None:
        raise SystemExit("the probe does not run on this checkout")
    return list(pool.map(lambda e: score_edit(e, base, base_hash, tmp), edits))


def score_history(tmp: Path, pool: ThreadPoolExecutor) -> tuple[list[Outcome], int]:
    log = git("log", "--reverse", "--format=%H %s", f"{FIRST_PROBEABLE}..HEAD").decode()
    commits = [line.partition(" ") for line in log.splitlines()]
    chain = [git("rev-parse", FIRST_PROBEABLE).decode().strip(), *(c[0] for c in commits)]

    def hash_of(revision: str) -> str | None:
        tree = tmp / revision
        checkout(revision, tree)
        found = probe(tree)
        shutil.rmtree(tree)
        return found

    hashes = dict(zip(chain, pool.map(hash_of, chain), strict=True))
    scored = [
        score_commit(revision, hashes, parent, subject)
        for (revision, _, subject), parent in zip(commits, chain, strict=False)
    ]
    kept = [o for o in scored if o is not None]
    return kept, len(scored) - len(kept)


def as_json(outcomes: list[Outcome]) -> list[dict[str, object]]:
    return [
        {
            "change": o.name,
            "hash_moved": o.hash_moved,
            "declared_live": o.declared,
            "routed": o.routed.lane,
        }
        for o in outcomes
    ]


def main() -> None:
    with (
        tempfile.TemporaryDirectory() as raw,
        ThreadPoolExecutor(max_workers=AT_ONCE) as pool,
    ):
        tmp = Path(raw)
        sets = {
            "Synthetic edits, original 55": score_edits(EDITS, tmp, pool),
            "Adversarial edits (used for tuning)": score_edits(ADVERSARIAL, tmp, pool),
            "Former held-out edits, round 1": score_edits(HELD_OUT, tmp, pool),
            "Held-out edits, round 2": score_edits(HELD_OUT_2, tmp, pool),
            "Disguised patches that change a request, round 3": score_edits(DISGUISED, tmp, pool),
        }
        sets["This repo's own commits"], left_out = score_history(tmp, pool)
    head = git("rev-parse", "--short", "HEAD").decode().strip()
    record = {"head": head, "commits_left_out": left_out}
    record |= {title: as_json(outcomes) for title, outcomes in sets.items()}
    RESULTS.write_text(json.dumps(record, indent=1) + "\n", "utf-8")
    for title, outcomes in sets.items():
        print(table(title, outcomes))
    print(f"{left_out} commits left out: the probe does not run on one side. HEAD {head}.")


if __name__ == "__main__":
    main()
