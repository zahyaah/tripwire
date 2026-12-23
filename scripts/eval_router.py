"""Measure the router against executed ground truth.

    uv run --group tau python scripts/eval_router.py edits
    uv run --group tau python scripts/eval_router.py history

For every change, both sides are written to a temporary tree and the request probe
(tripwire.bench.fingerprint) is run on each. If the hash of the model requests moves, the change
needed the live lane. The router sees only the diff. Two sets: edits listed below, and this repo's
own commits wherever the probe runs on both sides.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from tripwire.router import Route, route

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "data" / "tau" / "upstream"
PROBE = ROOT / "src" / "tripwire" / "bench" / "fingerprint.py"
MAIN = """

if __name__ == "__main__":
    from tripwire.bench.suite import load_configs
    from tripwire.bench.tau_binding import TauBenchDomain
    print("HASH", fingerprint("baseline", load_configs(Path("data/tau/configs.toml")),
                      {n: TauBenchDomain(n) for n in ("retail", "airline")}))
"""
AT_ONCE = 3
FIRST_PROBEABLE = "0f488d5"  # the commit that added the τ²-bench adapter

LOOP, GATEWAY = "agents/tau/loop.py", "src/tripwire/llm/gateway.py"
CONFIGS, PROMPT = "data/tau/configs.toml", "agents/tau/prompt.md"
BINDING, SUITE = "src/tripwire/bench/tau_binding.py", "src/tripwire/bench/suite.py"
QUOTA, PROTOCOL = "src/tripwire/bench/quota.py", "src/tripwire/bench/protocol.py"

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


@dataclass(frozen=True)
class Outcome:
    name: str
    needed_live: bool
    routed: Route

    @property
    def right(self) -> bool:
        return self.needed_live == self.routed.live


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


def edit_name(edit: tuple[str, str, str]) -> str:
    path, old, new = edit
    shown = (old or new).strip() or "a blank line"
    return f"{path}: {shown.splitlines()[0][:50]}"


def score_edit(edit: tuple[str, str, str], base: Path, base_hash: str, tmp: Path) -> Outcome:
    path, old, new = edit
    name = edit_name(edit)
    before = (ROOT / path).read_text("utf-8")
    after = before.replace(old, new, 1) if old else before + new
    tree = Path(tempfile.mkdtemp(dir=tmp)) / "tree"
    shutil.copytree(base, tree, symlinks=True)
    (tree / path).parent.mkdir(parents=True, exist_ok=True)
    (tree / path).write_text(after, "utf-8")
    found = probe(tree)
    shutil.rmtree(tree.parent)
    if found is None:
        raise ValueError(f"the probe crashed on: {name}")

    def read_before(p: str) -> str | None:
        return (ROOT / p).read_text("utf-8") if (ROOT / p).exists() else None

    routed = route([path], read_before, lambda p: after if p == path else read_before(p))
    return Outcome(name, found != base_hash, routed)


def score_commit(
    revision: str, hashes: dict[str, str | None], parent: str, subject: str
) -> Outcome | None:
    old, new = hashes[parent], hashes[revision]
    if old is None or new is None:
        return None

    def reader(at: str):  # noqa: ANN202 - a Reader
        def read(path: str) -> str | None:
            try:
                return git("show", f"{at}:{path}").decode()
            except (subprocess.CalledProcessError, UnicodeDecodeError):
                return None

        return read

    names = git("diff", "--name-only", "--no-renames", "-z", parent, revision).decode()
    changed = [n for n in names.split("\0") if n]
    return Outcome(
        f"{revision[:7]} {subject}", old != new, route(changed, reader(parent), reader(revision))
    )


def table(title: str, outcomes: list[Outcome]) -> str:
    needed = [o for o in outcomes if o.needed_live]
    unneeded = [o for o in outcomes if not o.needed_live]
    under = [o for o in needed if not o.routed.live]
    over = [o for o in unneeded if o.routed.live]
    right = sum(o.right for o in outcomes)
    lines = [
        f"### {title}",
        "",
        "| Changes | Correct | Under-routed (missed) | Over-routed (wasted) |",
        "|---|---|---|---|",
        (
            f"| {len(outcomes)} | {right} ({right / len(outcomes):.0%}) | {len(under)} of "
            f"{len(needed)} that needed live | {len(over)} of {len(unneeded)} that did not |"
        ),
        "",
        *(f"- under-routed: `{o.name}`" for o in under),
        *(f"- over-routed: `{o.name}`" for o in over),
        "",
    ]
    return "\n".join(lines)


def score_edits(tmp: Path, pool: ThreadPoolExecutor) -> str:
    for edit in EDITS:  # before any slow probe
        if edit[1] not in (ROOT / edit[0]).read_text("utf-8"):
            raise ValueError(f"edit does not apply: {edit_name(edit)}")
    base = tmp / "base"
    base.mkdir()
    for name in ("src", "agents", "data"):
        ignore = shutil.ignore_patterns("__pycache__", "upstream")
        shutil.copytree(ROOT / name, base / name, ignore=ignore)
    base_hash = probe(base)
    if base_hash is None:
        raise SystemExit("the probe does not run on this checkout")
    outcomes = list(pool.map(lambda e: score_edit(e, base, base_hash, tmp), EDITS))
    return table("Synthetic edits", outcomes)


def score_history(tmp: Path, pool: ThreadPoolExecutor) -> str:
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
    left_out = len(scored) - len(kept)
    return (
        table("This repo's own commits", kept)
        + f"\n{left_out} commits left out: the probe does not run on one side.\n"
    )


def main() -> None:
    part = {"edits": score_edits, "history": score_history}[sys.argv[1]]
    with (
        tempfile.TemporaryDirectory() as raw,
        ThreadPoolExecutor(max_workers=AT_ONCE) as pool,
    ):
        print(part(Path(raw), pool))


if __name__ == "__main__":
    main()
