# SPDX-License-Identifier: copyleft-next-0.3.1
"""Print what a series changes that a check of one file or of the tree reads.

Run at the top of the Git work tree, its HEAD the series' tip, once
krecord series has written the series:

    krecord files --config build/.config

The .config names the architecture alone, and nothing is written. Print on
standard output source=PATH for each C file and header the series changes,
header=PATH for each header a build of the architecture can compile, and
sphinxdir=NAME for each directory of Documentation with an index.rst that
it changes, each list with its length as sources=N, headers=N and
sphinxdirs=N. Then NAME=yes or NAME=no for each part of the tree a check
of the whole tree reads, by the paths the series changes: uapi, kconfig,
maintainers, documentation, doctools and rust. rust is yes only where
the .config also has CONFIG_RUST: a build compiles no Rust without it.
Exit 0, or 1 with why there is no list.
"""

import argparse
import json
import re
import sys
from collections.abc import Sequence

from objects import OUTSIDE
from record import (
    Json,
    add_build,
    add_tree,
    commit_under,
    exit_of,
    find,
    need,
    parser_of,
    whole,
)
from series import changed, named

# Each part of the tree, and what matches a path of it. A path the series
# deletes counts: the check reports what still names it.
PARTS = {
    "uapi": r"^(arch/[^/]+/)?include/uapi/",
    "kconfig": r"(^|/)Kconfig[^/]*$",
    "maintainers": r"^MAINTAINERS$",
    "documentation": r"^Documentation/",
    "doctools": r"^tools/(docs|lib/python|unittests)/",
    "rust": r"(^rust/|\.rs$)",
}


def compiles(header: str, arch: str) -> bool:
    """Return whether a build of an architecture can compile a header."""
    if header.startswith(OUTSIDE):
        return False
    return not header.startswith("arch/") or header.startswith(f"arch/{arch}/")


def lists_of(args: argparse.Namespace) -> tuple[dict[str, list[str]], dict[str, bool]]:
    """Return the lists and the parts of a series, or raise why it has none."""
    config = args.config
    need(config.is_file(), f"{config} does not exist")
    text = config.read_bytes().decode(errors="replace")
    # The directory of the architecture, as the .config's header names it.
    arch = find(r"^# Linux/(\S+) .*Kernel Configuration$", text)
    need(arch, f"{config} names no ARCH")
    commit = whole("HEAD")
    need(commit, "the working directory is no Git work tree")
    directory = commit_under(args.records / args.project, named(commit, args.project))
    file = directory / "series.json"
    need(file.is_file(), f"{file} does not exist: krecord series writes it")
    series: Json = json.loads(file.read_bytes())
    need(series["commits"], f"{file} is a base's: krecord series names a series")
    sources: list[str] = series["sources"]
    headers = [one for one in sources if one.endswith(".h") and compiles(one, arch)]
    lists = {"source": sources, "header": headers, "sphinxdir": series["docs"]}
    paths = changed(series["base"], commit, "--no-renames")
    parts = {
        name: any(re.search(pattern, path) for path in paths)
        for name, pattern in PARTS.items()
    }
    # No build compiles Rust, nor checks it, without the option.
    parts["rust"] = parts["rust"] and bool(find(r"^(CONFIG_RUST=y)$", text))
    return lists, parts


def write_lists(args: argparse.Namespace) -> None:
    """Print the lists and the parts of a series, or raise why it has none."""
    lists, parts = lists_of(args)
    # A caller that reads no length read no list: an empty one has it.
    for kind, paths in lists.items():
        sys.stdout.write("".join(f"{kind}={path}\n" for path in paths))
        sys.stdout.write(f"{kind}s={len(paths)}\n")
    for name, holds in parts.items():
        sys.stdout.write(f"{name}={'yes' if holds else 'no'}\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = parser_of(__doc__, "files")
    add_build(parser, required=False)
    add_tree(parser)
    args = parser.parse_args(argv)
    if args.config is None:
        parser.error("the following arguments are required: --config")
    return exit_of(lambda: write_lists(args), "list", fails=True)
