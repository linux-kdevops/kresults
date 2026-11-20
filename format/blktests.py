# SPDX-License-Identifier: copyleft-next-0.3.1
"""File the results of one blktests run as records under --records (README.md).

Run in the tree of the kernel under test, once the run has copied its
results directory with, in it:

- machine/, the facts of the machine under test: arch, cpuinfo, meminfo,
  and version, the `git describe` of the blktests that ran; url, where
  that source can be read, is a tool's `url` when the run copies it;
  devices, when the run copies it, lists the machine's device links, one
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

--qemu names the QEMU the machine under test ran on, a tool of each entry.
Print each file written, and how many results leave no record with why.
A result that lacks its status or its date was cut off as check wrote it,
and leaves none. Exit 0 either way, as krecord run does.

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
device nothing kept.

--list-skips prints every skip of the results in the list's form, and
files nothing. It exits 1 where it cannot read them.
"""

import argparse
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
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
    output_of,
    parser_of,
    placed,
    printed_in,
    qemu_of,
    recorded,
    touch,
    write,
    write_base,
)

# A result file is named by its test's number alone: 001.full, 001.out.bad
# and 001.dmesg lie beside it.
RESULT = re.compile(r"[0-9]+")
# The files a failed test leaves beside its result, in the output's order.
FAILURES = ("out.bad", "dmesg")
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
# The statuses of a test that ran, which blktests marked as it started.
RAN = frozenset({"pass", "fail"})
# An entry's verdict, by the status of a result.
VERDICTS = {"pass": "pass", "fail": "fail", "not run": "skip"}
# The line check prints of a test as it ends, on a device, on an array of
# them or on none: the test, with its condition if it has one and its
# description, or a whole group it did not run, loop/***, with neither. The
# lines of why it did not run follow, indented.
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
# What the kernel prints as it crashes or hangs: a panic, which panic=-1,
# hung_task_panic=1 and softlockup_panic=1 make of every hang, an oops and
# BUG(), and the hangs it reports on a kernel without those options. A
# WARNING does not stop a test, and check reads it in the result's dmesg.
# "NMI watchdog:" and "watchdog:" alone are lines of every boot.
CRASH = re.compile(
    r"Kernel panic - not syncing|\bBUG: |kernel BUG at |\bOops\b"
    r"|general protection fault|blocked for more than \d+ seconds"
    r"|soft lockup|hard LOCKUP|detected stalls? on CPU"
)
# The lines of a crash's output, as --console says.
ABOVE = 20
BELOW = 200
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
    # left no result of.
    printed: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Crash:
    """A test the machine under test crashed or hung in, from its console."""

    test: str
    # When blktests marked the test as started, as its result's date.
    date: str
    seconds: int
    # The console from the marker, less its prefix.
    printed: tuple[str, ...]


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


def crashes_in(console: Path) -> list[Crash]:
    """Return each test after whose marker a console shows a crash or a hang.

    What a test printed ends at the next marker or the next boot. A prefix
    the marker's line holds before the kernel's text, as a journal's, is cut
    from each line that has one of its shape.
    """
    need(console.is_file(), f"{console} does not exist")
    text = console.read_text("utf-8", errors="replace").replace("\r", "")
    crashes: list[Crash] = []
    marked: re.Match[str] | None = None
    lines: list[str] = []
    for line in [*text.splitlines(), "Linux version 0"]:
        if not (found := MARKER.search(line)) and not BOOT.search(line):
            lines.append(line)
            continue
        if marked and (crash := crash_of(marked, lines)):
            crashes.append(crash)
        marked, lines = found, [line] if found else []
    return crashes


def crash_of(marked: re.Match[str], lines: Sequence[str]) -> Crash | None:
    """Return the crash a marker's lines show, or None where they show none."""
    first = next((at for at, line in enumerate(lines) if CRASH.search(line)), None)
    if first is None:
        return None
    prefix = marked.string[: marked.start()]
    if stamp := list(SINCE.finditer(prefix)):
        prefix = prefix[: stamp[-1].start()]
    # The prefix's numbers, as a time and a process, change from line to line.
    escaped = re.sub(r"\d+", r"\\d+", re.escape(prefix))
    shape = re.compile(re.sub(r"(?:\\? )+", " +", escaped))
    kept = [lines[0], *lines[max(1, first - ABOVE) : first + BELOW]]
    printed = [
        line[cut.end() :] if (cut := shape.match(line)) else line for line in kept
    ]
    stamps = [float(found[1]) for line in lines if (found := SINCE.search(line))]
    seconds = round(stamps[-1] - stamps[0]) if stamps else 0
    return Crash(marked[1], marked[2], seconds, tuple(printed))


def crashed_in(
    console: Path, results: Path, found: Iterable[Result]
) -> tuple[list[Result], Devices, list[Crash]]:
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
    lost: list[Crash] = []
    for crash in crashes_in(console):
        if crash.test not in running:
            # A hang the kernel reported and the test outlived: it ended.
            if (crash.test, crash.date) not in {key[1:] for key in ended}:
                lost.append(crash)
            continue
        directory, on = running[crash.test]
        if (directory, crash.test, crash.date) in ended:
            continue
        fields = {"status": "fail", "date": crash.date, "runtime": f"{crash.seconds}s"}
        crashed.append(Result(console, directory, crash.test, fields, crash.printed))
        devices[directory, crash.test] = on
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
        entry["output"] = f"exited with status {exited}\n"
        if any(printed):
            entry["output"] = output_of(printed, top)
    seconds = round(float(fields.get("runtime", "0").removesuffix("s")))
    started = started_of(file, fields.get("date", ""))
    entry["invocations"] = [{"started": started, "seconds": seconds}]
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
    ran: Json = {"tools": [installed("blktests", facts)]}
    ran["tools"] += [qemu_of(args.qemu)] if args.qemu else []
    ran["build"] = built(args.config, settings, str(configuration_of(args)))
    ran["config"] = digest_of(settings)
    return ran, made_by(args, lab)


def filed_before(directory: Path, crash: Crash) -> bool:
    """Return whether a commit's records hold a crash as a fail already.

    A run resumed after the crash printed its tests anew, and no line of
    them names the test that crashed: the filing before the resume did.
    """
    started = started_of(Path(crash.test), crash.date)
    for file in (directory / "blktests").glob(f"*/{crash.test}.json"):
        record: Json = json.loads(file.read_bytes())
        if any(
            invocation["started"] == started
            for entry in record["entries"]
            if entry["status"] == "fail"
            for invocation in entry["invocations"]
        ):
            return True
    return False


def found_in(
    results: Path, console: Path | None
) -> tuple[list[Result], Reasons, Devices, list[Crash]]:
    """Return the results of a run, with the crashes its console shows.

    Then why each did not run, the devices of each, and the crashes of a
    test no output says check was running.
    """
    reasons, devices = printed_of(results)
    found = results_in(results) + groups_in(reasons)
    lost: list[Crash] = []
    if console:
        crashed, more, lost = crashed_in(console, results, found)
        found += crashed
        devices |= more
    need(found or lost, f"{results} holds no result")
    return found, reasons, devices, lost


def given(config: Path, results: Path) -> None:
    """Raise why a .config and a run's results cannot be filed, if they cannot."""
    need(config.is_file(), f"{config} does not exist")
    need(results.is_dir(), f"{results} is no directory")
    for fact in (results / "machine" / name for name in FACTS):
        need(fact.is_file(), f"{fact} does not exist: the run copies it")


def file_results(args: argparse.Namespace) -> None:
    """File each result under --results, or raise why they leave no record."""
    results: Path = args.results
    config: Path = args.config
    facts = results / "machine"
    lab, top, commit = filed_from()
    given(config, results)
    expected = expected_in(args.expected) if args.expected else None
    settings = config.read_bytes()
    subject, name = placed(None, commit, args.project)
    directory = commit_under(args.records / args.project, name)
    ran, who = ran_of(args, settings, lab)
    where = {"machine": machine_of(facts)}
    links = links_of(facts / "devices")
    found, reasons, devices, missing = found_in(results, args.console)
    crashed = crashes_of(directory, found, missing)
    lost = sum(fact.startswith(UNFILED) for fact in crashed)
    skips = skips_of(found, reasons)
    # Every result is read before a record is written: one that cannot be
    # read leaves none.
    runs: list[tuple[Path, Json, Json]] = []
    unnamed = cut = 0
    for result in found:
        skip = (result.directory, result.test)
        # check writes the fields in any order.
        if not result.fields.keys() >= {"status", "date"}:
            cut += 1
            continue
        if result.fields.get("status") == "not run" and skip not in skips:
            continue
        # A device cut from the directory would be a guess: a link's name
        # holds a _, as a condition's does.
        if (on := devices_of(result, devices)) is None:
            unnamed += 1
            continue
        reason = skips.get(skip, [])
        known = None if expected is None else skip in expected
        entry = entry_of(result, ran, top, reason, expected=known)
        entry["env"] = env_of(on, links)
        entry["invocations"] = [{**who, **entry["invocations"][0], **where}]
        filed = directory / "blktests" / result.directory / f"{result.test}.json"
        runs.append((filed, {**subject, "test": result.test}, entry))
    new = [one for one in runs if not recorded(*one)]
    if new:
        keep_config(directory, settings)
    for filed, tested, entry in new:
        write(filed, merged(filed, tested, entry))
    wrote = len(new)
    unknown = len(found) - len(runs) - unnamed - cut
    left = {
        "did not run, and nothing kept their reason": unknown,
        "ran on a device, and nothing kept its name": unnamed,
        "were cut off before they ended": cut,
        "crashed the machine, and nothing kept where they ran": lost,
        "are recorded already": len(runs) - wrote,
    }
    say_left(left, len(found) + lost)
    if wrote:
        write_base(directory, subject["commit"], name)
        touch(args.records)
    sys.stdout.writelines(crashed)
    if expected is not None:
        sys.stdout.write(listed(skips, skips.keys() - expected))


def crashes_of(
    directory: Path, found: Iterable[Result], missing: Iterable[Crash]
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


def main(argv: Sequence[str] | None = None) -> int:
    # A list files nothing, so it needs nothing that names a run.
    filing = "--list-skips" not in (sys.argv[1:] if argv is None else argv)
    parser = parser_of(__doc__, "blktests")
    parser.add_argument("--results", type=Path, required=True, metavar="DIR")
    listing = parser.add_mutually_exclusive_group()
    listing.add_argument("--expected", type=Path, metavar="FILE")
    listing.add_argument("--list-skips", action="store_true")
    add_tree(parser)
    add_producer(parser, required=filing)
    # A test names the build of the kernel it ran on.
    add_build(parser, required=filing)
    parser.add_argument("--qemu", type=Path, metavar="FILE")
    parser.add_argument("--console", type=Path, metavar="FILE")
    args = parser.parse_args(argv)
    if args.list_skips:
        return exit_of(lambda: list_skips(args), "list", fails=True)
    return exit_of(lambda: file_results(args), fails=False)
