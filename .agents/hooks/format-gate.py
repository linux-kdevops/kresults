#!/usr/bin/env python3
# SPDX-License-Identifier: copyleft-next-0.3.1
"""PreToolUse hook: block format/ commits until designs/format.md is read."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

GIT_COMMIT_RE = re.compile(r"\bgit\b[^\n]*\bcommit\b")
FORMAT_DOC = "designs/format.md"


def _emit(obj: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")


def staged_format_files(cwd: str) -> list[str]:
    """Return staged paths under format/."""
    git = shutil.which("git")
    if not git:
        return []
    res = subprocess.run(  # noqa: S603
        [git, "-C", cwd, "diff", "--cached", "--name-only"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return []
    return [p for p in res.stdout.splitlines() if p.startswith("format/")]


def doc_loaded(transcript_path: str) -> bool:
    """Return True if the transcript shows designs/format.md was read."""
    if not transcript_path:
        return False
    path = Path(transcript_path)
    if not path.is_file():
        return False
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if FORMAT_DOC in line and ("read_file" in line or "view_file" in line):
                    return True
    except OSError:
        return False
    return False


def main() -> int:
    """Require designs/format.md to be read before committing format/ changes."""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        _emit({"decision": "allow"})
        return 0

    tool_call = payload.get("toolCall") or {}
    args = tool_call.get("args") or {}
    cmd = str(args.get("CommandLine") or "")
    if not GIT_COMMIT_RE.search(cmd):
        _emit({"decision": "allow"})
        return 0

    cwd = str(payload.get("cwd") or ".")
    if not staged_format_files(cwd):
        _emit({"decision": "allow"})
        return 0

    transcript = str(payload.get("transcriptPath") or "")
    if doc_loaded(transcript):
        _emit({"decision": "allow"})
        return 0

    _emit(
        {
            "decision": "deny",
            "reason": (
                f"Read {FORMAT_DOC} and verify render.py, validate.py, "
                "and record schemas stay in sync before committing format/ changes."
            ),
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
