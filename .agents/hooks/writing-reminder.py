#!/usr/bin/env python3
# SPDX-License-Identifier: copyleft-next-0.3.1
"""PreInvocation hook: remind the agent to run the writing skill on doc edits."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

PORCELAIN_PREFIX = 3
MAX_LISTED_FILES = 8


def _emit(obj: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")


def changed_doc_files(cwd: str) -> list[str]:
    """Return sorted modified or untracked files under docs/, designs/, or READMEs."""
    git = shutil.which("git")
    if not git:
        return []
    res = subprocess.run(  # noqa: S603
        [
            git,
            "-C",
            cwd,
            "status",
            "--porcelain",
            "--",
            "docs/",
            "designs/",
            "format/README.md",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return []
    return sorted(
        line[PORCELAIN_PREFIX:].strip()
        for line in res.stdout.splitlines()
        if len(line) > PORCELAIN_PREFIX
    )


def main() -> int:
    """Emit an injectSteps reminder once per set of dirty doc/design files."""
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        _emit({})
        return 0

    cwd = str(payload.get("cwd") or ".")
    art_dir = str(payload.get("artifactDirectoryPath") or "")
    conv_id = str(payload.get("conversationId") or "default")

    dirty = changed_doc_files(cwd)
    state_file = (
        Path(art_dir) / "scratch" / ".kresults_writing_hook_state.json"
        if art_dir
        else None
    )
    state: dict[str, list[str]] = {}
    if state_file and state_file.is_file():
        try:
            loaded = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = loaded
        except (OSError, json.JSONDecodeError):
            state = {}

    if not dirty:
        if state_file and conv_id in state:
            state.pop(conv_id, None)
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(json.dumps(state), encoding="utf-8")
        _emit({})
        return 0

    if state.get(conv_id) == dirty:
        _emit({})
        return 0

    if state_file:
        state[conv_id] = dirty
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(state), encoding="utf-8")

    listed = ", ".join(dirty[:MAX_LISTED_FILES])
    if len(dirty) > MAX_LISTED_FILES:
        listed += f", and {len(dirty) - MAX_LISTED_FILES} more"
    _emit(
        {
            "injectSteps": [
                (
                    f"Modified docs/designs detected ({listed}). "
                    "Run .agents/skills/writing/SKILL.md before committing."
                )
            ]
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
