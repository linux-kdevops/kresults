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

In any tree, a build may keep each profile of its configuration a
directory of its own. The configuration then ends at the first
directory named for an ARCH with one named for a compiler below it.
After the moves above, its profiles become one directory, joined by +.

Print each move, and with --dry-run move nothing. Refuse a tree with
nothing in the old places, a commit with no day, and a move onto a
directory that is there, before anything moves: print why and exit 1.
"""

import argparse
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

from record import ARCHES, COMPILERS, JOIN, YEAR, day_of, is_message, release_of

# The directory a project kept its series under.
SERIES = "series"
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class RefusedError(Exception):
    """Why the tree is not moved: one line for each problem."""


@dataclass(frozen=True, slots=True)
class Move:
    source: Path
    target: Path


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


def nested(commit: Path, below: tuple[str, ...] = ()) -> Iterator[tuple[str, ...]]:
    """Yield each build of a commit whose configuration is two directories or more."""
    for path in subdirs(commit.joinpath(*below)):
        parts = (*below, path.name)
        if not (parts[2:] and parts[-2] in ARCHES and parts[-1] in COMPILERS):
            yield from nested(commit, parts)
        elif parts[3:]:
            yield parts


def relocated(path: Path, moves: Sequence[Move]) -> Path:
    """Return where a directory lies once the moves are done."""
    for move in moves:
        if path.is_relative_to(move.source):
            return move.target / path.relative_to(move.source)
    return path


def joins_of(records: Path, moves: Sequence[Move]) -> tuple[list[Move], list[Path]]:
    """Return the moves that join each build's profiles, and what is in their way."""
    joins: list[Move] = []
    taken: list[Path] = []
    for commit in commits_in(records):
        into = relocated(commit, moves)
        for *profiles, arch, compiler in nested(commit):
            joined = (JOIN.join(profiles), arch, compiler)
            if commit.joinpath(*joined).exists():
                taken.append(into.joinpath(*joined))
            source = into.joinpath(*profiles, arch, compiler)
            joins.append(Move(source, into.joinpath(*joined)))
    return joins, taken


def planned(records: Path, given: Sequence[str]) -> tuple[list[Move], list[Move]]:
    """Return the tree's moves and its builds' joins, or raise why it does not move."""
    days = days_given(given)
    moves: list[Move] = []
    undated: list[str] = []
    for project in subdirs(records):
        found, missing = moves_of(project, days)
        moves += found
        undated += missing
    joins, taken = joins_of(records, moves)
    problems = [
        f"{name} has no day: give --day {name.rpartition('/')[2]}=YYYY-MM-DD"
        for name in undated
    ]
    problems += [f"--day names {name}, which has no day to give" for name in days]
    if not moves and not joins and not problems:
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
    problems += [
        f"{path.relative_to(records).as_posix()} is there already" for path in taken
    ]
    if problems:
        raise RefusedError("\n".join(problems))
    return moves, joins


def migrate(records: Path, given: Sequence[str], *, dry_run: bool) -> None:
    """Move each directory in the old places to its new one, and say so."""
    moves, joins = planned(records, given)
    if not dry_run:
        # A commit may bear its release's name, as v7.4 does, and a release
        # would lie in it: every directory moves aside first. A series moves
        # before the commits that move into it.
        aside = Path(tempfile.mkdtemp(prefix=".migrate-", dir=records))
        for number, move in enumerate(moves):
            move.source.rename(aside / str(number))
        for number, move in enumerate(moves):
            move.target.parent.mkdir(parents=True, exist_ok=True)
            (aside / str(number)).rename(move.target)
        aside.rmdir()
        for move in joins:
            move.target.parent.mkdir(parents=True, exist_ok=True)
            move.source.rename(move.target)
        # A directory that held only what moved goes with it.
        for move in (*moves, *joins):
            for parent in move.source.parents:
                if parent == records or not parent.is_dir() or any(parent.iterdir()):
                    break
                parent.rmdir()
    verb = "would move" if dry_run else "moved"
    for move in (*moves, *joins):
        source, target = (
            path.relative_to(records) for path in (move.source, move.target)
        )
        sys.stdout.write(f"{verb}: {source} to {target}\n")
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
