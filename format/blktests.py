# SPDX-License-Identifier: copyleft-next-0.3.1
"""File the results of one blktests run as records under --records (README.md).

Run in the tree of the kernel under test, once the run has copied its
results directory with, in it:

- machine/, the facts of the machine under test: arch, cpuinfo, meminfo,
  and version, the `git describe` of the blktests that ran; url, where
  that source can be read, is a tool's `url` when the run copies it;
  tools, when the run copies it, lists the tools the machine had as the
  run started (README.md, "Tools"), each a tool of every entry after
  blktests; devices, when the run copies it, lists the machine's device links, one
  absolute path a line, as `find /dev/disk/by-id /dev/mapper -mindepth 1
  -maxdepth 1` prints them;
- NAME.stdout, what check printed for each group or test the run asked
  for, which alone says why a test did not run and which device a test
  ran on. Without its line there, a test that did not run, or that ran on
  a device, leaves no record.

A test's TEST_DEVS is the path devices lists whose last name is the one
check printed of its device, else /dev/ and that name, as /dev/sdb.

    krecord blktests --results DIR --config build/.config --configuration NAME ...
    krecord blktests --results DIR --list-skips
    krecord blktests --find GROUP --shape HEX --config FILE --blktests BUILD --qemu FILE
    krecord blktests --turned GROUP --config FILE

--qemu names the QEMU the machine under test ran on, a tool of each entry.
Print each file written, and how many results leave no record with why.
A result that lacks its status or its date was cut off as check wrote it,
and leaves none, as does one whose runtime is no number of seconds. Exit
0 either way, as krecord run does.

--expected names the producer's list of the skips its machines make, one
reason a line: DEVICE TEST REASON. DEVICE is the directory check put the
results in, as nvme0n1_tr_loop, TEST its group/NNN or a group alone, and
REASON a line check printed under it. A line that starts with # and a
blank line are no skip. Each skip filed is expected when the list names
its DEVICE and TEST, whatever the reason: one can name a kernel device, as
/dev/nvme0n2, which another boot names otherwise. Then print each skip the
list does not expect to standard output, in its form.

--console names the text of the machine's console during the run, as the
serial console printed it, each line maybe after a prefix such as the
journal's. A test whose marker there, run blktests TEST at DATE, is
followed by a panic, an oops, a BUG or a hang before the next marker or
boot is a fail when it has no result with that date: its output is the
console from the marker, at most 20 lines above the first sign of the crash
and 200 from it on, less the marker line's prefix, and it started at DATE.
Its device is the one check printed as it started the test. A test marked
and stopped without a crash leaves no record. Print crashed=TEST for each
test the console shows the machine crashed in that is filed, now or by a
filing before the run resumed, and crashed_unfiled=TEST for one whose
device nothing kept. Each invocation of a test that ran, and whose marker
the console holds, keeps the kinds of warning it printed, as fingerprint.
A run that timed out, and a run of a series' commit, which its
series.json says lies on a base, that regressed against the base's record
of the test, keep their lines as kmsg/HEX.log under the commit (README.md,
"Invocations").

Of such a series' run, print introduced=TEST DEVICE for each test that
failed where the base's entry it is set against passed, or crashed the
machine where that entry did not fail, and fixed=TEST DEVICE for each that
passed where that entry failed. DEVICE is the directory of the record, as
nodev_tr_tcp: a test may turn one way on one and the other way on another.
A slower run or a new kind of warning prints none. The base's entry may
name other tools than the run's: a line tools_differ= then follows, with
each tool the two differ in, as fio (BUILD -> BUILD), or with the side
that alone names it.

--shape names the machine under test, by the SHA-256 of what makes it, in
hexadecimal. With it, each group whose GROUP.done the results hold has
its whole run filed as well: the machine's unit writes there, once check
exits, what `systemctl show --timestamp=unix --property=ExecStart` says
of the unit itself (README.md, "Verdicts").

--find prints whether the records hold a run of a group that a run on the
tree's HEAD would repeat: found=yes, then record=, run=, started=,
status= and tests= of the latest such run, or found=no. A run is the same
when it ran on the same commit, under a .config of the same SHA-256, with
the blktests build --blktests names, the same build and version of the
QEMU --qemu names, on a machine of the same shape, and ran to the end. A
tree with changes not committed has none. It exits 1 where it cannot
search.

--turned prints those two facts again from the records, for each test of
a group that an entry of the series' commit at HEAD, under a .config of
the same SHA-256, turned against the base's, and files nothing: what a
filing printed is gone once it ends, and a run that a crash cut filed its
tests in more than one. It exits 1 where HEAD is no commit of a series
the records hold.

--list-skips prints every skip of the results in the list's form, and
files nothing. It exits 1 where it cannot read them.
"""

import argparse
import dataclasses
import json
import re
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from record import (
    DIRTY,
    KMSG,
    Json,
    Timed,
    add_build,
    add_producer,
    add_tree,
    apart,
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
    output_of,
    parser_of,
    placed,
    printed_in,
    qemu_of,
    recorded,
    resources_in,
    run_times,
    stand_in,
    timed_of,
    tools_apart,
    tools_of,
    tools_said,
    touch,
    whole,
    write,
    write_base,
)
from workloads import resolve_suite_machine, update_crashed_file

# A result file is named by its test's number alone: 001.full, 001.out.bad,
# 001.dmesg and 001.kmemleak lie beside it.
RESULT = re.compile(r"[0-9]+")

# The files a failed test leaves beside its result, in the output's order.
FAILURES = ("out.bad", "dmesg", "kmemleak")
# The exit status check gives a test it stopped at its time limit.
TIMED_OUT = 124
FACTS = ("arch", "cpuinfo", "meminfo", "version")
# A result's path from the results directory ends in the directory of its
# device, its group and its number.
DEPTH = 3
DATE = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")
STAMP = "%Y-%m-%d %H:%M:%S"
# The facts --console prints of a test that crashed the machine: filed as a
# fail, or not, for want of the device it ran on.
CRASHED = "crashed="
UNFILED = "crashed_unfiled="
# The facts of a series' run that failed where its base passed, or passed
# where it failed.
INTRODUCED = "introduced="
FIXED = "fixed="
TOOLS_DIFFER = "tools_differ="
# The statuses of a test that ran, which blktests marked as it started.
RAN = frozenset({"pass", "fail"})
# An entry's verdict, by the status of a result.
VERDICTS = {"pass": "pass", "fail": "fail", "not run": "skip"}
# Check line for a test (with optional device, condition, description) or
# skipped group (loop/***). Indented skip reasons follow on later lines.
NAMED = (
    r"(\S+?)(?:/\*\*\*|(/\d+))(?: =>((?: [^\s(\[]\S*)+))?"
    r"(?:(?: \(([^()]*)\))? \(.*\))?\s*"
)
PRINTED = re.compile(NAMED + r"\[(passed|failed|not run)\]")
# The line check prints of a test as it starts: the same, without a status.
STARTED = re.compile(NAMED)
# Where check puts the results of a test that makes its own device, then
# its condition after a _, as in nodev_tr_loop.
NODEV = re.compile(r"nodev(?:_.*)?")
INDENT = "    "
# A line check prints above the reasons of a test that ran before it gave
# up, as "runtime    ...  0.046s": no reason, and another on each run.
MEASURED = re.compile(r"\S.*? {2,}\.\.\.(?: {2,}.*)?")
# What blktests writes to the kernel log as a test starts, with the date its
# result takes, to the second. A console line may hold it after a prefix, as
# a journal's.
MARKER = re.compile(r"run blktests (\S+/\d+) at (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\S*")
# The kernel's time stamp of a console line, in seconds since it booted.
SINCE = re.compile(r"\[ *(\d+\.\d+)\]")
# The first line a kernel prints as it boots, which ends what a test printed.
BOOT = re.compile(r"Linux version \d")
# Kernel crash and hang lines: panic, BUG, Oops, and lockups/stalls.
# WARNING does not stop a test (check reads it in dmesg), and bare
# "watchdog:" lines appear on every boot.
CRASH = re.compile(
    r"Kernel panic - not syncing|\bBUG: |kernel BUG at |\bOops\b"
    r"|general protection fault|blocked for more than \d+ seconds"
    r"|soft lockup|hard LOCKUP|detected stalls? on CPU"
)
# The lines of a crash's output, as --console says.
ABOVE = 20
BELOW = 200
# What the guest's unit writes beside a group's output, GROUP.done, once check
# exits, and never when the guest stops first.
DONE = ".done"
SHAPE = re.compile(r"[0-9a-f]{64}")
# A line of the kernel's that warns: a crash or a hang, a WARNING, an error.
# The kernel stamps its lines with its time, and a line of systemd or of a
# program on the console has no stamp.
WARNS = re.compile(
    "^" + SINCE.pattern + r" .*(?:" + CRASH.pattern + r"|WARNING:|(?i:\berror\b))"
)
# What a kind of warning loses: every number, whole or in hexadecimal, as an
# address, a CPU, a PID or a sector; and runs of blanks.
NUMBER = re.compile(r"0x[0-9a-fA-F]+|\b[0-9a-fA-F]*[0-9][0-9a-fA-F]*\b|\d+")
WHITE = re.compile(r"\s+")
# How long a kind is kept, and how many an entry keeps, as a reader compares
# them and a page lists those that are new.
KIND_MAX = 200
KINDS_MAX = 64
# A line of a list of expected skips is DEVICE TEST REASON, its test
# group/NNN or a group check did not run.
FIELDS = 3
TEST = re.compile(r"[\w-]+(?:/\d+)?")
# Why each test or group did not run, with the file that says so, by the
# directory of its results and its name.
type Reasons = dict[tuple[str, str], tuple[Path, list[str]]]
# The devices of each test or group, as check names them, by the directory
# of its results and its name: none, one, or an array's.
type Devices = dict[tuple[str, str], tuple[str, ...]]
# A test or a group that did not run, by the directory of its results and
# its name, as a list of expected skips names it.
type Skip = tuple[str, str]
# A record's path, its subject and an entry, as a run of a test files it.
type Run = tuple[Path, Json, Json]
# The directory and the devices of each test check started and did not end,
# by its name.
type Running = dict[str, tuple[str, tuple[str, ...]]]


@dataclass(frozen=True, slots=True)
class Result:
    """What check left of a test, or printed of a group it did not run."""

    file: Path
    # Where check put the result: the device, or nodev for a test that makes
    # its own, then the condition the test ran under, as in nvme0n1_tr_loop.
    directory: str
    test: str
    fields: dict[str, str]
    # What the console printed of a test the machine crashed in, which check
    # left no result of, and the line that first shows the crash.
    printed: tuple[str, ...] = ()
    crash: str = ""


@dataclass(frozen=True, slots=True)
class Filing:
    """Where a run's records go, and what each of its entries holds."""

    directory: Path
    subject: Json
    # The tools, the build, its .config and the machine's shape.
    ran: Json
    # Who ran it, then what machine it ran on, as an invocation says.
    who: Json
    where: Json


@dataclass(frozen=True, slots=True)
class Log:
    """What the console printed of a test, from its marker to the next one."""

    test: str
    # When blktests marked the test as started, as its result's date.
    date: str
    # The lines, less the prefix the marker's line holds.
    printed: tuple[str, ...]
    # Where the first sign of a crash or a hang lies in them, or None.
    crashed: int | None

    @property
    def started(self) -> str:
        return started_of(Path(self.test), self.date)

    @property
    def excerpt(self) -> tuple[str, ...]:
        """The lines a crash keeps as its output: around its first sign."""
        first = self.crashed or 0
        return (self.printed[0], *self.printed[max(1, first - ABOVE) : first + BELOW])


@dataclass(frozen=True, slots=True)
class Read:
    """What a run's results say, all read before a record is written."""

    found: list[Result]
    skips: dict[Skip, list[str]]
    devices: Devices
    # The machine's device links, by their last names.
    links: dict[str, str]
    # The crashes of a test that nothing says check was running.
    lost: list[Log]
    # The console's log of each test, by its name and when it started.
    logs: dict[tuple[str, str], Log]


def results_in(results: Path) -> list[Result]:
    """Return the results under a results directory, in the order of their files.

    A result lies in its group's directory under its device's. What lies
    above the device is what the run was asked for, a group or one test, so
    the depth varies.
    """
    found = (
        file.relative_to(results)
        for file in sorted(results.rglob("*"))
        if RESULT.fullmatch(file.name) and file.is_file()
    )
    return [
        Result(
            results / file,
            file.parts[-DEPTH],
            "/".join(file.parts[-2:]),
            fields_of(results / file),
        )
        for file in found
        if len(file.parts) >= DEPTH and file.parts[0] != "machine"
    ]


def named_of(found: re.Match[str]) -> tuple[tuple[str, str], tuple[str, ...]]:
    """Return the directory and the name of a test check printed, then its devices."""
    on = tuple((found[3] or "").split())
    # check names the directory as its devices, joined by _, then its
    # condition with a _ for each space and each =.
    postfix = "_" + re.sub("[ =]", "_", found[4]) if found[4] else ""
    return (("_".join(on) or "nodev") + postfix, found[1] + (found[2] or "")), on


def running_of(results: Path) -> Running:
    """Return each test check printed as it started and not as it ended.

    That is the test it was running when it stopped. Of a test started more
    than once, the last line counts.
    """
    running: dict[tuple[str, str], tuple[str, ...]] = {}
    for line in printed_in(sorted(results.glob("*.stdout"))):
        if found := PRINTED.fullmatch(line):
            running.pop(named_of(found)[0], None)
        elif (found := STARTED.fullmatch(line)) and found[2]:
            named, on = named_of(found)
            running.pop(named, None)
            running[named] = on
    return {test: (directory, on) for (directory, test), on in running.items()}


def logs_in(console: Path) -> list[Log]:
    """Return what a console printed of each test blktests marked.

    What a test printed ends at the next marker or the next boot. A prefix
    the marker's line holds before the kernel's text, as a journal's, is cut
    from each line that has one of its shape.
    """
    need(console.is_file(), f"{console} does not exist")
    text = console.read_text("utf-8", errors="replace").replace("\r", "")
    logs: list[Log] = []
    marked: re.Match[str] | None = None
    lines: list[str] = []
    for line in [*text.splitlines(), "Linux version 0"]:
        if not (found := MARKER.search(line)) and not BOOT.search(line):
            lines.append(line)
            continue
        if marked:
            logs.append(log_of(marked, lines))
        marked, lines = found, [line] if found else []
    return logs


def log_of(marked: re.Match[str], lines: Sequence[str]) -> Log:
    """Return what a console printed of the test a marker names."""
    prefix = marked.string[: marked.start()]
    if stamp := list(SINCE.finditer(prefix)):
        prefix = prefix[: stamp[-1].start()]
    # The prefix's numbers, as a time and a process, change from line to line.
    escaped = re.sub(r"\d+", r"\\d+", re.escape(prefix))
    shape = re.compile(re.sub(r"(?:\\? )+", " +", escaped))
    printed = [
        line[cut.end() :] if (cut := shape.match(line)) else line for line in lines
    ]
    first = next((at for at, line in enumerate(printed) if CRASH.search(line)), None)
    return Log(marked[1], marked[2], tuple(printed), first)


def fingerprint_of(printed: Iterable[str]) -> list[str]:
    """Return the kinds of warning a kernel log holds, each once, in order.

    A kind is a line that warns, less what changes from one run to the
    next: its time stamp and every number, as an address, a CPU or a PID.
    """
    kinds = {
        WHITE.sub(" ", NUMBER.sub("#", SINCE.sub("", line))).strip()[:KIND_MAX]
        for line in printed
        if WARNS.search(line)
    }
    return sorted(kinds)[:KINDS_MAX]


def crashed_in(
    logs: Iterable[Log], results: Path, found: Iterable[Result]
) -> tuple[list[Result], Devices, list[Log]]:
    """Return each test a console shows the machine crashed in, as a result.

    Then the devices of each, and the crashes of a test that nothing says
    check was running. A test that ran on the device check was running it
    on, and whose result has the marker's date, ended before the crash,
    which no test then caused. A skip has no marker, and its date says
    nothing of one.
    """
    ended = {
        (one.directory, one.test, one.fields.get("date"))
        for one in found
        if one.fields.get("status") in RAN
    }
    running = running_of(results)
    crashed: list[Result] = []
    devices: Devices = {}
    lost: list[Log] = []
    for log in logs:
        if log.crashed is None:
            continue
        if log.test not in running:
            # A hang the kernel reported and the test outlived: it ended.
            if (log.test, log.date) not in {key[1:] for key in ended}:
                lost.append(log)
            continue
        directory, on = running[log.test]
        if (directory, log.test, log.date) in ended:
            continue
        fields = {"status": "fail", "date": log.date}
        sign = SINCE.sub("", log.printed[log.crashed]).strip()
        crashed.append(Result(results, directory, log.test, fields, log.excerpt, sign))
        devices[directory, log.test] = on
    return crashed, devices, lost


def printed_of(results: Path) -> tuple[Reasons, Devices]:
    """Return what check printed of each test and group it named.

    That is why it did not run, then the devices it ran on. A group is
    named without ***. The last file that names a test or a group gives
    its reason.
    """
    reasons: Reasons = {}
    devices: Devices = {}
    for file in sorted(results.glob("*.stdout")):
        # The reason being read. An indented line of anything else is kept
        # nowhere.
        reason: list[str] = []
        for line in printed_in([file]):
            if line.startswith(INDENT):
                reason.append(line.removeprefix(INDENT))
                continue
            reason = []
            if not (found := PRINTED.fullmatch(line)):
                continue
            named, on = named_of(found)
            devices[named] = on
            if found[5] == "not run":
                reasons[named] = file, reason
    return reasons, devices


def groups_in(reasons: Reasons) -> list[Result]:
    """Return the groups check did not run, each as a result.

    check writes no result of such a group: its date is when check last
    wrote the file that names it.
    """
    return [
        Result(file, directory, group, {"status": "not run", "date": date_of(file)})
        for (directory, group), (file, _) in reasons.items()
        if "/" not in group
    ]


def expected_in(file: Path) -> frozenset[Skip]:
    """Return the skips a list expects, which its lines name with a reason."""
    need(file.is_file(), f"{file} does not exist")
    expected: set[Skip] = set()
    lines = file.read_text("utf-8", errors="replace").splitlines()
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split(maxsplit=FIELDS - 1)
        named = len(fields) == FIELDS and TEST.fullmatch(fields[1])
        need(named, f"{file}:{number} is not DEVICE TEST REASON: {line}")
        expected.add((fields[0], fields[1]))
    return frozenset(expected)


def reasons_of(printed: Sequence[str]) -> list[str]:
    """Return the reasons among the lines check printed of a skip.

    A line of what the run measured is none, unless no other line is.
    """
    return [line for line in printed if not MEASURED.fullmatch(line)] or [*printed]


def listed(skips: Mapping[Skip, Sequence[str]], shown: Iterable[Skip]) -> str:
    """Return skips as a list of expected skips has them, a line a reason."""
    return "".join(
        f"{directory} {test} {reason}\n"
        for directory, test in sorted(shown)
        for reason in reasons_of(skips[directory, test])
    )


def date_of(file: Path) -> str:
    """Return when a file was last written, as a result's date."""
    return datetime.fromtimestamp(file.stat().st_mtime, UTC).strftime(STAMP)


def fields_of(file: Path) -> dict[str, str]:
    """Return a result file's fields: each line is a key, a tab and a value.

    A line without its newline is no field: check was cut off writing it.
    """
    lines = file.read_text("utf-8", errors="replace").split("\n")[:-1]
    return {key: value for key, _, value in (line.partition("\t") for line in lines)}


def links_of(file: Path) -> dict[str, str]:
    """Return the device links a machine lists, each by its last name.

    A machine that lists none has none.
    """
    if not file.is_file():
        return {}
    links: dict[str, str] = {}
    lines = file.read_text("utf-8", errors="replace").splitlines()
    for number, line in enumerate(lines, 1):
        if line.strip():
            need(line.startswith("/"), f"{file}:{number} is no absolute path: {line}")
            links[Path(line).name] = line
    return links


def devices_of(result: Result, devices: Devices) -> tuple[str, ...] | None:
    """Return the devices a result ran on, or None where nothing names them.

    check's line of the test names them. A result under nodev ran on none,
    with that line or without it.
    """
    if NODEV.fullmatch(result.directory):
        return ()
    return devices.get((result.directory, result.test))


def env_of(devices: Sequence[str], links: Mapping[str, str]) -> dict[str, str]:
    """Return what a test on devices ran with, as check names them."""
    if not devices:
        return {}
    # An array is given by TEST_CASE_DEV_ARRAY, which no environment sets:
    # its first device stands for it.
    return {"TEST_DEVS": links.get(devices[0], f"/dev/{devices[0]}")}


def started_of(file: Path, date: str) -> str:
    """Return when a test started, from the date of its result, taken as UTC."""
    need(DATE.fullmatch(date), f"{file} has no date: {date!r}")
    at = datetime.strptime(date, STAMP).replace(tzinfo=UTC)
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def entry_of(
    result: Result,
    ran: Json,
    top: str,
    reason: Sequence[str],
    *,
    expected: bool | None = None,
) -> Json:
    """Return a result as an entry, less who ran it, on what machine and devices.

    One that did not run has its reason, and whether it was expected unless
    that is None.
    """
    file, fields = result.file, result.fields
    status = fields.get("status")
    verdict = VERDICTS.get(status or "")
    need(verdict, f"{file} has the status {status!r}")
    entry: Json = {"tools": ran["tools"], "command": f"check {result.test}"}
    entry |= {"env": {}, "build": ran["build"], "config": ran["config"]}
    entry |= {"status": verdict, "exit": 0}
    if verdict == "skip":
        entry["output"] = output_of(reason, top)
        if expected is not None:
            entry["expected"] = expected
    if verdict == "fail" and result.printed:
        entry["exit"], entry["output"] = 1, output_of(result.printed, top)
    elif verdict == "fail":
        exited = int(fields.get("exit_status") or 0)
        printed = printed_in([file.with_name(f"{file.name}.{end}") for end in FAILURES])
        entry["exit"] = exited or 1
        if any(printed):
            entry["output"] = output_of(printed, top)
        elif fields.get("reason") == "exit":
            # The line check prints of such a test, and of no other.
            entry["output"] = f"exited with status {exited}\n"
    started = started_of(file, fields.get("date", ""))
    # check keeps the files of the scope it ran the test in beside its result.
    took = resources_in(file.with_name(f"{file.name}.cgroup"))
    # check writes a runtime of a test it ran, and none of one it did not.
    if "runtime" in fields:
        took = {"seconds": float(fields["runtime"].removesuffix("s")), **took}
    # The verdict and the output of a test with no result are the console's.
    if result.crash:
        took = {**took, "crash": result.crash}
    entry["invocations"] = [{"started": started, **took}]
    return entry


def skips_of(found: Iterable[Result], reasons: Reasons) -> dict[Skip, list[str]]:
    """Return each result that did not run, with the reason check printed.

    One with no reason kept is no skip (README.md, "Verdicts").
    """
    skips: dict[Skip, list[str]] = {}
    for result in found:
        said = reasons.get((result.directory, result.test))
        if result.fields.get("status") == "not run" and said and any(said[1]):
            skips[result.directory, result.test] = said[1]
    return skips


def list_skips(args: argparse.Namespace) -> None:
    """Print every skip under --results as a list of expected skips has it."""
    results: Path = args.results
    need(results.is_dir(), f"{results} is no directory")
    reasons, _ = printed_of(results)
    skips = skips_of(results_in(results) + groups_in(reasons), reasons)
    sys.stdout.write(listed(skips, skips))


def say_left(left: Mapping[str, int], found: int) -> None:
    """Print why each count of the results found left no record."""
    for why, count in left.items():
        if count:
            sys.stderr.write(f"no record: {count} of {found} results {why}\n")


def ran_of(args: argparse.Namespace, settings: bytes, lab: str) -> tuple[Json, Json]:
    """Return what each entry of a run holds, then each of its invocations.

    That is the tools and the build, then who ran it.
    """
    facts = args.results / "machine"
    ran: Json = {"tools": tools_of("blktests", facts)}
    ran["tools"] += [qemu_of(args.qemu)] if args.qemu else []
    ran["build"] = built(args.config, settings, str(configuration_of(args)))
    ran["config"] = digest_of(settings)
    return ran, made_by(args, lab)


def filed_before(directory: Path, crash: Log) -> bool:
    """Return whether a commit's records hold a crash as a fail already.

    A run resumed after the crash printed its tests anew, and no line of
    them names the test that crashed: the filing before the resume did.
    """
    for file in (directory / "blktests").glob(f"*/{crash.test}.json"):
        record: Json = json.loads(file.read_bytes())
        if any(
            invocation["started"] == crash.started
            for entry in record["entries"]
            if entry["status"] == "fail"
            for invocation in entry["invocations"]
        ):
            return True
    return False


def found_in(results: Path, console: Path | None) -> Read:
    """Return what a run's results say, with what its console printed."""
    reasons, devices = printed_of(results)
    found = results_in(results) + groups_in(reasons)
    logs = logs_in(console) if console else []
    crashed, more, lost = crashed_in(logs, results, found)
    found += crashed
    devices |= more
    need(found or lost, f"{results} holds no result")
    links = links_of(results / "machine" / "devices")
    by_start = {(log.test, log.started): log for log in logs}
    return Read(found, skips_of(found, reasons), devices, links, lost, by_start)


# A runtime as check writes it, from bash's time with TIMEFORMAT=%Rs.
RUNTIME = re.compile(r"[0-9]+(\.[0-9]+)?s")


def runs_of(
    filing: Filing, read: Read, expected: frozenset[Skip] | None, top: str
) -> tuple[list[Run], int, int, int]:
    """Return the runs of the results, then the counts of those left out.

    Those name no device, were cut off, or give a runtime that is no number.

    Every result is read before a record is written: one that cannot be
    read leaves none.
    """
    runs: list[Run] = []
    unnamed = cut = garbled = 0
    shared = Counter(
        (result.test, started_of(result.file, result.fields["date"]))
        for result in read.found
        if result.fields.get("status") in RAN and "date" in result.fields
    )
    for result in read.found:
        skip = (result.directory, result.test)
        # check writes the fields in any order.
        if not result.fields.keys() >= {"status", "date"}:
            cut += 1
            continue
        # check writes the runtime that time printed, which a process the
        # test left behind can write over: one result is lost, not the run.
        if not RUNTIME.fullmatch(result.fields.get("runtime", "0s")):
            garbled += 1
            continue
        if result.fields.get("status") == "not run" and skip not in read.skips:
            continue
        # A device cut from the directory would be a guess: a link's name
        # holds a _, as a condition's does.
        if (on := devices_of(result, read.devices)) is None:
            unnamed += 1
            continue
        reason = read.skips.get(skip, [])
        known = None if expected is None else skip in expected
        entry = entry_of(result, filing.ran, top, reason, expected=known)
        entry["env"] = env_of(on, read.links)
        started = entry["invocations"][0]
        entry["invocations"] = [{**filing.who, **started, **filing.where}]
        key = (result.test, started["started"])
        # A skip writes no marker, and two runs that started together share one.
        ran = result.fields["status"] in RAN
        if ran and shared[key] == 1 and (log := read.logs.get(key)):
            entry["invocations"][0]["fingerprint"] = fingerprint_of(log.printed)
        filed = filing.directory / "blktests" / result.directory / f"{result.test}.json"
        runs.append((filed, {**filing.subject, "test": result.test}, entry))
    return runs, unnamed, cut, garbled


def given(config: Path, results: Path) -> None:
    """Raise why a .config and a run's results cannot be filed, if they cannot."""
    need(config.is_file(), f"{config} does not exist")
    need(results.is_dir(), f"{results} is no directory")
    for fact in (results / "machine" / name for name in FACTS):
        need(fact.is_file(), f"{fact} does not exist: the run copies it")


def _apply_machine(args: argparse.Namespace) -> bool:
    if not args.machine:
        return True
    resolved = resolve_suite_machine("blktests", args.machine, args.config, "*.stdout")
    if resolved is None:
        return False
    args.results, qemu, state = resolved
    args.qemu = args.qemu or qemu
    if args.console is None and (console := state / "console.log").is_file():
        args.console = console
    return True


def _finish_machine(
    args: argparse.Namespace, results: Path, crashed: list[str]
) -> None:
    if not args.machine:
        return
    if args.group:
        update_crashed_file(results, args.group, crashed, prefix=CRASHED)
    sys.stdout.write("filed=yes\n")


def file_results(args: argparse.Namespace) -> None:
    """File each result under --results, or raise why they leave no record."""
    if not _apply_machine(args):
        return
    results: Path = args.results
    config: Path = args.config
    lab, top, commit = filed_from()
    given(config, results)
    expected = expected_in(args.expected) if args.expected else None
    settings = config.read_bytes()
    subject, name = placed(None, commit, args.project)
    project = args.records / args.project
    directory = commit_under(project, name)
    ran, who = ran_of(args, settings, lab)
    where = {"machine": machine_of(results / "machine")}
    filing = Filing(directory, subject, ran, who, where)
    read = found_in(results, args.console)
    crashed = crashes_of(directory, read.found, read.lost)
    runs, unnamed, cut, garbled = runs_of(filing, read, expected, top)
    lost = sum(fact.startswith(UNFILED) for fact in crashed)
    new = [one for one in runs if not recorded(*one)]
    if new:
        keep_config(directory, settings)
    base = base_under(project, directory)
    turns = turns_of(filing, base, new)
    keep_logs(filing, base, new, read.logs, top)
    for filed, tested, entry in new:
        write(filed, merged(filed, tested, entry))
    grouped = file_groups(filing, results, read.found, args.shape)
    unknown = len(read.found) - len(runs) - unnamed - cut - garbled
    left = {
        "did not run, and nothing kept their reason": unknown,
        "ran on a device, and nothing kept its name": unnamed,
        "were cut off before they ended": cut,
        "gave a runtime that is no number of seconds": garbled,
        "crashed the machine, and nothing kept where they ran": lost,
        "are recorded already": len(runs) - len(new),
    }
    say_left(left, len(read.found) + lost)
    if new or grouped:
        write_base(directory, subject["commit"], name)
        touch(args.records)
    sys.stdout.writelines(crashed)
    sys.stdout.writelines(turns)
    if expected is not None:
        sys.stdout.write(listed(read.skips, read.skips.keys() - expected))
    _finish_machine(args, results, crashed)


def base_under(project: Path, directory: Path) -> Path | None:
    """Return the directory of the base of a series' commit, or None for a base.

    A commit's series.json names its base, and lists the commits of its
    series; a base's lists none.
    """
    file = directory / "series.json"
    if not file.is_file():
        return None
    series: Json = json.loads(file.read_bytes())
    if not series.get("commits") or not series.get("base_name"):
        return None
    return commit_under(project, series["base_name"])


def turn_of(entry: Json, then: Timed) -> str | None:
    """Return the fact a run of a series turned to against the base's entry.

    INTRODUCED where it failed where then passed, or crashed the machine
    where then did not fail, FIXED where it passed where then failed, and
    None where its verdict did not turn.
    """
    # A crash's output starts at its marker.
    crashed = bool(MARKER.search(entry.get("output", "").partition("\n")[0]))
    worse = then.status == "pass" or (crashed and then.status != "fail")
    if entry["status"] == "fail" and worse:
        return INTRODUCED
    if entry["status"] == "pass" and then.status == "fail":
        return FIXED
    return None


def regressed(entry: Json, mine: Sequence[Json], base: Sequence[Json]) -> bool:
    """Return whether a run of a series is worse than its base's runs.

    entry holds the run alone, mine the series' other entries of its test,
    and base the base's. They are set against each other as a page sets
    them (record.run_times()): the base's entry that ran what the run ran,
    under its .config first, stands in for the base. The run is worse when
    turn_of() says it introduced a fail, when the series' runs of its
    verdict are slower than the base's by the page's rule (apart()), or
    when it warned of a kind no run the base's entry stands for warned of.
    Without such runs that kept their kernel log, no kind is new.
    """
    now = timed_of(entry)
    based = list(map(timed_of, base))
    then = stand_in(now, based)
    if then is None:
        return False
    if turn_of(entry, then) == INTRODUCED:
        return True
    took = run_times(now, [now, *map(timed_of, mine)], based)
    if (medians := apart(*took)) and medians[0] > medians[1]:
        return True
    kinds = [
        invocation["fingerprint"]
        for one, timed in zip(base, based, strict=True)
        if timed.run == then.run
        for invocation in one["invocations"]
        if "fingerprint" in invocation
    ]
    seen = {kind for found in kinds for kind in found}
    warned = entry["invocations"][0]["fingerprint"]
    return bool(kinds) and bool(set(warned) - seen)


def differing_of(then: Timed, now: Timed) -> str:
    """Return the fact line of the tools a base's entry and a series' differ in.

    Their runs are set against each other all the same, and who reads the
    turns judges them by it. Nothing for the same tools.
    """
    differing = tools_apart(then.tools, now.tools)
    return f"{TOOLS_DIFFER}{tools_said(differing)}\n" if differing else ""


def based_of(filing: Filing, base: Path, filed: Path) -> list[Json]:
    """Return the base's entries of the test and device a run filed, or none."""
    against = base / filed.relative_to(filing.directory)
    if not against.is_file():
        return []
    return json.loads(against.read_bytes())["entries"]


def turns_of(filing: Filing, base: Path | None, runs: Iterable[Run]) -> list[str]:
    """Return a fact line for each test and device a series' runs turned.

    turn_of() sets each run against the stand_in() of the base's entries
    of its test and device.
    """
    if base is None:
        return []
    facts: set[str] = set()
    differ: set[str] = set()
    for filed, tested, entry in runs:
        based = [timed_of(one) for one in based_of(filing, base, filed)]
        now = timed_of(entry)
        then = stand_in(now, based)
        if then and (turn := turn_of(entry, then)):
            facts.add(f"{turn}{tested['test']} {filed.parent.parent.name}\n")
        if then:
            differ.add(differing_of(then, now))
    return sorted(facts) + sorted(differ - {""})


def keep_logs(
    filing: Filing,
    base: Path | None,
    runs: Iterable[Run],
    logs: Mapping[tuple[str, str], Log],
    top: str,
) -> None:
    """Keep the kernel log of each run that timed out or regressed, and name it.

    A run with no log of its own, as a skip, is judged by none. A run of a
    series is set against the base's record of the same test on the same
    device. A run that timed out, the base's too, keeps its log whatever
    the other kernel did: it holds the stacks of what hung. The log is
    kept as kmsg/HEX.log under the commit, HEX its SHA-256, and only
    there: a run's log is large, and only these are read.
    """
    for filed, tested, entry in runs:
        invocation = entry["invocations"][0]
        if "fingerprint" not in invocation:
            continue
        log = logs[tested["test"], invocation["started"]]
        theirs = based_of(filing, base, filed) if base else []
        mine: Json = json.loads(filed.read_bytes()) if filed.is_file() else {}
        if entry.get("exit") == TIMED_OUT or (
            theirs and regressed(entry, mine.get("entries", []), theirs)
        ):
            text = output_of(log.printed, top).encode()
            digest = digest_of(text)
            name = f"{digest.removeprefix('sha256:')}.log"
            write(filing.directory / KMSG / name, text, "kmsg")
            invocation["kmsg"] = digest


def crashes_of(
    directory: Path, found: Iterable[Result], missing: Iterable[Log]
) -> list[str]:
    """Return a fact line for each test the console shows the machine crashed in.

    crashed= names one filed as a fail, now or by a filing before a resume,
    and crashed_unfiled= one that nothing says where it ran.
    """
    facts = [f"{CRASHED}{result.test}\n" for result in found if result.printed]
    for crash in missing:
        fact = CRASHED if filed_before(directory, crash) else UNFILED
        facts.append(f"{fact}{crash.test}\n")
    return facts


def shape_of(shape: str) -> str:
    """Return a machine's shape as an entry names it, from the hash given."""
    need(SHAPE.fullmatch(shape), f"--shape {shape} is no SHA-256 in hexadecimal")
    return f"sha256:{shape}"


def done_in(results: Path) -> list[str]:
    """Return the groups whose run ended: check exited, pass or fail."""
    return [file.name.removesuffix(DONE) for file in sorted(results.glob(f"*{DONE}"))]


def runs_in(filing: Filing, group: str, since: str) -> list[tuple[str, Json, Json]]:
    """Return each test of a group the run filed since a time, with its entry.

    Then its invocation. A run that a crash or a stop cut and a later one
    resumed filed its tests in two filings, and the records hold both: of
    the same producer, lab and machine, whatever version of the producer
    and name of the run each had.
    """
    tests = filing.directory / "blktests"
    files = sorted(tests.glob(f"*/{group}/*.json")) + sorted(
        tests.glob(f"*/{group}.json")
    )
    producer = {
        "producer": filing.who["producer"]["name"],
        "origin": filing.who["origin"],
        "machine": filing.where["machine"],
    }
    found: list[tuple[str, Json, Json]] = []
    for file in files:
        record: Json = json.loads(file.read_bytes())
        for entry in record["entries"]:
            if (entry["tools"], entry.get("config")) != (
                filing.ran["tools"],
                filing.ran["config"],
            ):
                continue
            found += [
                (file.relative_to(tests).with_suffix("").as_posix(), entry, invocation)
                for invocation in entry["invocations"]
                if invocation["started"] >= since
                and {
                    "producer": invocation["producer"]["name"],
                    "origin": invocation["origin"],
                    "machine": invocation["machine"],
                }
                == producer
            ]
    return found


# What the service manager shows of one command of a unit that ended: its
# line, when it started and stopped in seconds since the epoch, and its
# exit status.
CHECKED = re.compile(
    r"argv\[\]=(?P<line>\S*/check \S.*?) ; ignore_errors=\S+ ;"
    r" start_time=\[@(?P<start>\d+)\] ; stop_time=\[@(?P<stop>\d+)\] ;"
    r" pid=\d+ ; code=exited ; status=(?P<status>\d+) "
)


def checks_of(done: Path) -> list[Json]:
    """Return each run of check a group's unit made, as the manager showed it.

    The unit writes what `systemctl show --property=ExecStart` says of
    itself as its last command. One that wrote nothing, as an older one
    did, says nothing of how check ran.
    """
    shown = done.read_text("utf-8", errors="replace")
    return [
        {
            "line": found["line"],
            "started": int(found["start"]),
            "seconds": int(found["stop"]) - int(found["start"]),
            "exit": int(found["status"]),
        }
        for found in CHECKED.finditer(shown)
    ]


def group_of(
    filing: Filing, group: str, results: Iterable[Result], done: Path
) -> list[tuple[Path, Json, Json]]:
    """Return a record of each run of check a group's unit made, where it filed a test.

    Each has check's own exit status, 1 where a test failed, the time the
    service manager stamped its start and its stop, and its line. The run
    counts the tests filed since the first test of the group whose result
    the results hold: check removes a test's result as it runs it again.
    That holds for a test filed before the run was resumed, whose line
    check printed in an output since removed.
    """
    mine = [
        started_of(result.file, result.fields["date"])
        for result in results
        if result.test.partition("/")[0] == group
        and result.fields.keys() >= {"status", "date"}
    ]
    found = runs_in(filing, group, min(mine)) if mine else []
    if not found:
        return []
    ran = filing.ran
    filed = filing.directory / "blktests" / f"{group}.json"
    records: list[tuple[Path, Json, Json]] = []
    for check in checks_of(done):
        entry: Json = {"tools": ran["tools"], "command": f"check {group}", "env": {}}
        entry |= {"build": ran["build"], "config": ran["config"]}
        entry |= {"shape": ran["shape"], "exit": check["exit"]}
        entry |= {"status": "fail" if check["exit"] else "pass", "tests": len(found)}
        at = datetime.fromtimestamp(check["started"], UTC)
        invocation = {"started": at.strftime("%Y-%m-%dT%H:%M:%SZ")}
        invocation |= {"seconds": check["seconds"], "line": check["line"]}
        entry["invocations"] = [{**filing.who, **invocation, **filing.where}]
        records.append((filed, {**filing.subject, "test": group}, entry))
    return records


def file_groups(
    filing: Filing, results: Path, found: Sequence[Result], shape: str | None
) -> int:
    """File the run of each group that ended, and return how many were new.

    Without the machine's shape, nothing says what a run can stand for, and
    none is filed.
    """
    if shape is None:
        return 0
    ran = filing.ran | {"shape": shape_of(shape)}
    filing = dataclasses.replace(filing, ran=ran)
    new = 0
    for group in done_in(results):
        done = results / f"{group}{DONE}"
        for filed, tested, entry in group_of(filing, group, found, done):
            if not recorded(filed, tested, entry):
                write(filed, merged(filed, tested, entry))
                new += 1
    return new


def same_tool(tool: Json, want: Json) -> bool:
    """Return whether two tools are one build, wherever their source is read."""
    return all(tool.get(name) == want[name] for name in ("name", "version", "build"))


def ran_with(entry: Json, tools: Sequence[Json]) -> bool:
    """Return whether an entry names each of tools, whatever else it names.

    A search is asked before the machine runs, and knows the suite and the
    QEMU alone: the tools a machine captures are known once it ran.
    """
    return all(any(same_tool(one, want) for one in entry["tools"]) for want in tools)


def find_group(args: argparse.Namespace) -> None:
    """Print found=yes and the run of --find that is the same, or found=no."""
    config: Path = args.config
    need(config.is_file(), f"{config} does not exist")
    need(args.blktests and args.qemu, "--find takes --blktests and --qemu")
    commit = whole("HEAD")
    need(commit, "the working directory is no Git work tree")
    subject, name = placed(None, commit, args.project)
    record = commit_under(args.records / args.project, name) / "blktests"
    record /= f"{args.find}.json"
    tools = [
        {"name": "blktests", "version": "", "build": args.blktests},
        qemu_of(args.qemu),
    ]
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
        if {name: entry.get(name) for name in want} == want and ran_with(entry, tools)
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
    differ: set[str] = set()
    for filed in (directory / "blktests").glob(f"*/{args.turned}/*.json"):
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
                test = f"{args.turned}/{filed.stem}"
                facts.add(f"{turn}{test} {filed.parent.parent.name}\n")
            if then:
                differ.add(differing_of(then, now))
    sys.stdout.writelines(sorted(facts) + sorted(differ - {""}))


def main(argv: Sequence[str] | None = None) -> int:
    words = sys.argv[1:] if argv is None else argv
    # A list files nothing, so it needs nothing that names a run, and a
    # search reads no results.
    finding = any(word.partition("=")[0] == "--find" for word in words)
    turning = any(word.partition("=")[0] == "--turned" for word in words)
    filing = "--list-skips" not in words and not finding and not turning
    parser = parser_of(__doc__, "blktests")
    asking = finding or turning
    source = parser.add_mutually_exclusive_group(required=not asking)
    source.add_argument("--results", type=Path, metavar="DIR")
    source.add_argument("--machine", metavar="NAME")
    listing = parser.add_mutually_exclusive_group()
    listing.add_argument("--expected", type=Path, metavar="FILE")
    listing.add_argument("--list-skips", action="store_true")
    listing.add_argument("--find", metavar="GROUP")
    listing.add_argument("--turned", metavar="GROUP")
    add_tree(parser)
    add_producer(parser, required=filing)
    # A test names the build of the kernel it ran on.
    add_build(parser, required=filing)
    parser.add_argument("--group", metavar="GROUP")
    parser.add_argument("--qemu", type=Path, metavar="FILE")
    parser.add_argument("--console", type=Path, metavar="FILE")
    parser.add_argument("--shape", required=finding, metavar="HEX")
    parser.add_argument("--blktests", metavar="BUILD")
    args = parser.parse_args(argv)
    if args.list_skips:
        return exit_of(lambda: list_skips(args), "list", fails=True)
    if finding:
        return exit_of(lambda: find_group(args), "search", fails=True)
    if turning:
        return exit_of(lambda: turned_in(args), "search", fails=True)
    return exit_of(lambda: file_results(args), fails=bool(args.machine))
