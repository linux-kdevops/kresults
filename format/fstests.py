# SPDX-License-Identifier: copyleft-next-0.3.1
"""File the results of fstests' runs as records under --records (README.md).

Run in the tree of the kernel under test, once the run has copied its
results directory with, in it:

- machine/, the facts of the machine under test: arch, cpuinfo, meminfo,
  and version, the `git describe` of the fstests that ran; url, where
  that source can be read, is a tool's `url` when the run copies it;
  tools, when the run copies it, lists the tools the machine had as the
  run started (README.md, "Tools"), each a tool of every entry after
  fstests;
- for each run of check, under a name of the run's own, as auto:
  auto/SECTION/result.xml, the report check wrote with -R xunit for a
  section of its config, and auto.done, what `systemctl show
  --timestamp=unix --property=ExecStart` says of the unit that ran it,
  once it ended.

    krecord fstests --results DIR --config build/.config --configuration NAME ...
    krecord fstests --find SECTION --group GROUP --shape HEX --config FILE
        --fstests BUILD --qemu FILE
    krecord fstests --turned SECTION --config FILE

A run without its .done did not end, and leaves no record. Each test of
a report is a record, fstests/SECTION/TEST.json, with:

- its verdict, as the report has it: a testcase with a failure is a fail,
  one that was skipped a skip, and any other a pass;
- its output: a skip's reason, or a failure's message, then the
  difference from the expected output and what a mount that failed
  printed, where the report holds them;
- its seconds, the report's time of the test;
- the time its run started, as the manager stamped it: the report dates
  the run, and no test. A test that failed has check's exit status, which
  is the run's, and any other 0.

A name that ends in .requirements is of a run that stopped each test
after what it requires of the system, and leaves no record: every test
of it is a skip. --qemu names the QEMU the machine under test ran on, a
tool of each entry. Print each file written, and how many tests are
recorded already. Exit 0 either way, as krecord run does.

--shape names the machine under test, by the SHA-256 of what makes it, in
hexadecimal. With it, a run of check that took a group, -g GROUP, is
filed as well, as fstests/SECTION.json: check's line, its exit status,
the time it started and took, as the manager stamped them, and the
number of tests the run filed.

--find prints whether the records hold such a run of --group that a run
on the tree's HEAD would repeat: found=yes, then record=, run=, started=,
status= and tests= of the latest, or found=no. A run is the same when it
ran on the same commit, under a .config of the same SHA-256, with the
fstests build --fstests names, the same build and version of the QEMU
--qemu names, whatever tools its machine captured, on a machine of the
same shape. A tree with changes not committed has none. It exits 1 where
it cannot search.

--turned prints introduced=TEST for each test of a section that an entry
of the series' commit at HEAD, under a .config of the same SHA-256,
failed where the base's passed, and fixed=TEST for one that passed where
the base's failed, and files nothing. A line tools_differ= follows where
the two entries name other tools, as krecord blktests prints it. It exits
1 where HEAD is no commit of a series the records hold.
"""

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from blktests import shape_of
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
    keep_config,
    machine_of,
    made_by,
    merged,
    need,
    parser_of,
    placed,
    qemu_of,
    recorded,
    tools_of,
    touch,
    write,
    write_base,
)
from suite import say_found, say_turned
from workloads import resolve_suite_machine

DONE = ".done"
REQUIREMENTS = ".requirements"
# What a failed test's testcase holds beside its message, in the order a
# record keeps them.
PRINTED = ("system-err", "mount-failure")
# What the service manager shows of check in a unit that ended: its line,
# when it started and stopped in seconds since the epoch, and its exit
# status.
RAN = re.compile(
    r"argv\[\]=(?P<line>\S*/check \S.*?) ; ignore_errors=\S+ ;"
    r" start_time=\[@(?P<start>\d+)\] ; stop_time=\[@(?P<stop>\d+)\] ;"
    r" pid=\d+ ; code=exited ; status=(?P<status>\d+) "
)
# The group a line of check took, where it took one.
GROUP = re.compile(r" -g (\S+)")
FIND_TAKES = "--find takes --group, --config, --shape, --fstests and --qemu"


def verdict_of(case: ET.Element) -> tuple[str, str]:
    """Return a testcase's verdict, and what its record keeps as its output."""
    failure = case.find("failure")
    if failure is not None:
        said = [failure.get("message", "")]
        held = [case.find(name) for name in PRINTED]
        said += [found.text or "" for found in held if found is not None]
        said = [part.strip() for part in said if part.strip()]
        return "fail", "".join(f"{part}\n" for part in said)
    skipped = case.find("skipped")
    if skipped is not None:
        reason = skipped.get("message", "").strip("\n")
        return "skip", f"{reason}\n" if reason else ""
    return "pass", ""


def whole_of(section: str, shown: re.Match[str], ran: Json, tests: int) -> Json:
    """Return the entry of a group's whole run, as the manager showed it."""
    group = GROUP.search(shown["line"])
    need(group, f"check's line names no group: {shown['line']}")
    entry: Json = {"tools": ran["tools"], "env": {}}
    entry |= {"command": f"check -s {section} -g {group[1] if group else ''}"}
    entry |= {"build": ran["build"], "config": ran["config"], "shape": ran["shape"]}
    exited = int(shown["status"])
    entry |= {"exit": exited, "status": "fail" if exited else "pass", "tests": tests}
    took = {"seconds": int(shown["stop"]) - int(shown["start"]), "line": shown["line"]}
    entry["invocations"] = [took]
    return entry


def runs_in(results: Path, ran: Json) -> list[tuple[str, Json]]:
    """Return each test that leaves a record, with its entry.

    With the machine's shape, a group's whole run is one more, after its
    tests.
    """
    runs: list[tuple[str, Json]] = []
    for done in sorted(results.glob(f"*{DONE}")):
        name = done.name.removesuffix(DONE)
        if name.endswith(REQUIREMENTS):
            continue
        shown = RAN.search(done.read_text("utf-8", errors="replace"))
        if shown is None:
            need(shown, f"{done} shows no run of check that ended")
            continue
        at = datetime.fromtimestamp(int(shown["start"]), UTC)
        started = at.strftime("%Y-%m-%dT%H:%M:%SZ")
        for report in sorted((results / name).glob("*/result.xml")):
            section = report.parent.name
            before = len(runs)
            # check wrote the report, and the guest is the producer's own.
            for case in ET.parse(report).getroot().iter("testcase"):  # noqa: S314
                test = case.get("name", "")
                status, said = verdict_of(case)
                entry: Json = {"tools": ran["tools"], "env": {}}
                entry |= {"command": f"check -s {section} {test}"}
                entry |= {"build": ran["build"], "config": ran["config"]}
                # check exits for the run: its status is a failed test's, and
                # no other's.
                exited = int(shown["status"]) if status == "fail" else 0
                entry |= {"status": status, "exit": exited}
                if said:
                    entry["output"] = said
                took = {"started": started, "seconds": float(case.get("time", "0"))}
                entry["invocations"] = [took]
                runs.append((f"{section}/{test}", entry))
            asked = len(runs) - before
            if "shape" in ran and GROUP.search(shown["line"]) and asked:
                run = whole_of(section, shown, ran, asked)
                run["invocations"][0] = {"started": started, **run["invocations"][0]}
                runs.append((section, run))
    return runs


def _apply_machine(args: argparse.Namespace) -> bool:
    if not args.machine:
        return True
    resolved = resolve_suite_machine("fstests", args.machine, args.config, "*.done")
    if resolved is None:
        return False
    args.results, qemu, _state = resolved
    args.qemu = args.qemu or qemu
    return True


def file_results(args: argparse.Namespace) -> None:
    """File each test under --results, or raise why they leave no record."""
    if not _apply_machine(args):
        return
    results: Path = args.results
    config: Path = args.config
    lab, _, commit = filed_from()
    need(config.is_file(), f"{config} does not exist")
    need(results.is_dir(), f"{results} is no directory")
    settings = config.read_bytes()
    subject, name = placed(None, commit, args.project)
    directory = commit_under(args.records / args.project, name)
    facts = results / "machine"
    ran: Json = {"tools": tools_of("fstests", facts)}
    ran["tools"] += [qemu_of(args.qemu)] if args.qemu else []
    ran["build"] = built(config, settings, str(configuration_of(args)))
    ran["config"] = digest_of(settings)
    if args.shape:
        ran["shape"] = shape_of(args.shape)
    who = made_by(args, lab)
    where = {"machine": machine_of(facts)}
    runs = runs_in(results, ran)
    new = again = 0
    for test, entry in runs:
        took = entry["invocations"][0]
        entry["invocations"] = [{**who, **took, **where}]
        filed = directory / "fstests" / f"{test}.json"
        # A section's whole run is named for the section, and a test for
        # its group and number.
        tested = {**subject, "test": test.partition("/")[2] or test}
        if recorded(filed, tested, entry):
            again += "/" in test
            continue
        if not new:
            keep_config(directory, settings)
        write(filed, merged(filed, tested, entry))
        new += 1
    asked = sum("/" in test for test, _ in runs)
    if again:
        sys.stderr.write(f"no record: {again} of {asked} tests are recorded already\n")
    if new:
        write_base(directory, subject["commit"], name)
        touch(args.records)
    if args.machine:
        sys.stdout.write("filed=yes\n")


def find_run(args: argparse.Namespace) -> None:
    """Print found=yes and the run of --find that is the same, or found=no."""
    given = args.group and args.config and args.fstests and args.qemu and args.shape
    need(given, FIND_TAKES)
    tools = [{"name": "fstests", "version": "", "build": args.fstests}]
    tools += [qemu_of(args.qemu)]
    command = f"check -s {args.find} -g {args.group}"
    say_found(args, f"fstests/{args.find}.json", tools, command)


def turned_in(args: argparse.Namespace) -> None:
    """Print each test of --turned that the records say the series turned."""
    need(args.config, "--turned takes --config")
    section: str = args.turned
    say_turned(
        args,
        lambda directory: (directory / "fstests" / section).glob("*/*.json"),
        lambda filed: f"{filed.parent.name}/{filed.stem}",
    )


def main(argv: Sequence[str] | None = None) -> int:
    words = sys.argv[1:] if argv is None else argv
    # A search reads no results, and names no run of its own.
    asking = any(word.partition("=")[0] in ("--find", "--turned") for word in words)
    parser = parser_of(__doc__, "fstests")
    source = parser.add_mutually_exclusive_group(required=not asking)
    source.add_argument("--results", type=Path, metavar="DIR")
    source.add_argument("--machine", metavar="NAME")
    search = parser.add_mutually_exclusive_group()
    search.add_argument("--find", metavar="SECTION")
    search.add_argument("--turned", metavar="SECTION")
    add_tree(parser)
    add_producer(parser, required=not asking)
    add_build(parser, required=not asking)
    parser.add_argument("--qemu", type=Path, metavar="FILE")
    parser.add_argument("--shape", metavar="HEX")
    parser.add_argument("--fstests", metavar="BUILD")
    parser.add_argument("--group", metavar="GROUP")
    args = parser.parse_args(argv)
    if args.find:
        return exit_of(lambda: find_run(args), "search", fails=True)
    if args.turned:
        return exit_of(lambda: turned_in(args), "search", fails=True)
    return exit_of(lambda: file_results(args), fails=bool(args.machine))


if __name__ == "__main__":
    sys.exit(main())
