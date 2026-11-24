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

A version without its .done did not run to the end, and leaves no record.
Each test of the JSON that the output names is a record,
pynfs/nfsVERSION/CODE.json, with:

- its verdict, from the word testserver.py printed of it: PASS is a pass,
  FAILURE a fail, UNSUPPORTED a skip, and WARNING a pass whose output is
  the warning. The JSON alone tells a failure from the rest;
- its output, for a failure the message and the traceback the JSON holds,
  for the others the word and what testserver.py printed under it;
- its seconds, the JSON's time of the test;
- the time its run started and testserver.py's exit status, as the
  manager stamped them of the whole run: pynfs dates no test, and exits
  for the run.

A test the JSON marks as skipped did not run, not asked for or left out
for a test it depends on, and one the output does not name has no
verdict: neither leaves a record. --qemu names the
QEMU the machine under test ran on, a tool of each entry. Print each
file written, and how many tests leave no record with why. Exit 0 either
way, as krecord run does.
"""

import argparse
import json
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from record import (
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
    touch,
    write,
    write_base,
)

DONE = ".done"
# The word testserver.py prints of a test, and the verdict it is.
VERDICTS = {"PASS": "pass", "FAILURE": "fail", "WARNING": "pass", "UNSUPPORTED": "skip"}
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


def runs_in(results: Path, ran: Json) -> tuple[list[tuple[str, Json]], dict[str, int]]:
    """Return each test that leaves a record, with its entry, and those left out."""
    runs: list[tuple[str, Json]] = []
    left = {"did not run": 0, "have no outcome in the output": 0}
    for done in sorted(results.glob(f"*{DONE}")):
        version = done.name.removesuffix(DONE)
        shown = RAN.search(done.read_text("utf-8", errors="replace"))
        if shown is None:
            need(shown, f"{done} shows no run of testserver.py that ended")
            continue
        report = results / f"{version}.json"
        need(report.is_file(), f"{report} does not exist")
        printed = printed_in(results / f"{version}.stdout")
        at = datetime.fromtimestamp(int(shown["start"]), UTC)
        started = at.strftime("%Y-%m-%dT%H:%M:%SZ")
        tests: list[Json] = json.loads(report.read_bytes())["testcase"]
        for test in tests:
            code: str = test["code"]
            if "skipped" in test:
                left["did not run"] += 1
                continue
            outcome, under = printed.get(code, ("", []))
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
    who = made_by(args, lab)
    where = {"machine": machine_of(facts)}
    runs, left = runs_in(results, ran)
    new = 0
    for test, entry in runs:
        took = entry["invocations"][0]
        entry["invocations"] = [{**who, **took, **where}]
        filed = directory / "pynfs" / f"{test}.json"
        tested = {**subject, "test": test.partition("/")[2]}
        if recorded(filed, tested, entry):
            left["are recorded already"] = left.get("are recorded already", 0) + 1
            continue
        if not new:
            keep_config(directory, settings)
        write(filed, merged(filed, tested, entry))
        new += 1
    total = len(runs) + sum(
        count for why, count in left.items() if "already" not in why
    )
    for why, count in left.items():
        if count:
            sys.stderr.write(f"no record: {count} of {total} tests {why}\n")
    if new:
        write_base(directory, subject["commit"], name)
        touch(args.records)


def main(argv: Sequence[str] | None = None) -> int:
    parser = parser_of(__doc__, "pynfs")
    parser.add_argument("--results", type=Path, required=True, metavar="DIR")
    add_tree(parser)
    add_producer(parser)
    add_build(parser, required=True)
    parser.add_argument("--qemu", type=Path, metavar="FILE")
    args = parser.parse_args(argv)
    return exit_of(lambda: file_results(args), fails=False)


if __name__ == "__main__":
    sys.exit(main())
