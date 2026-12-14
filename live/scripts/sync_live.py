"""Mirror the deployable project files into ``live/``.

``live/`` is the folder that gets uploaded to the server. It must always match
the working copy exactly, so every task ends by running::

    python -m scripts.sync_live            # copy new/changed files into live/
    python -m scripts.sync_live --check    # exit 1 if live/ is out of date

Everything is mirrored EXCEPT the paths in ``EXCLUDE`` (git data, tests,
prompts, local secrets, databases, caches). Files that exist in ``live/`` but
no longer exist in the project are only REPORTED, never deleted automatically:
pass ``--prune`` to delete them, and only after the owner has agreed.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIVE = ROOT / "live"

#: Top-level names (files or folders) that never go to the server.
EXCLUDE_TOP = {
    ".git",
    ".gitignore",
    ".vscode",
    ".claude",       # local preview/launch settings
    ".pytest_cache",
    ".env",          # real secrets stay on each machine; .env.example is copied
    ".venv-test",    # local test venv (created with uv)
    "uv",            # mirrored toolchain cache from the uv download
    "live",
    "tests",
    "prompts",
    "mockups",
    "data",          # local database files
    "requirements-dev.txt",
    "test-out.txt",
    "e2e_check.py",   # one-off E2E service check script; stays on the dev machine
}
#: Names skipped at any depth.
EXCLUDE_ANY = {"__pycache__"}
EXCLUDE_SUFFIX = {".pyc", ".db", ".db-wal", ".db-shm", ".sqlite"}


def _wanted(rel: Path) -> bool:
    if rel.parts[0] in EXCLUDE_TOP:
        return False
    if any(part in EXCLUDE_ANY for part in rel.parts):
        return False
    return rel.suffix not in EXCLUDE_SUFFIX


def source_files() -> dict[Path, Path]:
    """Relative path -> absolute source path for every file that belongs in live/."""
    files: dict[Path, Path] = {}
    for path in ROOT.rglob("*"):
        if path.is_file():
            rel = path.relative_to(ROOT)
            if _wanted(rel):
                files[rel] = path
    return files


def live_files() -> dict[Path, Path]:
    if not LIVE.exists():
        return {}
    return {
        p.relative_to(LIVE): p
        for p in LIVE.rglob("*")
        if p.is_file() and not any(part in EXCLUDE_ANY for part in p.relative_to(LIVE).parts)
    }


def diff() -> tuple[list[Path], list[Path], list[Path]]:
    """Return (missing in live, different in live, extra in live)."""
    src, dst = source_files(), live_files()
    missing = sorted(rel for rel in src if rel not in dst)
    changed = sorted(
        rel for rel in src if rel in dst and src[rel].read_bytes() != dst[rel].read_bytes()
    )
    extra = sorted(rel for rel in dst if rel not in src)
    return missing, changed, extra


def sync(prune: bool = False) -> int:
    missing, changed, extra = diff()
    src = source_files()
    for rel in missing + changed:
        target = LIVE / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src[rel], target)
    for rel in missing:
        print(f"added    live/{rel.as_posix()}")
    for rel in changed:
        print(f"updated  live/{rel.as_posix()}")
    for rel in extra:
        if prune:
            (LIVE / rel).unlink()
            print(f"DELETED  live/{rel.as_posix()}")
        else:
            print(f"EXTRA    live/{rel.as_posix()}  (not in project; kept - run --prune after OK)")
    print(f"live/ synced: {len(missing)} added, {len(changed)} updated, {len(extra)} extra")
    return 0


def check() -> int:
    missing, changed, extra = diff()
    for label, items in (("missing", missing), ("out of date", changed), ("extra", extra)):
        for rel in items:
            print(f"{label:12} live/{rel.as_posix()}")
    if missing or changed or extra:
        print("live/ is NOT in sync - run: python -m scripts.sync_live")
        return 1
    print("live/ is in sync")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.sync_live")
    parser.add_argument("--check", action="store_true", help="only report; exit 1 if out of sync")
    parser.add_argument("--prune", action="store_true", help="delete files in live/ that the project no longer has")
    args = parser.parse_args(argv)
    return check() if args.check else sync(prune=args.prune)


if __name__ == "__main__":
    sys.exit(main())
