#!/usr/bin/env python3
# SPDX-License-Identifier: copyleft-next-0.3.1
"""PreToolUse hook: block git commit until .agents/skills/writing/SKILL.md is read."""

import json
import re
import sys
from pathlib import Path

GIT_COMMIT_RE = re.compile(r"\bgit\b[^\n]*\bcommit\b")
NO_EDIT_RE = re.compile(r"--no-edit\b")
WRITING_SKILL = ".agents/skills/writing/SKILL.md"


def _emit(obj: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")


def skill_loaded(transcript_path: str) -> bool:
    """Return True if the transcript shows writing/SKILL.md was read."""
    if not transcript_path:
        return False
    path = Path(transcript_path)
    if not path.is_file():
        return False
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if WRITING_SKILL in line and (
                    "read_file" in line or "view_file" in line
                ):
                    return True
    except OSError:
        return False
    return False


def main() -> int:
    """Allow non-commit commands; require writing/SKILL.md before git commit."""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        _emit({"decision": "allow"})
        return 0

    tool_call = payload.get("toolCall") or {}
    args = tool_call.get("args") or {}
    cmd = str(args.get("CommandLine") or "")
    if not GIT_COMMIT_RE.search(cmd) or NO_EDIT_RE.search(cmd):
        _emit({"decision": "allow"})
        return 0

    transcript = str(payload.get("transcriptPath") or "")
    if skill_loaded(transcript):
        _emit({"decision": "allow"})
        return 0

    _emit(
        {
            "decision": "deny",
            "reason": (
                f"Read {WRITING_SKILL} and apply the writing pass to your "
                "commit message and edited docs/designs before committing."
            ),
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
