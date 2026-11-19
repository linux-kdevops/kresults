# SPDX-License-Identifier: copyleft-next-0.3.1
"""Print the commit message of what the index of --records stages.

    krecord message --records DIR | git -C DIR commit -s -F -

A commit adds the records of one series, with any base or other commit
staged beside it, or else of one commit. Its subject is the project and
the directory of the series under it, without the domain of the
Message-ID, or else of the commit. Its body gives the subject the series
was posted with, its Message-ID and each commit staged. Exit 1 and say
why when nothing is staged, when the paths staged span two series, or two
commits and no series, or when one lies outside the days and releases of
a project.
"""

import json
import re
import sys
import textwrap
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from record import (
    YEAR,
    NoRecordError,
    exit_of,
    is_message,
    need,
    parser_of,
    release_of,
    run,
    state,
)

# A commit's subject and the lines of its body are this wide at most, by
# git's convention. GitHub cuts a longer subject on its pages.
WIDTH = 72
TWO = re.compile(r"\d{2}")


@dataclass(frozen=True, slots=True, order=True)
class Directory:
    """A series' or a commit's directory under the top of the records."""

    project: str
    # What it lies in under the project: a day's YYYY, MM and DD, a
    # release, or a day and the series a commit lies in.
    home: tuple[str, ...]
    name: str

    @property
    def path(self) -> str:
        return "/".join((self.project, *self.home, self.name))


def placed(
    path: str, is_commit: Callable[[str], bool]
) -> tuple[Directory | None, Directory | None]:
    """Return the series and the commit a path of the records lies in.

    In a series' directory, a commit's is one that holds series.json
    (README.md), which is_commit tells by its path.
    """
    project, *rest = path.split("/")
    rest = [] if project.startswith(".") else rest
    if rest[4:] and YEAR.fullmatch(rest[0]) and all(map(TWO.fullmatch, rest[1:3])):
        day, name, below = tuple(rest[:3]), rest[3], rest[4:]
        if not is_message(name):
            return None, Directory(project, day, name)
        series = Directory(project, day, name)
        inner = Directory(project, (*day, name), below[0])
        return series, inner if below[1:] and is_commit(inner.path) else None
    if rest[2:] and release_of(rest[0]) == rest[0]:
        return None, Directory(project, (rest[0],), rest[1])
    why = f"{path} lies in no day or release of a project"
    raise NoRecordError(why)


def apart(found: Sequence[Directory], what: str) -> None:
    """Raise that the paths staged span two of the directories found."""
    if found[1:]:
        why = f"the paths staged span {what}, {found[0].path} and {found[1].path}"
        raise NoRecordError(why)


def wrapped(lines: Sequence[str]) -> str:
    """Return each line wrapped at WIDTH, a name longer kept whole."""
    return "".join(
        "\n".join(
            textwrap.wrap(line, WIDTH, break_long_words=False, break_on_hyphens=False)
        )
        + "\n"
        for line in lines
    )


def message_of(records: Path) -> str:
    """Return the commit message of what the index of records stages."""
    top = run("git", "-C", str(records), "rev-parse", "--show-toplevel")
    need(top, f"{records} is no Git work tree")
    prefix = run("git", "-C", str(records), "rev-parse", "--show-prefix")
    git = ("git", "-C", top)
    listed = run(*git, "diff", "--cached", "--name-only", "--no-renames", "-z")
    staged = [path for path in listed.split("\0") if path]
    need(staged, f"nothing is staged in {records}")
    for path in staged:
        need(path.startswith(prefix), f"{path} lies outside {records}")

    def indexed(path: str) -> dict[str, object]:
        """Return the JSON object the index holds at a path, or an empty one."""
        try:
            data: object = json.loads(run(*git, "show", f":{prefix}{path}"))
        except ValueError:
            return {}
        return cast("dict[str, object]", data) if isinstance(data, dict) else {}

    def is_commit(directory: str) -> bool:
        file = f"{prefix}{directory}/series.json"
        return file in staged or bool(run(*git, "ls-files", "--", file))

    found = [placed(path.removeprefix(prefix), is_commit) for path in staged]
    every = sorted({series for series, _ in found if series})
    commits = sorted({commit for _, commit in found if commit})
    apart(every, "two series")
    paragraphs: list[list[str]] = []
    if every:
        (series,) = every
        name = series.name.rpartition("@")[0]
        subject = f"{series.project}: {'/'.join((*series.home, name))}"
        posted = indexed(f"{series.path}/series.json").get("subject")
        told = [posted] if isinstance(posted, str) and posted else []
        paragraphs.append([*told, f"<{series.name}>"])
    else:
        # Each path staged lies in a commit, with no series.
        apart(commits, "two commits and no series")
        (commit,) = commits
        subject = f"{commit.project}: {'/'.join((*commit.home, commit.name))}"
    paragraphs.append(commits_of(every[0] if every else None, commits, indexed))
    body = "".join(f"\n{wrapped(lines)}" for lines in paragraphs if lines)
    return f"{subject[:WIDTH]}\n{body}"


def commits_of(
    series: Directory | None,
    commits: Sequence[Directory],
    indexed: Callable[[str], dict[str, object]],
) -> list[str]:
    """Return a line of each commit staged, those of the series first.

    A commit of the series gives its base, and one beside it is named, a
    base as one. The one commit staged with no series, which the subject
    names, gives its base.
    """
    bases: dict[Directory, str] = {}
    for commit in commits:
        came = indexed(f"{commit.path}/series.json")
        base = came.get("base_name")
        if came.get("commits") and isinstance(base, str):
            bases[commit] = base
    own = (*series.home, series.name) if series else None
    applied = [commit for commit in commits if commit.home == own]
    lines = [
        (
            f"Applied as {commit.name} on {bases[commit]}."
            if commit in bases
            else f"Applied as {commit.name}."
        )
        for commit in applied
    ]
    for commit in (commit for commit in commits if commit not in applied):
        if not series:
            lines += [f"Its base is {bases[commit]}."] if commit in bases else []
        elif commit.name in {bases.get(one) for one in applied}:
            lines.append(f"With the base {commit.name}.")
        else:
            lines.append(f"With {commit.name}.")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    parser = parser_of(__doc__, "message")
    parser.add_argument("--records", type=Path, default=state(), metavar="DIR")
    args = parser.parse_args(argv)
    found: list[str] = []
    status = exit_of(
        lambda: found.append(message_of(args.records)), "message", fails=True
    )
    sys.stdout.write("".join(found))
    return status
