"""Publish addon/MarketLadder to Fletch with fresh Blackwater history inside (History.lua), so players only update
in Fletch and /reload. A WoW addon cannot reach the internet: the history has to ride in the package.

  uv run python scripts/publish_addon.py            data build: published 10.1.N -> 10.1.N+1 (the scheduled task)
  uv run python scripts/publish_addon.py --code     the committed .toc version as is (post-commit hook, after a bump)
  add --check                                       everything but the publish: Fletch's check instead

Versions: the committed .toc holds MAJOR.MINOR.PATCH of the last code release; a code release bumps MINOR (never only
PATCH), each data build bumps PATCH of what is published. The committed files are published (git archive HEAD), never
the working tree, and nothing is published unless Blackwater gave a full history (Fletch has no rollback).
"""

import argparse
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ADDON = "addon/MarketLadder"
NAME = "MarketLadder"
MIN_ITEMS = 3000  # a normal export has ~5700 items (every item with sales evidence); fewer means Blackwater answered badly - do not ship it


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)


def parse_version(v: str) -> tuple[int, int, int]:
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", v.strip())
    if not m:
        raise SystemExit(f"version {v!r} is not MAJOR.MINOR.PATCH")
    return int(m[1]), int(m[2]), int(m[3])


def published_version(fletch: Path) -> tuple[int, int, int] | None:
    r = run([str(fletch), "--dev", "list"])
    if r.returncode:
        raise SystemExit(f"Fletch list failed:\n{r.stdout}{r.stderr}")
    m = re.search(rf"^{NAME}\s+(\S+)", r.stdout, re.M)
    return parse_version(m[1]) if m else None


def next_version(toc: tuple, published: tuple | None, code: bool) -> tuple[int, int, int]:
    if code:
        if published and toc <= published:
            raise SystemExit(f".toc {'.'.join(map(str, toc))} is not above the published "
                             f"{'.'.join(map(str, published))}: bump MINOR for a code release")
        return toc
    if not published or published[:2] != toc[:2]:
        raise SystemExit(f"the code version {'.'.join(map(str, toc))} is not published yet: run with --code first")
    return published[0], published[1], published[2] + 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--code", action="store_true", help="publish the committed .toc version (a code release)")
    ap.add_argument("--check", action="store_true", help="Fletch's check instead of publish")
    args = ap.parse_args()
    fletch = Path(os.environ.get("LOCALAPPDATA", "")) / "Fletch" / "Fletch.exe"
    if not fletch.exists():
        raise SystemExit(f"{fletch} not found")

    toc_text = run(["git", "show", f"HEAD:{ADDON}/{NAME}.toc"], check=True).stdout
    toc = parse_version(re.search(r"^## Version:\s*(\S+)", toc_text, re.M)[1])
    version = ".".join(map(str, next_version(toc, published_version(fletch), args.code)))

    with tempfile.TemporaryDirectory() as tmp:
        archive = subprocess.run(["git", "archive", "HEAD", ADDON], cwd=REPO, capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(tmp, filter="data")
        folder = Path(tmp) / ADDON
        toc_path = folder / f"{NAME}.toc"
        toc_path.write_text(re.sub(r"^## Version:.*$", f"## Version: {version}", toc_text, flags=re.M), encoding="utf-8")

        r = run([sys.executable, "-m", "wow_market", "export-history", "--addon-dir", str(folder)],
                env=os.environ | {"PYTHONIOENCODING": "utf-8"})
        print(r.stdout.strip(), r.stderr.strip(), sep="\n")
        n = re.search(r"\bn=(\d+),", (folder / "History.lua").read_text(encoding="utf-8"))
        if r.returncode or not n or int(n[1]) < MIN_ITEMS:
            print(f"NOT published: the history export failed or is too small ({n[1] if n else 0} items)")
            return 1

        cmd = "check" if args.check else "publish"
        r = run([str(fletch), "--dev", cmd, str(folder)])
        print(f"{NAME} {version} ({n[1]} items of history): Fletch {cmd}\n{r.stdout.strip()}")
        return r.returncode


if __name__ == "__main__":
    sys.exit(main())
