#!/usr/bin/env python3
# SPDX-License-Identifier: copyleft-next-0.3.1
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Move a tree of records to the layout of format/README.md.

    migrate-layout.py --records DIR [--day NAME=YYYY-MM-DD]... [--dry-run]

A tree written first kept a project's series under PROJECT/series/ and
its commits directly under the project. A later one kept them under its
days and releases, a commit beside the series it came from. A series
moves under the day of its own series.json, and a commit whose
series.json names a Message-ID into that series' directory, under the
day of the series or else of the commit's directory. Any other commit
whose series.json lists commits moves under its day, and the rest under
their release. A commit at the top of a project that came from no
message, or whose message has no series.json, has no day the tree
gives: --day names it, by its directory, as the day in UTC of its tip's
commit, or of its message.

In any tree, a build was a directory under its commit: its
configuration, one directory or one for each profile, then its ARCH and
its compiler. The configuration ends at the first directory named for an
ARCH with one named for a compiler below it. After the moves above, each
build's directory goes. Its records move up to the commit, each entry
naming the build, and the records of one subject from several builds
become one, an equal run's invocations joined. Its config moves to
config/HEX.config, HEX its SHA-256, and its objects.json to
objects/HEX.json, which names that .config in place of the build.

Print each move and each record merged, and with --dry-run move nothing.
Refuse a tree with nothing in the old places, a commit with no day, a
move onto a directory that is there, records of one path that name two
subjects, and an objects.json no .config names, before anything moves:
print why and exit 1.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

from record import (
    ARCHES,
    COMPILERS,
    CONFIGS,
    JOIN,
    OBJECTS,
    YEAR,
    day_of,
    is_message,
    release_of,
    run_of,
)

type Json = dict[str, Any]

# The directory a project kept its series under.
SERIES = "series"
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class RefusedError(Exception):
    """Why the tree is not moved: one line for each problem."""


@dataclass(frozen=True, slots=True)
class Move:
    source: Path
    target: Path


# A record to move under its commit: the file it is read from, what it
# holds, and the build its entries ran in, or None for one of the commit's.
type Filed = tuple[Path, Json, Json | None]


@dataclass(slots=True)
class Flat:
    """The builds of a commit, and what their files become under it.

    Each path is where it lies once the moves are done, but for a file
    read.
    """

    commit: Path
    builds: list[Path] = field(default_factory=list[Path])
    # Each record of the builds by where it goes.
    filed: dict[Path, list[Filed]] = field(default_factory=dict[Path, list[Filed]])
    # Each file written under the commit, and how many records each it
    # merges holds.
    files: dict[Path, bytes] = field(default_factory=dict[Path, bytes])
    merged: dict[Path, int] = field(default_factory=dict[Path, int])


def subdirs(path: Path) -> list[Path]:
    """Return the directories of a path, but for a hidden one or a link."""
    return sorted(
        child
        for child in path.iterdir()
        if child.is_dir() and not child.is_symlink() and not child.name.startswith(".")
    )


def read(file: Path) -> dict[str, object]:
    """Return the JSON object of a file, or an empty one of a file that holds none."""
    try:
        data: object = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return cast("dict[str, object]", data) if isinstance(data, dict) else {}


def posted_on(series: Path) -> str | None:
    """Return the day a series' own series.json says it was posted, if any."""
    when = read(series / "series.json").get("date")
    try:
        return day_of(when) if isinstance(when, str) else None
    except ValueError:
        return None


def days_given(given: Sequence[str]) -> dict[str, str]:
    """Return the days --day names, YYYY/MM/DD by a directory's name."""
    days: dict[str, str] = {}
    for one in given:
        name, _, day = one.partition("=")
        try:
            valid = bool(name and DAY.fullmatch(day) and date.fromisoformat(day))
        except ValueError:
            valid = False
        if not valid:
            why = f"--day {one} is no NAME=YYYY-MM-DD"
            raise RefusedError(why)
        days[name] = day.replace("-", "/")
    return days


def is_commit(top: Path) -> bool:
    """Return whether a directory at the top of a project is a commit's.

    A commit's holds its series.json, and a day's year or a release's holds
    the commits.
    """
    return (top / "series.json").is_file() or not (
        YEAR.fullmatch(top.name) or release_of(top.name) == top.name
    )


def days_of(project: Path) -> list[Path]:
    """Return a project's days, YYYY/MM/DD."""
    years = [top for top in subdirs(project) if YEAR.fullmatch(top.name)]
    return [day for year in years for month in subdirs(year) for day in subdirs(month)]


def message_of(commit: Path) -> str:
    """Return the Message-ID a commit's series.json names, or nothing."""
    message = read(commit / "series.json").get("message_id")
    return message if isinstance(message, str) else ""


def moves_of(project: Path, days: dict[str, str]) -> tuple[list[Move], list[str]]:
    """Return a project's moves, and the commits that have no day."""
    moves: list[Move] = []
    undated: list[str] = []
    # Each series' directory, where it lies or will lie, by its Message-ID.
    series_of: dict[str, Path] = {}
    held = project / SERIES
    for series in subdirs(held) if held.is_dir() else []:
        day = posted_on(series) or days.pop(series.name, None)
        if day is None:
            undated.append(series.relative_to(project.parent).as_posix())
            continue
        series_of[series.name] = project / day / series.name
        moves.append(Move(series, series_of[series.name]))
    dated = [(day, path) for day in days_of(project) for path in subdirs(day)]
    series_of |= {path.name: path for _, path in dated if is_message(path.name)}
    # A tip that lies beside its series moves into it.
    for day, tip in dated:
        if not is_message(tip.name) and (message := message_of(tip)):
            into = series_of.get(message, day / message)
            moves.append(Move(tip, into / tip.name))
    for top in subdirs(project):
        if top.name == SERIES or not is_commit(top):
            continue
        came = read(top / "series.json")
        if not came.get("commits"):
            moves.append(Move(top, project / release_of(top.name) / top.name))
            continue
        # A series lies under the day of the message it came from.
        message = message_of(top)
        into = series_of.get(message) if message else None
        if into:
            moves.append(Move(top, into / top.name))
        elif day := days.pop(top.name, None):
            moves.append(Move(top, project / day / message / top.name))
        else:
            undated.append(top.relative_to(project.parent).as_posix())
    return moves, undated


def commits_in(directory: Path) -> Iterator[Path]:
    """Yield the directory of each commit below a directory, in any layout.

    A commit's holds series.json, as a series' own does under its Message-ID.
    """
    for path in subdirs(directory):
        if (path / "series.json").is_file() and not is_message(path.name):
            yield path
        else:
            yield from commits_in(path)


def builds_in(commit: Path, below: tuple[str, ...] = ()) -> Iterator[tuple[str, ...]]:
    """Yield each build's directory under a commit's, as its directories."""
    for path in subdirs(commit.joinpath(*below)):
        parts = (*below, path.name)
        if parts[2:] and parts[-2] in ARCHES and parts[-1] in COMPILERS:
            yield parts
        else:
            yield from builds_in(commit, parts)


def relocated(path: Path, moves: Sequence[Move]) -> Path:
    """Return where a directory lies once the moves are done."""
    for move in moves:
        if path.is_relative_to(move.source):
            return move.target / path.relative_to(move.source)
    return path


def files_in(directory: Path) -> list[Path]:
    """Return the files under a directory."""
    return sorted(path for path in directory.rglob("*") if path.is_file())


def json_of(data: bytes) -> Json:
    """Return the JSON object a file holds, or an empty one."""
    try:
        found: object = json.loads(data)
    except (ValueError, RecursionError):
        return {}
    return cast("Json", found) if isinstance(found, dict) else {}


def dumped(data: Mapping[str, object]) -> bytes:
    """Return a file as krecord writes it."""
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()


def built(entry: Json, build: Json) -> Json:
    """Return an entry that names its build, beside its config."""
    keys = [*entry]
    at = keys.index("config") if "config" in keys else keys.index("status")
    named = [*keys[:at], "build", *keys[at:]]
    return {key: build if key == "build" else entry[key] for key in named}


def started(invocation: Json) -> str:
    return str(invocation.get("started", ""))


def united(records: Sequence[Json]) -> Json:
    """Return one record of the entries of several of one subject.

    An entry equal to one before it adds its invocations to that one's, each
    once, and invocations are kept oldest first.
    """
    entries: list[Json] = []
    for record in records:
        for entry in record.get("entries", []):
            same = [known for known in entries if run_of(known) == run_of(entry)]
            if not same:
                entries.append(dict(entry))
                continue
            invocations: list[Json] = same[0]["invocations"]
            invocations += [
                one for one in entry["invocations"] if one not in invocations
            ]
            invocations.sort(key=started)
    return {**records[0], "entries": entries}


def take(flat: Flat, source: Path, parts: Sequence[str]) -> str | None:
    """Take a build's files into what its commit becomes, or return why not.

    source is the build's directory as the tree has it, and parts its
    directories under the commit.
    """
    *profiles, arch, compiler = parts
    flat.builds.append(flat.commit.joinpath(*parts))
    configuration = sorted(name for one in profiles for name in one.split(JOIN))
    build = {"configuration": configuration, "arch": arch, "compiler": compiler}
    # The .config the build kept, else that of its latest run.
    kept = ""
    runs: list[tuple[str, str]] = []
    for file in files_in(source):
        below = file.relative_to(source)
        target = flat.commit / below
        data = file.read_bytes()
        record = json_of(data) if file.suffix == ".json" else {}
        if below.parts == ("config",):
            kept = hashlib.sha256(data).hexdigest()
            flat.files[flat.commit / CONFIGS / f"{kept}.config"] = data
        elif below.parts == ("objects.json",):
            continue
        elif "entries" in record and target not in flat.files:
            flat.filed.setdefault(target, []).append((file, record, build))
            runs += [
                (started(one), str(entry["config"]).removeprefix("sha256:"))
                for entry in record["entries"]
                if "config" in entry
                for one in entry.get("invocations", [])
            ]
        # What is no record moves as it is.
        elif flat.files.setdefault(target, data) != data or target in flat.filed:
            return f"{below.as_posix()} is another build's file as well"
    if not (source / "objects.json").is_file():
        return None
    digest = kept or max(runs, default=("", ""))[1]
    if not digest:
        return "objects.json names no .config"
    data = json_of((source / "objects.json").read_bytes())
    data.pop("build", None)
    named = {"schema": data.get("schema"), "commit": data.get("commit")}
    named["config"] = f"sha256:{digest}"
    target = flat.commit / OBJECTS / f"{digest}.json"
    if flat.files.setdefault(target, dumped(named | data)) != dumped(named | data):
        return f"objects.json differs from another build's of {digest}"
    return None


def unite(flat: Flat, commit: Path) -> Iterator[Filed]:
    """Write each record of the builds of a commit, with any the commit holds.

    Yield the first two of records of one path that name two subjects.
    """
    for target, sources in flat.filed.items():
        held = commit / target.relative_to(flat.commit)
        if held.is_file():
            sources.insert(0, (held, json_of(held.read_bytes()), None))
        subjects = [
            {k: v for k, v in record.get("subject", {}).items() if k != "build"}
            for _, record, _ in sources
        ]
        if any(subject != subjects[0] for subject in subjects):
            yield from sources[:2]
            continue
        rewritten = [
            record
            | {
                "subject": subjects[0],
                "entries": [
                    built(entry, build) if build else entry
                    for entry in record.get("entries", [])
                ],
            }
            for _, record, build in sources
        ]
        flat.files[target] = dumped(united(rewritten))
        if sources[1:]:
            flat.merged[target] = len(sources)


def flat_of(records: Path, commit: Path, into: Path) -> tuple[Flat, list[str]]:
    """Return what a commit's builds become under it, and why it cannot.

    commit is the commit's directory as the tree has it, and into where it
    lies once the moves are done.
    """
    flat = Flat(into)
    problems: list[str] = []
    for parts in builds_in(commit):
        source = commit.joinpath(*parts)
        if why := take(flat, source, parts):
            problems.append(f"{source.relative_to(records).as_posix()}/{why}")
    clashes = [
        file.relative_to(records).as_posix() for file, _, _ in unite(flat, commit)
    ]
    problems += [
        f"{clashes[at]} and {clashes[at + 1]} name two subjects"
        for at in range(0, len(clashes), 2)
    ]
    problems += [
        f"{target.relative_to(records).as_posix()} would lie in a build's directory"
        for target in flat.files
        if any(target.is_relative_to(build) for build in flat.builds)
    ]
    return flat, problems


def flats_of(records: Path, moves: Sequence[Move], problems: list[str]) -> list[Flat]:
    """Return what the builds of each commit become, and add why not to problems."""
    flats: list[Flat] = []
    for commit in commits_in(records):
        flat, found = flat_of(records, commit, relocated(commit, moves))
        flats += [flat] if flat.builds else []
        problems += found
    return flats


def planned(records: Path, given: Sequence[str]) -> tuple[list[Move], list[Flat]]:
    """Return the tree's moves and what its builds become, or raise why not."""
    days = days_given(given)
    moves: list[Move] = []
    undated: list[str] = []
    for project in subdirs(records):
        found, missing = moves_of(project, days)
        moves += found
        undated += missing
    problems = [
        f"{name} has no day: give --day {name.rpartition('/')[2]}=YYYY-MM-DD"
        for name in undated
    ]
    problems += [f"--day names {name}, which has no day to give" for name in days]
    flats = flats_of(records, moves, problems)
    if not moves and not flats and not problems:
        problems.append(f"{records} holds nothing in the old places")
    sources = [move.source for move in moves]
    targets: set[Path] = set()
    for move in moves:
        # What lies in a directory that moves is no longer in the way.
        moving = any(move.target.is_relative_to(source) for source in sources)
        if (move.target.exists() and not moving) or move.target in targets:
            where = move.target.relative_to(records).as_posix()
            problems.append(f"{where} is there already")
        targets.add(move.target)
    if problems:
        raise RefusedError("\n".join(problems))
    return moves, flats


def flatten(flat: Flat) -> None:
    """Write what a commit's builds become under it, then remove the builds."""
    for file, data in flat.files.items():
        file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=file.parent, delete=False) as temporary:
            temporary.write(data)
        Path(temporary.name).chmod(0o644)
        Path(temporary.name).replace(file)
    for build in flat.builds:
        shutil.rmtree(build)
        for parent in build.parents:
            if parent == flat.commit or any(parent.iterdir()):
                break
            parent.rmdir()


def move(records: Path, moves: Sequence[Move]) -> None:
    """Move each directory to its new place."""
    # A commit may bear its release's name, as v7.4 does, and a release
    # would lie in it: every directory moves aside first. A series moves
    # before the commits that move into it.
    aside = Path(tempfile.mkdtemp(prefix=".migrate-", dir=records))
    for number, one in enumerate(moves):
        one.source.rename(aside / str(number))
    for number, one in enumerate(moves):
        one.target.parent.mkdir(parents=True, exist_ok=True)
        (aside / str(number)).rename(one.target)
    aside.rmdir()
    # A directory that held only what moved goes with it.
    for one in moves:
        for parent in one.source.parents:
            if parent == records or not parent.is_dir() or any(parent.iterdir()):
                break
            parent.rmdir()


def migrate(records: Path, given: Sequence[str], *, dry_run: bool) -> None:
    """Move each directory in the old places to its new one, and say so."""
    moves, flats = planned(records, given)
    if not dry_run:
        move(records, moves)
        for flat in flats:
            flatten(flat)
    verb, merge = ("would move", "would merge") if dry_run else ("moved", "merged")
    built = [Move(build, flat.commit) for flat in flats for build in flat.builds]
    for one in (*moves, *built):
        source, target = (
            path.relative_to(records) for path in (one.source, one.target)
        )
        sys.stdout.write(f"{verb}: {source} to {target}\n")
    for flat in flats:
        for file, count in sorted(flat.merged.items()):
            where = file.relative_to(records)
            sys.stdout.write(f"{merge}: {where} from {count} records\n")
    if dry_run:
        return
    # A path unit on the top sees no write below it (designs/site.md).
    os.utime(records)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--records", type=Path, required=True, metavar="DIR")
    parser.add_argument("--day", action="append", default=[], metavar="NAME=DAY")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    records: Path = args.records
    if not records.is_dir():
        parser.error(f"{records} is not a directory")
    try:
        migrate(records, args.day, dry_run=args.dry_run)
    except RefusedError as why:
        sys.stderr.write("".join(f"refused: {line}\n" for line in str(why).split("\n")))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
