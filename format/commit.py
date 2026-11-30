# SPDX-License-Identifier: copyleft-next-0.3.1
"""Commit one record directory of the tree of records, alone.

    krecord commit [--records DIR] --path PATH --ran TEXT

PATH is a directory krecord changed lists. A base or a commit is committed as
PROJECT: NAME, and as PROJECT: NAME: SUITE RECORD, ... where it holds the
records of one suite alone. A series is committed as PROJECT: SUBJECT, its
cover letter's subject without the [PATCH ...] tag, cut at a word to 72
columns, with the subject as posted, its Message-ID and each commit it became
in the body. The body ends with "Ran TEXT.". The commit is the developer's,
signed off, holds PATH alone and no file krecord has not finished writing,
and waits for a commit of another krecord to end. A commit that krecord
series moved into PATH leaves the directory it was filed in, which the commit
removes. Print committed=HASH, or committed=no where PATH holds nothing to
commit, and exit 0, or say why not and exit 1.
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


def filed_of(path: str, staged: list[str]) -> str:
    """Return the suite and the records a commit holds, where it holds one suite's.

    A file lies at SUITE/.../RECORD.json in the directory, and a commit of
    files of more than one suite, as a build's, is named by its directory alone.
    """
    under = [name.removeprefix(f"{path}/").split("/") for name in staged]
    suites = {parts[0] for parts in under if len(parts) > 1}
    if len(suites) != 1 or any(len(parts) == 1 for parts in under):
        return ""
    records = sorted({Path(parts[-1]).stem for parts in under})
    return f": {suites.pop()} {', '.join(records)}"


def message_of(records: Path, path: str, staged: list[str]) -> list[str]:
    """Return the paragraphs of the commit of a directory, its title first."""
    project, name = path.partition("/")[0], path.rpartition("/")[2]
    if not is_series(path):
        return [title_of(project, name + filed_of(path, staged))]
    posted = json.loads((records / path / "series.json").read_bytes())["subject"]
    message = [title_of(project, TAG.sub("", posted)), posted, f"<{name}>"]
    for file in sorted((records / path).glob("*/series.json")):
        base = json.loads(file.read_bytes())["base_name"]
        message.append(f"Applied as {file.parent.name} on {base}.")
    return message


def moved_from(records: Path, path: str) -> list[str]:
    """Return the directories, gone, of the commits a directory holds.

    krecord series moves a commit's directory into its series, and the
    commit of the series removes the directory it left.
    """
    held = {path.rpartition("/")[2]}
    held |= {file.parent.name for file in (records / path).glob("*/series.json")}
    deleted = git(records, "ls-files", "-z", "--deleted").split("\0")
    gone: set[str] = set()
    for parts in (name.split("/") for name in filter(None, deleted)):
        for end, part in enumerate(parts[:-1], start=1):
            directory = "/".join(parts[:end])
            if part in held and not f"{directory}/".startswith(f"{path}/"):
                gone.add(directory)
    return sorted(each for each in gone if not (records / each).exists())


def commit(args: argparse.Namespace) -> None:
    """Commit the directory and print the commit, or raise why not."""
    records, path = args.records, args.path.strip("/")
    need((records / ".git").exists(), f"{records} is no Git repository")
    named = re.fullmatch(r"[^./][^/]*/[^/].*", path) and (records / path).is_dir()
    need(named, f"--path {args.path} names no record directory")
    with (records / ".git" / "krecords-commit.lock").open("w") as lock:
        # Machines that file at once commit one at a time.
        fcntl.flock(lock, fcntl.LOCK_EX)
        paths = [path, *moved_from(records, path)]
        git(records, "add", "--", *paths, f":(exclude,glob){path}/**/.*{TEMPORARY}")
        staged = git(records, "diff", "--cached", "--name-only", "-z", "--", path)
        if not git(records, "diff", "--cached", "--name-only", "--", *paths):
            sys.stdout.write("committed=no\n")
            return
        message = message_of(records, path, list(filter(None, staged.split("\0"))))
        message.append(f"Ran {args.ran}.")
        paragraphs = [option for text in message for option in ("--message", text)]
        git(records, "commit", "--quiet", "--signoff", *paragraphs, "--", *paths)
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
