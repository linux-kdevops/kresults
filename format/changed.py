# SPDX-License-Identifier: copyleft-next-0.3.1
"""List the record directories with a file changed and not committed.

    krecord changed [--records DIR] --since TIME

DIR is a Git repository. Print changed=PATH for each directory of a base, of
a commit or of a series that holds a file Git calls modified or untracked,
changed at TIME or later, a base or a commit before a series, then
changes=N, their number. TIME is seconds since the epoch, or a time in UTC
as a record writes one, 2026-11-10T09:12:03Z. A series that was only fetched, with
its series.json and its b4/ alone, is left out, and so is a file krecord has
not finished writing. Exit 0, or say why there is no list and exit 1.
"""

import argparse
import re
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from record import TEMPORARY, exit_of, need, parser_of, state

# The layouts a project has (README.md): PROJECT/RELEASE/COMMIT, then
# PROJECT/YYYY/MM/DD/NAME, a commit or the Message-ID of a series.
BASE = re.compile(r"[^./][^/]*/(?:v[0-9][^/]*|untagged)/[^/]+(?=/)")
DAY = re.compile(r"[^./][^/]*/[0-9]{4}/[0-9]{2}/[0-9]{2}/[^/]+(?=/)")
# What fetching a series leaves under it.
FETCHED = ("series.json", "b4")


def git(records: Path, *command: str) -> str:
    """Return what a git command prints in the tree of records, or say why not."""
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(records), *command],  # noqa: S607
        check=False,
        capture_output=True,
        text=True,
    )
    need(done.returncode == 0, f"git {command[0]}: {done.stderr.strip()}")
    return done.stdout


def is_series(path: str) -> bool:
    """Return whether a directory of records is a series': its name has an @."""
    return "@" in path.rpartition("/")[2]


def only_fetched(directory: Path) -> bool:
    """Return whether a series' directory holds what fetching leaves alone."""
    return not any(
        file.is_file()
        and file.name != FETCHED[0]
        and file.relative_to(directory).parts[0] not in FETCHED
        for file in directory.rglob("*")
    )


def changed_in(records: Path, since: int) -> list[str]:
    """Return the directories changed since a time, a series after the others."""
    need((records / ".git").exists(), f"{records} is no Git repository")
    listing = ("ls-files", "-z", "--modified", "--others", "--exclude-standard")
    listed = git(records, *listing, "--", f":(exclude,glob)**/.*{TEMPORARY}")
    found: set[tuple[int, str]] = set()
    for name in filter(None, listed.split("\0")):
        file = records / name
        if not file.exists() or file.stat().st_mtime < since:
            continue
        if match := BASE.match(name):
            found.add((0, match[0]))
        elif match := DAY.match(name):
            found.add((1 + is_series(match[0]), match[0]))
    return [
        path
        for _, path in sorted(found)
        if not (is_series(path) and only_fetched(records / path))
    ]


def write_changed(args: argparse.Namespace) -> None:
    """Print the directories changed and their number, or raise why not."""
    changed = changed_in(args.records, args.since)
    sys.stdout.write("".join(f"changed={path}\n" for path in changed))
    sys.stdout.write(f"changes={len(changed)}\n")


def since_of(given: str) -> int:
    """Return a time given in seconds or as a record writes it, in seconds."""
    if given.isdigit():
        return int(given)
    try:
        at = datetime.strptime(given, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        why = f"{given} is no number of seconds and no time as 2026-11-10T09:12:03Z"
        raise argparse.ArgumentTypeError(why) from None
    return int(at.timestamp())


def main(argv: Sequence[str] | None = None) -> int:
    parser = parser_of(__doc__, "changed")
    parser.add_argument("--records", type=Path, default=state(), metavar="DIR")
    parser.add_argument("--since", type=since_of, required=True, metavar="TIME")
    args = parser.parse_args(argv)
    return exit_of(lambda: write_changed(args), "list", fails=True)


if __name__ == "__main__":
    sys.exit(main())
