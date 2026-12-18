#!/usr/bin/env python3
# SPDX-License-Identifier: copyleft-next-0.3.1
# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema"]
# ///
"""Check the records under --records against the format (README.md).

Print each file that breaks it, with why, and exit 1 if any does.

    validate.py --records ../records
"""

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date
from itertools import chain, groupby
from pathlib import Path
from typing import Any, NotRequired, TypedDict, cast

from jsonschema import Draft7Validator, ValidationError, validators
from jsonschema.protocols import Validator
from record import (
    ARCHES,
    CONFIGS,
    JOBS,
    JOIN,
    KMSG,
    OBJECTS,
    SCHEMA,
    UNTAGGED,
    YEAR,
    is_commit_in,
    is_message,
    known,
    misplaced,
    names_of,
    release_of,
    run_of,
)

# The fields the checks read, which a file has once its schema passes it.


class Build(TypedDict):
    configuration: list[str]
    arch: str
    compiler: str


class TreeSubject(TypedDict):
    project: str
    commit: str
    file: NotRequired[str]
    test: NotRequired[str]
    range: NotRequired[str]


class SeriesSubject(TypedDict):
    project: str
    message_id: str


class Entry(TypedDict):
    command: str
    env: dict[str, str]
    build: NotRequired[Build]
    config: NotRequired[str]
    status: str
    expected: NotRequired[bool]
    exit: int
    output: NotRequired[str]
    invocations: list[dict[str, object]]


class Record(TypedDict):
    schema: int
    subject: TreeSubject | SeriesSubject
    entries: list[Entry]


class Series(TypedDict):
    schema: int
    cover: NotRequired[dict[str, object]]
    commit: str
    message_id: str
    base: str
    commits: list[dict[str, str]]


class Posted(TypedDict):
    message_id: str
    date: str


class Objects(TypedDict):
    commit: str
    config: str


# The abbreviated hash in the name git describe gives a commit that no tag
# names: all of the name, or what follows a tag and a count.
HASH = re.compile(r"(?:.+-\d+-g)?([0-9a-f]{12,})")
# A home directory where a path starts, or right after an option as in
# -I/home/x. Inside a longer path, home is a directory of the tree.
HOME = re.compile(r"(?<![\w.~])(?:-\w+)?/(?:home|Users)/[^/\s]")
# How an invocation names its kernel log: by the SHA-256 of what it holds.
DIGEST = re.compile(r"sha256:([0-9a-f]{64})")
# The fields of a suite's whole run, as blktests/GROUP.json,
# fstests/SECTION.json and pynfs/nfsVERSION.json, and of no other record.
GROUP_FIELDS = frozenset({"shape", "tests"})
SUITES = frozenset({"blktests", "fstests", "pynfs"})
# The benchmarks, whose entries name the shape of the machine as well.
BENCHMARKS = frozenset({"fio", "kvcache-bench", "syscall-replay"})
GROUP_DEPTH = 2
# A .config kept under its commit, by the SHA-256 of what it holds.
KEPT = re.compile(r"([0-9a-f]{64})\.config")
# A kernel log kept under its commit, by the SHA-256 of what it holds.
LOGGED = re.compile(r"([0-9a-f]{64})\.log")
# A job file kept under its commit, by the SHA-256 of what it holds.
RAN = re.compile(r"([0-9a-f]{64})\.job")
# The longest name a directory takes, which a page's address makes of a
# configuration (README.md).
NAME_MAX = 255


def match_pattern(
    _validator: object, pattern: str, instance: object, _schema: object
) -> Iterator[ValidationError]:
    """Yield an error for a string that a pattern of its schema does not match.

    The $ of JSON Schema matches at the end of a string alone. The $ of re
    matches before a last line break too, and would pass a commit that ends in
    one.
    """
    at_the_end = re.sub(r"(?<!\\)\$", r"\\Z", pattern)
    if isinstance(instance, str) and not re.search(at_the_end, instance):
        yield ValidationError(f"{instance!r} does not match {pattern!r}")


Draft7 = cast(
    "type[Validator]",
    # The stubs of jsonschema give extend() no types.
    validators.extend(  # pyright: ignore[reportUnknownMemberType]
        Draft7Validator, {"pattern": match_pattern}
    ),
)
HERE = Path(__file__).parent
SCHEMAS: dict[str, Validator] = {
    kind: Draft7(json.loads((HERE / f"{kind}.schema.json").read_text("utf-8")))
    for kind in ("record", "series", "posted", "objects")
}


# The fields the checks read of a line of commands.json.
class Command(TypedDict):
    record: str
    reads: str


PROJECTS: dict[str, dict[str, list[Command]]] = known()["projects"]
# Each project's commands, with what matches the name of its record.
RECORDS = {
    project: [(names_of(command["record"]), command) for command in of["commands"]]
    for project, of in PROJECTS.items()
}
# What a record lies under: a series, for a command that reads one, and
# else the commit.
UNDER = {"commit": "the commit", "series": "a series"}
# Each project's directories of the tools of a series, as b4/. A directory
# in a series that holds series.json is a commit's (README.md), so none of
# them holds one.
TOOLS = {
    project: {
        name
        for command in of["commands"]
        if command["reads"] == "series"
        and (name := command["record"].partition("/")[0]) != command["record"]
    }
    for project, of in PROJECTS.items()
}
TOOL_SERIES = (
    "is a tool's directory of its series and holds series.json, as only a"
    " commit's may; no record of a series is named series.json"
)
# The directories of a day: YYYY, MM and DD.
DAY = 3


def closest(error: ValidationError) -> Iterator[ValidationError]:
    """Yield the errors of the alternative of a oneOf that a value is closest to.

    A value that fits no alternative fails each one, and the error of the
    oneOf prints only the value. The closest alternative has the fewest errors
    on the value itself, as a missing field is, and not on a field of it.
    """
    if not error.context:
        yield error
        return
    alternatives = groupby(error.context, lambda inner: inner.relative_schema_path[0])
    failures = [list(errors) for _, errors in alternatives]
    on_value = [sum(not inner.relative_path for inner in errors) for errors in failures]
    for inner in failures[on_value.index(min(on_value))]:
        yield from closest(inner)


@dataclass(frozen=True, slots=True)
class Place:
    """Where a file lies: under a series or a commit."""

    project: str
    # What the commit or the series lies under: a day's YYYY, MM and DD, or
    # a release.
    home: tuple[str, ...]
    # The directory of the commit, or the series' Message-ID.
    name: str
    # The path below the commit or the series.
    below: tuple[str, ...]
    series: bool = False
    # The Message-ID of the series a commit lies in; empty for one that lies
    # directly under a day or a release.
    within: str = ""

    @property
    def level(self) -> str:
        return "series" if self.series else "commit"

    @property
    def kept(self) -> bool:
        """Whether it lies in a directory of a commit that holds no record."""
        kept = ((CONFIGS,), (OBJECTS,), (KMSG,), (JOBS,))
        return not self.series and self.below[:1] in kept

    @property
    def directory(self) -> str:
        """The path of the commit or the series, from the top of the records."""
        within = (self.within,) if self.within else ()
        return "/".join((self.project, *self.home, *within, self.name))

    @property
    def dated(self) -> bool:
        return len(self.home) == DAY


def locate(records: Path, parts: tuple[str, ...]) -> Place | None:
    """Return where a file lies, or None for one under no commit or series."""
    project, *rest = parts
    home = DAY if rest and YEAR.fullmatch(rest[0]) else 1
    # A file beside the commits and series of a day or a release is of none.
    if not rest[home + 1 :]:
        return None
    homed, name, rest = tuple(rest[:home]), rest[home], rest[home + 1 :]
    within = ""
    if home == DAY and is_message(name):
        series = records.joinpath(project, *homed, name)
        if not (rest[1:] and is_commit_in(series / rest[0])):
            return Place(project, homed, name, tuple(rest), series=True)
        within, name, rest = name, rest[0], rest[1:]
    return Place(project, homed, name, tuple(rest), within=within)


def is_day(home: tuple[str, ...]) -> bool:
    """Return whether the directories YYYY, MM and DD name a day of the calendar."""
    try:
        named = date(*map(int, home))
    except (TypeError, ValueError):
        return False
    return named.strftime("%Y/%m/%d") == "/".join(home)


def check_home(place: Place) -> Iterator[str]:
    """Yield the problem of what a commit or a series lies under, by its name.

    A day is one of the calendar, and anything else a release, as a commit's
    name gives it, or UNTAGGED.
    """
    if place.dated:
        if not is_day(place.home):
            yield "is no day of the calendar, YYYY/MM/DD"
    elif release_of(place.home[0]) != place.home[0]:
        yield f"is no year, release or {UNTAGGED}"


def kind_of(place: Place) -> str:
    """Return which schema a JSON file follows, by where it lies."""
    if place.kept:
        return "objects"
    if place.below == ("series.json",):
        return "posted" if place.series else "series"
    return "record"


def is_record(file: Path, place: Place) -> bool:
    named = file.name.endswith(".json") and kind_of(place) == "record"
    return named and not file.is_symlink()


def level_of(command: Command) -> str:
    """Return what a command's record lies under: a series, or the commit."""
    return "series" if command["reads"] == "series" else "commit"


def command_of(place: Place) -> Command | None:
    """Return the command whose record has the name of a file, where it lies."""
    path = "/".join(place.below)
    records = RECORDS.get(place.project, [])
    found = [c for names, c in records if names.fullmatch(path)]
    here = [c for c in found if level_of(c) == place.level]
    return next(iter(here or found), None)


def ran_in(env: dict[str, str], compiler: str) -> bool:
    """Return whether an entry's LLVM names the compiler of its build.

    make compiles with clang under any LLVM that is not empty, and with gcc
    under none. A tool that reads no LLVM names no compiler. The machine a
    build is of comes from the .config, so the ARCH an entry sets names
    nothing (README.md).
    """
    named = "clang" if env.get("LLVM") else "gcc"
    return not env.get("LLVM") or named == compiler


def check_commit(place: Place, sha: str) -> Iterator[str]:
    """Yield the problem of a directory named for another commit.

    A tag tells nothing of its commit, so a directory named for one passes.
    """
    found = HASH.fullmatch(place.name)
    if found and not sha.startswith(found[1]):
        yield f"lies under {place.name}/, which does not name {sha}"


def check_build(build: Build) -> Iterator[str]:
    """Yield what the build an entry names breaks."""
    configuration = build["configuration"]
    if configuration != sorted(configuration):
        yield "names its configuration out of order; sort it by name"
    # A page's address makes a directory of the configuration.
    if len(JOIN.join(configuration).encode()) > NAME_MAX:
        yield f"names a configuration of more than {NAME_MAX} bytes joined by {JOIN}"
    if build["arch"] not in ARCHES:
        yield f"names {build['arch']}, which is no ARCH of kbuild's"


def check_tree(place: Place, subject: TreeSubject) -> Iterator[str]:
    yield from check_commit(place, subject["commit"])
    if "range" in subject and not subject["range"].endswith(f"..{subject['commit']}"):
        yield "names a range that does not end at its commit"
    # A record is named for its tool, then for what the tool was run on.
    path = "/".join(place.below)
    for target in (subject.get("file"), subject.get("test")):
        if target is not None and not path.endswith(f"/{target}.json"):
            yield f"is not named for {target}"


def check_name(place: Place) -> Iterator[str]:
    """Yield the problem of a record that commands.json lists elsewhere or nowhere."""
    command = command_of(place)
    if place.project not in RECORDS:
        yield "is of no known project; add its commands to commands.json"
    elif command is None:
        yield "is of no known command; add its line to commands.json"
    elif level_of(command) != place.level:
        here, there = UNDER[place.level], UNDER[level_of(command)]
        yield f"lies under {here}, and commands.json has it under {there}"


def reads_build(place: Place) -> bool | None:
    """Return whether a record's command reads a build, or None for one not known."""
    command = command_of(place)
    return command["reads"] == "build" if command else None


def check_entry(entry: Entry, *, built: bool | None) -> Iterator[str]:
    """Yield what an entry breaks, to be told after its number.

    built says whether its command reads a build, and None leaves it to the
    entry.
    """
    if built and "build" not in entry:
        yield "names no build, and commands.json has its command read one"
    if built is False and "build" in entry:
        yield "names a build, and commands.json has its command read none"
    if "build" in entry:
        yield from check_build(entry["build"])
        if not ran_in(entry["env"], entry["build"]["compiler"]):
            yield "sets an LLVM its build does not name"
    texts = (entry["command"], entry.get("output", ""), *entry["env"].values())
    if any(HOME.search(text) for text in texts):
        yield "names a home directory; write it as ~"
    if entry["status"] == "pass" and entry["exit"]:
        yield f"is a pass, and its exit status is {entry['exit']}"
    if entry["status"] == "skip" and not entry.get("output"):
        yield "is a skip, and has no output to give its reason"
    if entry["status"] != "skip" and "expected" in entry:
        yield f"is a {entry['status']}, and only a skip is expected or not"


def check_whole(place: Place, record: Record) -> Iterator[str]:
    """Yield the fields of a suite's whole run that another record holds.

    A benchmark's record may name the shape, and no other record either.
    """
    group = len(place.below) == GROUP_DEPTH and place.below[0] in SUITES
    benchmark = bool(BENCHMARKS.intersection(place.below[:1]))
    for number, entry in enumerate(record["entries"], 1):
        fields = cast("dict[str, object]", entry)
        alone = GROUP_FIELDS - ({"shape"} if benchmark else set())
        held = sorted(fields.keys() & alone)
        if held and not group:
            yield f"entry {number} has {', '.join(held)}, of a suite's whole run alone"


def check_logs(file: Path, place: Place, record: Record) -> Iterator[str]:
    """Yield each kernel log a record names that its commit does not keep.

    A log is written before the record that names it.
    """
    commit = file.parents[len(place.below) - 1]
    for number, entry in enumerate(record["entries"], 1):
        for one in entry["invocations"]:
            found = DIGEST.fullmatch(str(one.get("kmsg", "")))
            if found and not (commit / KMSG / f"{found[1]}.log").is_file():
                yield f"entry {number} names {KMSG}/{found[1]}.log, which is missing"


def check_histograms(entry: Entry) -> Iterator[str]:
    """Yield what the histograms of an entry's invocations break.

    No schema says that a name is given once, nor how a bucket lies to
    the bucket before it.
    """
    for one in entry["invocations"]:
        named: set[str] = set()
        for histogram in cast("list[dict[str, Any]]", one.get("histograms", [])):
            name: str = histogram["name"]
            if name in named:
                yield f"has the histogram {name} twice in one invocation"
            named.add(name)
            buckets: list[dict[str, Any]] = histogram["buckets"]
            for before, bucket in zip([None, *buckets], buckets, strict=False):
                if why := misplaced(bucket, before):
                    yield f"has in the histogram {name} {why}"


def check_entries(place: Place, entries: list[Entry]) -> Iterator[str]:
    runs: dict[str, int] = {}
    # A series is read before any build of it.
    built = False if place.series else reads_build(place)
    for number, entry in enumerate(entries, 1):
        if (first := runs.setdefault(run_of(entry), number)) != number:
            yield f"entry {number} is the run of entry {first}; add to its invocations"
        for problem in chain(check_entry(entry, built=built), check_histograms(entry)):
            yield f"entry {number} {problem}"


def check_record(place: Place, record: Record) -> Iterator[str]:
    subject = record["subject"]
    if place.project != subject["project"]:
        yield f"lies under {place.project}/, not {subject['project']}/"
    if "message_id" not in subject:
        if place.series:
            # Without series.json, a directory in a series is a tool's.
            hint = "; a commit's directory there holds series.json"
            yield f"lies under a series, and its subject is a commit{hint}"
        else:
            yield from check_tree(place, subject)
    elif not place.series:
        yield "lies under a commit, and its subject is a series"
    elif place.name != subject["message_id"]:
        yield f"lies under {place.name}/, not {subject['message_id']}/"
    yield from check_entries(place, record["entries"])
    yield from check_whole(place, record)


def check_series(place: Place, series: Series) -> Iterator[str]:
    yield from check_commit(place, series["commit"])
    commits = series["commits"]
    last = commits[-1]["commit"] if commits else series["base"]
    if series["commit"] != last:
        yield "names a commit that is neither its last one nor, with none, its base"
    # A series lies under the day it was posted, and a base under its release.
    if place.dated and not commits:
        yield "lists no commits, and lies under a day; a base lies under its release"
    if not place.dated and commits:
        yield "lists commits, and lies under a release; a series lies under its day"
    # A commit lies in the series it came from, and one from no message
    # directly under its day.
    message = series["message_id"]
    if place.within and message != place.within:
        yield f"lies in {place.within}/, and names {message or 'no Message-ID'}"
    if not place.within and message:
        yield f"names {message}, and lies outside its directory"


def check_posted(place: Place, posted: Posted) -> Iterator[str]:
    if place.name != posted["message_id"]:
        yield f"lies under {place.name}/, not {posted['message_id']}/"
    # The date is in UTC already, and its pattern no proof of a day.
    day = posted["date"][:10].replace("-", "/")
    if day != "/".join(place.home):
        yield f"was posted on {day}/, and lies under {'/'.join(place.home)}/"


def check_objects(place: Place, objects: Objects) -> Iterator[str]:
    yield from check_commit(place, objects["commit"])
    named = objects["config"].removeprefix("sha256:") + ".json"
    if place.below != (OBJECTS, named):
        yield f"is not named for its config, {OBJECTS}/{named}"


def check_kept(file: Path, place: Place) -> Iterator[str]:
    """Yield the problem of a file in a commit's config/ or objects/.

    A .config is named by the SHA-256 of what it holds, which an entry names
    it by.
    """
    match place.below:
        case (directory, name) if (
            (directory == CONFIGS and KEPT.fullmatch(name))
            or (directory == KMSG and LOGGED.fullmatch(name))
            or (directory == JOBS and RAN.fullmatch(name))
        ):
            if hashlib.sha256(file.read_bytes()).hexdigest() != name.partition(".")[0]:
                yield "is not named for the SHA-256 of what it holds"
        case (directory, name) if directory == OBJECTS and name.endswith(".json"):
            yield from check_json(file, place)
        case _:
            yield "is not a file the format names"


CHECKS: dict[str, Callable[[Place, Any], Iterator[str]]] = {
    "record": check_record,
    "series": check_series,
    "posted": check_posted,
    "objects": check_objects,
}


def check_json(file: Path, place: Place) -> Iterator[str]:
    try:
        data: object = json.loads(file.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as error:
        yield f"is not JSON in UTF-8: {error}"
        return
    if not isinstance(data, dict):
        yield "is not a JSON object"
        return
    fields = cast("dict[str, Any]", data)
    version = fields.get("schema")
    if not isinstance(version, int):
        yield "has no integer schema"
        return
    if version != SCHEMA:
        yield f"schema {version} is not a version this validator knows"
        return
    kind = kind_of(place)
    found = SCHEMAS[kind].iter_errors(fields)
    errors = [error for outer in found for error in closest(outer)]
    for error in errors:
        where = "/".join(map(str, error.absolute_path))
        yield f"{where}: {error.message}" if where else error.message
    if not errors:
        yield from CHECKS[kind](place, fields)
    if not errors and kind == "record" and not place.series:
        yield from check_logs(file, place, cast("Record", fields))


REPORT_SCOPE_SEG = re.compile(r"^[A-Za-z0-9._@:+-]+$")


def _valid_scope_item(item: str) -> bool:
    if not item:
        return False
    segs = item.split("/")
    return all(
        seg not in (".", "..") and REPORT_SCOPE_SEG.fullmatch(seg) for seg in segs
    )


def _split_report_frontmatter(
    text: str,
) -> tuple[list[str] | None, bool]:
    cleaned = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL).strip()
    if not cleaned:
        return None, False
    lines = cleaned.splitlines()
    if lines[0].strip() != "---":
        return None, False
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            return lines[1:idx], False
    return None, True


def _check_scope_inline(rest: str, scopes: list[str]) -> Iterator[str]:
    for item in rest.split(","):
        part = item.strip()
        if not part:
            yield "has an empty entry in report scope"
        elif not _valid_scope_item(part):
            yield f"has invalid report scope {part!r}"
        else:
            scopes.append(part)


def _check_report_frontmatter(header: list[str]) -> Iterator[str]:
    in_scope = False
    saw_scope = False
    had_error = False
    scopes: list[str] = []
    for raw in header:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("scope:"):
            if saw_scope:
                yield "has duplicate scope in frontmatter"
                had_error = True
                in_scope = False
                continue
            saw_scope = True
            rest = line[6:].strip()
            in_scope = not rest
            if rest:
                for err in _check_scope_inline(rest, scopes):
                    yield err
                    had_error = True
        elif in_scope and (line == "-" or line.startswith(("- ", "-\t"))):
            part = line[1:].strip()
            if not _valid_scope_item(part):
                yield f"has invalid report scope {part!r}"
                had_error = True
            else:
                scopes.append(part)
        else:
            key = line.split(":", 1)[0].strip()
            yield f"has unknown frontmatter line {key!r}"
            had_error = True
            in_scope = False
    if not had_error and (not saw_scope or not scopes):
        yield "has an empty report scope"


def check_report(file: Path) -> Iterator[str]:
    """Yield problems in a commit's Markdown report."""
    try:
        text = file.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        yield f"is not UTF-8 text: {error}"
        return
    if HOME.search(text):
        yield "names a home directory; write it as ~"
    header, unclosed = _split_report_frontmatter(text)
    if unclosed:
        yield "has an unclosed frontmatter block"
        return
    if header is not None:
        yield from _check_report_frontmatter(header)


def check_file(file: Path, place: Place | None) -> Iterator[str]:
    if file.is_symlink():
        yield "is a symbolic link"
    elif place is None:
        yield "lies under no commit or series"
    elif place.kept:
        yield from check_kept(file, place)
    elif place.below == ("report.md",) or (
        file.name.endswith(".md")
        and len(place.below) > 1
        and file.with_suffix(".json").is_file()
    ):
        yield from check_report(file)
    elif file.name.endswith(".json"):
        if is_record(file, place):
            yield from check_name(place)
        yield from check_json(file, place)
    else:
        yield "is not a file the format names"


def files(directory: Path) -> Iterator[Path]:
    """Yield each file under a directory, in order, and none of a hidden one."""
    for path in sorted(directory.iterdir()):
        if path.is_symlink() or not path.is_dir():
            yield path
        elif not path.name.startswith("."):
            yield from files(path)


@dataclass(slots=True)
class Walk:
    """The places a walk of the records met, for the checks that span them.

    A day or a release, and a commit or a series, is told of once.
    """

    seen: set[str] = field(default_factory=set[str])
    # Each name of each project, with the directory that holds it first: a
    # name lies in one place, which every writer and reader finds.
    held: dict[tuple[str, str], str] = field(default_factory=dict[tuple[str, str], str])

    def met(self, place: Place) -> Iterator[tuple[str, str]]:
        """Yield the problems of where a file lies, those not told of before."""
        if (home := "/".join((place.project, *place.home))) not in self.seen:
            self.seen.add(home)
            yield from ((home, problem) for problem in check_home(place))
        # A commit in a series lies in the series' directory as well.
        series = Place(place.project, place.home, place.within, (), series=True)
        for directory in (series, place) if place.within else (place,):
            if directory.directory not in self.seen:
                self.seen.add(directory.directory)
                problems = self.check(directory)
                yield from ((directory.directory, problem) for problem in problems)

    def check(self, place: Place) -> Iterator[str]:
        """Yield the problems of a commit's or a series' directory."""
        first = self.held.setdefault((place.project, place.name), place.directory)
        if first != place.directory:
            yield f"holds the records of {place.name}, which {first}/ holds as well"
        release = release_of(place.name)
        if not place.dated and release != place.home[0]:
            yield f"lies under {place.home[0]}/, and its name's release is {release}"
        if place.within and place.name in TOOLS.get(place.project, ()):
            yield TOOL_SERIES


COMPARISONS = "comparisons"
STUDY_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
STUDY_KEYS = frozenset(
    {"title", "summary", "baseline", "metrics", "histograms", "runs"}
)
STUDY_RUN_KEYS = frozenset(
    {"label", "project", "commit", "build", "record", "anchor", "shape"}
)
STUDY_BUILD_PARTS = 3
STUDY_MIN_RUNS = 2
STUDY_PATH_PARTS = 2


def _check_study_run(index: int, run: object) -> Iterator[str]:
    if not isinstance(run, dict):
        yield f"runs[{index}]: must be an object"
        return
    obj = cast("dict[str, object]", run)
    for key in sorted(set(obj) - STUDY_RUN_KEYS):
        yield f"runs[{index}]: has unknown key {key!r}"
    for req in ("label", "project", "commit", "build", "record"):
        val = obj.get(req)
        if not isinstance(val, str) or not val.strip():
            yield f"runs[{index}].{req}: must be a non-empty string"
    build = obj.get("build")
    if isinstance(build, str):
        parts = build.split("/")
        if len(parts) != STUDY_BUILD_PARTS or any(not p.strip() for p in parts):
            yield f"runs[{index}].build: must be <config>/<arch>/<compiler>"
    for opt in ("anchor", "shape"):
        val = obj.get(opt)
        if val is not None and (not isinstance(val, str) or not val.strip()):
            yield f"runs[{index}].{opt}: must be a non-empty string"


def _check_study_meta(data: dict[str, object]) -> Iterator[str]:
    for key in sorted(set(data) - STUDY_KEYS):
        yield f"has unknown key {key!r}"
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        yield "title: must be a non-empty string"
    summary = data.get("summary")
    if summary is not None and not isinstance(summary, str):
        yield "summary: must be a string"
    for name in ("metrics", "histograms"):
        raw = data.get(name)
        if raw is not None and (
            not isinstance(raw, list)
            or not all(
                isinstance(item, str) and item.strip()
                for item in cast("list[object]", raw)
            )
        ):
            yield f"{name}: must be a list of non-empty strings"


def _check_study_runs(data: dict[str, object]) -> Iterator[str]:
    raw_runs = data.get("runs")
    if not isinstance(raw_runs, list):
        yield "runs: must list at least two runs"
        return
    runs = cast("list[object]", raw_runs)
    if len(runs) < STUDY_MIN_RUNS:
        yield "runs: must list at least two runs"
        return
    baseline = data.get("baseline", 0)
    if (
        isinstance(baseline, bool)
        or not isinstance(baseline, int)
        or not (0 <= baseline < len(runs))
    ):
        yield f"baseline: must be an integer between 0 and {len(runs) - 1}"
    seen_labels: set[str] = set()
    for idx, run in enumerate(runs):
        yield from _check_study_run(idx, run)
        if isinstance(run, dict):
            obj = cast("dict[str, object]", run)
            lbl = obj.get("label")
            if isinstance(lbl, str):
                norm = lbl.strip()
                if norm and norm in seen_labels:
                    yield f"runs[{idx}].label: duplicates {norm!r}"
                seen_labels.add(norm)


def _check_study_json(file: Path) -> Iterator[str]:
    try:
        text = file.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        yield f"is not UTF-8 text: {error}"
        return
    if HOME.search(text):
        yield "names a home directory; write it as ~"
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as error:
        yield f"is not valid JSON: {error.msg}"
        return
    if not isinstance(raw, dict):
        yield "must be a JSON object"
        return
    data = cast("dict[str, object]", raw)
    yield from _check_study_meta(data)
    yield from _check_study_runs(data)


def check_study_file(records: Path, file: Path, relative: Path) -> Iterator[str]:
    """Yield problems in a comparisons/<slug>.{json,md} file."""
    if file.is_symlink():
        yield "is a symbolic link"
        return
    if len(relative.parts) != STUDY_PATH_PARTS:
        yield "is not a file the format names"
        return
    name = relative.parts[1]
    if name.endswith(".json"):
        slug = name[:-5]
        if slug == "index" or not STUDY_SLUG.fullmatch(slug):
            yield f"has invalid study name {slug!r}"
            return
        yield from _check_study_json(file)
    elif name.endswith(".md"):
        slug = name[:-3]
        if slug == "index" or not STUDY_SLUG.fullmatch(slug):
            yield f"has invalid study name {slug!r}"
            return
        if not (records / COMPARISONS / f"{slug}.json").is_file():
            yield f"has no matching {COMPARISONS}/{slug}.json"
        yield from check_report(file)
    else:
        yield "is not a file the format names"


def check(records: Path) -> Iterator[tuple[str, str]]:
    """Yield each file under records that breaks the format, and why."""
    commits: set[str] = set()
    walk = Walk()
    for file in files(records):
        relative = file.relative_to(records)
        # Root dotfiles (.git, .gitignore, .pre-commit-config.yaml, etc.) are
        # repository tooling, not records.
        if len(relative.parts) == 1 and relative.parts[0].startswith("."):
            continue
        if relative.parts[0] == COMPARISONS:
            for problem in check_study_file(records, file, relative):
                yield relative.as_posix(), problem
            continue
        place = locate(records, relative.parts)
        if place:
            yield from walk.met(place)
        # A commit is told of its missing series.json once, at its first record.
        if place and not place.series and is_record(file, place):
            series = f"{place.directory}/series.json"
            if series not in commits and not (records / series).is_file():
                yield series, "is missing; each commit that has a record holds one"
            commits.add(series)
        for problem in check_file(file, place):
            yield relative.as_posix(), problem


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--records", type=Path, required=True, metavar="DIR")
    records: Path = parser.parse_args(argv).records
    if not records.is_dir():
        parser.error(f"{records} is not a directory")
    problems = [f"{path}: {problem}\n" for path, problem in check(records)]
    sys.stdout.writelines(problems)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
