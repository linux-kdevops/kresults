#!/usr/bin/env python3
# SPDX-License-Identifier: copyleft-next-0.3.1
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""File one run of a command as a record under --records (README.md).

Run as the ExecStopPost= of the transient systemd user unit that ran the
command, in the tree it ran on. The unit's StandardOutput= and StandardError=
append to files, and --output-file names those the record's output is read
from.

    systemd-run --user --unit=NAME --wait -p StandardError=append:FILE \
        -p ExecStopPost='krecord --output-file FILE ...' make

--unit FILE files a run after its unit is gone. The unit's ExecStopPost=
printed to FILE, each line after "unit: ", what this program otherwise
reads of the unit while it stops: the lines of its cgroup's files as
FILE:LINE, the machine's as machine.NAME:LINE, what `systemctl show` says
of ExecStart, Environment and the three ExecMain timestamps as NAME=VALUE,
and EXIT_CODE and EXIT_STATUS. FILE is usually an --output-file too, and
the marked lines are in no record's output. Where the unit's command wraps
a tool and exits with whether the tool ran, it prints the tool's own status
as "tool: EXIT_STATUS=N", and the record holds that one.

--skip REGEX files a run whose output holds a line the expression matches
as a skip, with the first such line alone as its output: the line a tool
prints where it did none of its work, whatever its exit status.

Print each file written, or why the run leaves no record. Exit 0 either way:
a failing ExecStopPost= would change the unit's result.
"""

import argparse
import functools
import hashlib
import importlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from typing import Any

type Json = dict[str, Any]

OS_RELEASE = Path("/etc/os-release")
MEMINFO = Path("/proc/meminfo")
SELF_CGROUP = Path("/proc/self/cgroup")
CGROUPS = Path("/sys/fs/cgroup")
# Unit ExecStopPost= output file (--unit): lines after MARK carry NAME=VALUE
# from systemctl show or FILE:LINE from cgroup/machine files.
UNIT: list[Path] = []
MARK = "unit: "
# What the unit's command printed of the tool it wraps, in the same file.
TOOL = "tool: "
# A line Bash traced of the unit's command, which names the tree's path:
# two runs of one tool then differ by it and by nothing the tool printed.
TRACE = re.compile(r"\$+ ")
CPUS = Path("/sys/devices/system/cpu")
# The units lscpu gives a cache's size in.
BINARY = {"KiB": 2**10, "MiB": 2**20, "GiB": 2**30}
# An invocation's resources: each value by the file of the cgroup that holds
# it and the pattern of its number there, summed over the lines that match.
ONLY = r"^(\d+)$"
SOME = r"^some .*\btotal=(\d+)$"
RESOURCES = {
    "cpu": {
        "seconds": ("cpu.stat", r"^usage_usec (\d+)$"),
        "user_seconds": ("cpu.stat", r"^user_usec (\d+)$"),
        "system_seconds": ("cpu.stat", r"^system_usec (\d+)$"),
        "stalled_seconds": ("cpu.pressure", SOME),
    },
    "memory": {
        "peak": ("memory.peak", ONLY),
        "swap_peak": ("memory.swap.peak", ONLY),
        "stalled_seconds": ("memory.pressure", SOME),
        "high_events": ("memory.events", r"^high (\d+)$"),
        "max_events": ("memory.events", r"^max (\d+)$"),
        "oom_kills": ("memory.events", r"^oom_kill (\d+)$"),
        "major_faults": ("memory.stat", r"^pgmajfault (\d+)$"),
    },
    "io": {
        "stalled_seconds": ("io.pressure", SOME),
        "read_bytes": ("io.stat", r"\brbytes=(\d+)"),
        "write_bytes": ("io.stat", r"\bwbytes=(\d+)"),
        "read_operations": ("io.stat", r"\brios=(\d+)"),
        "write_operations": ("io.stat", r"\bwios=(\d+)"),
    },
    "tasks": {"peak": ("pids.peak", ONLY)},
}
# The names kbuild takes as ARCH: each directory of arch/, then each name its
# top Makefile maps to one.
ARCHES = frozenset(
    {
        "alpha",
        "arc",
        "arm",
        "arm64",
        "csky",
        "hexagon",
        "loongarch",
        "m68k",
        "microblaze",
        "mips",
        "nios2",
        "openrisc",
        "parisc",
        "powerpc",
        "riscv",
        "s390",
        "sh",
        "sparc",
        "um",
        "x86",
        "xtensa",
        "i386",
        "parisc64",
        "sparc32",
        "sparc64",
        "x86_64",
    }
)
COMPILERS = frozenset({"clang", "gcc"})
# What an entry says a run reported, which its other fields do not decide.
REPORTED = frozenset({"status", "exit", "output", "invocations"})
# The version of the format a file follows: the one krecord writes and a
# reader takes (CHANGES.md).
SCHEMA = 1
# What ends the name of a file being written, which starts with a dot.
TEMPORARY = ".tmp"
# What git describe --dirty adds to the name of a tree with changes.
DIRTY = "-dirty"
# What joins the profiles of a configuration where a build is named as text:
# the name krecord is given, and a page's address (README.md).
JOIN = "+"
# The directories under a commit that hold its builds' files, each named by
# the SHA-256 of a .config: the .config, and what it compiles of the series.
CONFIGS = "config"
OBJECTS = "objects"
# The directory under a commit that holds the kernel log of a run of its
# series that regressed, named by its SHA-256.
KMSG = "kmsg"
# The directory under a commit that holds the job files its benchmarks ran,
# each named by its SHA-256.
JOBS = "job"
# The file of a machine's facts that lists the tools it had as a run started,
# one a line: name, build, url and the line printed of the version, with a
# tab between them (README.md, "Tools").
CAPTURED = "tools"
CAPTURE_FIELDS = 4
# The samples of run time a side needs before a reader judges by their
# ranges. With fewer, how far apart two medians must lie: SECONDS_APART
# and PERCENT_APART of the base's, or SECONDS_ALONE (designs/site.md).
ENOUGH = 3
SECONDS_APART = 5
PERCENT_APART = 20
SECONDS_ALONE = 60
# The machines an arch of two word sizes builds, which the .config's symbols
# name as kbuild's UTS_MACHINE does (README.md). An arch not here builds one.
MACHINES = {
    "x86": (("CONFIG_X86_64=y", "x86_64"), ("CONFIG_X86_32=y", "i386")),
}
# What moves from one run of a command to the next, dropped from a line before
# two outputs are compared (README.md, "Output"): a kernel log's time stamp, a
# code address, and the time diff prints after a file's name.
STAMP = re.compile(r"^\[ *\d+\.\d+\]")
ADDRESS = re.compile(r"0x[0-9a-fA-F]{6,}")
DIFF_TIME = re.compile(r"^((?:---|\+\+\+) [^\t]*)\t.*")
VERSION = re.compile(r"\d+(?:\.\d+)+")
AFTER_VERSION = re.compile(r"\bversion\s+v?(\d+(?:\.\d+)+)")
# A tool's url, as the schema allows one (record.schema.json).
WEB = re.compile(r"https?://")
# A word that is a `git describe` name, as a tool built from its Git tree
# prints for its version: v0.5.0-9187-g5189e3fb.
DESCRIBE = re.compile(r"(?<!\S)\S*-g[0-9a-f]{7,}(?:-dirty)?(?!\S)")
# A Message-ID as the schema allows one (record.schema.json): a series
# whose Message-ID holds a slash is not recorded.
MESSAGE = re.compile(r"[^<>\s/]+@[^<>\s/]+")
# Where a project's commits and series lie (README.md, "Record paths"):
# a day, YYYY/MM/DD, or a release, or UNTAGGED for a commit no tag precedes.
YEAR = re.compile(r"\d{4}")
UNTAGGED = "untagged"
# The tag git describe starts a commit's name with, then the count and the
# hash it adds after a tag, and -dirty.
DESCRIBED = re.compile(r"(v\d.*?)(?:-\d+-g[0-9a-f]+)?(?:-dirty)?")
CANDIDATE = re.compile(r"-rc\d+$")


class NoRecordError(Exception):
    """Why a run leaves no record."""


class FiledAlreadyError(NoRecordError):
    """A run its record holds: a subcommand run again has nothing left to do."""


def need(holds: object, why: str, error: type[NoRecordError] = NoRecordError) -> None:
    """Leave no record, and say why, unless a condition holds."""
    if not holds:
        raise error(why)


def unmoved(line: str) -> str:
    """Return a line of an output less what moves from one run to the next."""
    return DIFF_TIME.sub(r"\1", ADDRESS.sub("", STAMP.sub("", line)))


def lines(output: str) -> list[str]:
    """Return an output's lines in a fixed order, less what moves between runs."""
    return sorted(map(unmoved, output.splitlines()))


def run_of(entry: Mapping[str, object]) -> str:
    """Return what is equal in two entries of one run: all but who ran it."""
    output = lines(str(entry.get("output", "")))
    return json.dumps({**entry, "output": output, "invocations": []}, sort_keys=True)


def misplaced(bucket: Json, before: Json | None) -> str | None:
    """Return why a histogram cannot hold bucket after before, or None.

    A bucket ends after it starts. It starts after the start of the bucket
    before it, and not before that bucket's end (README.md).
    """
    start = bucket["from"]
    if "to" in bucket and bucket["to"] <= start:
        return f"a bucket from {start} ends at {bucket['to']}"
    if before is None:
        return None
    if start <= before["from"]:
        return f"a bucket from {start} follows the bucket from {before['from']}"
    if start < before.get("to", start):
        end = before["to"]
        return f"a bucket from {start} starts before {end}, where the one before ends"
    return None


def ran_of(entry: Mapping[str, object]) -> str:
    """Return what an entry ran, less all it reported and who ran it."""
    ran = {key: value for key, value in entry.items() if key not in REPORTED}
    return json.dumps(ran, sort_keys=True)


def above(base: Sequence[float], series: Sequence[float]) -> bool | None:
    """Return whether series' samples all lie above base's, or all below; else None."""
    if min(series) > max(base):
        return True
    return False if max(series) < min(base) else None


# A tool as two entries are told apart by it: its name, version and build.
type Named = tuple[str, str, str]
# A tool two entries differ in: its name, then the base's and the series',
# None where that side names none.
type Differing = tuple[str, Named | None, Named | None]


@dataclass(frozen=True, slots=True)
class Timed:
    """An entry as a comparison of run times reads it."""

    tools: tuple[Named, ...]
    # What it ran with them, which a base's entry must equal to be set
    # against it: its command, its environment and its job, and the shape
    # of the machine it ran on.
    ran: Hashable
    config: str | None
    status: str
    # Each invocation, the oldest first: when it started, its machine's type
    # as label_of() gives it, and its seconds, where it has them.
    runs: tuple[tuple[str, str, float | None], ...]

    @property
    def started(self) -> str:
        return max(started for started, _, _ in self.runs)

    @property
    def run(self) -> Hashable:
        """What the entries of one side that count together share."""
        return self.tools, self.ran, self.config


# What of an invocation's machine names its type, in label_of()'s order.
MACHINE = ("cpu", "cpus", "memory")


def label_of(cpu: str, cpus: int, memory: int) -> str:
    """Return a machine's type: the CPU, how many, and the memory to a GiB."""
    return f"{cpu}, {cpus} CPUs, {round(memory / 2**30)} GiB"


def timed_of(entry: Json) -> Timed:
    """Return an entry of a record file as a comparison of run times reads it."""
    tools = tuple((one["name"], one["version"], one["build"]) for one in entry["tools"])
    run = (entry["command"], tuple(sorted(entry["env"].items())))
    invocations = sorted(entry["invocations"], key=lambda one: one["started"])
    runs = tuple(
        (
            one["started"],
            label_of(*map(one["machine"].get, MACHINE)),
            one.get("seconds"),
        )
        for one in invocations
    )
    ran = (*run, entry.get("job"), entry.get("shape"))
    return Timed(tools, ran, entry.get("config"), entry["status"], runs)


def stand_in(now: Timed, base: Sequence[Timed]) -> Timed | None:
    """Return the base's entry a series' is set against, or None for none.

    It ran what the series' ran, whatever its tools: the reader of a
    comparison is told which differ, and judges it (designs/format.md).
    Of several, the one under the series' .config first, then the one of
    the same tools, then the one that shares the most tools, then the
    latest.
    """
    same = [one for one in base if one.ran == now.ran]
    if not same:
        return None
    mine = set(now.tools)
    return max(
        same,
        key=lambda one: (
            one.config == now.config,
            one.tools == now.tools,
            len(mine.intersection(one.tools)),
            one.started,
        ),
    )


def tools_apart(then: Sequence[Named], now: Sequence[Named]) -> tuple[Differing, ...]:
    """Return each tool a base's entry and a series' differ in, in their order."""
    theirs, ours = ({tool[0]: tool for tool in side} for side in (then, now))
    return tuple(
        (name, theirs.get(name), ours.get(name))
        for name in dict.fromkeys([*theirs, *ours])
        if theirs.get(name) != ours.get(name)
    )


def tools_said(differing: Sequence[Differing], arrow: str = "->") -> str:
    """Return the tools two entries differ in as one line of text.

    A tool of both sides has the base's build, then the series', after
    both versions where they differ, and a tool of one side says which.
    """
    said: list[str] = []
    for name, then, now in differing:
        if then and now:
            versions = f" {then[1]} {arrow} {now[1]}" if then[1] != now[1] else ""
            said.append(f"{name}{versions} ({then[2]} {arrow} {now[2]})")
            continue
        _, version, build = one = then or now or (name, "", "")
        side = "base" if one is then else "series"
        said.append(f"{name} {version}".rstrip() + f" ({build}) in the {side} only")
    return "; ".join(said)


def unstable(entries: Iterable[Timed]) -> bool:
    """Return whether one kernel's runs both passed and failed."""
    statuses = {one.status for one in entries}
    return {"pass", "fail"} <= statuses


def run_times(
    now: Timed, mine: Sequence[Timed], base: Sequence[Timed]
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Return the seconds of the runs of one verdict on one machine type, each side's.

    Of the base's entries, the stand_in() is set against now, a series'
    entry, and each side's entries that ran what those two ran under their
    .config count: of mine, the series', and of base. The verdict is a pass
    where a side both passed and failed, else the one now and the stand-in
    share; the machine type is the one the series' latest such run had.
    Both are empty where the stand-in ran under another .config than now,
    or where either side has no such run (designs/site.md).
    """
    then = stand_in(now, base)
    if then is None or (
        None not in (now.config, then.config) and now.config != then.config
    ):
        return (), ()
    ours = [one for one in mine if one.run == now.run]
    theirs = [one for one in base if one.run == then.run]
    if unstable(ours) or unstable(theirs):
        verdict = "pass"
    elif now.status == then.status:
        verdict = now.status
    else:
        return (), ()
    runs = [
        [run for one in side if one.status == verdict for run in one.runs]
        for side in (ours, theirs)
    ]
    if not runs[0]:
        return (), ()
    # Of runs that started together, the last.
    machine = max(reversed(runs[0]), key=lambda run: run[0])[1]
    series, against = (
        tuple(
            seconds
            for _, label, seconds in side
            if label == machine and seconds is not None
        )
        for side in runs
    )
    return (series, against) if against else ((), ())


def apart(ours: Sequence[float], theirs: Sequence[float]) -> tuple[float, float] | None:
    """Return the medians of two sides' run times where they lie apart, else None.

    Ours, the series', comes first. With ENOUGH samples a side, their ranges
    must not meet; with fewer, their medians must lie far enough apart.
    """
    if not (ours and theirs):
        return None
    found = median(ours), median(theirs)
    if min(len(ours), len(theirs)) >= ENOUGH:
        lie = above(theirs, ours) is not None
    else:
        gap = abs(found[0] - found[1])
        share = gap * 100 >= PERCENT_APART * found[1]
        lie = gap >= SECONDS_ALONE or (gap >= SECONDS_APART and share)
    return found if lie else None


def run(*command: str) -> str:
    """Return what a command printed, or nothing when it failed."""
    # lscpu and the tools name their fields and versions in the C locale.
    environ = {**os.environ, "LC_ALL": "C"}
    done = subprocess.run(  # noqa: S603
        command, capture_output=True, check=False, env=environ
    )
    return done.stdout.decode(errors="replace").strip() if not done.returncode else ""


def whole(revision: str) -> str:
    """Return a revision's commit, whole, or nothing when it names none."""
    # After --end-of-options a revision that starts with - is no option.
    name = f"{revision}^{{commit}}"
    return run("git", "rev-parse", "--verify", "--end-of-options", name)


def state() -> Path:
    """Return where the records go when no option says: the user's state."""
    home = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(home, "krecords")


def touch(records: Path) -> None:
    """Mark a change of the records, as a path unit on their top sees no write below."""
    os.utime(records)


def filed_from() -> tuple[str, str, str]:
    """Return where a run is filed from: the lab, the tree's top and its commit."""
    lab = run("git", "config", "--global", "--get", "kresults.origin")
    top, _, commit = run("git", "rev-parse", "--show-toplevel", "HEAD").partition("\n")
    need(lab, "git config --global kresults.origin names no lab")
    need(commit, "the working directory is no Git work tree")
    return lab, top, commit


def version_of(tree: Path) -> str:
    """Return what git describe names the work tree that holds a path's real one."""
    need(tree.exists(), f"{tree} does not exist")
    version = run("git", "-C", str(tree.resolve()), "describe", "--always", "--dirty")
    need(version, f"{tree} is in no Git work tree")
    return version


def made_by(args: argparse.Namespace, lab: str) -> Json:
    """Return who made a run, as its invocation says: the producer, the lab, the run.

    The producer's version is what git describe names --producer-tree, given one.
    """
    tree: Path | None = args.producer_tree
    version = version_of(tree) if tree else args.producer_version
    producer = {"name": args.producer, "version": version}
    return {"producer": producer, "origin": lab, "run": args.run}


def configuration_of(args: argparse.Namespace) -> str | None:
    """Return the configuration's name: the one given, or its file's first line."""
    file: Path | None = args.configuration_file
    if file is None:
        return args.configuration
    need(file.is_file(), f"{file} does not exist")
    name = file.read_text("utf-8").partition("\n")[0].strip()
    need(name, f"{file} names no configuration")
    return name


def named(
    text: str,
    configuration: str | None,
    range_: str | None = None,
    file_: str | None = None,
    compiler: str | None = None,
) -> str:
    """Return a text with its placeholders filled.

    {configuration} takes the configuration's name, {range} the range,
    {base} its first commit, {file} the file the command worked on and
    {compiler} the build's compiler. One that nothing given fills would be
    filed as it stands: the run leaves no record.
    """
    fills = {"configuration": configuration, "range": range_, "file": file_}
    fills |= {"base": (range_ or "").partition("..")[0], "compiler": compiler}

    def fill(placeholder: re.Match[str]) -> str:
        value = fills[placeholder[1]]
        need(value, f"{text} holds {placeholder[0]}, which nothing given fills")
        return str(value)

    return re.sub(r"\{(" + "|".join(fills) + r")\}", fill, text)


def range_of(args: argparse.Namespace) -> str | None:
    """Return the commits a tool read as patches, BASE..COMMIT both whole.

    Nothing without --range or --range-file. The option, or the file's first
    line, holds the range as the task took it: BASE..COMMIT, BASE.. for the
    tree's HEAD, or one commit, whose patch is its parent's..its own.
    """
    text: str | None = args.range
    if args.range_file is not None:
        need(args.range_file.is_file(), f"{args.range_file} does not exist")
        text = args.range_file.read_text("utf-8").partition("\n")[0].strip()
        need(text, f"{args.range_file} names no range")
    if text is None:
        return None
    base, dots, tip = text.partition("..")
    if not dots:
        base, tip = text + "^", text
    tip = tip or "HEAD"
    first, last = whole(base), whole(tip)
    need(first and last, f"{text} names no commit")
    need(first != last, f"{text} checks no commit")
    return f"{first}..{last}"


def message_id_of(args: argparse.Namespace) -> str | None:
    """Return the Message-ID of the series a tool took, as it was posted.

    Nothing without --message-id-file. The file holds the Message-ID as
    the task took it, one line, in the schema's own form: a series whose
    Message-ID holds a slash is not recorded.
    """
    if args.message_id_file is None:
        return None
    need(args.message_id_file.is_file(), f"{args.message_id_file} does not exist")
    message = args.message_id_file.read_text("utf-8").partition("\n")[0].strip()
    need(message, f"{args.message_id_file} names no Message-ID")
    need(MESSAGE.fullmatch(message), f"{message} is no Message-ID")
    return message


def file_of(args: argparse.Namespace) -> str | None:
    """Return what the command worked on, as the command names it.

    Nothing without --file. The option holds the name as the task took it:
    a file or an object, a path from the top of the tree, or a name a
    command of make's takes, as SPHINXDIRS.
    """
    path: str | None = args.file
    if path is None:
        return None
    need(path, "--file names no file")
    need(not path.startswith("/"), f"{path} is no path from the top of the tree")
    # A directory names no file: {file}.json under it would be .json.
    need(not path.endswith("/"), f"{path} names no file")
    # The schema allows no . or .. in it either, nor an empty part: one
    # would name a file outside the tree, or the tree's own directory.
    need(
        not re.search(r"(^|/)(\.\.?)?(/|$)", path),
        f"{path} is no path from the top of the tree",
    )
    return path


def arguments_of(args: argparse.Namespace) -> str:
    """Return the arguments --arguments-file adds to the command (docs/deploy.rst)."""
    if args.arguments_file is None:
        return ""
    need(args.arguments_file.is_file(), f"{args.arguments_file} does not exist")
    lines = args.arguments_file.read_text("utf-8").splitlines()
    return "".join(f" {shlex.quote(line)}" for line in lines if line)


def release_of(name: str) -> str:
    """Return the release a commit lies under, by its directory's name.

    That is the tag git describe starts the name with, without an -rcN
    suffix, and UNTAGGED for a name that is a hash alone.
    """
    found = DESCRIBED.fullmatch(name)
    return CANDIDATE.sub("", found[1]) if found else UNTAGGED


def is_message(name: str) -> bool:
    """Return whether a directory under a day is a series' Message-ID.

    A Message-ID holds an @ (MESSAGE), and no name of a commit does.
    """
    return "@" in name


def day_of(when: str) -> str:
    """Return the directory of the day of a time in UTC, as a file keeps one."""
    return datetime.fromisoformat(when).astimezone(UTC).strftime("%Y/%m/%d")


def is_commit_in(path: Path) -> bool:
    """Return whether a directory in a series' is a commit's, not a tool's.

    No name tells the two apart, as a tool's may start with v and a digit
    and a commit's may be a hash alone: a commit's holds series.json.
    """
    return (path / "series.json").is_file()


def dated_in(project: Path) -> dict[str, Path]:
    """Return the directories a project's days hold, by name.

    They are its series and the tips of branches, and the commits that lie
    in a series.
    """
    days = sorted(project.glob("[0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9]"))
    found: dict[str, Path] = {}
    for path in (path for day in days if day.is_dir() for path in day.iterdir()):
        if path.is_dir():
            found[path.name] = path
            inner = path.iterdir() if is_message(path.name) else ()
            found |= {one.name: one for one in inner if is_commit_in(one)}
    return found


def commit_under(project: Path, name: str) -> Path:
    """Return the directory of a commit's records, by its name.

    A commit lies where krecord series filed it, in its series or under
    its day, and any other commit under its release.
    """
    return dated_in(project).get(name) or project / release_of(name) / name


def series_under(project: Path, name: str, posted: str | None) -> Path:
    """Return the directory of a series' records, by its Message-ID.

    It lies under the day it was posted, which a directory filed before
    names, or else the date of the message it was posted as.
    """
    if found := dated_in(project).get(name):
        return found
    if posted is None:
        why = f"no day holds {name}, and no mbox gives its date: file its mbox first"
        raise NoRecordError(why)
    return project / day_of(posted) / name


def placed(
    checked: str | None,
    commit: str,
    project: str,
    file_: str | None = None,
    message: str | None = None,
) -> tuple[Json, str]:
    """Return the subject of a record and the name of its directory.

    A tool that read a range read the commits, not the working tree: the
    range's last commit names the record, without the -dirty of a tree with
    changes not committed, for the commits it read are the same whatever
    the tree wears. A tool that took a series names it by the Message-ID
    it was posted as, before it applies to any commit.
    """
    describe = ("--tags", "--match", "v[0-9]*", "--abbrev=12", "--always")
    if message:
        return {"project": project, "message_id": message}, message
    if checked:
        tip = checked.partition("..")[2]
        subject: Json = {"project": project, "commit": tip, "range": checked}
        name = run("git", "describe", *describe, tip)
    else:
        subject = {"project": project, "commit": commit}
        name = run("git", "describe", *describe, "--dirty")
    if file_:
        subject["file"] = file_
    return subject, name


@functools.cache
def known() -> Json:
    """Return commands.json, which lies beside this file whatever links to it."""
    return json.loads(Path(__file__).resolve().with_name("commands.json").read_bytes())


def names_of(record: str) -> re.Pattern[str]:
    """Return what matches a record's name: * is a name or part of one, ** a path."""
    path = re.escape(record).replace(r"\*\*", "[^/]+(?:/[^/]+)*")
    return re.compile(path.replace(r"\*", "[^/]+"))


def listed(project: str) -> Json:
    """Return what commands.json lists for a project: its commands and their env."""
    projects = known()["projects"]
    need(project in projects, f"commands.json lists no project {project!r}")
    return projects[project]


def record_of(command: str, project: str) -> str:
    """Return the name of a command's record: that of the one argv it matches."""
    names = [
        entry["record"].replace("*", "".join(found.groups()))
        for entry in listed(project)["commands"]
        # An argv's * is the text its record's * stands for: part of one name.
        if (argv := re.escape(entry.get("argv", "")).replace(r"\*", "([^ /]+)"))
        and (found := re.fullmatch(argv, command))
    ]
    count = "more than one record" if names else "no record"
    need(len(names) == 1, f"commands.json names {count} for {command!r}; pass --output")
    return names[0]


def env_of(args: argparse.Namespace, first: str) -> dict[str, str]:
    """Return the variables an entry records, each as set and not empty.

    They are those commands.json lists for the command's first tool, then
    --env's.
    """
    names = dict.fromkeys([*listed(args.project)["env"].get(first, []), *args.env])
    environ: Mapping[str, str] = os.environ
    if UNIT:
        # The unit's variables, as the manager shows them in one line.
        environ = dict(word.split("=", 1) for word in shown("Environment").split())
    return {name: environ[name] for name in names if environ.get(name)}


def ran(args: argparse.Namespace, command: str, top: str) -> Json:
    """Return what an entry says ran: the tools, the command and its environment.

    The command's first word is the first tool, and commands.json lists the
    variables of its environment; the tools and variables given follow them.
    """
    # A tool in the tree is named without its directory (README.md, "Tools").
    word = command.partition(" ")[0]
    first = Path(word).name
    need(first, "the command is empty")
    env = env_of(args, first)
    # A tool of the tree is not run for its version: QEMU's configure empties
    # its build directory before it reads an option.
    own = first if not word.startswith("/") and Path(top, word).is_file() else ""
    used = [
        {"name": name, "version": "", "build": "tree"} if name == own else tool(name)
        for name in dict.fromkeys([first, *args.tool])
    ]
    return {"tools": used, "command": command, "env": env}


def find(pattern: str, text: str) -> str:
    """Return the first group of a pattern's first match in a text, or nothing."""
    found = re.search(pattern, text, re.MULTILINE)
    return found[1] if found else ""


def printed_in(files: Sequence[Path]) -> list[str]:
    """Return the lines the unit's command printed to files, in the files' order.

    A file that does not exist holds no line: the command was killed before
    it wrote.
    """
    printed: list[str] = []
    for file in files:
        try:
            text = file.read_bytes().decode(errors="replace")
        except FileNotFoundError:
            continue
        # Only a newline ends a line, and the last one starts no line.
        printed += text.removesuffix("\n").split("\n") if text else []
    return printed


def left() -> list[str]:
    """Return the lines the unit left of its run, without their mark."""
    if not UNIT:
        return []
    said = UNIT[0].read_text("utf-8", errors="replace").splitlines()
    return [line.removeprefix(MARK) for line in said if line.startswith(MARK)]


def shown(name: str, *options: str) -> str:
    """Return a property of the unit: from what it left, or from the manager."""
    if UNIT:
        return find(rf"^{name}=(.*)$", "\n".join(left()))
    unit = Path(cgroup()).name
    show = ("systemctl", "--user", "show", "--value", *options)
    return unit and run(*show, f"--property={name}", "--", unit)


def started_at() -> int:
    """Return when the unit's command started, in seconds since the epoch."""
    # The cgroup's last part is the unit's name.
    at = shown("ExecMainStartTimestamp", "--timestamp=unix")
    started = find(r"^@(\d+)$", at)
    need(started, "the service manager does not say when the command started")
    return int(started)


def lasted() -> float | None:
    """Return how long the unit's command ran, or nothing where no stamp says.

    The manager stamps its start and its exit on the clock that never
    steps, in microseconds.
    """
    stamps = [shown(f"ExecMain{end}TimestampMonotonic") for end in ("Start", "Exit")]
    if not all(stamp.isdigit() and int(stamp) for stamp in stamps):
        return None
    return max(0.0, round((int(stamps[1]) - int(stamps[0])) / 10**6, 3))


def build_of(path: str, version: str = "") -> str:
    """Return the exact build of a program.

    That is its store path, or its package, or else the `git describe` name
    in the line it prints of its version.
    """
    if path.startswith("/nix/store/"):
        return "/".join(path.split("/")[:4])
    release = OS_RELEASE.read_text("utf-8") if OS_RELEASE.is_file() else ""
    distribution = find(r'^ID="?([^"\n]*)', release)
    if distribution == "fedora" and shutil.which("rpm"):
        form = "%{NAME} %{VERSION}-%{RELEASE}"
        package = run("rpm", "--query", "--file", path, "--queryformat", form)
    elif shutil.which("dpkg-query"):
        owner = run("dpkg-query", "--search", path).partition(":")[0]
        form = "--showformat=${Package} ${Version}"
        package = owner and run("dpkg-query", "--show", form, owner)
    else:
        package = ""
    if package:
        return f"{distribution}:{package}"
    described = DESCRIBE.search(version)
    packages = f"no package of {distribution or 'the host'}"
    need(described, f"{path} is in {packages} and prints no git describe")
    return described[0] if described else ""


def tool(name: str) -> Json:
    """Return a tool as an entry names it: its name, version and build."""
    path = shutil.which(name) or ""
    need(path, f"{name} is not on PATH")
    return tool_of(name, path, run(name, "--version").partition("\n")[0])


def tool_of(name: str, path: str, printed: str) -> Json:
    """Return a tool as an entry names it, from the line it prints of its version."""
    build = build_of(str(Path(path).resolve()), printed)
    return {"name": name, "version": version_in(printed), "build": build}


def version_in(printed: str) -> str:
    """Return the version in the line a tool prints of it, or nothing."""
    # The number after the word "version" where the line has it, as spatch
    # names OCaml's after its own, and else the last on the line.
    versions = AFTER_VERSION.findall(printed)[:1] or VERSION.findall(printed)[-1:]
    return "".join(versions)


def tools_in(file: Path) -> list[Json]:
    """Return the tools a machine's CAPTURED file lists, as an entry names them.

    A record names a tool as the machine that ran had it. The program that
    files the run may run on another host, or later, so nothing here looks
    a tool up on PATH.
    """
    need(file.is_file(), f"{file} does not exist")
    tools: dict[str, Json] = {}
    for number, line in enumerate(file.read_text("utf-8").splitlines(), 1):
        where = f"{file}:{number}"
        fields = line.split("\t")
        need(len(fields) == CAPTURE_FIELDS, f"{where} is not four fields between tabs")
        name, build, url, printed = (field.strip() for field in fields)
        need(name, f"{where} names no tool")
        need(name not in tools, f"{where} names {name} again")
        need(build, f"{where} names no build of {name}")
        need(not url or WEB.match(url), f"{where}: {url!r} is no URL of the web")
        found: Json = {"name": name, "version": version_in(printed), "build": build}
        tools[name] = found | {"url": url} if url else found
    return list(tools.values())


def tools_of(suite: str, facts: Path) -> list[Json]:
    """Return the tools of a suite's run on a machine, from the machine's facts.

    The suite is first, from the files its install left, then each tool
    the machine captured.
    """
    captured = facts / CAPTURED
    more = tools_in(captured) if captured.is_file() else []
    # The suite's install names its source, and the capture may list it too.
    return [installed(suite, facts), *(one for one in more if one["name"] != suite)]


def installed(name: str, directory: Path) -> Json:
    """Return a tool as an entry names it, from the files its install left.

    version holds the `git describe` of its source, the tool's build, and
    url, of an install that left one, where that source can be read.
    """
    version, url = directory / "version", directory / "url"
    need(version.is_file(), f"{version} does not exist")
    build = version.read_text("utf-8").strip()
    need(build, f"{version} names no {name}")
    source = url.read_text("utf-8").strip() if url.is_file() else ""
    found: Json = {"name": name, "version": "", "build": build}
    return found | {"url": source} if source else found


def counted(file: Path, pattern: str) -> int | None:
    """Return the sum of a pattern's numbers in a file, or nothing without one."""
    try:
        found = re.findall(pattern, file.read_text("utf-8"), re.MULTILINE)
    except (OSError, ValueError):
        return None
    return sum(map(int, found)) if found else None


def cgroup() -> str:
    """Return the path of this process's cgroup, the unit's, or nothing."""
    own = SELF_CGROUP.read_text("utf-8") if SELF_CGROUP.is_file() else ""
    return find(r"^0::(/.*)$", own)


def _read_text(file: Path) -> str:
    """Return the stripped text of a file, or '' if missing or unreadable."""
    if not file.is_file():
        return ""
    try:
        return file.read_text("utf-8", errors="replace").strip()
    except OSError:
        return ""


def _read_lines(file: Path) -> list[str]:
    """Return the non-empty stripped lines of a file, or [] if unreadable."""
    try:
        lines = file.read_text("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [text for line in lines if (text := line.strip())]


def resources_in(directory: Path | None, field: str = "resources") -> Json:
    """Return what the kernel counted in the files of a cgroup, or of a copy."""
    used: Json = {}
    if directory is None:
        return used
    for group, members in RESOURCES.items():
        for member, (file, pattern) in members.items():
            if (total := counted(directory / file, pattern)) is not None:
                seconds = member.endswith("seconds")
                value = round(total / 10**6, 3) if seconds else total
                used.setdefault(group, {})[member] = value
    for key in ("unit", "cgroup"):
        if text := _read_text(directory / key):
            used[key] = text
    procs_file = directory / "processes"
    if procs_file.is_file() and (procs := sorted(set(_read_lines(procs_file)))):
        used["processes"] = procs
    return {field: used} if used else {}


def resources() -> Json:
    """Return what the kernel counted of this process's cgroup: the unit's."""
    if UNIT:
        # The files of the cgroup again, from the lines the unit left.
        with tempfile.TemporaryDirectory() as copy:
            for line in left():
                if found := re.match(
                    r"(unit|cgroup|processes|[a-z]+\.[a-z.]+):(.*)$", line
                ):
                    with (Path(copy) / found[1]).open("a", encoding="utf-8") as file:
                        file.write(found[2] + "\n")
            return resources_in(Path(copy))
    # Without a cgroup v2 path, CGROUPS alone would be the whole machine's.
    directory = f"{CGROUPS}{cgroup()}"
    return resources_in(Path(directory)) if directory != str(CGROUPS) else {}


def memory_of(meminfo: Path) -> int:
    """Return a machine's memory in bytes, as its /proc/meminfo counts it."""
    total = find(r"^MemTotal:\s*(\d+) kB$", meminfo.read_text("utf-8"))
    return int(total or 0) * 1024


def swap_of(meminfo: Path) -> Json:
    """Return a machine's configured swap in bytes from /proc/meminfo, where nonzero."""
    total = int(find(r"^SwapTotal:\s*(\d+) kB$", meminfo.read_text("utf-8")) or 0)
    return {"swap": total * 1024} if total > 0 else {}


def _bracketed(value: str) -> str:
    """Return the [active] choice of a sysfs policy line, or the stripped line."""
    return find(r"\[([^\]]+)\]", value) or value.strip()


def _bool_of(value: str) -> bool | None:
    """Return a boolean for a kernel sysfs/procfs flag, or None where unrecognised."""
    low = value.strip().lower()
    if low in ("1", "y", "yes", "true"):
        return True
    if low in ("0", "n", "no", "false"):
        return False
    return None


def _int_of(value: str) -> int | None:
    """Return a non-negative integer from a kernel knob, or None where unrecognised."""
    text = value.strip()
    return int(text) if text.isdigit() else None


KHUGEPAGED_INTS = (
    "pages_to_scan",
    "scan_sleep_millisecs",
    "alloc_sleep_millisecs",
    "max_ptes_none",
    "max_ptes_swap",
    "max_ptes_shared",
)
VM_INTS = (
    "swappiness",
    "vfs_cache_pressure",
    "min_free_kbytes",
    "watermark_scale_factor",
    "dirty_ratio",
    "dirty_background_ratio",
    "dirty_bytes",
    "dirty_background_bytes",
    "dirty_expire_centisecs",
    "dirty_writeback_centisecs",
    "overcommit_memory",
    "overcommit_ratio",
    "max_map_count",
    "zone_reclaim_mode",
)


def _knobs_of(
    raw: dict[str, str],
    prefix: str,
    *,
    ints: tuple[str, ...] = (),
    bools: tuple[str, ...] = (),
    strings: tuple[str, ...] = (),
) -> Json:
    """Return typed values from raw keys sharing prefix."""
    found: Json = {}
    for key in strings:
        if val := raw.get(f"{prefix}{key}"):
            found[key] = val
    for key in bools:
        if (flag := _bool_of(raw.get(f"{prefix}{key}", ""))) is not None:
            found[key] = flag
    for key in ints:
        if (num := _int_of(raw.get(f"{prefix}{key}", ""))) is not None:
            found[key] = num
    return found


def _thp_of(raw: dict[str, str]) -> Json:
    """Return the transparent huge page section of a memory file."""
    thp: Json = {
        key: _bracketed(val)
        for key in ("enabled", "defrag", "shmem_enabled")
        if (val := raw.get(f"thp.{key}"))
    }
    thp |= _knobs_of(raw, "thp.", bools=("use_zero_page", "shrink_underused"))
    if (pmd := _int_of(raw.get("thp.hpage_pmd_size", ""))) and pmd > 0:
        thp["hpage_pmd_size"] = pmd
    khuge = _knobs_of(raw, "thp.khugepaged.", bools=("defrag",), ints=KHUGEPAGED_INTS)
    if khuge:
        thp["khugepaged"] = khuge
    sizes: dict[str, Json] = {}
    for key, val in sorted(raw.items()):
        if match := re.fullmatch(
            r"thp\.size\.([0-9]+kB)\.(enabled|shmem_enabled)", key
        ):
            sizes.setdefault(match[1], {})[match[2]] = _bracketed(val)
    if sizes:
        thp["sizes"] = sizes
    return thp


def _hugetlb_of(raw: dict[str, str]) -> Json:
    """Return the HugeTLB pool section of a memory file."""
    pools: dict[str, Json] = {}
    pattern = r"hugetlb\.([0-9]+kB)\.(nr_hugepages|nr_overcommit_hugepages)"
    for key, val in sorted(raw.items()):
        if (match := re.fullmatch(pattern, key)) and (num := _int_of(val)) is not None:
            pools.setdefault(match[1], {})[match[2]] = num
    return pools


def _numa_of(raw: dict[str, str]) -> Json:
    """Return the NUMA balancing, demotion and distance section of a memory file."""
    numa = _knobs_of(raw, "numa.", ints=("balancing",), bools=("demotion_enabled",))
    rows: dict[int, list[int]] = {}
    for key, val in raw.items():
        if match := re.fullmatch(r"numa\.distance\.(\d+)", key):
            parsed = [_int_of(tok) for tok in val.split()]
            if len(parsed) > 1 and all(x is not None for x in parsed):
                rows[int(match[1])] = [x for x in parsed if x is not None]
    if len(rows) > 1:
        numa["distances"] = [rows[idx] for idx in sorted(rows)]
    return numa


def memory_config_of(text: str) -> Json:
    """Return a machine's page size and MM configuration from its memory file."""
    raw = {
        key.strip(): val.strip()
        for line in text.splitlines()
        if "=" in line
        for key, _, val in (line.partition("="),)
        if key.strip() and val.strip()
    }
    if not raw:
        return {}
    found: Json = {}
    if (ps := _int_of(raw.get("page_size", ""))) and ps > 0:
        found["page_size"] = ps
    groups: dict[str, Json] = {
        "thp": _thp_of(raw),
        "hugetlb": _hugetlb_of(raw),
        "lru_gen": _knobs_of(
            raw, "lru_gen.", strings=("enabled",), ints=("min_ttl_ms",)
        ),
        "zswap": _knobs_of(
            raw,
            "zswap.",
            bools=("enabled", "shrinker_enabled"),
            strings=("compressor",),
            ints=("max_pool_percent",),
        ),
        "ksm": _knobs_of(raw, "ksm.", ints=("run",), bools=("merge_across_nodes",)),
        "numa": _numa_of(raw),
        "swap": _knobs_of(
            raw, "swap.", bools=("vma_ra_enabled",), ints=("page_cluster",)
        ),
        "vm": _knobs_of(raw, "vm.", ints=VM_INTS),
    }
    if mm := {name: value for name, value in groups.items() if value}:
        found["mm"] = mm
    return found


def cpu_of(lscpu: str) -> str:
    """Return the CPU as lscpu printed it: each Model name once, in its order."""
    names = re.findall(r"^Model name:\s*(.+)$", lscpu, re.MULTILINE)
    return ", ".join(dict.fromkeys(names))


def processors_of(lscpu: str, governors: str) -> Json:
    """Return what else lscpu and cpufreq say of a machine's CPUs, each where said.

    The caches are lscpu's sums over the machine, and governors is each
    CPU's scaling_governor, a line each.
    """
    caches = {
        level: {"size": int(float(size) * BINARY[unit]), "instances": int(count)}
        for level, size, unit, count in re.findall(
            r"^(L\d[di]?) cache:\s*([\d.]+) (KiB|MiB|GiB) \((\d+) instances?\)$",
            lscpu,
            re.MULTILINE,
        )
    }
    threads = re.findall(r"^Thread\(s\) per core:\s*(\d+)$", lscpu, re.MULTILINE)
    found: Json = {"caches": caches} if caches else {}
    if nodes := find(r"^NUMA node\(s\):\s*(\d+)$", lscpu):
        found["numa_nodes"] = int(nodes)
    sockets_s = find(r"^Socket\(s\):\s*(\d+)$", lscpu)
    cores_per_socket_s = find(r"^Core\(s\) per socket:\s*(\d+)$", lscpu)
    if sockets_s:
        found["sockets"] = int(sockets_s)
    if cores_per_socket_s:
        found["cores"] = int(cores_per_socket_s) * int(sockets_s or "1")
    if max_mhz := find(r"^CPU max MHz:\s*([\d.]+)$", lscpu):
        found["cpu_max_mhz"] = round(float(max_mhz), 2)
    if threads:
        found["smt"] = max(map(int, threads)) > 1
    if names := sorted(set(governors.split())):
        found["governor"] = ", ".join(names)
    return found


def gpu_of(query: str) -> Json:
    """Return a machine's GPUs from what nvidia-smi --query --xml-format prints.

    The models each once, how many GPUs, the driver and the CUDA release
    the driver takes; nothing where the output names no GPU.
    """

    def said(tag: str) -> list[str]:
        return [one.strip() for one in re.findall(rf"<{tag}>([^<]+)</{tag}>", query)]

    models, drivers = said("product_name"), said("driver_version")
    if not models or not drivers:
        return {}
    found: Json = {
        "model": ", ".join(dict.fromkeys(models)),
        "count": len(models),
        "driver": drivers[0],
    }
    if cuda := said("cuda_version"):
        found["cuda"] = cuda[0]
    return {"gpu": found}


# A word of a kernel command line that no record holds: one that starts
# with a name of NAMED, or holds a text of HELD (README.md).
NAMED = ("BOOT_IMAGE=", "hostname=", "systemd.hostname=")
HELD = ("UUID=", "LABEL=", "/dev/disk/by-")
# Double quotes keep the spaces between them in one word, as the kernel
# reads them.
WORD = re.compile(r'(?:[^\s"]|"[^"]*"?)+')


def cmdline_of(text: str) -> Json:
    """Return a machine's kernel command line from its /proc/cmdline."""
    words = [
        word
        for word in WORD.findall(text)
        if not word.lstrip('"').startswith(NAMED)
        and not any(held in word for held in HELD)
    ]
    return {"cmdline": " ".join(words)} if words else {}


def os_of(text: str) -> Json:
    """Return a machine's distribution from its os-release, where it has an ID."""
    said: dict[str, str] = {}
    for line in text.splitlines():
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            continue
        if len(words) == 1:
            name, _, value = words[0].partition("=")
            said[name] = value
    if not said.get("ID"):
        return {}
    version = said.get("VERSION_ID")
    return {"os": {"id": said["ID"]} | ({"version": version} if version else {})}


def machine() -> Json:
    """Return the machine this program runs on, as an invocation names one."""
    if UNIT:
        # The machine the unit ran on, which is not always this one.
        said = "\n".join(left())
        named = "\n".join(re.findall(r"^machine\.lscpu:(.*)$", said, re.MULTILINE))
        model = find(r"^machine\.cpuinfo:model name\s*:\s*(.+)$", said)
        memory = find(r"^machine\.meminfo:MemTotal:\s*(\d+) kB$", said)
        return {
            "arch": find(r"^machine\.arch:(.*)$", said),
            "cpu": model or cpu_of(named),
            "cpus": int(find(r"^machine\.cpus:(\d+)$", said) or 0),
            "memory": int(memory or 0) * 1024,
        } | processors_of(named, "")
    lscpu = run("lscpu")
    governors = CPUS.glob("cpu[0-9]*/cpufreq/scaling_governor")
    return {
        "arch": os.uname().machine,
        "cpu": cpu_of(lscpu),
        "cpus": len(os.sched_getaffinity(0)),
        "memory": memory_of(MEMINFO),
    } | processors_of(lscpu, "".join(file.read_text("utf-8") for file in governors))


def _parse_dimm_block(block: str) -> tuple[str | None, int | None, int | None] | None:
    """Parse one dmidecode Memory Device block, or return None if unpopulated."""
    if "Memory Device" not in block:
        return None
    size_m = re.search(r"^\s*Size:\s*(.+)$", block, re.MULTILINE)
    if not size_m:
        return None
    size_val = size_m.group(1).strip()
    if not size_val or size_val.startswith(("No Module", "Unknown", "Not ")):
        return None
    mtype: str | None = None
    if (type_m := re.search(r"^\s*Type:\s*(\S+)", block, re.MULTILINE)) and (
        val := type_m.group(1).strip()
    ) not in ("Unknown", "Other"):
        mtype = val
    speed_m = re.search(
        r"^\s*Configured Memory Speed:\s*(\d+)\s*(?:MT/s|MHz)", block, re.MULTILINE
    ) or re.search(r"^\s*Speed:\s*(\d+)\s*(?:MT/s|MHz)", block, re.MULTILINE)
    speed = int(speed_m.group(1)) if speed_m else None
    width_m = re.search(r"^\s*Data Width:\s*(\d+)\s*bits", block, re.MULTILINE)
    width = int(width_m.group(1)) if width_m else None
    return (mtype, speed, width)


def dmidecode_memory_of(text: str) -> Json:
    """Return populated DIMM facts from dmidecode --type memory output."""
    blocks = re.split(r"^Handle 0x[0-9A-Fa-f]+", text, flags=re.MULTILINE)
    rows = [row for b in blocks if (row := _parse_dimm_block(b)) is not None]
    if not rows:
        return {}
    hw: Json = {"dimms": len(rows)}
    mem_types = [r[0] for r in rows if r[0] is not None]
    speeds = [r[1] for r in rows if r[1] is not None]
    widths = [r[2] for r in rows if r[2] is not None]
    if mem_types:
        hw["type"] = mem_types[0]
    if speeds:
        hw["speed_mts"] = min(speeds)
    if widths:
        hw["data_width_bits"] = widths[0]
    return {"memory_hardware": hw}


_PCI_BDF_RE = re.compile(r"^[0-9a-fA-F]{4,8}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]$")
_LSPCI_DEV_HDR_RE = re.compile(
    r"^([0-9a-fA-F]{4,8}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7])\s+"
)
_LSPCI_HEADER_RE = re.compile(r"^\s+[A-Za-z][A-Za-z0-9 ]*:")
_LSPCI_DEVCAP_RE = re.compile(r"(?:^|\s)DevCap:")
_LSPCI_DEVCTL_RE = re.compile(r"(?:^|\s)DevCtl:")


def lspci_sections_of(text: str) -> dict[str, str]:
    """Split multi-device lspci -D -vv output into {bdf: section_text}."""
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        if m := _LSPCI_DEV_HDR_RE.match(line):
            current = m.group(1).lower()
            sections.setdefault(current, []).append(line)
        elif current is not None:
            sections[current].append(line)
    return {bdf: "\n".join(lines) for bdf, lines in sections.items()}


def lspci_caps_of(text: str) -> dict[str, int]:
    """Return PCIe MPS/MRRS capabilities parsed from lspci -vv output."""
    caps: dict[str, int] = {}
    in_devctl = False
    for line in text.splitlines():
        if _LSPCI_DEVCAP_RE.search(line):
            in_devctl = False
            if "mps_max" not in caps and (
                m := re.search(r"\bMaxPayload (\d+) bytes\b", line)
            ):
                caps["mps_max"] = int(m.group(1))
            continue
        if _LSPCI_DEVCTL_RE.search(line):
            in_devctl = True
        elif in_devctl and (
            not line.startswith((" ", "\t")) or _LSPCI_HEADER_RE.match(line)
        ):
            in_devctl = False
        if in_devctl:
            if "mps" not in caps and (
                m := re.search(r"\bMaxPayload (\d+) bytes\b", line)
            ):
                caps["mps"] = int(m.group(1))
            if "mrrs" not in caps and (
                m := re.search(r"\bMaxReadReq (\d+) bytes\b", line)
            ):
                caps["mrrs"] = int(m.group(1))
    return caps


def machine_of(facts: Path) -> Json:
    """Return the machine under test, as an invocation names one."""
    for fact in ("arch", "cpuinfo", "meminfo"):
        need((facts / fact).is_file(), f"{facts / fact} does not exist")

    def said(fact: str) -> str:
        file = facts / fact
        return file.read_text("utf-8", errors="replace") if file.is_file() else ""

    cpuinfo = said("cpuinfo")
    # An arm64 cpuinfo has no model name, only the numbers lscpu names it from.
    named = said("lscpu")
    found: Json = {
        "arch": (facts / "arch").read_text("utf-8").strip(),
        "cpu": find(r"^model name\s*:\s*(.+)$", cpuinfo) or cpu_of(named),
        "cpus": len(re.findall(r"^processor\s*:", cpuinfo, re.MULTILINE)),
        "memory": memory_of(facts / "meminfo"),
    }
    for fact, value in found.items():
        need(value, f"{facts} names no {fact} of the machine under test")
    found |= processors_of(named, said("governor")) | gpu_of(said("nvidia-smi"))
    if (
        "cpu_max_mhz" not in found
        and (max_khz := said("cpuinfo_max_freq").strip())
        and max_khz.isdigit()
    ):
        found["cpu_max_mhz"] = round(int(max_khz) / 1000.0, 2)
    if nvme_text := said("nvme.json").strip():
        try:
            nvme_list = json.loads(nvme_text)
        except json.JSONDecodeError:
            nvme_list = None
        if isinstance(nvme_list, list) and nvme_list:
            lspci_all = lspci_sections_of(said("lspci-nvme"))
            for item in nvme_list:
                if (
                    isinstance(item, dict)
                    and isinstance(pcie := item.get("pcie"), dict)
                    and isinstance(bdf := pcie.get("bdf"), str)
                    and _PCI_BDF_RE.match(bdf)
                ):
                    raw_lspci = lspci_all.get(bdf.lower()) or said(f"lspci-{bdf}")
                    if raw_lspci:
                        pcie.update(lspci_caps_of(raw_lspci))
            found["nvme"] = nvme_list
    found |= swap_of(facts / "meminfo") | memory_config_of(said("memory"))
    found |= dmidecode_memory_of(said("dmidecode-memory"))
    return found | os_of(said("os-release")) | cmdline_of(said("cmdline"))


def qemu_of(file: Path) -> Json:
    """Return the QEMU the machine under test ran on, as an entry names a tool."""
    path = shutil.which(file.resolve()) or ""
    need(path, f"{file} is no program")
    printed = run(path, "--version").partition("\n")[0]
    need(printed, f"{file} prints no version")
    # QEMU prints its version, then in brackets its package or the describe
    # name of its source, which holds a version of its own.
    found = tool_of("qemu", path, re.sub(r"[()]", " ", printed))
    return {**found, "version": find(f"({VERSION.pattern})", printed)}


def line_of(shown: str) -> str:
    """Return the command line of what the manager shows as a unit's ExecStart.

    Each command is { path=... ; argv[]=WORD... ; ignore_errors=... }, and
    a unit of several has a line for each, joined here as a shell would
    run them one after the other.
    """
    return " && ".join(re.findall(r"argv\[\]=(.*?) ; ignore_errors=", shown))


def ran_as(top: str) -> str:
    """Return the command line the manager ran in the unit, or "" where none says."""
    line = line_of(shown("ExecStart"))
    return output_of([line], top).rstrip("\n") if line else ""


def invocation(who: Json, started: int, top: str) -> Json:
    """Return who ran the command, when and where, and what it used."""
    at = datetime.fromtimestamp(started, UTC)
    seconds, line = lasted(), ran_as(top)
    return {
        **who,
        "started": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        **({} if seconds is None else {"seconds": seconds}),
        **({"line": line} if line else {}),
        **resources(),
        "machine": machine(),
    }


# blktests cleans the output of each result: git runs once for them all.
@functools.cache
def git_dirs_of(top: str) -> tuple[str, ...]:
    """Return the git directories of the work tree at top, the longer first.

    They are the tree's own and the common one, apart in a linked worktree.
    A directory that holds no .git is no work tree, and has none.
    """
    if not top or not Path(top, ".git").exists():
        return ()
    asked = ("--absolute-git-dir", "--path-format=absolute", "--git-common-dir")
    found = run("git", "-C", top, "rev-parse", *asked)
    return tuple(sorted(dict.fromkeys(found.splitlines()), key=len, reverse=True))


def output_of(printed: Sequence[str], top: str) -> str:
    """Return what a run printed, with no path of the host in it.

    The records may be public: paths lie in the tree, the tree's top is .,
    its git directories are .git, as in a clone, and home is ~. The tree
    goes first, as a linked worktree may lie inside a git directory.
    """
    output = "\n".join(printed)
    # A path ends with its last name: linux.git-old is not linux.git.
    end = r"(?![\w.-])"
    if top:
        output = output.replace(f"{top}/", "")
        output = re.sub(re.escape(top) + r"(?![\w./-])", ".", output)
    for directory in git_dirs_of(top):
        output = re.sub(re.escape(directory) + end, ".git", output)
    return re.sub(re.escape(str(Path.home())) + end, "~", output) + "\n"


def write(file: Path, data: Json | bytes, kind: str = "record") -> None:
    """Write a file whole, so that no reader finds part of it, and print its name."""
    if not isinstance(data, bytes):
        data = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()
    file.parent.mkdir(parents=True, exist_ok=True)
    # Hidden, so that what commits a directory of records whole takes no file
    # being written beside them, nor one a killed writer left (README.md).
    with tempfile.NamedTemporaryFile(
        dir=file.parent, prefix=f".{file.name}.", suffix=TEMPORARY, delete=False
    ) as temporary:
        written = Path(temporary.name)
        try:
            temporary.write(data)
        except BaseException:
            written.unlink()
            raise
    try:
        written.chmod(0o644)
        written.replace(file)
    except BaseException:
        written.unlink(missing_ok=True)
        raise
    sys.stderr.write(f"{kind}: {file}\n")


def merged(path: Path, subject: Json, entry: Json) -> Json:
    """Return the record at path with a run added: to the entry it equals, or as one."""
    record: Json = {"schema": SCHEMA, "subject": subject, "entries": []}
    if path.is_file():
        filed: Json = json.loads(path.read_bytes())
        record = filed if filed["subject"] == subject else record
    record["schema"] = SCHEMA
    entries: list[Json] = record["entries"]
    same = [known for known in entries if run_of(known) == run_of(entry)]
    if same:
        same[0]["invocations"] += entry["invocations"]
    else:
        entries.append(entry)
    return record


def recorded(filed: Path, subject: Json, entry: Json) -> bool:
    """Return whether a record holds a run already, from results read before.

    Its invocation is then in an entry that ran what it ran, with the same
    producer, run and start, whatever that entry reported: a run filed
    again may read more than it did, as a console kept since, and is still
    the run filed.
    """
    if not filed.is_file():
        return False

    def named(invocation: Json) -> tuple[str, str, str]:
        return invocation["producer"]["name"], invocation["run"], invocation["started"]

    record: Json = json.loads(filed.read_bytes())
    return record["subject"] == subject and any(
        named(invocation) == named(entry["invocations"][0])
        for known in record["entries"]
        if ran_of(known) == ran_of(entry)
        for invocation in known["invocations"]
    )


def trees_of(commit: str) -> list[Json]:
    """Return the public trees with a branch that holds a commit, as git lists them.

    Outside a Git work tree, or where git fails, there are none.
    """
    form = "--format=%(refname:lstrip=2)"
    held = run("git", "for-each-ref", "--contains", commit, form, "refs/remotes")
    holders = {branch.partition("/")[0] for branch in held.splitlines()}
    trees = [
        {"remote": remote, "url": run("git", "remote", "get-url", remote)}
        for remote in run("git", "remote").splitlines()
        if remote in holders
    ]
    # A tree at a path or over SSH is not public.
    return [tree for tree in trees if tree["url"].startswith(("http://", "https://"))]


def base_of(commit: str, name: str) -> Json:
    """Return the series.json of a commit that came from no message: its own base."""
    trees = trees_of(commit)
    series: Json = {"schema": SCHEMA, "commit": commit, "message_id": "", "ref": ""}
    series |= {"trees": trees, "base": commit, "base_name": name, "base_trees": trees}
    series |= {"commits": [], "sources": [], "docs": [], "added": [], "lists": []}
    return series


def write_base(directory: Path, commit: str, name: str) -> None:
    """Write the series.json of a commit's directory that holds none.

    Run in the Git work tree that holds the commit, which names its trees.
    """
    if (directory / "series.json").exists():
        return
    write(directory / "series.json", base_of(commit, name))


def built(config: Path, settings: bytes, configuration: str) -> Json:
    """Return the build a .config names, as an entry does."""
    text = settings.decode(errors="replace")
    # Derive arch from the .config header and word-size symbols (UTS_MACHINE
    # in kbuild); env ARCH changes neither and stays in env.
    srcarch = find(r"^# Linux/(\S+) .*Kernel Configuration$", text)
    arch = next(
        (
            machine
            for symbol, machine in MACHINES.get(srcarch, ())
            if find(rf"^({symbol})$", text)
        ),
        srcarch,
    )
    need(arch, f"{config} names no ARCH")
    compiler = "clang" if find(r"^(CONFIG_CC_IS_CLANG=y)$", text) else "gcc"
    names = {"configuration": sorted(configuration.split(JOIN)), "arch": arch}
    return {**names, "compiler": compiler}


def digest_of(settings: bytes) -> str:
    """Return the hash an entry names a file by: its .config, or its job."""
    return "sha256:" + hashlib.sha256(settings).hexdigest()


def keep_config(directory: Path, settings: bytes) -> None:
    """Keep a .config under its commit's directory, named by its hash.

    It is written before the record that names it, so a reader that finds
    the hash finds the file.
    """
    name = f"{hashlib.sha256(settings).hexdigest()}.config"
    write(directory / CONFIGS / name, settings, "config")


def keep_job(directory: Path, job: bytes) -> None:
    """Keep a job file under its commit's directory, as a .config is kept."""
    name = f"{hashlib.sha256(job).hexdigest()}.job"
    write(directory / JOBS / name, job, "job")


def ended(unit: Path | None) -> Mapping[str, str]:
    """Return how the run ended, as the manager says it to an ExecStopPost=.

    From the file that --unit names where it names one, which every later
    reading of the unit then takes too, else from the environment.
    """
    UNIT[:] = [unit] if unit else []
    if not UNIT:
        return os.environ
    how = {name: shown(name) for name in ("EXIT_CODE", "EXIT_STATUS")}
    said = UNIT[0].read_text("utf-8", errors="replace").splitlines()
    told = [line.removeprefix(TOOL) for line in said if line.startswith(TOOL)]
    status = find(r"^EXIT_STATUS=(.*)$", "\n".join(told))
    return how | ({"EXIT_STATUS": status} if status else {})


def file_run(args: argparse.Namespace) -> None:
    """File the run the environment names, or raise why it leaves no record."""
    environ = ended(args.unit)
    # The files take what this program prints too, as it inherits the unit's
    # standard output and error: read them before anything is printed.
    printed = [
        line
        for line in printed_in(args.output_file)
        if not line.startswith((MARK, TOOL)) and not (args.unit and TRACE.match(line))
    ]
    started = started_at()
    lab, top, commit = filed_from()
    config: Path | None = args.config
    need(config is None or config.is_file(), f"{config} does not exist")
    need(environ.get("EXIT_CODE") == "exited", "the command was stopped")
    configuration = configuration_of(args)
    checked = range_of(args)
    worked = file_of(args)
    who = made_by(args, lab)
    subject, name = placed(checked, commit, args.project, worked, message_id_of(args))
    entry = ran(
        args,
        named(args.command, configuration, checked, worked) + arguments_of(args),
        top,
    )
    settings = config.read_bytes() if config else b""
    compiler = ""
    if config:
        entry["build"] = built(config, settings, str(configuration))
        compiler = entry["build"]["compiler"]
        # The .config says which compiler built: no producer names it too.
        named_too = any(one["name"] == compiler for one in entry["tools"])
        entry["tools"] += [] if named_too else [tool(compiler)]
        entry["config"] = digest_of(settings)
    status = int(environ.get("EXIT_STATUS", "0"))
    entry |= {"status": "fail" if status else "pass", "exit": status}
    # The line that says the tool did none of its work is a skip's reason.
    reason = next(
        (line for line in printed if any(re.search(p, line) for p in args.skip)), None
    )
    if reason is not None:
        entry |= {"status": "skip", "output": output_of([reason], top)}
    elif any(printed):
        entry["output"] = output_of(printed, top)
    entry["invocations"] = [invocation(who, started, top)]
    # Without a name given, commands.json names the record of the command.
    given = named(args.output or "", configuration, checked, worked, compiler)
    filed_as = given or record_of(entry["command"], args.project)
    project = args.records / args.project
    posted = None
    if "message_id" in subject:
        posted = posted_from(args.mbox, name)
        directory = series_under(project, name, posted["date"] if posted else None)
    else:
        directory = commit_under(project, name)
    if config:
        keep_config(directory, settings)
    filed = directory / filed_as
    write(filed, merged(filed, subject, entry))
    if "message_id" not in subject:
        # The series names the commit the record lies under, the range's
        # tip where one was checked, not the tree's HEAD.
        write_base(directory, subject["commit"], name)
    elif posted:
        write(directory / "series.json", posted, "series")
    touch(args.records)


def posted_from(mbox: Path | None, name: str) -> Json | None:
    """Return a series' own series.json from the thread a tool fetched of it.

    None without --mbox, or with one that does not hold the series, and
    then say why: a fetch that failed leaves none.
    """
    if mbox is None:
        return None
    # Read only by a run that fetched a thread: run starts as every tool
    # exits.
    posted_in = importlib.import_module("series").posted_in
    found: list[Json] = []
    exit_of(lambda: found.append(posted_in(mbox, name)), "series", fails=False)
    return found[0] if found else None


def parser_of(doc: str | None, name: str) -> argparse.ArgumentParser:
    """Return the parser of a subcommand, described by its docstring's first line."""
    summary = (doc or "").partition("\n")[0]
    return argparse.ArgumentParser(
        prog=f"krecord {name}", description=summary, allow_abbrev=False
    )


def add_tree(parser: argparse.ArgumentParser) -> None:
    """Add the options that name the tree of records and the project in it."""
    parser.add_argument("--records", type=Path, default=state(), metavar="DIR")
    parser.add_argument("--project", default="linux", metavar="NAME")


def add_producer(parser: argparse.ArgumentParser, *, required: bool = True) -> None:
    """Add the options that name who made a run (made_by())."""
    parser.add_argument("--producer", required=required, metavar="NAME")
    version = parser.add_mutually_exclusive_group(required=required)
    version.add_argument("--producer-version", metavar="VERSION")
    version.add_argument("--producer-tree", type=Path, metavar="DIR")
    parser.add_argument("--run", default="manual", metavar="NAME")


def add_build(parser: argparse.ArgumentParser, *, required: bool) -> None:
    """Add the options that name a build: its .config and its configuration."""
    parser.add_argument("--config", type=Path, required=required, metavar="FILE")
    name = parser.add_mutually_exclusive_group(required=required)
    name.add_argument("--configuration", metavar="NAME")
    name.add_argument("--configuration-file", type=Path, metavar="FILE")


def exit_of(work: Callable[[], None], kind: str = "record", *, fails: bool) -> int:
    """Return a subcommand's exit status once it did its work or said why not.

    One that fails exits 1 with the reason. One that does not exits 0 whatever
    went wrong, and says an error it did not expect too: it runs as an
    ExecStopPost=, where a failure would change the unit's result.
    """
    try:
        work()
    except NoRecordError as why:
        sys.stderr.write(f"no {kind}: {why}\n")
        return int(fails and not isinstance(why, FiledAlreadyError))
    except Exception as error:
        if fails:
            raise
        sys.stderr.write(f"no {kind}: {type(error).__name__}: {error}\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = parser_of(__doc__, "run")
    add_tree(parser)
    parser.add_argument("--command", required=True)
    parser.add_argument("--output", metavar="NAME")
    add_producer(parser)
    add_build(parser, required=False)
    checked = parser.add_mutually_exclusive_group()
    checked.add_argument("--range", metavar="RANGE")
    checked.add_argument("--range-file", type=Path, metavar="FILE")
    parser.add_argument("--file", metavar="NAME")
    parser.add_argument("--arguments-file", type=Path, metavar="FILE")
    parser.add_argument("--message-id-file", type=Path, metavar="FILE")
    parser.add_argument("--mbox", type=Path, metavar="FILE")
    parser.add_argument("--tool", action="append", default=[], metavar="NAME")
    parser.add_argument("--env", action="append", default=[], metavar="VAR")
    parser.add_argument(
        "--output-file", type=Path, action="append", default=[], metavar="FILE"
    )
    parser.add_argument("--skip", action="append", default=[], metavar="REGEX")
    parser.add_argument("--unit", type=Path, metavar="FILE")
    args = parser.parse_args(argv)
    if args.config and not (args.configuration or args.configuration_file):
        parser.error("--config needs --configuration or --configuration-file")
    ranged = args.range is not None or args.range_file
    if args.config and ranged:
        parser.error(
            "--config names a build of the working tree, and "
            "--range or --range-file commits apart from it"
        )
    if args.config and args.message_id_file:
        parser.error(
            "--config names a build of the working tree, and "
            "--message-id-file a series apart from it"
        )
    if args.mbox and not args.message_id_file:
        parser.error("--mbox holds the thread of the series --message-id-file names")
    if ranged and args.message_id_file:
        parser.error(
            "--range or --range-file names commits a tool read, and "
            "--message-id-file a series it took"
        )
    return exit_of(lambda: file_run(args), fails=False)


if __name__ == "__main__":
    sys.exit(main())
