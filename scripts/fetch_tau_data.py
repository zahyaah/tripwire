"""Download τ²-bench's retail and airline data at the pinned commit and verify each file.

The `tau2` package does not ship its data, so TripWire fetches the files it needs into
`data/tau/upstream/` (gitignored) and points `TAU2_DATA_DIR` there (SPEC-tau-adapter.md
§ τ²-bench binding). Each file is checked against `data/tau/upstream.sha256`; a mismatch deletes
the file and exits non-zero. No API key is needed, so replay CI runs this too.

    uv run python scripts/fetch_tau_data.py            # fetch missing files, verify all
    uv run python scripts/fetch_tau_data.py --write-hashes   # maintainer only: re-pin hashes
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

COMMIT = "65e418bb7cea9cbf546811ac9ec96e7f4468e6c4"
BASE_URL = f"https://raw.githubusercontent.com/sierra-research/tau2-bench/{COMMIT}"
FILES = [
    "LICENSE",
    *(
        f"data/tau2/domains/{domain}/{name}"
        for domain in ("retail", "airline")
        for name in ("db.json", "policy.md", "tasks.json", "split_tasks.json")
    ),
    # The simulated user's guidelines are rendered from the English language pack.
    "data/tau2/multilingual/en/pack.yaml",
]
REPO_ROOT = Path(__file__).resolve().parents[1]
DEST = REPO_ROOT / "data" / "tau" / "upstream"
HASHES = REPO_ROOT / "data" / "tau" / "upstream.sha256"


def local_path(remote: str) -> Path:
    # data/tau2/... -> upstream/tau2/..., which is the layout TAU2_DATA_DIR expects.
    return DEST / remote.removeprefix("data/")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_hashes() -> dict[str, str]:
    pinned: dict[str, str] = {}
    for line in HASHES.read_text(encoding="utf-8").splitlines():
        if line.strip():
            digest, name = line.split(maxsplit=1)
            pinned[name] = digest
    return pinned


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write-hashes", action="store_true")
    args = parser.parse_args()

    for remote in FILES:
        path = local_path(remote)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            print(f"fetch {remote}")
            with urllib.request.urlopen(f"{BASE_URL}/{remote}", timeout=60) as response:
                path.write_bytes(response.read())

    if args.write_hashes:
        HASHES.write_text(
            "".join(f"{sha256(local_path(r))}  {r}\n" for r in FILES), encoding="utf-8"
        )
        print(f"wrote {HASHES.relative_to(REPO_ROOT)}")
        return 0

    pinned = load_hashes()
    bad = [r for r in FILES if pinned.get(r) != sha256(local_path(r))]
    for remote in bad:
        local_path(remote).unlink()
        print(f"hash mismatch, deleted: {remote}", file=sys.stderr)
    if bad:
        return 1
    print(f"ok: {len(FILES)} files verified in {DEST.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
