# SPDX-License-Identifier: copyleft-next-0.3.1
"""Commit one record directory of the tree of records, alone.

    krecord commit [--records DIR] --path PATH --ran TEXT

PATH is a directory krecord changed lists. A base or a commit is committed as
PROJECT: NAME. A series is committed as PROJECT: SUBJECT, its cover letter's
subject without the [PATCH ...] tag, cut at a word to 72 columns, with the
subject as posted, its Message-ID and each commit it became in the body. The
body ends with "Ran TEXT.". The commit is the developer's, signed off, holds
PATH alone and no file krecord has not finished writing, and waits for a
commit of another krecord to end. Print committed=HASH, or committed=no where
PATH holds nothing to commit, and exit 0, or say why not and exit 1.
"""

import argparse
import fcntl
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from changed import git, is_series
from record import TEMPORARY, exit_of, need, parser_of, state

# The most columns of a commit's title.
TITLE = 72
TAG = re.compile(r"^\[[^]]*\] *")


def title_of(project: str, subject: str) -> str:
    """Return a commit's title, cut at a word where it is too long."""
    title = f"{project}: {subject}"
    return title if len(title) <= TITLE else title[:TITLE].rpartition(" ")[0]


def message_of(records: Path, path: str) -> list[str]:
    """Return the paragraphs of the commit of a directory, its title first."""
    project, name = path.partition("/")[0], path.rpartition("/")[2]
    if not is_series(path):
        return [title_of(project, name)]
    posted = json.loads((records / path / "series.json").read_bytes())["subject"]
    message = [title_of(project, TAG.sub("", posted)), posted, f"<{name}>"]
    for file in sorted((records / path).glob("*/series.json")):
        base = json.loads(file.read_bytes())["base_name"]
        message.append(f"Applied as {file.parent.name} on {base}.")
    return message


def commit(args: argparse.Namespace) -> None:
    """Commit the directory and print the commit, or raise why not."""
    records, path = args.records, args.path.strip("/")
    need((records / ".git").exists(), f"{records} is no Git repository")
    named = re.fullmatch(r"[^./][^/]*/[^/].*", path) and (records / path).is_dir()
    need(named, f"--path {args.path} names no record directory")
    message = [*message_of(records, path), f"Ran {args.ran}."]
    with (records / ".git" / "krecords-commit.lock").open("w") as lock:
        # Machines that file at once commit one at a time.
        fcntl.flock(lock, fcntl.LOCK_EX)
        git(records, "add", "--", path, f":(exclude,glob){path}/**/.*{TEMPORARY}")
        if not git(records, "diff", "--cached", "--name-only", "--", path):
            sys.stdout.write("committed=no\n")
            return
        paragraphs = [option for text in message for option in ("--message", text)]
        git(records, "commit", "--quiet", "--signoff", *paragraphs, "--", path)
        sys.stdout.write(f"committed={git(records, 'rev-parse', 'HEAD')}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = parser_of(__doc__, "commit")
    parser.add_argument("--records", type=Path, default=state(), metavar="DIR")
    parser.add_argument("--path", required=True, metavar="PATH")
    parser.add_argument("--ran", required=True, metavar="TEXT")
    args = parser.parse_args(argv)
    return exit_of(lambda: commit(args), "commit", fails=True)


if __name__ == "__main__":
    sys.exit(main())
