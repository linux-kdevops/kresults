# SPDX-License-Identifier: copyleft-next-0.3.1
"""Say whether the records hold a run that a run on the tree would repeat.

    krecord find --record sparse/init/main.o.json --config build/.config \
        --tool sparse --tool gcc [--command COMMAND] [--env NAME=VALUE]...

Run in the tree, whose HEAD names the commit. --record is the record's path
under the commit, as README.md names it. A run is the same when an entry
there ran under a .config of the same SHA-256, with the tools --tool names
and no other, each of the same build, and finished with a verdict: an
error is no run to stand for another. --tool NAME takes the build of the
NAME on PATH, as krecord run does, and NAME=BUILD the build given.
--command and each --env, given, must match the entry's command and
environment as well, every variable of it. A tree with changes not
committed has none.

Print found=yes, then record=, run=, started=, status= and exit= of the
latest such run, or found=no. Exit 1, with why, where it cannot search.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from record import (
    DIRTY,
    Json,
    add_tree,
    commit_under,
    digest_of,
    exit_of,
    need,
    parser_of,
    placed,
    tool,
    whole,
)


def builds_of(given: Sequence[str]) -> dict[str, str]:
    """Return the build of each tool given, NAME=BUILD or NAME on PATH, by name."""
    builds: dict[str, str] = {}
    for word in given:
        name, _, build = word.partition("=")
        need(name, f"--tool {word} names no tool")
        builds[name] = build or tool(name)["build"]
    return builds


def env_of(given: Sequence[str]) -> dict[str, str] | None:
    """Return the environment given as NAME=VALUE words, or None for none."""
    if not given:
        return None
    pairs = [word.partition("=") for word in given]
    need(all(sep for _, sep, _ in pairs), "--env takes NAME=VALUE")
    return {name: value for name, _, value in pairs}


def same(entry: Json, want: Json, builds: dict[str, str]) -> bool:
    """Return whether an entry ran what a run on the tree would."""
    tools = {one["name"]: one["build"] for one in entry["tools"]}
    named = {name: entry.get(name) for name in want}
    return entry["status"] != "error" and tools == builds and named == want


def find(args: argparse.Namespace) -> None:
    """Print found=yes and the run that is the same, or found=no."""
    config: Path = args.config
    need(config.is_file(), f"{config} does not exist")
    need(args.tool, "--tool names no tool")
    builds = builds_of(args.tool)
    want: Json = {"config": digest_of(config.read_bytes())}
    if args.command is not None:
        want["command"] = args.command
    if (env := env_of(args.env)) is not None:
        want["env"] = env
    commit = whole("HEAD")
    need(commit, "the working directory is no Git work tree")
    subject, name = placed(None, commit, args.project)
    record = commit_under(args.records / args.project, name) / args.record
    entries: list[Json] = []
    if record.is_file() and not name.endswith(DIRTY):
        filed: Json = json.loads(record.read_bytes())
        if filed["subject"]["commit"] == subject["commit"]:
            entries = filed["entries"]
    found = [
        (invocation, entry)
        for entry in entries
        if same(entry, want, builds)
        for invocation in entry["invocations"]
    ]
    if not found:
        sys.stdout.write("found=no\n")
        return
    invocation, entry = max(found, key=lambda one: one[0]["started"])
    facts = {"found": "yes", "record": record, "run": invocation["run"]}
    facts |= {"started": invocation["started"], "status": entry["status"]}
    facts |= {"exit": entry["exit"]}
    sys.stdout.write("".join(f"{key}={value}\n" for key, value in facts.items()))


def main(argv: Sequence[str] | None = None) -> int:
    parser = parser_of(__doc__, "find")
    parser.add_argument("--record", type=Path, required=True, metavar="PATH")
    parser.add_argument("--config", type=Path, required=True, metavar="FILE")
    parser.add_argument("--tool", action="append", default=[], metavar="NAME[=BUILD]")
    parser.add_argument("--command", metavar="COMMAND")
    parser.add_argument("--env", action="append", default=[], metavar="NAME=VALUE")
    add_tree(parser)
    args = parser.parse_args(argv)
    return exit_of(lambda: find(args), "search", fails=True)
