# SPDX-License-Identifier: copyleft-next-0.3.1
"""What the readers of a test suite's results share: the two searches.

A suite files a record for each test and one for a whole run. A producer
asks of them whether a run on the tree's HEAD would repeat one filed
before, and which tests a series' commit turned against its base's.
"""

import argparse
import json
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from blktests import base_under, differing_of, ran_with, shape_of, turn_of
from record import (
    DIRTY,
    Json,
    commit_under,
    digest_of,
    need,
    placed,
    stand_in,
    timed_of,
    whole,
)


def say_found(
    args: argparse.Namespace, record: str, tools: Sequence[Json], command: str = ""
) -> None:
    """Print found=yes and the latest whole run that is the same, or found=no.

    record is the run's file under the commit, as pynfs/nfs4.1.json. A run
    is the same when it ran under a .config of the SHA-256 of --config, on
    a machine of --shape, with the build of each of tools among its own,
    and, where a record holds runs of several, the same command. A tree with changes
    not committed is another tree on each run, and has none.
    """
    config: Path = args.config
    need(config.is_file(), f"{config} does not exist")
    commit = whole("HEAD")
    need(commit, "the working directory is no Git work tree")
    subject, name = placed(None, commit, args.project)
    file = commit_under(args.records / args.project, name) / record
    want = {"config": digest_of(config.read_bytes()), "shape": shape_of(args.shape)}
    if command:
        want["command"] = command
    entries: list[Json] = []
    if file.is_file() and not name.endswith(DIRTY):
        filed: Json = json.loads(file.read_bytes())
        if filed["subject"] == {**subject, "test": file.stem}:
            entries = filed["entries"]
    found = [
        (invocation, entry)
        for entry in entries
        if {name: entry.get(name) for name in want} == want and ran_with(entry, tools)
        for invocation in entry["invocations"]
    ]
    if not found:
        sys.stdout.write("found=no\n")
        return
    invocation, entry = max(found, key=lambda one: one[0]["started"])
    facts = {"found": "yes", "record": file, "run": invocation["run"]}
    facts |= {"started": invocation["started"], "status": entry["status"]}
    facts |= {"tests": entry["tests"]}
    sys.stdout.write("".join(f"{name}={value}\n" for name, value in facts.items()))


def say_turned(
    args: argparse.Namespace,
    files: Callable[[Path], Iterable[Path]],
    named: Callable[[Path], str],
) -> None:
    """Print introduced=NAME or fixed=NAME for each test a series' commit turned.

    files gives the tests' records under the commit's directory, and named
    what a line calls one. An entry counts under a .config of the SHA-256
    of --config, against the base's entry stand_in() sets it against. A
    last line, tools_differ=, names the tools the two sides differ in.
    """
    config: Path = args.config
    need(config.is_file(), f"{config} does not exist")
    commit = whole("HEAD")
    need(commit, "the working directory is no Git work tree")
    _, name = placed(None, commit, args.project)
    project = args.records / args.project
    directory = commit_under(project, name)
    base = base_under(project, directory)
    need(base, f"{directory} holds no series.json that names a base")
    if base is None:
        return
    digest = digest_of(config.read_bytes())
    facts: set[str] = set()
    differ: set[str] = set()
    for filed in files(directory):
        against = base / filed.relative_to(directory)
        if not against.is_file():
            continue
        based = [timed_of(one) for one in json.loads(against.read_bytes())["entries"]]
        for entry in json.loads(filed.read_bytes())["entries"]:
            if entry.get("config") != digest:
                continue
            now = timed_of(entry)
            then = stand_in(now, based)
            if then and (turn := turn_of(entry, then)):
                facts.add(f"{turn}{named(filed)}\n")
            if then:
                differ.add(differing_of(then, now))
    sys.stdout.writelines(sorted(facts) + sorted(differ - {""}))
