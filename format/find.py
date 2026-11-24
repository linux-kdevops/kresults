# SPDX-License-Identifier: copyleft-next-0.3.1
"""Say whether the records hold a run that a run on the tree would repeat.

    krecord find --record sparse/init/main.o.json --config build/.config \
        --tool sparse --tool gcc [--command COMMAND] [--env NAME=VALUE]...

Run in the tree, whose HEAD names the commit. --record is the record's path
under the commit, as README.md names it. A run is the same when an entry
there ran under a .config of the same SHA-256, with the tools --tool names
and no other, each of the same build, and finished with a verdict: an
error is no run to stand for another, and nor is a skip, which the tool
asked again may run. --tool NAME takes the build of the
NAME on PATH, as krecord run does, and NAME=BUILD the build given.
--command and each --env, given, must match the entry's command and
environment as well, every variable of it. A tree with changes not
committed has none.

A task that files its run with krecord run asks with the same options:

    krecord find --command "make C=2 CF=-Wsparse-error {file}" \
        --file init/main.o --config build/.config \
        --configuration-file build/.config.name \
        --output "sparse/{file}.json" --tool sparse

--output names the record as krecord run takes it, and --command, --file,
--range, --tool and the build's options say what would run, as there: the
tools are those on PATH and the build's compiler, and the environment the
variables commands.json lists that are set. A record a range names lies
under the range's last commit. Neither --record nor --env goes with
--output. --skip is taken as there, and changes nothing of the search.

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
    add_build,
    add_tree,
    built,
    commit_under,
    configuration_of,
    digest_of,
    exit_of,
    file_of,
    named,
    need,
    parser_of,
    placed,
    ran,
    range_of,
    run,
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
    ran = entry["status"] not in {"error", "skip"}
    return ran and tools == builds and named == want


def asked(args: argparse.Namespace, commit: str) -> tuple[Json, dict[str, str], Path]:
    """Return what a run must hold, its tools' builds and its record, by --record."""
    need(args.config is not None, "--record needs --config")
    config: Path = args.config
    need(config.is_file(), f"{config} does not exist")
    need(args.tool, "--tool names no tool")
    want: Json = {"config": digest_of(config.read_bytes())}
    if args.command is not None:
        want["command"] = args.command
    if (env := env_of(args.env)) is not None:
        want["env"] = env
    subject, name = placed(None, commit, args.project)
    record = commit_under(args.records / args.project, name) / args.record
    return want | {"subject": subject, "name": name}, builds_of(args.tool), record


def as_run(args: argparse.Namespace, commit: str) -> tuple[Json, dict[str, str], Path]:
    """Return what a run must hold, its tools' builds and its record, as run would."""
    need(args.command, "--output needs --command")
    config: Path | None = args.config
    need(config is None or config.is_file(), f"{config} does not exist")
    configuration = configuration_of(args)
    checked, worked = range_of(args), file_of(args)
    top = run("git", "rev-parse", "--show-toplevel")
    entry = ran(args, named(args.command, configuration, checked, worked), top)
    builds = {one["name"]: one["build"] for one in entry["tools"]}
    want: Json = {"command": entry["command"], "env": entry["env"]}
    compiler = ""
    if config:
        settings = config.read_bytes()
        want["config"] = digest_of(settings)
        compiler = built(config, settings, str(configuration))["compiler"]
        builds.setdefault(compiler, tool(compiler)["build"])
    subject, name = placed(checked, commit, args.project, worked)
    filed_as = named(args.output, configuration, checked, worked, compiler)
    record = commit_under(args.records / args.project, name) / filed_as
    return want | {"subject": subject, "name": name}, builds, record


def find(args: argparse.Namespace) -> None:
    """Print found=yes and the run that is the same, or found=no."""
    commit = whole("HEAD")
    need(commit, "the working directory is no Git work tree")
    want, builds, record = (as_run if args.output else asked)(args, commit)
    subject, name = want.pop("subject"), want.pop("name")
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
    named_by = parser.add_mutually_exclusive_group(required=True)
    named_by.add_argument("--record", type=Path, metavar="PATH")
    named_by.add_argument("--output", metavar="NAME")
    add_build(parser, required=False)
    parser.add_argument("--tool", action="append", default=[], metavar="NAME[=BUILD]")
    parser.add_argument("--command", metavar="COMMAND")
    parser.add_argument("--env", action="append", default=[], metavar="NAME=VALUE")
    checked = parser.add_mutually_exclusive_group()
    checked.add_argument("--range", metavar="RANGE")
    checked.add_argument("--range-file", type=Path, metavar="FILE")
    parser.add_argument("--file", metavar="NAME")
    # An option of the run that the search has no use for.
    parser.add_argument("--skip", action="append", default=[], metavar="REGEX")
    add_tree(parser)
    args = parser.parse_args(argv)
    if args.output and args.env:
        parser.error("--env goes with --record: --output takes the environment's")
    return exit_of(lambda: find(args), "search", fails=True)
