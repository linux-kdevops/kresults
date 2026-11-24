# SPDX-License-Identifier: copyleft-next-0.3.1
"""File the results of pynfs' runs as records under --records (README.md).

Run in the tree of the kernel under test, once the run has copied its
results directory with, in it:

- machine/, the facts of the machine under test: arch, cpuinfo, meminfo,
  and version, the `git describe` of the pynfs that ran; url, where that
  source can be read, is a tool's `url` when the run copies it;
- for each minor version of NFSv4 it tested, as 4.1: 4.1.json, what
  testserver.py wrote with --json; 4.1.stdout, what it printed, whose
  lines between the two rows of stars name each test with its outcome;
  and 4.1.done, what `systemctl show --timestamp=unix --property=ExecStart`
  says of the unit that ran it, once it ended.

    krecord pynfs --results DIR --config build/.config --configuration NAME ...
    krecord pynfs --find nfsVERSION --shape HEX --config FILE --pynfs BUILD --qemu FILE
    krecord pynfs --turned nfsVERSION --config FILE

A run of one test alone leaves its files under the version and the
test's code, as 4.1-EID4.json. A version without its .done did not run
to the end, and leaves no record.
Each test of the JSON that the output names is a record,
pynfs/nfsVERSION/CODE.json, with:

- its verdict, from the word testserver.py printed of it: PASS is a pass,
  FAILURE a fail, WARNING a pass whose output is the warning, and both
  UNSUPPORTED and OMIT a skip: the server lacks what the test asks, or
  a test it depends on did not pass, which --showomit prints. The JSON
  alone tells a failure from the rest;
- its output, for a failure the message and the traceback the JSON holds,
  for the others the word and what testserver.py printed under it;
- its seconds, the JSON's time of the test;
- the time its run started and testserver.py's exit status, as the
  manager stamped them of the whole run: pynfs dates no test, and exits
  for the run.

A test the JSON marks as skipped and the output does not name was not
asked for, and one the output does not name has no verdict: neither
leaves a record. --qemu names the
QEMU the machine under test ran on, a tool of each entry. Print each
file written, and how many tests leave no record with why. Exit 0 either
way, as krecord run does.

--shape names the machine under test, by the SHA-256 of what makes it, in
hexadecimal. With it, the run of a whole version is filed as well, as
pynfs/nfsVERSION.json: testserver.py's line less what names the server,
its exit status and the time it started and took, as the manager stamped
them, and the number of tests the run filed.

--find prints whether the records hold such a run that a run on the
tree's HEAD would repeat: found=yes, then record=, run=, started=,
status= and tests= of the latest, or found=no. A run is the same when it
ran on the same commit, under a .config of the same SHA-256, with the
pynfs build --pynfs names, the same build and version of the QEMU --qemu
names, on a machine of the same shape. A tree with changes not committed
has none. It exits 1 where it cannot search.

--turned prints introduced=CODE for each test of a version that an entry
of the series' commit at HEAD, under a .config of the same SHA-256,
failed where the base's passed, and fixed=CODE for one that passed where
the base's failed, and files nothing. It exits 1 where HEAD is no commit
of a series the records hold.
"""

import argparse
import json
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from blktests import base_under, same_tool, shape_of, turn_of
from record import (
    DIRTY,
    Json,
    add_build,
    add_producer,
    add_tree,
    built,
    commit_under,
    configuration_of,
    digest_of,
    exit_of,
    filed_from,
    installed,
    keep_config,
    machine_of,
    made_by,
    merged,
    need,
    parser_of,
    placed,
    qemu_of,
    recorded,
    stand_in,
    timed_of,
    touch,
    whole,
    write,
    write_base,
)

DONE = ".done"
# The word testserver.py prints of a test, and the verdict it is.
VERDICTS = {
    "PASS": "pass",
    "FAILURE": "fail",
    "WARNING": "pass",
    "UNSUPPORTED": "skip",
    "OMIT": "skip",
}
# A test as testserver.py prints it between its rows of stars: its code,
# its module and name, and its outcome.
PRINTED = re.compile(r"(\S+) +(\S+) +: (PASS|FAILURE|WARNING|UNSUPPORTED|OMIT)")
STARS = re.compile(r"\*{50}")
# What the service manager shows of testserver.py in a unit that ended: its
# line, when it started and stopped in seconds since the epoch, and its
# exit status.
RAN = re.compile(
    r"argv\[\]=(?P<line>\S*/testserver\.py \S.*?) ; ignore_errors=\S+ ;"
    r" start_time=\[@(?P<start>\d+)\] ; stop_time=\[@(?P<stop>\d+)\] ;"
    r" pid=\d+ ; code=exited ; status=(?P<status>\d+) "
)


def printed_in(output: Path) -> dict[str, tuple[str, list[str]]]:
    """Return each test the output names: its outcome, and the lines under it.

    The tests lie between the two rows of stars that testserver.py prints
    as it ends, each on a line, with what it has to say of the test
    indented below.
    """
    found: dict[str, tuple[str, list[str]]] = {}
    inside = False
    code = None
    for line in output.read_text("utf-8", errors="replace").splitlines():
        if STARS.fullmatch(line):
            if inside:
                break
            inside = True
        elif not inside:
            continue
        elif test := PRINTED.fullmatch(line):
            code = test[1]
            found[code] = (test[3], [])
        elif code:
            found[code][1].append(line)
    return found


def output_of(test: Json, outcome: str, under: Sequence[str]) -> str:
    """Return what a test's record keeps of what pynfs said of it."""
    failure: Json | None = test.get("failure")
    if failure:
        said = [failure["message"], failure["err"]]
        return "".join(part if part.endswith("\n") else part + "\n" for part in said)
    if outcome == "PASS" and not any(under):
        return ""
    return "".join(f"{line}\n" for line in (outcome, *under))


def whole_of(shown: re.Match[str], ran: Json, tests: int) -> Json:
    """Return the entry of a version's whole run, as the manager showed it."""
    words = shown["line"].split()
    # The word that names the server and its export ends what a run of
    # another server would write otherwise.
    served = max(i for i, word in enumerate(words) if ":/" in word)
    entry: Json = {"tools": ran["tools"], "env": {}}
    entry |= {"command": " ".join(["testserver.py", *words[served + 1 :]])}
    entry |= {"build": ran["build"], "config": ran["config"], "shape": ran["shape"]}
    exited = int(shown["status"])
    entry |= {"exit": exited, "status": "fail" if exited else "pass", "tests": tests}
    took = {"seconds": int(shown["stop"]) - int(shown["start"]), "line": shown["line"]}
    entry["invocations"] = [took]
    return entry


def runs_in(results: Path, ran: Json) -> tuple[list[tuple[str, Json]], dict[str, int]]:
    """Return each test that leaves a record, with its entry, and those left out.

    With the machine's shape, a version's whole run is one more, after its
    tests.
    """
    runs: list[tuple[str, Json]] = []
    left = {"did not run": 0, "have no outcome in the output": 0}
    for done in sorted(results.glob(f"*{DONE}")):
        name = done.name.removesuffix(DONE)
        version = name.partition("-")[0]
        shown = RAN.search(done.read_text("utf-8", errors="replace"))
        if shown is None:
            need(shown, f"{done} shows no run of testserver.py that ended")
            continue
        report = results / f"{name}.json"
        need(report.is_file(), f"{report} does not exist")
        printed = printed_in(results / f"{name}.stdout")
        at = datetime.fromtimestamp(int(shown["start"]), UTC)
        started = at.strftime("%Y-%m-%dT%H:%M:%SZ")
        before = len(runs)
        tests: list[Json] = json.loads(report.read_bytes())["testcase"]
        for test in tests:
            code: str = test["code"]
            outcome, under = printed.get(code, ("", []))
            # The JSON marks alike a test that was not asked for and one left
            # out for a test it depends on. --showomit prints the second.
            if "skipped" in test and outcome != "OMIT":
                left["did not run"] += 1
                continue
            if outcome not in VERDICTS:
                left["have no outcome in the output"] += 1
                continue
            entry: Json = {"tools": ran["tools"], "command": f"testserver.py {code}"}
            entry |= {"env": {}, "build": ran["build"], "config": ran["config"]}
            entry |= {"status": VERDICTS[outcome], "exit": int(shown["status"])}
            said = output_of(test, outcome, under)
            if said:
                entry["output"] = said
            took = {"started": started, "seconds": float(test["time"])}
            entry["invocations"] = [took]
            runs.append((f"nfs{version}/{code}", entry))
        if "shape" in ran and name == version and len(runs) > before:
            run = whole_of(shown, ran, len(runs) - before)
            run["invocations"][0] = {"started": started, **run["invocations"][0]}
            runs.append((f"nfs{version}", run))
    return runs, left


def file_results(args: argparse.Namespace) -> None:
    """File each test under --results, or raise why they leave no record."""
    results: Path = args.results
    config: Path = args.config
    lab, _, commit = filed_from()
    need(config.is_file(), f"{config} does not exist")
    need(results.is_dir(), f"{results} is no directory")
    settings = config.read_bytes()
    subject, name = placed(None, commit, args.project)
    directory = commit_under(args.records / args.project, name)
    facts = results / "machine"
    ran: Json = {"tools": [installed("pynfs", facts)]}
    ran["tools"] += [qemu_of(args.qemu)] if args.qemu else []
    ran["build"] = built(config, settings, str(configuration_of(args)))
    ran["config"] = digest_of(settings)
    if args.shape:
        ran["shape"] = shape_of(args.shape)
    who = made_by(args, lab)
    where = {"machine": machine_of(facts)}
    runs, left = runs_in(results, ran)
    new = 0
    for test, entry in runs:
        took = entry["invocations"][0]
        entry["invocations"] = [{**who, **took, **where}]
        filed = directory / "pynfs" / f"{test}.json"
        tested = {**subject, "test": test.rpartition("/")[2]}
        if recorded(filed, tested, entry):
            # The count is of tests, and a whole run is none.
            again = left.get("are recorded already", 0) + ("/" in test)
            left["are recorded already"] = again
            continue
        if not new:
            keep_config(directory, settings)
        write(filed, merged(filed, tested, entry))
        new += 1
    asked = sum("/" in test for test, _ in runs)
    total = asked + sum(left[why] for why in left if "already" not in why)
    for why, count in left.items():
        if count:
            sys.stderr.write(f"no record: {count} of {total} tests {why}\n")
    if new:
        write_base(directory, subject["commit"], name)
        touch(args.records)


def find_run(args: argparse.Namespace) -> None:
    """Print found=yes and the run of --find that is the same, or found=no."""
    need(args.config and args.pynfs and args.qemu and args.shape, FIND_TAKES)
    config: Path = args.config
    need(config.is_file(), f"{config} does not exist")
    commit = whole("HEAD")
    need(commit, "the working directory is no Git work tree")
    subject, name = placed(None, commit, args.project)
    record = commit_under(args.records / args.project, name) / "pynfs"
    record /= f"{args.find}.json"
    tools = [{"name": "pynfs", "version": "", "build": args.pynfs}, qemu_of(args.qemu)]
    want = {"config": digest_of(config.read_bytes()), "shape": shape_of(args.shape)}
    entries: list[Json] = []
    # A tree with changes not committed is another tree on each run.
    if record.is_file() and not name.endswith(DIRTY):
        filed: Json = json.loads(record.read_bytes())
        if filed["subject"] == {**subject, "test": args.find}:
            entries = filed["entries"]
    found = [
        (invocation, entry)
        for entry in entries
        if {name: entry.get(name) for name in want} == want
        and len(entry["tools"]) == len(tools)
        and all(map(same_tool, entry["tools"], tools))
        for invocation in entry["invocations"]
    ]
    if not found:
        sys.stdout.write("found=no\n")
        return
    invocation, entry = max(found, key=lambda one: one[0]["started"])
    facts = {"found": "yes", "record": record, "run": invocation["run"]}
    facts |= {"started": invocation["started"], "status": entry["status"]}
    facts |= {"tests": entry["tests"]}
    sys.stdout.write("".join(f"{name}={value}\n" for name, value in facts.items()))


def turned_in(args: argparse.Namespace) -> None:
    """Print each test of --turned that the records say the series turned."""
    need(args.config, "--turned takes --config")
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
    for filed in (directory / "pynfs" / args.turned).glob("*.json"):
        against = base / filed.relative_to(directory)
        if not against.is_file():
            continue
        based = [timed_of(one) for one in json.loads(against.read_bytes())["entries"]]
        for entry in json.loads(filed.read_bytes())["entries"]:
            if entry.get("config") != digest:
                continue
            then = stand_in(timed_of(entry), based)
            if then and (turn := turn_of(entry, then)):
                facts.add(f"{turn}{filed.stem}\n")
    sys.stdout.write("".join(sorted(facts)))


FIND_TAKES = "--find takes --config, --shape, --pynfs and --qemu"


def main(argv: Sequence[str] | None = None) -> int:
    words = sys.argv[1:] if argv is None else argv
    # A search reads no results, and names no run of its own.
    asking = any(word.partition("=")[0] in ("--find", "--turned") for word in words)
    parser = parser_of(__doc__, "pynfs")
    parser.add_argument("--results", type=Path, required=not asking, metavar="DIR")
    search = parser.add_mutually_exclusive_group()
    search.add_argument("--find", metavar="nfsVERSION")
    search.add_argument("--turned", metavar="nfsVERSION")
    add_tree(parser)
    add_producer(parser, required=not asking)
    add_build(parser, required=not asking)
    parser.add_argument("--qemu", type=Path, metavar="FILE")
    parser.add_argument("--shape", metavar="HEX")
    parser.add_argument("--pynfs", metavar="BUILD")
    args = parser.parse_args(argv)
    if args.find:
        return exit_of(lambda: find_run(args), "search", fails=True)
    if args.turned:
        return exit_of(lambda: turned_in(args), "search", fails=True)
    return exit_of(lambda: file_results(args), fails=False)


if __name__ == "__main__":
    sys.exit(main())
