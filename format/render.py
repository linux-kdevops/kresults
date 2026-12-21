#!/usr/bin/env python3
# SPDX-License-Identifier: copyleft-next-0.3.1 AND MIT
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Render the records under --records as a static site in --output.

The site is plain HTML and CSS, every recorded string escaped. Its scripts
only search and keep settings, and every page reads the same without them.
A commit whose series.json lists commits is a series, set against its
base's records of the same build, and any other commit is a base.

    render.py --records ../records --output public

With --list in place of --output, print the series of one project, a line
each and the newest first, and write no site: in columns on a terminal, and
with a header and tabs between the fields into a pipe.

    render.py --records ../records --list [--project NAME]
"""

import argparse
import dataclasses
import functools
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unicodedata
from collections import Counter
from collections.abc import (
    Callable,
    Collection,
    Hashable,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from difflib import SequenceMatcher
from email import policy
from email.utils import format_datetime, parseaddr, parsedate_to_datetime
from enum import Enum
from html import escape
from itertools import chain, groupby, pairwise, takewhile
from pathlib import Path
from statistics import NormalDist, median
from typing import TypeIs, cast
from urllib.parse import quote, unquote, urlsplit

from pcie_overhead import (
    DEFAULT_MRRS,
    LinkConfig,
    io_overhead_summary,
    link_gen_from_speed,
)
from record import (
    ARCHES,
    COMPILERS,
    CONFIGS,
    DIRTY,
    ENOUGH,
    JOBS,
    JOIN,
    KMSG,
    OBJECTS,
    SCHEMA,
    YEAR,
    Differing,
    Named,
    Timed,
    apart,
    is_message,
    label_of,
    names_of,
    run_times,
    stand_in,
    tools_apart,
    tools_said,
    unmoved,
)

# A record's first directory is the tool that ran; make's, the build, comes
# first, any other by name.
MAKE = "make"
# The build itself: make with no target.
BUILD = "make/all"
# Where an earlier commit's build of a series shows on the series' page.
BISECT = "bisect"
# Strip line positions, source gutters, prose line numbers, and Nix store
# hashes when matching series output against base output.
POSITION = re.compile(r"(\.[A-Za-z0-9]+):\d+(?::\d+(?:-\d+)?)?")
GUTTER = re.compile(r"^\s*\d+ \|")
LINE = re.compile(r"\bline \d+")
STORE = re.compile(r"/nix/store/[0-9a-z]{32}-")
# The head of a finding in a compiler's form, path:LINE[:COL]: and error,
# warning or fatal error, as clang, gcc and sparse print them; the lines up to
# the next head (notes, source) belong to it.
DIAGNOSTIC = re.compile(r"\S+:\d+(?::\d+)?: (?:error|warning|fatal error):")
# What a diff draws of a finding: its head and the source quoted under it,
# then its notes but those that only name a macro the line expands, as
# clang and gcc word them, and no source quoted under a note.
NOTE = re.compile(r"\S+:\d+(?::\d+)?: note:")
MACRO = re.compile(r"\S+: note: (?:expanded from|in (?:expansion|definition) of) macro")
QUOTED = re.compile(r"\s*\d* \|")
# The count clang prints ahead of its findings, which a diff leaves out.
GENERATED = re.compile(
    r"\d+ (?:warnings?|errors?)(?: and \d+ (?:warnings?|errors?))? generated\."
)
# Output lines a page shows; a longer output is linked whole beside it.
CUT = 50
# Lines of a series' output shown either side of what differs from its base's.
CONTEXT = 3
# A tree that holds a project's recorded commits, by the project's name,
# which a path:LINE in a record links to.
CODE = {
    "linux": "https://github.com/linux-kdevops/linux",
    "qemu": "https://gitlab.com/qemu-project/qemu",
}
# A project's name in the controls bar; any other shows as its directory.
PROJECTS = {"linux": "Linux kernel", "qemu": "QEMU"}
# The project whose listings are the site's root pages, when it has rows;
# without it the first by name is.
DEFAULT = "linux"
# The tree a base without base_trees is on, by its project and name: of
# linux a release or release candidate on torvalds', a stable release on
# stable, a linux-next tag on linux-next; any other name on CODE.
KERNEL_ORG = "https://git.kernel.org/pub/scm/linux/kernel/git/"
TAG_TREES = {
    "linux": (
        (
            re.compile(r"v\d+\.\d+(?:-rc\d+)?"),
            "torvalds",
            f"{KERNEL_ORG}torvalds/linux.git",
        ),
        (re.compile(r"v\d+\.\d+\.\d+"), "stable", f"{KERNEL_ORG}stable/linux.git"),
        (re.compile(r"next-\d{8}"), "linux-next", f"{KERNEL_ORG}next/linux-next.git"),
    )
}
# A file of the tree and a line of it as a tool prints them: the path from
# the tree, or from "../" under a build directory in it, then :LINE.
CITED = re.compile(r"(?<![\w/.-])(?:\.\.?/)?((?:[\w.+-]+/)*[\w+-][\w.+-]*\.\w+):(\d+)")
# A commit's name that no tag gives whole: git describe's hash after -g.
DESCRIBED = re.compile(r"-g([0-9a-f]{7,40})(?:-dirty)?$")
# The suites whose records are tests a machine ran, not a checker's report:
# a test's output may differ each run, as a process ID does. The record of
# a whole run of one lies right under it: blktests/GROUP.json.
TESTS = frozenset({"blktests", "fstests", "pynfs"})
GROUP_DEPTH = 2
# The directory, under a commit's on the site, of the page of its entries
# that name no build. A configuration's name starts with a letter or a
# digit, so no build has it.
NO_BUILD_DIR = "-"
# What that page is called where a build is named.
NO_BUILD = "no build"
# A profile's name, which a page's address makes part of a directory's, and
# the longest name a directory takes (README.md).
PROFILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
NAME_MAX = 255
# How an entry names its .config: by the SHA-256 that names the file under
# its commit that holds it.
DIGEST = re.compile(r"sha256:([0-9a-f]{64})")
# The targets a configure was given, in a tree whose entries name no build.
TARGET_LIST = re.compile(r"configure\b.* --target-list=(\S+)")
JOB_MODEL = re.compile(r"^\s*model\s*:\s*(.+?)\s*$", re.MULTILINE)
JOB_MAX_MODEL_LEN = re.compile(r"^\s*max-model-len\s*:\s*(\S+)", re.MULTILINE)
NIX_STORE_VER = re.compile(r"^/nix/store/([0-9a-z]{32})-[^/]+?-([0-9][^/]*)$")
# What an anchor of a record's key keeps; anything else becomes "-".
ANCHOR = re.compile(r"[^A-Za-z0-9._-]")
# The C0 controls but tab and newline, and DEL, as their Unicode control
# pictures, so that a lone carriage return cannot break a line on a page.
PICTURES = {code: 0x2400 + code for code in range(0x20) if code not in {0x09, 0x0A}}
PICTURES[0x7F] = 0x2421
# A Select Graphic Rendition sequence, ESC [ codes m, which a page draws as a
# terminal would, in the colour it sets; any other ESC shows as its picture.
SGR = re.compile(r"\x1b\[([0-9;]*)m")
# The SGR codes that set the foreground colour, "" and "0" resetting it, and
# the style.css class of each colour b4 prints; any other draws as plain text.
FOREGROUND = frozenset({"", "0", *map(str, range(30, 40)), *map(str, range(90, 98))})
COLOURS = {"31": "fail", "32": "pass", "33": "warn", "90": "none"}
# Codes that pick a colour by number: the parameters after them are its number.
EXTENDED = frozenset({"38", "48", "58"})
# The site's own files at its root, which a project must not be named, nor
# index-N.html (PAGED), nor either after another project's name and "-", as
# that project's listings are.
COMPARISONS = "comparisons"
RESERVED = frozenset(
    {
        "index.html",
        "bases.html",
        "search.html",
        "about.html",
        "settings.html",
        "stats.html",
        "style.css",
        "theme.js",
        "search.js",
        "settings.js",
        "stats.js",
        "compare.js",
    }
)
# A build's .config, beside its page.
CONFIG = "config.txt"
# The index's series per page, as sashiko's; page N > 1 is index-N.html.
PER_PAGE = 50
PAGED = re.compile(r"index-\d+\.html")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
LORE = "https://lore.kernel.org/all/"
# Where a producer publishes its own commits, by its name: its version, when
# REVISION reads it as one, links there. Any other producer's shows as text.
KDEVOPS_NG_NAME = "kdevops-ng"
KDEVOPS_NG = "https://github.com/linux-kdevops/kdevops-ng"
PRODUCER_COMMITS = {KDEVOPS_NG_NAME: f"{KDEVOPS_NG}/commit/"}
REVISION = re.compile(r"([0-9a-f]{40})(-dirty)?")
# The project, as the site names and links itself.
NAME = "kresults"
HOME = "https://github.com/linux-kdevops/kresults"
CSP = (
    "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self';"
    " base-uri 'none'; form-action 'self'"
)

# The colour tokens, light and dark. The system's preference picks one unless
# settings.html set data-theme on <html>; data-colorblind swaps the verdict
# colours for sashiko's colorblind ones (Okabe-Ito), darker on light.
LIGHT = """
  --bg: #f5f5f5; --border: #ccc; --border-light: #eee; --text: #24292f;
  --text-muted: #666; --text-dim: #999; --link: #007bff; --hover: #e0e0e0;
  --code-bg: #f6f8fa; --code-border: #d0d7de; --card-bg: #fff; --th-bg: #fafafa;
  --status-error: #0366d6; --status-inreview: #d67f05;
  --status-reviewed: #22863a; --status-failed: #d73a49;
  --tag-bg: #e0f7fa; --tag-text: #006064;
  --diff-add-bg: #e6ffec; --diff-rm-bg: #ffebe9;
  --warn-bg: #fff3cd; --warn-text: #856404;
  --lineage-bg: #f1f5f9; --lineage-text: #334155; --lineage-border: #cbd5e1;
  --series-1: #2a78d6; --series-2: #eb6834; --series-3: #1baf7a;
  --mon-0: #2563eb; --mon-1: #9333ea; --mon-2: #0d9488; --mon-3: #d97706;
  --mon-4: #16a34a; --mon-5: #e11d48; --mon-6: #ea580c; --mon-7: #4f46e5;
"""
DARK = """
  color-scheme: dark;
  --bg: #0d1117; --border: #30363d; --border-light: #21262d; --text: #c9d1d9;
  --text-muted: #8b949e; --text-dim: #6e7681; --link: #58a6ff; --hover: #21262d;
  --code-bg: #161b22; --code-border: #30363d; --card-bg: #161b22; --th-bg: #161b22;
  --status-error: #58a6ff; --status-inreview: #d29922;
  --status-reviewed: #3fb950; --status-failed: #f85149;
  --tag-bg: #032f62; --tag-text: #79c0ff;
  --diff-add-bg: rgba(46, 160, 67, .15); --diff-rm-bg: rgba(248, 81, 73, .15);
  --warn-bg: #3a2a00; --warn-text: #e5b300;
  --lineage-bg: rgba(148, 163, 184, .12); --lineage-text: #cbd5e1;
  --lineage-border: #475569;
  --series-1: #3987e5; --series-2: #d95926; --series-3: #199e70;
  --mon-0: #60a5fa; --mon-1: #c084fc; --mon-2: #2dd4bf; --mon-3: #fbbf24;
  --mon-4: #4ade80; --mon-5: #fb7185; --mon-6: #fb923c; --mon-7: #818cf8;
"""
COLORBLIND_LIGHT = """
  --status-error: #336C8B; --status-inreview: #8A5F00;
  --status-reviewed: #004D73; --status-failed: #803800;
"""
COLORBLIND_DARK = """
  --status-error: #56B4E9; --status-inreview: #E69F00;
  --status-reviewed: #0072B2; --status-failed: #D55E00;
"""
SYSTEM_DARK = "@media (prefers-color-scheme: dark)"
TOKENS = (
    f":root {{ color-scheme: light;{LIGHT}}}\n"
    f"{SYSTEM_DARK} {{ :root:not([data-theme=light]) {{{DARK}}} }}\n"
    f":root[data-theme=dark] {{{DARK}}}\n"
    f":root[data-colorblind] {{{COLORBLIND_LIGHT}}}\n"
    f"{SYSTEM_DARK} {{ :root[data-colorblind]:not([data-theme=light]) {{"
    f"{COLORBLIND_DARK}}} }}\n"
    f":root[data-colorblind][data-theme=dark] {{{COLORBLIND_DARK}}}\n"
)

CSS = """
body { font-family: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas,
  monospace; font-size: 13px; line-height: 1.4; max-width: 1200px; margin: 0 auto;
  padding: 12px 16px; background: var(--bg); color: var(--text); }
pre, code { font-family: inherit; font-size: inherit; }
.wrap > * + * { margin-top: 16px; }
header { padding-bottom: 8px; border-bottom: 1px solid var(--border-light); }
header a { font-weight: 600; color: var(--text); }
a { color: var(--link); text-decoration: none; }
a:hover { text-decoration: underline; }
h1 { font-size: 2em; margin: 0 0 16px; padding-bottom: 12px;
  border-bottom: 1px solid var(--border); overflow-wrap: anywhere; }
h2 { font-size: 1.1em; margin: 0 0 8px; }
p { margin: 0; }
.muted { color: var(--text-muted); }
.text-muted-sm { color: var(--text-muted); font-size: .85em; }
.scroll { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; }
th, td { text-align: left; padding: 6px 8px; vertical-align: top;
  border-bottom: 1px solid var(--border-light); }
th { font-weight: 600; background: var(--th-bg); }
tr:hover { background: var(--hover); }
/* A row of a table.rows is one link, as sashiko's rows are. Each cell is
   the containing block of its own cover: the main link's ::after in its
   cell, a row-cover to the same page in every other. Safari positions no
   tr, so nothing here may. The row's other links, and what names itself on
   hover, sit above the covers. */
table.rows tbody tr { cursor: pointer; }
table.rows tbody td { position: relative; }
a.row-link { color: inherit; text-decoration: none; }
a.row-link:hover { text-decoration: none; }
a.row-link::after { content: ""; position: absolute; inset: 0; }
a.row-cover { position: absolute; inset: 0; }
a.row-link:focus-visible { outline: none; }
a.row-link:focus-visible::after { outline: 2px solid var(--link);
  outline-offset: -2px; }
table.rows tbody tr:focus-within { background: var(--hover); }
table.rows a:not(.row-link, .row-cover), table.rows [title] {
  position: relative; z-index: 1; }
td.num, th.num { text-align: right; }
.tag { display: inline-block; background: var(--tag-bg); color: var(--tag-text);
  padding: 1px 4px; border-radius: 3px; font-size: .75em; margin-right: 4px;
  border: 1px solid var(--tag-bg); vertical-align: middle; }
.lists { margin-top: 2px; }
.badge { display: inline-block; font-size: .85em; padding: 0 4px;
  border-radius: 3px; border: 1px solid currentColor; white-space: nowrap; }
.pass { color: var(--status-reviewed); } .fail { color: var(--status-failed); }
.warn { color: var(--status-inreview); } .none { color: var(--text-dim); }
/* A head's run time against its base's, as text: --warn-text reads at 5.5:1
   on a light card, where --status-inreview reads at 3.0:1. */
.slower { color: var(--warn-text); } .faster { color: var(--status-reviewed); }
.error { color: var(--status-error); }
/* A queue attribute a series' kernel made otherwise than its base's. */
tr.unlike td { color: var(--warn-text); font-weight: 600; }
/* The policy allows no style attribute, so a histogram's bar is the rect
   of an SVG, stretched over its cell. */
td.bar { width: 40%; vertical-align: middle; }
svg.bar { display: block; width: 100%; height: 10px; }
progress.bar { display: block; width: 100%; height: 10px; appearance: none;
  border: 0; background: transparent; }
progress.bar::-webkit-progress-bar { background: transparent; }
progress.bar::-webkit-progress-value { background: var(--series-1); }
progress.bar::-moz-progress-bar { background: var(--series-1); }
.histograms details { margin: 4px 8px; }
.apart { display: inline-flex; flex-wrap: wrap; gap: 4px; align-items: baseline; }
.chip { display: inline-block; font-size: .85em; padding: 0 5px;
  border-radius: 3px; border: 1px solid var(--border);
  background: var(--code-bg); color: var(--text); white-space: nowrap; }
.suite { white-space: nowrap; margin-right: 8px; }
.nowrap { white-space: nowrap; }
dl { display: grid; grid-template-columns: 120px 1fr; gap: 4px 8px; margin: 0; }
dt { font-weight: 600; color: var(--text-muted); }
dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }
dl.meta { padding: 6px 8px; grid-template-columns: 125px 1fr; gap: 3px 10px;
  font-size: .85em; color: var(--text-muted); }
dl.meta .meta-row { grid-column: 1 / -1; display: grid;
  grid-template-columns: 125px 1fr; gap: 3px 10px; margin: 0 -5px;
  padding: 1px 4px; border: 1px solid transparent; border-radius: 3px; }
dl.meta .meta-row:target {
  background: color-mix(in srgb, var(--link) 12%, transparent);
  border-color: var(--link); }
dl.meta dt { font-weight: 600; color: var(--text-dim); }
dl.meta dd { color: var(--text); }
dl.meta + dl.meta { padding-top: 0; }
section > dl.meta { background: var(--card-bg);
  border: 1px solid var(--border-light); border-radius: 4px;
  margin-bottom: 4px; }
ul.tools { list-style: none; margin: 0; padding: 0; }
ul.tools li + li { margin-top: 2px; }
.sep { color: var(--text-dim); padding: 0 4px; }
details { background: var(--card-bg); border: 1px solid var(--border-light);
  border-radius: 4px; }
details details { margin: 6px 8px; }
details details > summary { background: var(--code-bg); border-radius: 3px; }
details details[open] > summary { border-bottom: 1px solid var(--border-light);
  border-radius: 3px 3px 0 0; }
/* The anchor of a record of several entries stands between two details;
   an output or a table under a details has a border or a head of its own. */
details + details, details + span:empty + details, details + pre,
details + .scroll { margin-top: 4px; }
details:target, span:empty:target + details { border-color: var(--link);
  box-shadow: 0 0 0 1px var(--link); }
details:target > summary, span:empty:target + details > summary {
  background: var(--hover); }
summary { cursor: pointer; padding: 4px 8px; display: flex; flex-wrap: wrap;
  gap: 4px 12px; align-items: baseline; }
.entry-link { color: var(--text-dim); text-decoration: none; margin-left: auto;
  padding: 0 2px; opacity: 0; }
.entry-link::after { content: "#"; }
summary:hover > .entry-link, .entry-link:focus { opacity: 1; }
.entry-link:hover, .entry-link:focus { color: var(--link); }
@media (hover: none) { .entry-link, .field-link { opacity: .6; } }
.mon-bar { display: flex; flex-wrap: wrap; gap: 4px; padding: 6px 8px;
  border-bottom: 1px solid var(--border-light); }
.mon-chip { display: inline-flex; align-items: center; gap: 2px; }
a.mon-doc { font-size: 0.78em; color: var(--text-dim); text-decoration: none;
  padding: 0 2px; line-height: 1; }
a.mon-doc:hover, a.mon-doc:focus { color: var(--link); }
[data-mon-i="0"] { --mon-c: var(--mon-0); }
[data-mon-i="1"] { --mon-c: var(--mon-1); }
[data-mon-i="2"] { --mon-c: var(--mon-2); }
[data-mon-i="3"] { --mon-c: var(--mon-3); }
[data-mon-i="4"] { --mon-c: var(--mon-4); }
[data-mon-i="5"] { --mon-c: var(--mon-5); }
[data-mon-i="6"] { --mon-c: var(--mon-6); }
[data-mon-i="7"] { --mon-c: var(--mon-7); }
button.mon-pick { font: inherit; color: var(--text); cursor: pointer; }
button.mon-pick:hover { background: var(--hover); }
.mon-scope { font-size: 0.8em; color: var(--text-dim); padding: 0 3px;
  border-radius: 2px; background: var(--hover); }
button.mon-pick.active, button.mon-pick.row-active {
  border-color: var(--mon-c, var(--link));
  background: color-mix(in srgb, var(--mon-c, var(--link)) 16%, transparent);
  font-weight: 600; }
table.metrics, table.pairs { border-collapse: separate; border-spacing: 0; }
table.metrics tbody tr { cursor: pointer; }
table.metrics tbody tr td, table.pairs tbody tr td {
  border-top: 1px solid transparent; }
table.metrics tbody tr td:first-child { border-left: 3px solid transparent; }
table.pairs tbody tr td:first-child { border-left: 1px solid transparent; }
table.metrics tbody tr td:last-child, table.pairs tbody tr td:last-child {
  border-right: 1px solid transparent; }
table.metrics tbody tr.highlighted td, table.metrics tbody tr.selected td {
  background: color-mix(in srgb, var(--mon-c, var(--link)) 11%, transparent); }
table.metrics tbody tr.highlighted td:first-child,
table.metrics tbody tr.selected td:first-child {
  border-left-color: var(--mon-c, var(--link)); }
table.metrics tbody tr:target td, table.pairs tbody tr:target td {
  background: color-mix(in srgb, var(--link) 12%, transparent);
  border-top-color: var(--link); border-bottom-color: var(--link); }
table.metrics tbody tr:target td:first-child {
  border-left: 1px solid var(--link); padding-left: 10px; }
table.pairs tbody tr:target td:first-child {
  border-left-color: var(--link); }
table.metrics tbody tr:target td:last-child,
table.pairs tbody tr:target td:last-child {
  border-right-color: var(--link); }
.field-link { color: var(--text-dim); text-decoration: none;
  margin-left: 6px; opacity: 0; }
table.metrics tbody tr:hover .field-link,
table.pairs tbody tr:hover .field-link,
.meta-row:hover .field-link,
.field-link:focus { opacity: 1; color: var(--link); }
.field-link::after { content: "#"; }
details.histograms details[data-monitor] { border-left: 3px solid transparent; }
details.histograms details[data-monitor].highlighted {
  border-left-color: var(--mon-c, var(--link)); }
details.histograms details[data-monitor].highlighted > summary {
  background: color-mix(in srgb, var(--mon-c, var(--link)) 11%, transparent); }
details details:target,
details.histograms details[data-monitor]:target,
details.histograms details[data-monitor].highlighted:target {
  border: 1px solid var(--link); box-shadow: none; }
.note { padding: 4px 8px; overflow-wrap: anywhere; }
section.report { margin: 12px 0 18px; padding: 12px 16px;
  border: 1px solid var(--border); border-radius: 6px; background: var(--bg); }
section.report[hidden] { display: none; }
section.report h2 { margin-top: 0; }
section.report h3, section.report h4,
.cmp-report-body h3, .cmp-report-body h4,
.entry-report-body h3, .entry-report-body h4 { margin: 12px 0 6px; font-size: 1em; }
.cmp-report-body h3:first-child,
.entry-report-body h3:first-child { margin-top: 2px; }
section.report p, .cmp-report-body p,
.entry-report-body p { margin: 6px 0; line-height: 1.5; }
section.report ul, .cmp-report-body ul,
.entry-report-body ul { margin: 6px 0 6px 20px; padding: 0; }
section.report li, .cmp-report-body li,
.entry-report-body li { margin: 3px 0; line-height: 1.5; }
section.report pre, .cmp-report-body pre,
.entry-report-body pre { padding: 8px 10px;
  background: var(--code-bg);
  border-radius: 4px; overflow-x: auto; font-size: 0.9em; }
section.report table, .cmp-report-body table,
.entry-report-body table { margin: 8px 0; width: 100%;
  border-collapse: collapse; }
section.report th, section.report td,
.cmp-report-body th, .cmp-report-body td,
.entry-report-body th, .entry-report-body td { padding: 4px 8px;
  border-bottom: 1px solid var(--border-light); text-align: left; }
section.report th, .cmp-report-body th,
.entry-report-body th { font-weight: 600; }
.cmp-report-body, .entry-report-body { padding: 8px 12px;
  border-top: 1px solid var(--border-light); font-size: .92em; }
.step { padding: 6px 8px; background: var(--code-bg);
  border-top: 1px solid var(--border-light);
  border-bottom: 1px solid var(--border-light); overflow-wrap: anywhere; }
.prompt { color: var(--text-dim); user-select: none; }
.code-line { padding: 6px 8px; overflow-wrap: anywhere; }
summary + .note { border-top: 1px solid var(--border-light); }
.toggle { position: absolute; opacity: 0; pointer-events: none; }
.toggles label, .toggles a { display: inline-block; padding: 0 6px; margin-right: 6px;
  border: 1px solid var(--border); border-radius: 3px; cursor: pointer; }
.toggles label:hover { background: var(--hover); }
.out { display: none; }
.toggle.series:checked ~ .out.series, .toggle.base:checked ~ .out.base {
  display: block; }
.toggle.series:checked ~ .toggles .series, .toggle.base:checked ~ .toggles .base {
  background: var(--hover); border-color: var(--link); }
.toggle.series:focus-visible ~ .toggles .series,
.toggle.base:focus-visible ~ .toggles .base { outline: 2px solid var(--link); }
pre { margin: 0; padding: 8px; background: var(--code-bg); overflow-x: auto;
  border: 1px solid var(--code-border); }
pre .added, pre .gone { display: inline-block; min-width: 100%; }
pre .added { background: var(--diff-add-bg); }
pre .gone { background: var(--diff-rm-bg); }
pre .added::before, pre .gone::before, pre .same::before, pre .skip::before {
  user-select: none; color: var(--text-muted); }
pre .added::before { content: "+ "; }
pre .gone::before { content: "- "; }
pre .same::before { content: "  "; }
pre .skip::before { content: "\\2026"; }
.controls { display: flex; gap: 8px; flex-wrap: wrap; align-items: center;
  margin-top: 8px; position: relative; z-index: 2; }
.controls input { flex: 1; min-width: 140px; max-width: 360px; padding: 4px 8px;
  font: inherit; color: var(--text); background: var(--card-bg);
  border: 1px solid var(--border); border-radius: 3px; }
.views { display: flex; gap: 8px; margin-left: auto; }
.button { display: inline-block; padding: 4px 10px; font: inherit; color: var(--text);
  background: var(--card-bg); border: 1px solid var(--border); border-radius: 3px;
  cursor: pointer; }
a.button:hover, button.button:hover { background: var(--hover);
  text-decoration: none; }
.button.active { background: var(--border); font-weight: bold; }
.button.disabled { opacity: .5; cursor: not-allowed; }
.pagination { display: flex; justify-content: center; align-items: center; gap: 8px;
  margin-top: 12px; font-size: .9em; position: relative; z-index: 2; }
footer { color: var(--text-muted); font-size: .85em;
  border-top: 1px solid var(--border-light); padding-top: 8px; }
table.fixed { table-layout: fixed; min-width: 1000px; }
table.fixed td { overflow-wrap: anywhere; }
col.subject { width: auto; }
col.author { width: 180px; } col.date { width: 110px; } col.parts { width: 50px; }
col.base { width: 200px; } col.findings { width: 300px; }
/* The bases' columns are as wide as what they hold: the commit and when it was
   recorded on one line, the builds and the producers sharing the rest. */
table.bases { min-width: 800px; }
table.bases td:not(:nth-child(2), :last-child) { white-space: nowrap; }
.versions { margin-top: 2px; }
.lineage-badge { display: inline-block; margin-right: 6px; padding: 0 7px;
  border-radius: 10px; border: 1px solid var(--lineage-border);
  background: var(--lineage-bg); color: var(--lineage-text); font-size: .75em;
  line-height: 1.6; text-decoration: none; vertical-align: middle;
  white-space: nowrap; }
a.lineage-badge:hover { border-color: var(--lineage-text); text-decoration: none; }
.lineage-badge.current { border-color: var(--lineage-text); font-weight: 600; }
.stats-container { display: flex; align-items: center; flex-wrap: wrap; gap: 12px;
  font-size: .9em; color: var(--text-muted); border-radius: 4px; padding: 8px 12px;
  margin-top: 20px; }
.stats-group { display: flex; align-items: center; gap: 6px; }
.stats-sep { width: 1px; height: 16px; background: var(--border-light);
  margin: 0 4px; }
.stats-label { font-weight: 600; color: var(--text); }
.stats-val { font-weight: bold; color: var(--text); }
.stats-sub { font-size: .85em; opacity: .7; }
.stats-link { font-weight: 500; }
.stat-card-grid { display: grid; gap: 16px;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); }
.stat-card { background: var(--card-bg); border: 1px solid var(--border);
  padding: 12px; border-radius: 4px; }
.stat-card h3 { margin: 0 0 8px; font-size: .9em; text-transform: uppercase;
  color: var(--text-muted); letter-spacing: .5px; }
.stat-card .value { font-size: 1.8em; font-weight: bold; }
.chart-card { background: var(--card-bg); border: 1px solid var(--border-light);
  border-radius: 4px; padding: 12px; }
svg.chart { display: block; width: 100%; height: auto; }
svg.chart text { fill: var(--text-muted); font-size: 11px; font-family: inherit; }
svg.chart text.label { fill: var(--text); }
svg.chart .grid { stroke: var(--border-light); stroke-width: 1; }
svg.chart .axis { stroke: var(--border); stroke-width: 1; }
svg.chart .ring { stroke: var(--card-bg); stroke-width: 2; }
svg.chart .hit { fill: transparent; }
svg.chart a.mark { cursor: pointer; }
svg.chart a.mark:focus-visible { outline: 2px solid var(--link); }
svg.chart .marks:hover a.mark:not(:hover) { opacity: .35; }
.s1 { fill: var(--series-1); } .s2 { fill: var(--series-2); }
.s3 { fill: var(--series-3); }
.o-introduced { fill: var(--status-failed); } .o-clean { fill: var(--status-reviewed); }
.o-unapplied { fill: var(--text-dim); } .o-fetched { fill: var(--border); }
.legend { display: flex; flex-wrap: wrap; gap: 4px 16px; margin: 0 0 8px;
  padding: 0; list-style: none; color: var(--text-muted); font-size: .9em; }
.legend svg { width: 10px; height: 10px; margin-right: 6px; vertical-align: -1px; }
.table-view { margin-top: 8px; border: none; background: none; }
.table-view summary { padding: 0; color: var(--text-muted); }
.chart-tip { position: fixed; z-index: 3; pointer-events: none; padding: 4px 8px;
  background: var(--card-bg); color: var(--text); border: 1px solid var(--border);
  border-radius: 4px; font-size: .9em; white-space: pre; }
.settings { display: grid; grid-template-columns: max-content max-content;
  gap: 12px 24px; align-items: center; }
/* About and Settings open as sashiko's modals, as popovers. A browser
   without them keeps the .modal hidden and, by @supports, the link to the
   page in place of the button; with no CSS, the button stays hidden. */
button.stats-link { padding: 0; font: inherit; color: var(--link);
  background: none; border: none; cursor: pointer; }
button.stats-link:hover { text-decoration: underline; }
@supports selector(:popover-open) {
  button.stats-link[hidden] { display: inline; }
  a.stats-link.page { display: none; }
}
.modal { display: none; }
.modal:popover-open { display: block; position: fixed; inset: 0; margin: auto;
  max-width: 600px; width: 90%; height: fit-content; max-height: 90vh;
  overflow-y: auto; padding: 32px; border-radius: 8px; color: var(--text);
  background: var(--bg); border: 1px solid var(--border-light);
  box-shadow: 0 4px 12px rgba(0, 0, 0, .15); }
.modal::backdrop { background: rgba(0, 0, 0, .5); }
.stack > * + * { margin-top: 12px; }
.modal-title { margin: 0; font-size: 1.4em; padding-bottom: 12px;
  border-bottom: 1px solid var(--border); }
.modal-close { position: absolute; top: 16px; right: 16px; padding: 4px;
  font: inherit; font-size: 1.5em; line-height: 1; color: var(--text-muted);
  background: none; border: none; cursor: pointer; }
.modal-close:hover { color: var(--text); }
.github { text-align: center; margin-top: 24px; }
.github a { display: inline-flex; align-items: center; gap: 8px; font-weight: bold;
  color: var(--text); padding: 8px 16px; border: 1px solid var(--border);
  border-radius: 6px; background: var(--card-bg);
  box-shadow: 0 1px 2px rgba(0, 0, 0, .05); }
.github a:hover { background: var(--hover); text-decoration: none; }
.github svg { width: 20px; height: 20px; fill: currentColor; }
.compare-actions { display: flex; flex-wrap: wrap; align-items: center;
  gap: 8px; margin: 6px 0 8px; }
.compare-btn { padding: 3px 9px; font: inherit; font-size: .85em;
  color: var(--text); background: var(--card-bg);
  border: 1px solid var(--border); border-radius: 4px; cursor: pointer; }
.compare-btn:hover { background: var(--hover); }
.compare-btn:focus-visible, .cmp-filter:focus-visible {
  outline: 2px solid var(--link); outline-offset: 2px; }
.compare-btn.pinned { border-color: var(--link); color: var(--link);
  font-weight: 600; }
body.has-compare-bar { padding-bottom: 64px; }
#compare-bar { position: fixed; left: 0; right: 0; bottom: 0; z-index: 40;
  display: flex; flex-wrap: wrap; align-items: center; gap: 10px;
  padding: 8px 16px; background: var(--card-bg); color: var(--text);
  border-top: 2px solid var(--link); box-shadow: 0 -2px 8px rgba(0,0,0,.12);
  font-size: .9em; overflow-wrap: anywhere; }
#compare-bar[hidden] { display: none; }
#compare-panel { width: min(94vw, 1100px); max-height: 88vh;
  margin: auto; padding: 18px 20px; border-radius: 8px;
  background: var(--bg); color: var(--text);
  border: 1px solid var(--border-light);
  box-shadow: 0 8px 28px rgba(0, 0, 0, .28); overflow-y: auto; }
#compare-panel::backdrop { background: rgba(0, 0, 0, .5); }
.cmp-head { display: flex; flex-wrap: wrap; align-items: center;
  justify-content: space-between; gap: 8px; padding-bottom: 10px;
  border-bottom: 1px solid var(--border); margin-bottom: 12px; }
.cmp-head h2 { margin: 0; font-size: 1.15em; }
.cmp-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.cmp-filter { padding: 4px 8px; font: inherit; font-size: .88em;
  min-width: 220px; color: var(--text); background: var(--card-bg);
  border: 1px solid var(--border); border-radius: 4px; }
.cmp-good { color: var(--status-reviewed); font-weight: 600; }
.cmp-bad { color: var(--status-failed); font-weight: 600; }
.cmp-sub { margin: 14px 0 6px; font-size: 1em; }
.cmp-chips { display: flex; flex-wrap: wrap; gap: 6px; padding: 6px 8px;
  border-bottom: 1px solid var(--border-light); }
.cmp-chip { display: inline-flex; align-items: center; gap: 5px;
  padding: 2px 8px; font: inherit; font-size: .82em; color: var(--text);
  background: var(--card-bg); border: 1px solid var(--border);
  border-radius: 4px; cursor: pointer; }
.cmp-chip:hover { background: var(--hover); }
.cmp-chip:focus-visible { outline: 2px solid var(--link); outline-offset: 2px; }
.cmp-chip.active { border-color: var(--link); color: var(--text);
  background: color-mix(in srgb, var(--link) 16%, transparent);
  font-weight: 600; }
.cmp-chip-scope { font-size: .85em; color: var(--text-muted); }
.cmp-details { margin-top: 12px; }
.cmp-details > summary { display: list-item; cursor: pointer; font-weight: 600; }
.cmp-details > summary:focus-visible { outline: 2px solid var(--link);
  outline-offset: -2px; }
.cmp-hist-list { padding: 8px; display: flex; flex-direction: column; gap: 6px; }
.cmp-hist { border: 1px solid var(--border-light); border-radius: 4px;
  background: var(--bg); }
.cmp-hist > summary { display: list-item; cursor: pointer; padding: 6px 10px;
  font-size: .9em; }
.cmp-hist > summary:focus-visible { outline: 2px solid var(--link);
  outline-offset: -2px; }
.cmp-cards { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px; margin-bottom: 12px; }
@media (max-width: 680px) { .cmp-cards { grid-template-columns: 1fr; } }
.cmp-card { padding: 10px 12px; border: 1px solid var(--border-light);
  border-radius: 6px; background: var(--card-bg); min-width: 0; }
.cmp-card-top { display: flex; flex-wrap: wrap; align-items: center;
  gap: 6px; margin-bottom: 6px; }
.cmp-card-meta { display: flex; flex-wrap: wrap; align-items: center;
  gap: 6px; margin-bottom: 6px; }
.cmp-tag { display: inline-block; padding: 1px 7px; border-radius: 4px;
  font-size: .8em; font-weight: 700; border: 1px solid var(--link);
  color: var(--text);
  background: color-mix(in srgb, var(--link) 14%, transparent); }
.cmp-card-title-row { margin-bottom: 6px; }
.cmp-card-title { font-weight: 600; font-size: .95em;
  overflow-wrap: anywhere; }
.cmp-card-sub { font-size: .82em; color: var(--text-muted);
  overflow-wrap: anywhere; }
.cmp-cat th { background: var(--code-bg); color: var(--text-muted);
  font-size: .82em; text-transform: uppercase; letter-spacing: .04em;
  padding: 5px 8px; text-align: left; }
.study-runs { display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 10px; margin: 12px 0 16px; }
.study-card-actions { display: flex; flex-wrap: wrap; align-items: center;
  gap: 8px; margin-top: 6px; font-size: .85em; }
.study-matrix th, .study-matrix td { padding: 5px 8px;
  border-bottom: 1px solid var(--border-light); white-space: nowrap; }
.study-matrix th:first-child, .study-matrix td:first-child {
  text-align: left; }
.study-matrix th:not(:first-child), .study-matrix td:not(:first-child) {
  text-align: right; font-variant-numeric: tabular-nums; }
.study-delta { display: block; font-size: .82em; }
.study-hist { border: 1px solid var(--border-light); border-radius: 6px;
  background: var(--card-bg); padding: 10px 12px; margin: 10px 0; }
.study-hist h3 { margin: 0 0 8px; font-size: .95em; }
.study-hist-legend { display: flex; flex-wrap: wrap; gap: 6px 12px;
  margin: 0 0 10px; font-size: .82em; }
.study-hist-leg { display: inline-flex; align-items: center; gap: 5px; }
.study-hist-swatch { width: 10px; height: 10px; border-radius: 2px;
  background: var(--mon-c); display: inline-block; flex: 0 0 auto; }
.study-hist-rows { display: grid; grid-template-columns: minmax(140px, 240px) 1fr auto;
  gap: 6px 10px; align-items: center; margin-bottom: 8px; }
.study-hist-label { font-size: .85em; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; }
svg.study-hist-bar { display: block; width: 100%; height: 18px; border-radius: 3px;
  background: var(--code-bg); border: 1px solid var(--border-light); }
.study-hist-seg { fill: var(--mon-c); }
[data-hist-tier="1"] { opacity: .62; }
[data-hist-tier="2"] { opacity: .38; }
.study-hist-total { font-size: .82em; color: var(--text-muted);
  font-variant-numeric: tabular-nums; text-align: right; white-space: nowrap; }
@media (max-width: 680px) {
  .study-hist-rows { grid-template-columns: 1fr auto; }
  .study-hist-label { grid-column: 1 / -1; }
}
.study-list { list-style: none; padding: 0; margin: 12px 0;
  display: grid; gap: 10px; }
.study-item { padding: 12px 14px; border: 1px solid var(--border-light);
  border-radius: 6px; background: var(--card-bg); }
.study-item-head { display: flex; flex-wrap: wrap; align-items: baseline;
  gap: 8px; margin-bottom: 4px; }
.study-item-title { font-weight: 600; font-size: 1.02em; }
"""
STYLE = TOKENS + CSS
STYLE_HASH = hashlib.sha256(STYLE.encode()).hexdigest()[:8]

COMPARE = """\
(() => {
  const KEY = "kresults.compareA";
  function safePath(p) {
    if (
      typeof p !== "string" ||
      location.protocol === "file:" ||
      !p.startsWith("/") ||
      p.startsWith("//") ||
      /[\\x00-\\x1f\\x7f?#\\\\]/.test(p)
    ) {
      return false;
    }
    if (location.origin && location.origin !== "null") {
      try {
        return new URL(p, location.origin).origin === location.origin;
      } catch {
        return false;
      }
    }
    return true;
  }
  const local = new Map();
  for (const script of document.querySelectorAll("script.compare-data")) {
    try {
      const data = JSON.parse(script.textContent || "{}");
      if (data && typeof data.id === "string" && typeof data.page === "string") {
        if (safePath(location.pathname)) data.path = location.pathname;
        local.set(data.id, data);
      }
    } catch {}
  }

  function validItem(x) {
    return (
      typeof x === "object" &&
      x !== null &&
      typeof x.id === "string" &&
      typeof x.label === "string" &&
      typeof x.page === "string"
    );
  }
  function loadA() {
    try {
      const raw = localStorage.getItem(KEY);
      const obj = raw ? JSON.parse(raw) : null;
      return validItem(obj) ? obj : null;
    } catch { return null; }
  }
  function saveA(item) {
    try {
      if (item) localStorage.setItem(KEY, JSON.stringify(item));
      else localStorage.removeItem(KEY);
    } catch {
      if (item && item.histograms) {
        try {
          const slim = Object.assign({}, item, { histogramsDropped: true });
          delete slim.histograms;
          localStorage.setItem(KEY, JSON.stringify(slim));
        } catch {}
      }
    }
  }
  function isLocal(x) {
    return !!(x && local.has(x.id) && local.get(x.id).page === x.page);
  }

  const REPORT_TAGS = new Set([
    "DIV", "H3", "H4", "H5", "H6", "P", "UL", "OL", "LI", "TABLE", "THEAD",
    "TBODY", "TR", "TH", "TD", "CODE", "PRE", "STRONG", "EM", "A",
    "BLOCKQUOTE", "HR", "BR", "SPAN",
  ]);
  const reportCache = new Map();
  const reportPending = new Map();

  function safeReportHref(href, basePath) {
    if (typeof href !== "string") return "";
    const trimmed = href.trim();
    if (!trimmed) return "";
    if (trimmed.startsWith("#")) {
      const frag = trimmed.slice(1);
      if (/[\\x00-\\x1f\\x7f\\\\]/.test(frag)) return "";
      if (!basePath || basePath === location.pathname) return trimmed;
      return safePath(basePath) ? basePath + trimmed : "";
    }
    if (trimmed.startsWith("https://") || trimmed.startsWith("http://")) {
      try {
        const u = new URL(trimmed);
        return u.protocol === "https:" || u.protocol === "http:" ? u.href : "";
      } catch {
        return "";
      }
    }
    if (trimmed.startsWith("./") || trimmed.startsWith("../")) {
      if (
        !basePath ||
        !safePath(basePath) ||
        !location.origin ||
        location.origin === "null"
      ) {
        return "";
      }
      try {
        const u = new URL(trimmed, new URL(basePath, location.origin));
        if (u.origin !== location.origin || !safePath(u.pathname)) return "";
        const frag = u.hash ? u.hash.slice(1) : "";
        if (/[\\x00-\\x1f\\x7f\\\\]/.test(frag)) return "";
        return u.pathname + u.hash;
      } catch {
        return "";
      }
    }
    if (safePath(trimmed)) return trimmed;
    const hashIdx = trimmed.indexOf("#");
    if (hashIdx > 0 && safePath(trimmed.slice(0, hashIdx))) {
      const frag = trimmed.slice(hashIdx + 1);
      if (!/[\\x00-\\x1f\\x7f\\\\]/.test(frag)) return trimmed;
    }
    return "";
  }

  function cloneReportNode(node, basePath, bindEvents) {
    if (node.nodeType === Node.TEXT_NODE) {
      return document.createTextNode(node.textContent || "");
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return null;
    const tag = node.tagName;
    if (!REPORT_TAGS.has(tag)) return null;
    const copy = document.createElement(tag.toLowerCase());
    if (tag === "DIV" && node.classList && node.classList.contains("scroll")) {
      copy.className = "scroll";
    }
    if (tag === "A") {
      const href = safeReportHref(node.getAttribute("href"), basePath);
      if (href) {
        copy.setAttribute("href", href);
        if (href.startsWith("http://") || href.startsWith("https://")) {
          copy.setAttribute("rel", "noopener");
        } else if (bindEvents && href.startsWith("#")) {
          copy.addEventListener("click", () => panel.close("jump"));
        }
      }
    }
    for (const child of node.childNodes) {
      const c = cloneReportNode(child, basePath, bindEvents);
      if (c) copy.appendChild(c);
    }
    return copy;
  }

  function extractReport(doc, basePath) {
    const sec = doc.getElementById("report");
    if (!sec) return null;
    const scopes = (sec.getAttribute("data-report-scope") || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const h3 = sec.querySelector("h3");
    const title = h3 && h3.textContent ? h3.textContent.trim() : "";
    const nodes = [];
    for (const child of sec.children) {
      if (child.tagName === "H2") continue;
      const cloned = cloneReportNode(child, basePath, false);
      if (cloned) nodes.push(cloned);
    }
    if (!nodes.length) return null;
    return { title, scopes, basePath, nodes };
  }

  function reportMatchesItem(rep, item) {
    if (!rep || !item) return false;
    if (!rep.scopes.length) return true;
    const label = item.label || "";
    return rep.scopes.some((p) => label === p || label.startsWith(p + "/"));
  }

  const localReport = extractReport(document, location.pathname);
  if (safePath(location.pathname)) {
    reportCache.set(location.pathname, localReport);
  }

  function getCachedReport(item) {
    if (!item) return null;
    if (isLocal(item)) return localReport;
    return safePath(item.path) && reportCache.has(item.path)
      ? reportCache.get(item.path)
      : null;
  }

  function fetchHtmlDoc(path) {
    if (!safePath(path)) return Promise.resolve(null);
    return fetch(path, { credentials: "same-origin" })
      .then((res) => {
        if (!res.ok) return "";
        const ct = res.headers.get("content-type") || "";
        if (!ct.includes("text/html")) return "";
        if (
          res.url &&
          location.origin !== "null" &&
          new URL(res.url).origin !== location.origin
        ) {
          return "";
        }
        return res.text();
      })
      .then((html) => {
        if (!html) return null;
        const doc = new DOMParser().parseFromString(html, "text/html");
        if (!reportCache.has(path)) {
          reportCache.set(path, extractReport(doc, path));
        }
        return doc;
      })
      .catch(() => null);
  }

  function fetchReport(path) {
    if (!safePath(path)) return Promise.resolve(null);
    if (reportCache.has(path)) return Promise.resolve(reportCache.get(path));
    if (reportPending.has(path)) return reportPending.get(path);
    const req = fetchHtmlDoc(path).then(() => {
      reportPending.delete(path);
      return reportCache.get(path) || null;
    });
    reportPending.set(path, req);
    return req;
  }

  let pinnedA = loadA();
  if (isLocal(pinnedA)) pinnedA = local.get(pinnedA.id);
  let currentB = null;
  let lastTrigger = null;
  const compareParam = new URLSearchParams(location.search).get("compare");
  if (!local.size && !pinnedA && !compareParam) return;

  function isNum(v) {
    return typeof v === "number" && Number.isFinite(v);
  }

  function fmtVal(val, unit, isDiff) {
    if (!isNum(val)) return "—";
    if (unit === "B") {
      const abs = Math.abs(val);
      const units = [
        [1024 ** 4, "TiB"],
        [1024 ** 3, "GiB"],
        [1024 ** 2, "MiB"],
        [1024, "KiB"],
      ];
      for (const [s, u] of units) if (abs >= s) return (val / s).toFixed(1) + " " + u;
      return Math.round(val) + " B";
    }
    if (unit === "ns") {
      const abs = Math.abs(val);
      if (abs >= 1e9) return (val / 1e9).toFixed(3) + " s";
      if (abs >= 1e6) return (val / 1e6).toFixed(2) + " ms";
      if (abs >= 1e3) return (val / 1e3).toFixed(1) + " µs";
      return Math.round(val) + " ns";
    }
    if (unit === "K") {
      if (isDiff) {
        const k = (Number.isInteger(val) ? val : Number(val.toFixed(1))) + 0;
        return k + " K";
      }
      return Math.round(val) + " K (" + Math.round(val - 273.15) + " °C)";
    }
    if (unit === "C") {
      const c = (Number.isInteger(val) ? val : Number(val.toFixed(1))) + 0;
      return c + " °C";
    }
    if (unit === "count") {
      const n = (Number.isInteger(val) ? val : Number(val.toFixed(1))) + 0;
      return n.toLocaleString("en-US");
    }
    if (unit === "%") {
      const p = (Number(val.toFixed(1)) + 0).toFixed(1);
      return p + (isDiff ? " pp" : "%");
    }
    if (val === 0) return unit ? "0 " + unit : "0";
    const num = Math.abs(val) >= 100
      ? Number(val).toFixed(2)
      : Number(val).toPrecision(4);
    return unit ? num + " " + unit : num;
  }

  function fmtDelta(a, b, unit) {
    if (!isNum(a) || !isNum(b)) return "—";
    const diff = b - a;
    if (diff === 0) return "0";
    const mag = fmtVal(Math.abs(diff), unit, true);
    const absTxt = /^0(\\.0+)?(\\s|$)/.test(mag)
      ? mag
      : (diff > 0 ? "+" : "-") + mag;
    if (a !== 0) {
      const pct = Math.round((diff / Math.abs(a)) * 1000) / 10 + 0;
      const pctTxt = pct === 0 ? "0.0%" : (pct > 0 ? "+" : "") + pct.toFixed(1) + "%";
      return pctTxt + " (" + absTxt + ")";
    }
    return absTxt;
  }

  function deltaClass(a, b, better) {
    if (!isNum(a) || !isNum(b) || !better || a === b) return "";
    if (a !== 0 && Math.abs((b - a) / Math.abs(a)) < 0.001) return "";
    const improved = better === "higher" ? b > a : b < a;
    return improved ? "cmp-good" : "cmp-bad";
  }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  const bar = el("div");
  bar.id = "compare-bar";
  bar.hidden = true;
  document.body.appendChild(bar);

  const panel = el("dialog");
  panel.id = "compare-panel";
  panel.setAttribute("aria-label", "A/B comparison");
  panel.addEventListener("click", (ev) => {
    if (ev.target === panel) panel.close();
  });
  panel.addEventListener("close", () => {
    const rv = panel.returnValue;
    panel.returnValue = "";
    if (rv !== "jump" && lastTrigger && document.contains(lastTrigger)) {
      lastTrigger.focus();
    }
  });
  document.body.appendChild(panel);

  function renderPanel(focusSwap, state) {
    if (!pinnedA || !currentB) {
      if (panel.open) panel.close();
      return;
    }
    const prev = state || {};
    panel.textContent = "";
    const head = el("div", "cmp-head");
    head.appendChild(el("h2", "", "A/B comparison"));
    const tools = el("div", "cmp-tools");
    const filter = el("input", "cmp-filter");
    filter.type = "search";
    filter.placeholder = "Filter metrics & histograms…";
    filter.setAttribute("aria-label", "Filter metrics and histograms");
    if (prev.q) filter.value = prev.q;
    let showAllCfg = !!prev.showAllCfg;
    let changedOnly = !!prev.changedOnly;
    let sortByDelta = !!prev.sortByDelta;
    let activeMon = prev.activeMon || "";
    let activeHistMon = prev.activeHistMon || "";
    let cfgDetails = null;
    let monDetails = null;
    let histDetails = null;
    const reportDetailsMap = new Map();

    const changedBtn = el("button", "compare-btn", "Changed only");
    changedBtn.type = "button";
    changedBtn.classList.toggle("pinned", changedOnly);
    changedBtn.setAttribute("aria-pressed", String(changedOnly));
    const sortBtn = el("button", "compare-btn", "Sort by |Δ%|");
    sortBtn.type = "button";
    sortBtn.setAttribute("aria-label", "Sort by absolute percent change");
    sortBtn.classList.toggle("pinned", sortByDelta);
    sortBtn.setAttribute("aria-pressed", String(sortByDelta));

    const swapBtn = el("button", "compare-btn", "Swap A ↔ B");
    swapBtn.type = "button";
    swapBtn.addEventListener("click", () => {
      const reportOpen = {};
      for (const [k, det] of reportDetailsMap.entries()) {
        reportOpen[k] = det.open;
      }
      const saved = {
        q: filter.value,
        showAllCfg,
        changedOnly,
        sortByDelta,
        activeMon,
        activeHistMon,
        cfgOpen: cfgDetails ? cfgDetails.open : true,
        monOpen: monDetails ? monDetails.open : false,
        histOpen: histDetails ? histDetails.open : false,
        reportOpen,
      };
      const tmp = pinnedA;
      pinnedA = currentB;
      currentB = tmp;
      saveA(pinnedA);
      syncUI();
      renderPanel(true, saved);
    });
    tools.appendChild(filter);
    tools.appendChild(changedBtn);
    tools.appendChild(sortBtn);
    tools.appendChild(swapBtn);
    function specFor(item) {
      if (isLocal(item)) return item.id;
      if (safePath(item.path)) return item.path + "#" + item.id;
      return "";
    }
    const specA = specFor(pinnedA);
    const specB = specFor(currentB);
    if (specA && specB) {
      const copyBtn = el("button", "compare-btn", "Copy link");
      copyBtn.type = "button";
      copyBtn.addEventListener("click", () => {
        const u = new URL(location.href);
        u.hash = "";
        u.searchParams.set("compare", specA + "," + specB);
        const clip = navigator.clipboard;
        if (!clip || !clip.writeText) {
          copyBtn.textContent = "Copy unsupported";
          return;
        }
        clip.writeText(u.toString()).then(
          () => {
            copyBtn.textContent = "Copied";
            setTimeout(() => { copyBtn.textContent = "Copy link"; }, 1200);
          },
          () => { copyBtn.textContent = "Copy failed"; }
        );
      });
      tools.appendChild(copyBtn);
    }
    const closeBtn = el("button", "compare-btn", "Close");
    closeBtn.type = "button";
    closeBtn.addEventListener("click", () => panel.close());
    tools.appendChild(closeBtn);
    head.appendChild(tools);
    panel.appendChild(head);

    function makeChip(k, v) {
      const chip = el("span", "chip");
      chip.appendChild(el("span", "muted", k));
      chip.appendChild(document.createTextNode(" " + v));
      return chip;
    }

    function makeCard(tag, item) {
      const card = el("div", "cmp-card");
      const cfg = item.config || {};
      const top = el("div", "cmp-card-top");
      top.appendChild(el("span", "cmp-tag", tag));
      if (Object.hasOwn(cfg, "status") && cfg.status) {
        const kind =
          cfg.status === "pass"
            ? "pass"
            : cfg.status === "fail" || cfg.status === "error"
              ? "fail"
              : "skip";
        top.appendChild(el("span", "badge " + kind, cfg.status));
      }
      if (item.took) top.appendChild(el("span", "muted", item.took));
      card.appendChild(top);

      const titleRow = el("div", "cmp-card-title-row");
      if (isLocal(item)) {
        const link = el("a", "mono cmp-card-title", item.label);
        link.href = "#" + item.id;
        link.setAttribute("aria-label", tag + ": " + item.label);
        link.addEventListener("click", () => panel.close("jump"));
        titleRow.appendChild(link);
      } else if (safePath(item.path)) {
        const link = el("a", "mono cmp-card-title", item.label);
        link.href = item.path + "#" + item.id;
        link.setAttribute("aria-label", tag + ": " + item.label);
        titleRow.appendChild(link);
      } else {
        titleRow.appendChild(el("span", "mono cmp-card-title", item.label));
      }
      card.appendChild(titleRow);

      const meta = el("div", "cmp-card-meta");
      if (Object.hasOwn(cfg, "model") && cfg.model) {
        meta.appendChild(makeChip("model", cfg.model));
      }
      if (Object.hasOwn(cfg, "device.model") && cfg["device.model"]) {
        meta.appendChild(makeChip("device", cfg["device.model"]));
      }
      if (
        Object.hasOwn(cfg, "queue.logical_block_size") &&
        cfg["queue.logical_block_size"]
      ) {
        meta.appendChild(makeChip("LBS", cfg["queue.logical_block_size"] + " B"));
      }
      if (Object.hasOwn(cfg, "shape") && cfg.shape) {
        meta.appendChild(makeChip("shape", cfg.shape));
      }
      if (meta.childNodes.length) card.appendChild(meta);

      card.appendChild(el("div", "mono cmp-card-sub", item.page));
      return card;
    }

    const cards = el("div", "cmp-cards");
    cards.appendChild(makeCard("A", pinnedA));
    cards.appendChild(makeCard("B", currentB));
    panel.appendChild(cards);

    const reportsBox = el("div", "cmp-reports");
    panel.appendChild(reportsBox);
    const prevReportOpen = Object.assign(
      Object.create(null),
      prev.reportOpen || {}
    );
    const activeA = pinnedA;
    const activeB = currentB;

    function fillReports() {
      for (const [k, det] of reportDetailsMap.entries()) {
        prevReportOpen[k] = det.open;
      }
      reportsBox.textContent = "";
      reportDetailsMap.clear();
      const repA = getCachedReport(activeA);
      const repB = getCachedReport(activeB);
      const matchA = reportMatchesItem(repA, activeA);
      const matchB = reportMatchesItem(repB, activeB);
      const samePage = !!(
        (isLocal(activeA) && isLocal(activeB)) ||
        (activeA.path && activeB.path && activeA.path === activeB.path)
      );
      const list = [];
      if (samePage) {
        const rep = repA || repB;
        if (rep && (matchA || matchB)) {
          list.push({
            key: "both",
            heading: rep.title ? "Report: " + rep.title : "Report",
            rep,
          });
        }
      } else {
        if (matchA) {
          list.push({
            key: "A",
            heading: repA.title ? "Report (A): " + repA.title : "Report (A)",
            rep: repA,
          });
        }
        if (matchB) {
          list.push({
            key: "B",
            heading: repB.title ? "Report (B): " + repB.title : "Report (B)",
            rep: repB,
          });
        }
      }
      for (const item of list) {
        const stateKey = item.rep.basePath || item.key;
        const det = el("details", "cmp-details cmp-report");
        det.open = !!prevReportOpen[stateKey];
        det.appendChild(el("summary", "", item.heading));
        const body = el("div", "cmp-report-body");
        for (const n of item.rep.nodes) {
          const cloned = cloneReportNode(n, item.rep.basePath, true);
          if (cloned) body.appendChild(cloned);
        }
        det.appendChild(body);
        reportsBox.appendChild(det);
        reportDetailsMap.set(stateKey, det);
      }
    }

    fillReports();
    const missingPaths = [];
    for (const it of [activeA, activeB]) {
      if (
        it &&
        !isLocal(it) &&
        safePath(it.path) &&
        !reportCache.has(it.path) &&
        !missingPaths.includes(it.path)
      ) {
        missingPaths.push(it.path);
      }
    }
    if (missingPaths.length) {
      Promise.all(missingPaths.map(fetchReport)).then(() => {
        if (pinnedA === activeA && currentB === activeB && panel.open) {
          fillReports();
        }
      });
    }

    cfgDetails = el("details", "cmp-details");
    cfgDetails.open = prev.cfgOpen !== undefined ? prev.cfgOpen : true;
    const cfgSum = el("summary", "", "What changed between A and B");
    cfgDetails.appendChild(cfgSum);
    const cfgBar = el("div", "cmp-chips");
    const cfgToggle = el(
      "button",
      "compare-btn",
      showAllCfg ? "Hide unchanged" : "Show unchanged"
    );
    cfgToggle.type = "button";
    cfgToggle.setAttribute("aria-pressed", String(showAllCfg));
    cfgBar.appendChild(cfgToggle);
    cfgDetails.appendChild(cfgBar);

    const cfgWrap = el("div", "scroll");
    const cfgTable = el("table", "pairs");
    const cfgThead = el("thead");
    const cfgHr = el("tr");
    for (const h of ["Field", "A", "B"]) cfgHr.appendChild(el("th", "", h));
    cfgThead.appendChild(cfgHr);
    cfgTable.appendChild(cfgThead);
    const cfgBody = el("tbody");
    cfgTable.appendChild(cfgBody);
    cfgWrap.appendChild(cfgTable);
    cfgDetails.appendChild(cfgWrap);
    panel.appendChild(cfgDetails);

    const cfgA = pinnedA.config || {};
    const cfgB = currentB.config || {};
    const cfgKeys = Array.from(
      new Set([...Object.keys(cfgA), ...Object.keys(cfgB)])
    ).sort();
    const CFG_GROUPS = [
      [
        "Kernel & Build",
        (k) => ["project", "commit", "build", "config", "status", "exit"].includes(k),
      ],
      [
        "Workload & Tools",
        (k) =>
          ["command", "model", "job", "shape"].includes(k) ||
          k.startsWith("env.") ||
          k.startsWith("tool."),
      ],
      [
        "Device, PCIe, NVMe & Queue",
        (k) =>
          k.startsWith("device.") ||
          k.startsWith("pcie.") ||
          k.startsWith("nvme.") ||
          k.startsWith("queue."),
      ],
      ["Machine & Memory", (k) => k.startsWith("machine.") || k.startsWith("mm.")],
    ];
    function cfgGroupOf(k) {
      for (const [label, fn] of CFG_GROUPS) if (fn(k)) return label;
      return "Other";
    }
    function fillCfg() {
      cfgBody.textContent = "";
      let diffCount = 0;
      const byGroup = new Map();
      for (const k of cfgKeys) {
        const va = Object.hasOwn(cfgA, k) ? cfgA[k] : "";
        const vb = Object.hasOwn(cfgB, k) ? cfgB[k] : "";
        if (va !== vb) diffCount++;
        if (!showAllCfg && va === vb) continue;
        const g = cfgGroupOf(k);
        if (!byGroup.has(g)) byGroup.set(g, []);
        byGroup.get(g).push([k, va, vb]);
      }
      const word = diffCount === 1 ? "difference" : "differences";
      cfgSum.textContent =
        "What changed between A and B (" + diffCount + " " + word + ")";
      let shown = 0;
      const order = [...CFG_GROUPS.map((x) => x[0]), "Other"];
      for (const g of order) {
        const rows = byGroup.get(g);
        if (!rows || !rows.length) continue;
        const hdr = el("tr", "cmp-cat");
        const th = el("th", "", g);
        th.colSpan = 3;
        hdr.appendChild(th);
        cfgBody.appendChild(hdr);
        for (const [k, va, vb] of rows) {
          const tr = el("tr");
          tr.appendChild(el("td", "mono", k));
          tr.appendChild(el("td", "mono", String(va || "—")));
          tr.appendChild(el("td", "mono", String(vb || "—")));
          cfgBody.appendChild(tr);
          shown++;
        }
      }
      if (!shown) {
        const tr = el("tr");
        const td = el("td", "text-muted-sm", "No configuration differences recorded.");
        td.colSpan = 3;
        tr.appendChild(td);
        cfgBody.appendChild(tr);
      }
    }
    cfgToggle.addEventListener("click", () => {
      showAllCfg = !showAllCfg;
      cfgToggle.textContent = showAllCfg ? "Hide unchanged" : "Show unchanged";
      cfgToggle.setAttribute("aria-pressed", String(showAllCfg));
      fillCfg();
    });
    fillCfg();

    const mA = pinnedA.metrics || {};
    const mB = currentB.metrics || {};
    const scopesA = pinnedA.scopes || {};
    const scopesB = currentB.scopes || {};
    function scopeOf(mon) {
      const sA = Object.hasOwn(scopesA, mon) ? scopesA[mon] : "";
      const sB = Object.hasOwn(scopesB, mon) ? scopesB[mon] : "";
      if (sA && sB && sA !== sB) return sA + " vs " + sB;
      return sA || sB;
    }
    const allKeys = Array.from(
      new Set([...Object.keys(mA), ...Object.keys(mB)])
    );
    function monOf(k) {
      const a = Object.hasOwn(mA, k) ? mA[k] : null;
      const b = Object.hasOwn(mB, k) ? mB[k] : null;
      return (b && b.monitor) || (a && a.monitor) || "";
    }
    const suiteKeys = allKeys.filter((k) => !monOf(k));
    const monKeys = allKeys.filter((k) => !!monOf(k));

    function makeMetricTable() {
      const wrap = el("div", "scroll");
      const table = el("table", "pairs cmp-metrics");
      const thead = el("thead");
      const hr = el("tr");
      for (const h of ["Metric", "A", "B", "Delta"]) {
        hr.appendChild(el("th", "", h));
      }
      thead.appendChild(hr);
      table.appendChild(thead);
      const tbody = el("tbody");
      table.appendChild(tbody);
      wrap.appendChild(table);
      return { wrap, tbody };
    }

    function fillTable(tbody, keys, emptyMsg) {
      tbody.textContent = "";
      let shown = 0;
      for (const k of keys) {
        const a = Object.hasOwn(mA, k) ? mA[k] : null;
        const b = Object.hasOwn(mB, k) ? mB[k] : null;
        const unit = (b && b.unit) || (a && a.unit) || "";
        const better = (b && b.better) || (a && a.better) || "";
        const tr = el("tr");
        tr.appendChild(el("td", "mono", unit ? k + " (" + unit + ")" : k));
        const aTxt = a ? fmtVal(a.value, unit, false) + " (" + a.n + ")" : "—";
        const bTxt = b ? fmtVal(b.value, unit, false) + " (" + b.n + ")" : "—";
        const av = a ? a.value : null;
        const bv = b ? b.value : null;
        tr.appendChild(el("td", "mono", aTxt));
        tr.appendChild(el("td", "mono", bTxt));
        const dCls = ("mono " + deltaClass(av, bv, better)).trim();
        tr.appendChild(el("td", dCls, fmtDelta(av, bv, unit)));
        tbody.appendChild(tr);
        shown++;
      }
      if (!shown) {
        const tr = el("tr");
        const td = el("td", "text-muted-sm", emptyMsg);
        td.colSpan = 4;
        tr.appendChild(td);
        tbody.appendChild(tr);
      }
      return shown;
    }

    let suiteTitle = null;
    let suiteBody = null;
    if (suiteKeys.length) {
      suiteTitle = el("h3", "cmp-sub", "Suite metrics (" + suiteKeys.length + ")");
      panel.appendChild(suiteTitle);
      const st = makeMetricTable();
      suiteBody = st.tbody;
      panel.appendChild(st.wrap);
    }

    let monSummary = null;
    let monBody = null;
    let autoOpened = false;
    const chipBtns = [];
    if (monKeys.length) {
      monDetails = el("details", "cmp-details");
      monDetails.open = prev.monOpen !== undefined ? prev.monOpen : !suiteKeys.length;
      monSummary = el("summary", "", "Monitor metrics (" + monKeys.length + ")");
      monDetails.appendChild(monSummary);
      const counts = new Map();
      for (const k of monKeys) {
        const m = monOf(k);
        counts.set(m, (counts.get(m) || 0) + 1);
      }
      if (activeMon && !counts.has(activeMon)) activeMon = "";
      const chips = el("div", "cmp-chips");
      for (const [mon, cnt] of counts.entries()) {
        const chip = el("button", "cmp-chip");
        chip.type = "button";
        const isOn = activeMon === mon;
        chip.classList.toggle("active", isOn);
        chip.setAttribute("aria-pressed", String(isOn));
        chip.appendChild(el("span", "mono", mon));
        const sc = scopeOf(mon);
        if (sc) chip.appendChild(el("span", "cmp-chip-scope", sc));
        chip.appendChild(el("span", "cmp-chip-scope", String(cnt)));
        chip.addEventListener("click", () => {
          activeMon = activeMon === mon ? "" : mon;
          for (const [b, name] of chipBtns) {
            const on = activeMon === name;
            b.classList.toggle("active", on);
            b.setAttribute("aria-pressed", String(on));
          }
          fillAllMetrics();
        });
        chipBtns.push([chip, mon]);
        chips.appendChild(chip);
      }
      monDetails.appendChild(chips);
      const mt = makeMetricTable();
      monBody = mt.tbody;
      monDetails.appendChild(mt.wrap);
      panel.appendChild(monDetails);
    }

    const hA = pinnedA.histograms || {};
    const hB = currentB.histograms || {};
    const histKeys = Array.from(
      new Set([...Object.keys(hA), ...Object.keys(hB)])
    );
    function histMonOf(k) {
      const a = Object.hasOwn(hA, k) ? hA[k] : null;
      const b = Object.hasOwn(hB, k) ? hB[k] : null;
      return (b && b.monitor) || (a && a.monitor) || "other";
    }
    let histSummary = null;
    let histList = null;
    let histAutoOpened = false;
    const histChipBtns = [];
    if (histKeys.length) {
      histDetails = el("details", "cmp-details");
      if (prev.histOpen) histDetails.open = true;
      histSummary = el("summary", "", "Histograms (" + histKeys.length + ")");
      histDetails.appendChild(histSummary);
      const hCounts = new Map();
      for (const k of histKeys) {
        const m = histMonOf(k);
        hCounts.set(m, (hCounts.get(m) || 0) + 1);
      }
      if (activeHistMon && !hCounts.has(activeHistMon)) activeHistMon = "";
      const hChips = el("div", "cmp-chips");
      for (const [mon, cnt] of hCounts.entries()) {
        const chip = el("button", "cmp-chip");
        chip.type = "button";
        const isOn = activeHistMon === mon;
        chip.classList.toggle("active", isOn);
        chip.setAttribute("aria-pressed", String(isOn));
        chip.appendChild(el("span", "mono", mon));
        const sc = scopeOf(mon);
        if (sc) chip.appendChild(el("span", "cmp-chip-scope", sc));
        chip.appendChild(el("span", "cmp-chip-scope", String(cnt)));
        chip.addEventListener("click", () => {
          activeHistMon = activeHistMon === mon ? "" : mon;
          for (const [b, name] of histChipBtns) {
            const on = activeHistMon === name;
            b.classList.toggle("active", on);
            b.setAttribute("aria-pressed", String(on));
          }
          fillHistograms();
        });
        histChipBtns.push([chip, mon]);
        hChips.appendChild(chip);
      }
      histDetails.appendChild(hChips);
      histList = el("div", "cmp-hist-list");
      histDetails.appendChild(histList);
      panel.appendChild(histDetails);
    }

    function fmtHistDelta(a, b, isDelta) {
      const diff = b - a;
      if (diff === 0) return "0";
      const absTxt = (diff > 0 ? "+" : "-") + Math.abs(diff).toLocaleString("en-US");
      if (isDelta || a === 0) return absTxt;
      const pct = Math.round((diff / Math.abs(a)) * 1000) / 10 + 0;
      const p = pct === 0 ? "0.0%" : (pct > 0 ? "+" : "") + pct.toFixed(1) + "%";
      return p + " (" + absTxt + ")";
    }

    function renderHistCard(name) {
      const a = Object.hasOwn(hA, name) ? hA[name] : null;
      const b = Object.hasOwn(hB, name) ? hB[name] : null;
      const unit = (b && b.unit) || (a && a.unit) || "";
      const isDelta = (a && a.kind === "delta") || (b && b.kind === "delta");
      const isCat = (a && a.kind === "category") || (b && b.kind === "category");
      const mapA = new Map();
      const mapB = new Map();
      const sortKey = new Map();
      for (const row of (a && a.buckets) || []) {
        mapA.set(row[0], row[1]);
        if (row.length >= 4) sortKey.set(row[0], [row[2], row[3]]);
      }
      for (const row of (b && b.buckets) || []) {
        mapB.set(row[0], row[1]);
        if (row.length >= 4 && !sortKey.has(row[0])) {
          sortKey.set(row[0], [row[2], row[3]]);
        }
      }
      const labels = Array.from(new Set([...mapA.keys(), ...mapB.keys()]));
      if (isCat) {
        labels.sort((x, y) => {
          const mx = Math.max(mapA.get(x) || 0, mapB.get(x) || 0);
          const my = Math.max(mapA.get(y) || 0, mapB.get(y) || 0);
          return my - mx || String(x).localeCompare(String(y));
        });
      } else if (sortKey.size) {
        labels.sort((x, y) => {
          const kx = sortKey.get(x) || [0, -1];
          const ky = sortKey.get(y) || [0, -1];
          return kx[0] - ky[0] || kx[1] - ky[1];
        });
      }
      const card = el("details", "cmp-hist");
      const title =
        name +
        (unit ? " (" + unit + ")" : "") +
        (isDelta ? " [before → after delta]" : "");
      const sum = el("summary", "mono", title + " · " + labels.length + " buckets");
      card.appendChild(sum);
      let built = false;
      card.addEventListener("toggle", () => {
        if (!card.open || built) return;
        built = true;
        if (a && b && a.runs && b.runs && a.runs !== b.runs) {
          card.appendChild(
            el(
              "p",
              "note text-muted-sm",
              "Summed over different run counts: A = " +
                a.runs + ", B = " + b.runs + "."
            )
          );
        }
        const wrap = el("div", "scroll");
        const tbl = el("table", "pairs");
        const th = el("thead");
        const hr = el("tr");
        const cols = isDelta
          ? ["Bucket", "A (Δ)", "B (Δ)", "B - A"]
          : ["Bucket", "A", "B", "Delta"];
        for (const c of cols) hr.appendChild(el("th", "", c));
        th.appendChild(hr);
        tbl.appendChild(th);
        const tb = el("tbody");
        const fmtC = (v) => {
          const s = v.toLocaleString("en-US");
          return isDelta && v > 0 ? "+" + s : s;
        };
        for (const lbl of labels) {
          const va = mapA.has(lbl) ? mapA.get(lbl) : 0;
          const vb = mapB.has(lbl) ? mapB.get(lbl) : 0;
          const tr = el("tr");
          tr.appendChild(el("td", "mono", String(lbl)));
          tr.appendChild(el("td", "mono", mapA.has(lbl) ? fmtC(va) : "—"));
          tr.appendChild(el("td", "mono", mapB.has(lbl) ? fmtC(vb) : "—"));
          tr.appendChild(el("td", "mono", fmtHistDelta(va, vb, isDelta)));
          tb.appendChild(tr);
        }
        tbl.appendChild(tb);
        wrap.appendChild(tbl);
        card.appendChild(wrap);
      });
      return card;
    }

    function metricChanged(k) {
      const a = Object.hasOwn(mA, k) ? mA[k] : null;
      const b = Object.hasOwn(mB, k) ? mB[k] : null;
      if (!a || !b) return true;
      return a.value !== b.value;
    }

    function metricDeltaScore(k) {
      const a = Object.hasOwn(mA, k) ? mA[k] : null;
      const b = Object.hasOwn(mB, k) ? mB[k] : null;
      if (!a || !b || !isNum(a.value) || !isNum(b.value)) return -1;
      const diff = Math.abs(b.value - a.value);
      if (diff === 0) return 0;
      return a.value !== 0 ? diff / Math.abs(a.value) : Infinity;
    }

    function histChanged(name) {
      const a = Object.hasOwn(hA, name) ? hA[name] : null;
      const b = Object.hasOwn(hB, name) ? hB[name] : null;
      if (!a || !b) return true;
      const m1 = new Map((a.buckets || []).map((r) => [r[0], r[1]]));
      const m2 = new Map((b.buckets || []).map((r) => [r[0], r[1]]));
      for (const lbl of new Set([...m1.keys(), ...m2.keys()])) {
        if ((m1.get(lbl) || 0) !== (m2.get(lbl) || 0)) return true;
      }
      return false;
    }

    function orderKeys(keys) {
      if (!sortByDelta) return keys;
      const idx = new Map(keys.map((k, i) => [k, i]));
      return keys.slice().sort((x, y) => {
        const sx = metricDeltaScore(x);
        const sy = metricDeltaScore(y);
        if (sy !== sx) return sy - sx;
        return idx.get(x) - idx.get(y);
      });
    }

    function fillHistograms() {
      if (!histList || !histSummary || !histDetails) return;
      const q = filter.value.trim().toLowerCase();
      const matched = histKeys.filter(
        (k) =>
          (!activeHistMon || histMonOf(k) === activeHistMon) &&
          (!changedOnly || histChanged(k)) &&
          (!q || k.toLowerCase().includes(q))
      );
      histList.textContent = "";
      if (pinnedA.histogramsDropped) {
        histList.appendChild(
          el(
            "p",
            "note text-muted-sm",
            "Baseline A's histograms exceeded browser storage quota and were omitted."
          )
        );
      }
      if (!matched.length) {
        histList.appendChild(
          el("p", "note text-muted-sm", "No histograms match this filter.")
        );
      } else {
        for (const k of matched) histList.appendChild(renderHistCard(k));
      }
      histSummary.textContent =
        q || activeHistMon || changedOnly
          ? "Histograms (" + matched.length + " / " + histKeys.length + ")"
          : "Histograms (" + histKeys.length + ")";
      if (q && matched.length > 0 && !histDetails.open) {
        histDetails.open = true;
        histAutoOpened = true;
      } else if (!q && histAutoOpened) {
        histDetails.open = false;
        histAutoOpened = false;
      }
    }

    function fillAllMetrics() {
      const q = filter.value.trim().toLowerCase();
      if (suiteBody && suiteTitle) {
        const matched = orderKeys(
          suiteKeys.filter(
            (k) =>
              (!changedOnly || metricChanged(k)) &&
              (!q || k.toLowerCase().includes(q))
          )
        );
        const n = fillTable(suiteBody, matched, "No suite metrics match this filter.");
        suiteTitle.textContent =
          q || changedOnly
            ? "Suite metrics (" + n + " / " + suiteKeys.length + ")"
            : "Suite metrics (" + suiteKeys.length + ")";
      }
      if (monBody && monSummary && monDetails) {
        const matched = orderKeys(
          monKeys.filter(
            (k) =>
              (!activeMon || monOf(k) === activeMon) &&
              (!changedOnly || metricChanged(k)) &&
              (!q || k.toLowerCase().includes(q))
          )
        );
        const n = fillTable(monBody, matched, "No monitor metrics match this filter.");
        monSummary.textContent =
          q || activeMon || changedOnly
            ? "Monitor metrics (" + n + " / " + monKeys.length + ")"
            : "Monitor metrics (" + monKeys.length + ")";
        if (q && n > 0 && !monDetails.open) {
          monDetails.open = true;
          autoOpened = true;
        } else if (!q && autoOpened) {
          monDetails.open = false;
          autoOpened = false;
        }
      }
      fillHistograms();
    }
    changedBtn.addEventListener("click", () => {
      changedOnly = !changedOnly;
      changedBtn.classList.toggle("pinned", changedOnly);
      changedBtn.setAttribute("aria-pressed", String(changedOnly));
      fillAllMetrics();
    });
    sortBtn.addEventListener("click", () => {
      sortByDelta = !sortByDelta;
      sortBtn.classList.toggle("pinned", sortByDelta);
      sortBtn.setAttribute("aria-pressed", String(sortByDelta));
      fillAllMetrics();
    });
    filter.addEventListener("input", fillAllMetrics);
    fillAllMetrics();

    if (!panel.open) panel.showModal();
    if (focusSwap) swapBtn.focus();
    else closeBtn.focus();
  }

  function syncUI() {
    for (const box of document.querySelectorAll(".compare-actions[data-compare-id]")) {
      const id = box.getAttribute("data-compare-id");
      const pinBtn = box.querySelector("[data-act='pin']");
      const cmpBtn = box.querySelector("[data-act='cmp']");
      const item = id ? local.get(id) : null;
      const isA = !!(
        pinnedA && item && pinnedA.id === id && pinnedA.page === item.page
      );
      if (pinBtn) {
        pinBtn.textContent = isA ? "Pinned as A" : "Pin as A";
        pinBtn.classList.toggle("pinned", isA);
        pinBtn.setAttribute("aria-pressed", String(isA));
      }
      if (cmpBtn) cmpBtn.hidden = !pinnedA || isA;
    }
    bar.textContent = "";
    if (!pinnedA) {
      bar.hidden = true;
      document.body.classList.remove("has-compare-bar");
      return;
    }
    bar.hidden = false;
    document.body.classList.add("has-compare-bar");
    bar.appendChild(el("span", "", "Baseline A: "));
    if (safePath(pinnedA.path)) {
      const aLink = el("a", "mono", pinnedA.label);
      aLink.href = isLocal(pinnedA)
        ? "#" + pinnedA.id
        : pinnedA.path + "#" + pinnedA.id;
      bar.appendChild(aLink);
    } else {
      bar.appendChild(el("strong", "mono", pinnedA.label));
    }
    bar.appendChild(el("span", "text-muted-sm", "(" + pinnedA.page + ")"));
    if (currentB) {
      const openBtn = el("button", "compare-btn", "Show A/B");
      openBtn.type = "button";
      openBtn.addEventListener("click", () => {
        lastTrigger = openBtn;
        renderPanel(false);
      });
      bar.appendChild(openBtn);
    }
    const clearBtn = el("button", "compare-btn", "Clear A");
    clearBtn.type = "button";
    clearBtn.addEventListener("click", () => {
      pinnedA = null;
      currentB = null;
      saveA(null);
      if (panel.open) panel.close();
      syncUI();
    });
    bar.appendChild(clearBtn);
  }

  document.addEventListener("click", (ev) => {
    const btn = ev.target instanceof Element
      ? ev.target.closest(".compare-btn[data-act]")
      : null;
    if (!btn) return;
    const box = btn.closest(".compare-actions[data-compare-id]");
    const id = box ? box.getAttribute("data-compare-id") : null;
    const item = id ? local.get(id) : null;
    if (!item) return;
    const act = btn.getAttribute("data-act");
    if (act === "pin") {
      pinnedA = item;
      saveA(item);
      syncUI();
    } else if (act === "cmp" && pinnedA) {
      lastTrigger = btn;
      currentB = item;
      syncUI();
      renderPanel(false);
    }
  });

  function resolveSpec(spec) {
    const hash = spec.indexOf("#");
    if (hash === -1) return Promise.resolve(local.get(spec) || null);
    const path = spec.slice(0, hash);
    const id = spec.slice(hash + 1);
    if (!id || !safePath(path)) return Promise.resolve(null);
    if (path === location.pathname && local.has(id)) {
      return Promise.resolve(local.get(id));
    }
    return fetchHtmlDoc(path).then((doc) => {
      if (!doc) return null;
      for (const sc of doc.querySelectorAll("script.compare-data")) {
        try {
          const d = JSON.parse(sc.textContent || "{}");
          if (validItem(d) && d.id === id) {
            d.path = path;
            return d;
          }
        } catch {}
      }
      return null;
    });
  }

  syncUI();
  if (compareParam) {
    const parts = compareParam.split(",");
    if (parts.length === 2 && parts[0] && parts[1] && parts[0] !== parts[1]) {
      Promise.all([resolveSpec(parts[0]), resolveSpec(parts[1])]).then(
        ([itemA, itemB]) => {
          if (
            itemA &&
            itemB &&
            !(itemA.id === itemB.id && itemA.page === itemB.page)
          ) {
            pinnedA = itemA;
            currentB = itemB;
            syncUI();
            renderPanel(false);
          } else {
            bar.textContent = "";
            bar.hidden = false;
            document.body.classList.add("has-compare-bar");
            bar.appendChild(
              el("span", "text-muted-sm", "Could not load A/B comparison target.")
            );
            const dismiss = el("button", "compare-btn", "Dismiss");
            dismiss.type = "button";
            dismiss.addEventListener("click", () => syncUI());
            bar.appendChild(dismiss);
          }
        }
      );
    }
  }
})();
"""

# Every page's first script, in its head: the settings saved by settings.html,
# as data-theme and data-colorblind on <html>. Without it, or without the
# browser's storage, the site follows the system's theme.
THEME = """\
"use strict";
try {
  const theme = localStorage.getItem("kresults.theme");
  if (theme === "light" || theme === "dark") {
    document.documentElement.dataset.theme = theme;
  }
  if (localStorage.getItem("kresults.colorblind") === "1") {
    document.documentElement.dataset.colorblind = "";
  }
} catch {
  // No storage: the system's theme.
}
// The controls bar's project opens the page chosen, the same view of that
// project, and leaves this page's own selected for when it is shown again.
// Its list submits its search at once, as sashiko's does.
document.addEventListener("change", (event) => {
  if (event.target.id === "project") {
    const page = event.target.value;
    event.target.querySelector("[selected]").selected = true;
    location.assign(page);
  }
  if (event.target.id === "list") event.target.form.submit();
});
document.addEventListener("click", (event) => {
  const pick = event.target.closest("button.mon-pick");
  if (pick) {
    const box = pick.closest("[data-monitors]");
    if (!box) return;
    const mon = pick.dataset.pick;
    const esc = CSS.escape(mon);
    const wasOn =
      pick.classList.contains("active") || pick.classList.contains("row-active");
    const on = !wasOn;
    pick.classList.toggle("active", on);
    pick.classList.remove("row-active");
    pick.setAttribute("aria-pressed", String(on));
    if (!on) {
      for (const sel of box.querySelectorAll(`tr[data-monitor="${esc}"].selected`)) {
        sel.classList.remove("selected");
      }
    }
    const chosen = new Set(
      [...box.querySelectorAll("button.mon-pick.active")].map((b) => b.dataset.pick),
    );
    let first = null;
    for (const item of box.querySelectorAll("[data-monitor]")) {
      const hit = chosen.has(item.dataset.monitor);
      item.classList.toggle("highlighted", hit);
      if (hit && on && item.dataset.monitor === mon && !first) {
        first = item;
      }
    }
    if (first) first.scrollIntoView({ block: "nearest" });
    return;
  }
  const row = event.target.closest("table.metrics tbody tr");
  if (row && !event.target.closest("a, button")) {
    row.classList.toggle("selected");
    const mon = row.dataset.monitor;
    const box = mon && row.closest("[data-monitors]");
    if (box) {
      const esc = CSS.escape(mon);
      const btn = box.querySelector(`button.mon-pick[data-pick="${esc}"]`);
      if (btn) {
        const any = !!box.querySelector(`tr[data-monitor="${esc}"].selected`);
        btn.classList.toggle("row-active", any);
        btn.setAttribute(
          "aria-pressed",
          String(btn.classList.contains("active") || any),
        );
      }
    }
  }
});
const hydrate = (d) => {
  const tpl = d.querySelector(":scope > template");
  if (tpl) tpl.replaceWith(tpl.content);
};
document.addEventListener("toggle", (e) => {
  if (e.target instanceof HTMLDetailsElement && e.target.open) {
    hydrate(e.target);
  }
}, true);
const openTarget = () => {
  if (!location.hash) return;
  let id;
  try { id = decodeURIComponent(location.hash.slice(1)); } catch { return; }
  const el = id && document.getElementById(id);
  if (!el) return;
  let target = el;
  let opened = false;
  if (el.tagName === "DETAILS") {
    hydrate(el);
    el.open = true;
    opened = true;
  } else if (el.tagName === "SPAN" && el.nextElementSibling?.tagName === "DETAILS") {
    hydrate(el.nextElementSibling);
    el.nextElementSibling.open = true;
    target = el.nextElementSibling;
    opened = true;
  }
  for (let p = target.parentElement; p; p = p.parentElement) {
    if (p.tagName === "DETAILS") {
      hydrate(p);
      p.open = true;
      opened = true;
    }
  }
  const center =
    target.tagName === "TR" || target.classList.contains("meta-row");
  if (opened || center) {
    const block = center ? "center" : "start";
    requestAnimationFrame(() => target.scrollIntoView({ block }));
  }
};
window.addEventListener("hashchange", openTarget);
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", openTarget);
} else {
  openTarget();
}
"""

# Every root page's script: it shows the settings, wherever settings_html put
# them (the Settings popover, or settings.html), saves each change and applies
# it at once, as THEME does on every page. A block keeps its names its own.
SETTINGS = """\
"use strict";
{
  const root = document.documentElement;
  const theme = document.getElementById("theme");
  const colorblind = document.getElementById("colorblind");
  const save = (key, value) => {
    try {
      localStorage.setItem(`kresults.${key}`, value);
    } catch {
      // No storage: the change lasts until the page is left.
    }
  };
  if (theme && colorblind) {
    theme.value = root.dataset.theme || "auto";
    colorblind.checked = "colorblind" in root.dataset;
    theme.addEventListener("change", () => {
      save("theme", theme.value);
      if (theme.value === "auto") delete root.dataset.theme;
      else root.dataset.theme = theme.value;
    });
    colorblind.addEventListener("change", () => {
      save("colorblind", colorblind.checked ? "1" : "0");
      if (colorblind.checked) root.dataset.colorblind = "";
      else delete root.dataset.colorblind;
    });
    document.getElementById("settings-form").hidden = false;
    document.getElementById("settings-nojs").hidden = true;
  }
}
"""

# stats.html's script: one tooltip for every chart mark, from the mark's own
# <title>, which it takes over so the browser's own does not show twice.
# Without it the <title> is the tooltip.
STATS = """\
"use strict";
const tip = document.createElement("div");
tip.className = "chart-tip";
tip.hidden = true;
document.body.append(tip);
function show(mark, x, y) {
  tip.textContent = mark.dataset.tip;
  tip.hidden = false;
  tip.style.left = `${Math.min(x + 12, innerWidth - tip.offsetWidth - 8)}px`;
  tip.style.top = `${y + 12}px`;
}
for (const mark of document.querySelectorAll("svg.chart a.mark")) {
  const title = mark.querySelector("title");
  mark.dataset.tip = title.textContent;
  title.remove();
  mark.addEventListener("pointermove", (event) => {
    show(mark, event.clientX, event.clientY);
  });
  mark.addEventListener("focus", () => {
    const box = mark.getBoundingClientRect();
    show(mark, box.right, box.top);
  });
  for (const name of ["pointerleave", "blur"]) {
    mark.addEventListener(name, () => {
      tip.hidden = true;
    });
  }
}
"""

# search.html filter: hides non-matching series rows and empty tables,
# keeping ?q= in the URL for linkable searches.
SEARCH = """\
"use strict";
const box = document.getElementById("search");
const list = document.getElementById("list");
const rows = document.querySelectorAll("tr[data-search]");
const bases = document.getElementById("bases");
const series = document.getElementById("series");
const note = document.getElementById("filters");
// Each filter of the address and the row attribute that must hold its value.
const FILTERS = { list: "lists", week: "week", outcome: "outcome", check: "checks" };
const query = new URLSearchParams(location.search);
const chosen = {};
for (const name of Object.keys(FILTERS)) chosen[name] = query.get(name) || "";
function holds(row, name) {
  const value = row.dataset[FILTERS[name]];
  return value !== undefined && value.split(" ").includes(chosen[name]);
}
function filter() {
  chosen.list = list.value;
  const words = box.value.toLowerCase().split(/\\s+/).filter(Boolean);
  const narrowed = Object.keys(FILTERS).filter((name) => chosen[name]);
  for (const row of rows) {
    const found = words.every((word) => row.dataset.search.includes(word));
    row.hidden = !found || !narrowed.every((name) => holds(row, name));
  }
  const shown = series.querySelector("tr[data-search]:not([hidden])");
  const sought = words.length > 0;
  series.hidden = (sought || narrowed.length > 0) && !shown;
  const named = narrowed.filter((name) => name !== "list");
  const label = named.map((name) => `${name} ${chosen[name]}`).join(", ");
  note.textContent = `Filtered by ${label}. Clear shows every series.`;
  note.hidden = named.length === 0;
  const base = bases.querySelector("tr[data-search]:not([hidden])");
  bases.hidden = narrowed.length > 0 || (sought && !base);
  const address = new URL(location.href);
  address.searchParams.set("q", box.value);
  for (const name of Object.keys(FILTERS)) {
    if (chosen[name]) address.searchParams.set(name, chosen[name]);
    else address.searchParams.delete(name);
  }
  try {
    history.replaceState(null, "", address);
  } catch {
    // A file:// page may not change its address; the search still works.
  }
}
box.value = query.get("q") || "";
list.value = chosen.list;
if (list.value !== chosen.list) list.value = "";
box.addEventListener("input", filter);
filter();
"""


# Load: the records tree as typed values; nothing here renders.


class Status(Enum):
    PASSED = "pass"
    FAILED = "fail"
    # A test that did not run, with the reason as its output.
    SKIPPED = "skip"
    # The tool did not finish for a cause outside the code: no verdict.
    ERROR = "error"


class RecordError(ValueError):
    """Why a JSON file under a tree cannot be read as a record."""


class RenderError(Exception):
    """Why render writes nothing."""


@dataclass(frozen=True, slots=True)
class DeviceSpec:
    """Manufacturer-rated performance figures, test conditions, and URLs."""

    seq_read_b_s: int | None = None
    seq_write_b_s: int | None = None
    rand_read_iops: int | None = None
    rand_write_iops: int | None = None
    seq_io_size: int | None = None
    seq_qd: int | None = None
    rand_io_size: int | None = None
    rand_read_qd: int | None = None
    rand_write_qd: int | None = None
    lba_size: int | None = None
    steady_state: bool | None = None
    segment: str | None = None
    dwpd: float | None = None
    url: str | None = None
    source_url: str | None = None


@dataclass(frozen=True, slots=True)
class Device:
    """The device a benchmark ran on, as an invocation's machine names it."""

    model: str
    # In bytes.
    size: int
    product: str | None = None
    spec: DeviceSpec | None = None
    firmware: str | None = None
    transport: str | None = None
    # The attributes of its queue/ in sysfs, which the kernel under test
    # makes, and the Identify fields it reports, each by name.
    queue: tuple[tuple[str, str], ...] = ()
    pcie: tuple[tuple[str, int | str], ...] = ()
    nvme: tuple[tuple[str, int | str], ...] = ()
    # Fields of its SMART log before the run, which every run changes.
    smart: tuple[tuple[str, int], ...] = ()
    # The type and the mount options of the file system the run's files
    # lay on, or None for a run on the device itself.
    filesystem: tuple[str, tuple[str, ...]] | None = None

    @property
    def hardware(self) -> tuple[object, ...]:
        """What it reports of itself, whatever kernel reads it, and its file system."""
        said = self.model, self.firmware, self.transport, self.size, self.nvme
        return *said, self.filesystem

    @property
    def text(self) -> str:
        """What a line says of it: "QEMU NVMe Ctrl, firmware 1, pcie, 1.0 GiB, ext4"."""
        said = [self.model]
        said += [f"firmware {self.firmware}"] if self.firmware else []
        said += [self.transport] if self.transport else []
        said += [bytes_text(self.size)]
        return ", ".join(said + ([self.filesystem[0]] if self.filesystem else []))


@dataclass(frozen=True, slots=True)
class Host:
    """The machine a command ran on, as an invocation names it.

    machine is its arch, cpus how many CPUs the command could use, memory
    in bytes.
    """

    machine: str
    cpu: str
    cpus: int
    memory: int
    # Whether it is a guest, or None where its producer does not say.
    virtual: bool | None = None
    device: Device | None = None
    # Each level of cache with its size in bytes and how many it has, the
    # NUMA nodes, whether cores run several threads and the cpufreq
    # governor, each where its producer says.
    caches: tuple[tuple[str, int, int], ...] = ()
    numa_nodes: int | None = None
    smt: bool | None = None
    governor: str | None = None
    # Its GPUs' model, how many, their driver and the CUDA release it takes.
    gpu: tuple[str, int, str, str | None] | None = None
    # Its distribution, by the ID and the VERSION_ID of os-release, and
    # its kernel command line, each where its producer says.
    os: tuple[str, str | None] | None = None
    cmdline: str | None = None
    # Its base page size, configured swap (each in bytes) and flattened
    # kernel memory management settings, where its producer says.
    page_size: int | None = None
    swap: int | None = None
    mm: tuple[tuple[str, str], ...] = ()
    cpu_max_mhz: float | None = None
    memory_hw: str | None = None
    nvme_devs: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        """Its machine type: the CPU, how many, and the memory to a GiB."""
        return label_of(self.cpu, self.cpus, self.memory)

    @property
    def kind(self) -> tuple[object, ...]:
        """What two machines share for their samples to be set against each other.

        The device's queue is no part: a series changes it. Nor is its
        SMART log, which every run changes (designs/site.md).
        """
        device = self.device.hardware if self.device else None
        processors = self.caches, self.numa_nodes, self.smt, self.governor
        memory = self.page_size, self.swap, self.mm
        said = self.machine, self.label, self.virtual, device, processors, self.gpu
        return *said, self.os, self.cmdline, memory


@dataclass(frozen=True, slots=True)
class Tool:
    """A tool a command ran: the version it prints, and its exact build."""

    name: str
    version: str
    build: str
    # Where the source its build names can be read, or "". Two entries that
    # differ in it alone ran the same.
    url: str = field(default="", compare=False)

    @property
    def named(self) -> str:
        """Its name, then the version it prints when it prints one."""
        return f"{self.name} {self.version}".rstrip()


@dataclass(frozen=True, slots=True, order=True)
class Producer:
    """What ran a command, as an invocation names it."""

    name: str
    version: str

    @property
    def label(self) -> str:
        return f"{self.name} {self.version}"


class Measure(Enum):
    """What a figure of an invocation's resources counts."""

    SECONDS = "seconds"
    BYTES = "bytes"
    COUNT = "count"


# An invocation's resources as record.schema.json names them: each group
# with what a page calls it, then each of its members the same way.
RESOURCES: Mapping[str, tuple[str, Mapping[str, tuple[str, Measure]]]] = {
    "cpu": (
        "CPU",
        {
            "seconds": ("time", Measure.SECONDS),
            "user_seconds": ("user", Measure.SECONDS),
            "system_seconds": ("system", Measure.SECONDS),
            "stalled_seconds": ("stalled", Measure.SECONDS),
        },
    ),
    "memory": (
        "memory",
        {
            "peak": ("peak", Measure.BYTES),
            "swap_peak": ("swap peak", Measure.BYTES),
            "stalled_seconds": ("stalled", Measure.SECONDS),
            "high_events": ("high events", Measure.COUNT),
            "max_events": ("max events", Measure.COUNT),
            "oom_kills": ("OOM kills", Measure.COUNT),
            "major_faults": ("major faults", Measure.COUNT),
        },
    ),
    "io": (
        "I/O",
        {
            "stalled_seconds": ("stalled", Measure.SECONDS),
            "read_bytes": ("read", Measure.BYTES),
            "write_bytes": ("written", Measure.BYTES),
            "read_operations": ("reads", Measure.COUNT),
            "write_operations": ("writes", Measure.COUNT),
        },
    ),
    "tasks": ("tasks", {"peak": ("peak", Measure.COUNT)}),
}
BYTE_UNITS = ("KiB", "MiB", "GiB", "TiB")
# Every figure by what a page calls it with its group, in the schema's order:
# "stalled" alone is of three groups.
FIGURES = tuple(
    f"{group} {name}"
    for group, members in RESOURCES.values()
    for name, _ in members.values()
)
# The figures the line that opens a run's resources gives, where the run
# recorded them, each as that line names it.
FIRST = {"CPU time": "CPU time", "memory peak": "memory peak", "I/O written": "written"}


def bytes_text(count: int) -> str:
    """A number of bytes in the largest binary unit it fills: 2.0 GiB."""
    size, unit = float(count), "B"
    for larger in BYTE_UNITS:
        if size < 2**10:
            break
        size, unit = size / 2**10, larger
    return f"{count} B" if unit == "B" else f"{size:.1f} {unit}"


@dataclass(frozen=True, slots=True)
class Figure:
    """One figure of what a run took: its group, its name and its value."""

    group: str
    name: str
    measure: Measure
    value: float

    @property
    def label(self) -> str:
        """Its name with its group's, as FIGURES has it: "memory peak"."""
        return f"{self.group} {self.name}"

    @property
    def text(self) -> str:
        """Its name and value, as measure_text() gives the value."""
        return f"{self.name} {measure_text(self.measure, self.value)}"


def measure_text(measure: Measure, value: float) -> str:
    """A figure's value: seconds to the millisecond, bytes in a unit, a count whole.

    The median of an even number of counts may lie half way between two.
    """
    if measure is Measure.SECONDS:
        return f"{value:.3f} s"
    if measure is Measure.BYTES:
        return bytes_text(int(value))
    return figure(value)


def resources_text(figures: Sequence[Figure]) -> str:
    """Every figure a run recorded, by group: "CPU time 2.000 s; memory peak 1 B"."""
    return "; ".join(
        f"{group} {', '.join(figure.text for figure in found)}"
        for group, found in groupby(figures, key=lambda figure: figure.group)
    )


@dataclass(frozen=True, slots=True)
class Metric:
    """One number a run measured, and whether a higher one is better."""

    name: str
    value: float
    unit: str
    higher: bool


# A bucket of a histogram by its bounds: its start, and its end or None.
type Bucket = tuple[int, int | None]


@dataclass(frozen=True, slots=True)
class Histogram:
    """A distribution a run counted: each bucket's start, end and count.

    A bucket of one value has no end.
    """

    name: str
    unit: str
    buckets: tuple[tuple[int, int | None, int], ...]


@dataclass(frozen=True, slots=True)
class ResourceMeta:
    """The systemd unit, cgroup path and process names observed in a cgroup."""

    unit: str | None = None
    cgroup: str | None = None
    processes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Invocation:
    """Who ran an entry's command, where, when, for how long and on what."""

    producer: Producer
    # The lab, by the name it records under, and the producer's name of the run.
    origin: str
    run: str
    started: str
    # How long it ran, where its tool or its service manager said.
    seconds: float | None
    host: Host
    physical_host: Host | None = None
    # What the run took, as its resources give it, in the schema's order,
    # and what the server it ran against took.
    resources: tuple[Figure, ...] = ()
    server: tuple[Figure, ...] = ()
    resources_meta: ResourceMeta = ResourceMeta()
    server_meta: ResourceMeta = ResourceMeta()
    metrics: tuple[Metric, ...] = ()
    histograms: tuple[Histogram, ...] = ()
    # The kinds of warning its kernel log held, or None where none was read.
    fingerprint: tuple[str, ...] | None = None
    # "sha256:" and the hash of its kernel log, kept for a run of a series
    # that regressed, or None.
    kmsg: str | None = None
    # Of a test that left no result: the console line that shows the crash.
    crash: str | None = None
    # The command line its service manager ran, where one kept it.
    line: str | None = None
    # The address of the job file it read, where a public remote has it.
    job_url: str | None = None


@dataclass(frozen=True, slots=True)
class Record:
    """One entry of a record file: a run of a command and what it reported.

    Its seconds, producer and machine are those of its latest invocation.
    """

    status: Status
    exit: int
    output: str
    # The command as run at the top of the tree, less the variables in env.
    command: str
    env: tuple[tuple[str, str], ...] = ()
    tools: tuple[Tool, ...] = ()
    # "sha256:" and the hash of the .config the command ran under, or None.
    config: str | None = None
    # The same of the job file a benchmark ran, or None.
    job: str | None = None
    # The same of what makes the machine under test, or None.
    shape: str | None = None
    # Of a skip, whether the producer's list of expected skips names it; None
    # where it gave no list.
    expected: bool | None = None
    seconds: float | None = None
    # Of a test that left no result: the console's line that shows the crash.
    crash: str | None = None
    # The command line the service manager ran for its latest invocation.
    line: str | None = None
    # The address of the job file its latest invocation read, or None.
    job_url: str | None = None
    # When its latest invocation started, in UTC: 2026-11-10T09:12:03Z.
    started: str = ""
    # When its first invocation started.
    first: str = ""
    producer: Producer | None = None
    host: Host | None = None
    # The lab of its latest invocation, the producer's name of that run,
    # what the run took and what its server did.
    origin: str = ""
    run: str = ""
    resources: tuple[Figure, ...] = ()
    server: tuple[Figure, ...] = ()
    resources_meta: ResourceMeta = ResourceMeta()
    server_meta: ResourceMeta = ResourceMeta()
    # The file or object its subject names, for a check of one, the test,
    # and the range of commits a check of the series read.
    file: str | None = None
    test: str | None = None
    range: str | None = None
    # Whether it checks the series itself, which no base has: its subject
    # names a range of commits, or it is the build of an earlier commit.
    series_check: bool = False
    # How many invocations it has.
    runs: int = field(default=1, compare=False)
    # Every invocation, the oldest first.
    invocations: tuple[Invocation, ...] = field(default=(), compare=False)

    @property
    def physical_host(self) -> Host | None:
        """The physical host of the latest invocation, if recorded."""
        return self.invocations[-1].physical_host if self.invocations else None

    @property
    def ran(self) -> tuple[object, ...]:
        """What it ran, which a base's entry must equal to be set against it."""
        return self.command, tuple(sorted(self.env)), self.job, self.shape

    @property
    def named(self) -> tuple[Named, ...]:
        """Its tools, each as two entries are told apart by it."""
        return tuple((tool.name, tool.version, tool.build) for tool in self.tools)

    @property
    def measured(self) -> tuple[Invocation, ...]:
        """Its runs that measured numbers, the oldest first."""
        return tuple(run for run in self.invocations if run.metrics)

    @property
    def repeated(self) -> bool:
        """Whether it is a benchmark's samples: several runs, with numbers measured."""
        return self.runs > 1 and bool(self.measured)

    @property
    def total(self) -> float | None:
        """The seconds of all its runs that say theirs, or None where none does."""
        took = [run.seconds for run in self.invocations if run.seconds is not None]
        return sum(took) if took else None

    @property
    def unexpected(self) -> bool:
        """Whether it is a skip the producer's list of expected skips lacks."""
        return self.status is Status.SKIPPED and self.expected is False

    @property
    def command_line(self) -> str:
        """The command as a developer types it: env's assignments, then it."""
        assignments = (f"{name}={shlex.quote(value)}" for name, value in self.env)
        return " ".join([*assignments, self.command])


@dataclass(frozen=True, slots=True)
class Unreadable:
    """A JSON file under a tree that render cannot read, and why."""

    path: str
    reason: str


type Entry = Record | Unreadable


@dataclass(frozen=True, slots=True)
class Build:
    """A build as an entry names it."""

    # A make target, or the profiles merged into the .config.
    configuration: tuple[str, ...]
    arch: str
    compiler: str

    @property
    def parts(self) -> tuple[str, str, str]:
        """Its directories under its commit's on the site."""
        return (JOIN.join(self.configuration), self.arch, self.compiler)

    @property
    def label(self) -> str:
        """It in words, as a title names it: tinyconfig for x86_64 with clang."""
        return f"{', '.join(self.configuration)} for {self.arch} with {self.compiler}"


# A tree by its project, commit and build; None for no build.
type Key = tuple[str, str, Build | None]


@dataclass(frozen=True, slots=True)
class Commit:
    commit: str
    subject: str
    author: str
    # The commit's last Link: trailer, or "" when it has none.
    link: str = ""


@dataclass(frozen=True, slots=True)
class BaseTree:
    """A public tree with a branch that holds a commit: its remote, its URL."""

    remote: str
    url: str


@dataclass(frozen=True, slots=True)
class Series:
    """A commit's series.json, with what its build compiles of the series."""

    base: str
    base_name: str
    commits: tuple[Commit, ...]
    # The series' C files the build does not compile, and the objects it
    # compiles of them, from objects/HEX.json of its .config; None without
    # one.
    unbuilt: tuple[str, ...]
    objects: tuple[str, ...] | None = None
    # The C files and headers it changes, the Documentation directories it
    # changes, and the files it adds.
    sources: tuple[str, ...] = ()
    docs: tuple[str, ...] = ()
    added: tuple[str, ...] = ()
    # The public trees whose branches hold base; empty when only a tag does.
    base_trees: tuple[BaseTree, ...] = ()
    # The tree's commit, whole; the series it came from by its Message-ID,
    # "" for none; the ref the run was given, "" for none; and the public
    # trees whose branches hold the commit.
    commit: str = ""
    message_id: str = ""
    ref: str = ""
    trees: tuple[BaseTree, ...] = ()
    # Its mailing lists, by short name.
    lists: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Cover:
    """What a series.json says of a series' cover letter, or of its first message."""

    subject: str
    author: str
    # As a mail gives one.
    date: str
    # The Message-ID of a series' own series.json; "" of a commit's letter.
    message_id: str
    # b4's change-id line of the body, or "" when it has none.
    change_id: str = ""
    # Its vN, 1 without one.
    revision: int = 1
    # The letter's text; "" of a series that starts with a patch.
    text: str = ""
    # How many patches the series was posted with; 0 of a commit's letter.
    patches: int = 0
    # A commit's letter's prefixes other than PATCH and the version, as RFC.
    prefixes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Recorded:
    """The last commit of the records that touched a tree."""

    when: datetime
    subject: str


@dataclass(frozen=True, slots=True)
class Head:
    commit: str
    when: datetime


@dataclass(frozen=True, slots=True)
class Tree:
    """The records of one project's commit built one way, or under no build."""

    project: str
    # The commit's directory: its name, which ends in DIRTY for a tree with
    # changes not committed.
    commit: str
    # None for the commit's entries of tools that read no build.
    build: Build | None
    records: Mapping[str, Entry]
    series: Series | Unreadable | None
    # The .config of the build's latest run that its commit keeps.
    config: bytes | None
    recorded: Recorded | None
    cover: Cover | Unreadable | None = None
    b4_log: str | Unreadable | None = None
    report: str = ""
    # Optional per-record reports (<record>.md beside <record>.json), by key.
    reports: Mapping[str, str] = dataclasses.field(default_factory=dict[str, str])
    # Every entry of each record that could be read, its representative
    # among them.
    runs: Mapping[str, tuple[Record, ...]] = dataclasses.field(
        default_factory=dict[str, tuple[Record, ...]]
    )
    # The kernel logs its commit keeps, by the hash a run names one by.
    kmsg: Mapping[str, str] = dataclasses.field(default_factory=dict[str, str])
    # The job files its commit keeps, by the hash an entry names one by.
    jobs: Mapping[str, str] = dataclasses.field(default_factory=dict[str, str])

    @property
    def key(self) -> Key:
        return (self.project, self.commit, self.build)

    @property
    def parts(self) -> tuple[str, ...]:
        """Its directories under the site, with no day, release or series in them."""
        build = self.build.parts if self.build else (NO_BUILD_DIR,)
        return (self.project, self.commit, *build)

    @property
    def named(self) -> str:
        """Its build in words: under no build, its configure's targets.

        Those of the configure that passed last, or failing one, that ran last.
        """
        if self.build:
            return self.build.label
        found = [
            (entry.status is Status.PASSED, entry.started, match[1])
            for entry in self.runs.get("configure", ())
            if (match := TARGET_LIST.match(entry.command))
        ]
        return max(found)[2] if found else NO_BUILD


class Applier(Enum):
    """The tool that applies a series by its Message-ID."""

    B4 = "b4"


# The record of fetching a series, under its Message-ID (commands.json).
FETCH = "b4/mbox"
# The record of applying a series; without one, that of fetching it, which
# did not get as far.
APPLIERS = (
    (Applier.B4, "b4/shazam"),
    (Applier.B4, FETCH),
)
# A commit's series.json and a series' own, which are no records.
SERIES_JSON = "series.json"


@dataclass(frozen=True, slots=True)
class Unapplied:
    """A series no commit came from, by its Message-ID, and its last record."""

    project: str
    applier: Applier
    name: str
    # Its record's path under the Message-ID, without .json.
    key: str
    record: Entry
    cover: Cover | Unreadable | None = None
    recorded: Recorded | None = None

    @property
    def parts(self) -> tuple[str, ...]:
        return (self.project, self.name)

    @property
    def fetched(self) -> bool:
        """Whether it was fetched and nothing tried to apply it."""
        record = self.record
        passed = isinstance(record, Record) and record.status is Status.PASSED
        return self.key == FETCH and passed


def bare_id(message_id: str) -> str:
    """A Message-Id without its <> and the space around it."""
    return message_id.strip().removeprefix("<").removesuffix(">")


def is_object(data: object) -> TypeIs[dict[str, object]]:
    # JSON object keys are strings.
    return isinstance(data, dict)


def is_list(data: object) -> TypeIs[list[object]]:
    return isinstance(data, list)


def json_object(data: object, reason: str) -> Mapping[str, object]:
    if not is_object(data):
        raise RecordError(reason)
    return data


def member(data: Mapping[str, object], name: str) -> object:
    if name not in data:
        raise RecordError(f"no {name}")
    return data[name]


def want[T](data: Mapping[str, object], name: str, kind: type[T], what: str) -> T:
    # JSON's true must not read as the integer 1; expected_of() reads the one
    # boolean field.
    value = member(data, name)
    if isinstance(value, bool) or not isinstance(value, kind):
        raise RecordError(f"{name} is not {what}")
    return value


def seconds_of(fields: Mapping[str, object]) -> float | None:
    """How long an invocation ran, where it says."""
    if "seconds" not in fields:
        return None
    value = fields["seconds"]
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        raise RecordError("seconds is not a number of seconds")
    return float(value)


def optional[T](
    data: Mapping[str, object], name: str, kind: type[T], what: str
) -> T | None:
    return want(data, name, kind, what) if name in data else None


def items(data: Mapping[str, object], name: str, *, empty: bool = True) -> list[object]:
    value = member(data, name)
    if not is_list(value):
        raise RecordError(f"{name} is not a list")
    if not value and not empty:
        raise RecordError(f"{name} is empty")
    return value


def strings(data: Mapping[str, object], name: str) -> tuple[str, ...]:
    found = items(data, name)
    texts = tuple(item for item in found if isinstance(item, str))
    if len(texts) != len(found):
        raise RecordError(f"{name} is not a list of strings")
    return texts


def schema(data: object) -> Mapping[str, object]:
    fields = json_object(data, "not a JSON object")
    if want(fields, "schema", int, "an integer") != SCHEMA:
        raise RecordError(f"schema is not {SCHEMA}")
    return fields


def parse_tool(data: object) -> Tool:
    fields = json_object(data, "a tool is not a JSON object")
    return Tool(
        name=want(fields, "name", str, "a string"),
        version=want(fields, "version", str, "a string"),
        build=want(fields, "build", str, "a string"),
        url=optional(fields, "url", str, "a string") or "",
    )


def parse_env(data: object) -> tuple[tuple[str, str], ...]:
    fields = json_object(data, "env is not a JSON object")
    found = tuple((k, v) for k, v in fields.items() if isinstance(v, str))
    if len(found) != len(fields):
        raise RecordError("env is not a JSON object of strings")
    return found


def parse_figure(field: str, group: str, name: str, value: object) -> Figure:
    """One member of a group of resources, or RecordError for one unknown."""
    label, members = RESOURCES[group]
    if name not in members:
        raise RecordError(f"{field}: {group} has no {name}")
    word, measure = members[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RecordError(f"{field}: {group} {name} is not a number")
    # Seconds may have a fraction; bytes and counts are whole.
    if isinstance(value, float) and measure is not Measure.SECONDS:
        raise RecordError(f"{field}: {group} {name} is not an integer")
    if value < 0:
        raise RecordError(f"{field}: {group} {name} is negative")
    return Figure(label, word, measure, value)


RESOURCE_META = frozenset({"unit", "cgroup", "processes"})


def parse_resource_meta(fields: Mapping[str, object], field: str) -> ResourceMeta:
    """Optional unit, cgroup path and process list on a resources or server object."""
    unit = optional(fields, "unit", str, "a string")
    if unit is not None and not unit:
        raise RecordError(f"{field}: unit is empty")
    cgroup = optional(fields, "cgroup", str, "a string")
    if cgroup is not None and not cgroup:
        raise RecordError(f"{field}: cgroup is empty")
    processes: tuple[str, ...] = ()
    if "processes" in fields:
        raw = items(fields, "processes", empty=False)
        names: list[str] = []
        for one in raw:
            if not isinstance(one, str) or not one:
                raise RecordError(f"{field}: a process is not a non-empty string")
            names.append(one)
        processes = tuple(names)
    return ResourceMeta(unit, cgroup, processes)


def parse_resources(
    invocation: Mapping[str, object], field: str
) -> tuple[tuple[Figure, ...], ResourceMeta]:
    """What field holds of an invocation, resources or server, in the schema's order."""
    if field not in invocation:
        return (), ResourceMeta()
    fields = json_object(invocation[field], f"{field} is not a JSON object")
    if unknown := sorted(fields.keys() - (RESOURCES.keys() | RESOURCE_META)):
        raise RecordError(f"{field} has no {unknown[0]}")
    found: list[Figure] = []
    for group, (_, members) in RESOURCES.items():
        if group not in fields:
            continue
        given = json_object(fields[group], f"{field}: {group} is not a JSON object")
        if unknown := sorted(given.keys() - members.keys()):
            raise RecordError(f"{field}: {group} has no {unknown[0]}")
        found += [
            parse_figure(field, group, name, given[name])
            for name in members
            if name in given
        ]
    return tuple(found), parse_resource_meta(fields, field)


# What every bucket of a histogram has.
COUNTED = ("from", "count")


def parse_metric(data: object) -> Metric:
    fields = json_object(data, "a metric is not a JSON object")
    value = member(fields, "value")
    better = want(fields, "better", str, "a string")
    try:
        number = float(value) if isinstance(value, int | float) else math.nan
    except OverflowError:
        number = math.nan
    if isinstance(value, bool) or not math.isfinite(number):
        raise RecordError("a metric's value is not a number")
    if better not in {"higher", "lower"}:
        raise RecordError("a metric's better is neither higher nor lower")
    name, unit = (want(fields, field, str, "a string") for field in ("name", "unit"))
    return Metric(name, number, unit, better == "higher")


def parse_histogram(data: object) -> Histogram:
    fields = json_object(data, "a histogram is not a JSON object")
    name, unit = (want(fields, field, str, "a string") for field in ("name", "unit"))
    buckets: list[tuple[int, int | None, int]] = []
    for one in items(fields, "buckets", empty=False):
        bucket = json_object(one, "a bucket is not a JSON object")
        start, count = (want(bucket, field, int, "an integer") for field in COUNTED)
        buckets.append((start, optional(bucket, "to", int, "an integer"), count))
    return Histogram(name, unit, tuple(buckets))


def parse_pairs(
    device: Mapping[str, object], name: str, *kinds: type[int | str]
) -> list[tuple[str, int | str]]:
    """A map of a device, each name with its value of kinds, in the file's order."""
    if name not in device:
        return []
    held = json_object(device[name], f"a device's {name} is not a JSON object")
    found: list[tuple[str, int | str]] = []
    for key, value in held.items():
        if isinstance(value, bool) or not isinstance(value, kinds):
            raise RecordError(f"{key} of a device's {name} is of no kind it holds")
        found.append((key, value))
    return found


def parse_device(data: object) -> Device:
    fields = json_object(data, "device is not a JSON object")
    queue, smart = parse_pairs(fields, "queue", str), parse_pairs(fields, "smart", int)
    mounted = None
    if "filesystem" in fields:
        held = json_object(fields["filesystem"], "filesystem is not a JSON object")
        mounted = want(held, "type", str, "a string"), strings(held, "options")
    spec = None
    if "spec" in fields:
        raw_spec = json_object(fields["spec"], "spec is not a JSON object")
        raw_dwpd = raw_spec.get("dwpd")
        dwpd = (
            float(raw_dwpd)
            if isinstance(raw_dwpd, (int, float)) and not isinstance(raw_dwpd, bool)
            else None
        )
        raw_steady = raw_spec.get("steady_state")
        steady = raw_steady if isinstance(raw_steady, bool) else None
        spec = DeviceSpec(
            seq_read_b_s=optional(raw_spec, "seq_read_b_s", int, "an integer"),
            seq_write_b_s=optional(raw_spec, "seq_write_b_s", int, "an integer"),
            rand_read_iops=optional(raw_spec, "rand_read_iops", int, "an integer"),
            rand_write_iops=optional(raw_spec, "rand_write_iops", int, "an integer"),
            seq_io_size=optional(raw_spec, "seq_io_size", int, "an integer"),
            seq_qd=optional(raw_spec, "seq_qd", int, "an integer"),
            rand_io_size=optional(raw_spec, "rand_io_size", int, "an integer"),
            rand_read_qd=optional(raw_spec, "rand_read_qd", int, "an integer"),
            rand_write_qd=optional(raw_spec, "rand_write_qd", int, "an integer"),
            lba_size=optional(raw_spec, "lba_size", int, "an integer"),
            steady_state=steady,
            segment=optional(raw_spec, "segment", str, "a string"),
            dwpd=dwpd,
            url=optional(raw_spec, "url", str, "a string"),
            source_url=optional(raw_spec, "source_url", str, "a string"),
        )
    return Device(
        model=want(fields, "model", str, "a string"),
        size=want(fields, "size", int, "an integer"),
        product=optional(fields, "product", str, "a string"),
        spec=spec,
        firmware=optional(fields, "firmware", str, "a string"),
        transport=optional(fields, "transport", str, "a string"),
        queue=tuple((name, str(value)) for name, value in queue),
        pcie=tuple(parse_pairs(fields, "pcie", int, str)),
        nvme=tuple(parse_pairs(fields, "nvme", int, str)),
        smart=tuple((name, int(value)) for name, value in smart),
        filesystem=mounted,
    )


def parse_caches(machine: Mapping[str, object]) -> tuple[tuple[str, int, int], ...]:
    """A machine's caches: each level with its size and how many it has."""
    if "caches" not in machine:
        return ()
    found: list[tuple[str, int, int]] = []
    for level, of in json_object(machine["caches"], "caches is no JSON object").items():
        cache = json_object(of, f"caches: {level} is not a JSON object")
        size = want(cache, "size", int, "an integer")
        found.append((level, size, want(cache, "instances", int, "an integer")))
    return tuple(found)


def parse_gpu(machine: Mapping[str, object]) -> tuple[str, int, str, str | None] | None:
    """A machine's GPUs: model, count, driver and CUDA release, or None."""
    if "gpu" not in machine:
        return None
    gpu = json_object(machine["gpu"], "gpu is no JSON object")
    return (
        want(gpu, "model", str, "a string"),
        want(gpu, "count", int, "an integer"),
        want(gpu, "driver", str, "a string"),
        optional(gpu, "cuda", str, "a string"),
    )


def parse_os(machine: Mapping[str, object]) -> tuple[str, str | None] | None:
    """A machine's distribution: its ID and its VERSION_ID, or None."""
    if "os" not in machine:
        return None
    held = json_object(machine["os"], "os is no JSON object")
    return want(held, "id", str, "a string"), optional(held, "version", str, "a string")


def virtual_of(machine: Mapping[str, object], name: str = "virtual") -> bool | None:
    """Whether a machine is a guest, or has SMT; None where no producer says."""
    if name not in machine:
        return None
    if not isinstance(virtual := machine[name], bool):
        raise RecordError(f"{name} is not a boolean")
    return virtual


def _flatten_mm(prefix: str, data: Mapping[str, object]) -> list[tuple[str, str]]:
    """Flatten a machine.mm object into sorted (dotted_name, display_value) pairs."""
    pairs: list[tuple[str, str]] = []
    for key in sorted(data):
        val = data[key]
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(val, dict):
            pairs.extend(_flatten_mm(name, cast("Mapping[str, object]", val)))
        elif isinstance(val, bool):
            pairs.append((name, "true" if val else "false"))
        elif isinstance(val, list):
            rows = [
                " ".join(str(x) for x in cast("list[object]", row))
                for row in cast("list[object]", val)
                if isinstance(row, list)
            ]
            pairs.append((name, "; ".join(rows)))
        else:
            pairs.append((name, str(val)))
    return pairs


def parse_mm(machine: Mapping[str, object]) -> tuple[tuple[str, str], ...]:
    if "mm" not in machine:
        return ()
    mm = json_object(machine["mm"], "mm is not a JSON object")
    return tuple(_flatten_mm("", mm))


def _parse_memory_hw(machine: Mapping[str, object]) -> str | None:
    """Summarize populated DIMM facts from a machine object, if present."""
    raw = machine.get("memory_hardware")
    if not isinstance(raw, dict):
        return None
    hw = cast("dict[str, object]", raw)
    parts: list[str] = []
    dimms = hw.get("dimms")
    if isinstance(dimms, int) and not isinstance(dimms, bool) and dimms > 0:
        parts.append(f"{dimms} DIMMs")
    mtype = hw.get("type")
    if isinstance(mtype, str) and mtype:
        parts.append(mtype)
    speed = hw.get("speed_mts")
    if isinstance(speed, int) and not isinstance(speed, bool) and speed > 0:
        parts.append(f"{speed} MT/s")
    return " ".join(parts) if parts else None


def _format_nvme_pcie(pcie: Mapping[str, object]) -> str:
    """Format negotiated PCIe link and optional device max when downgraded."""
    spd = pcie.get("current_link_speed")
    wid = pcie.get("current_link_width")
    if not isinstance(spd, str) or not isinstance(wid, str):
        return ""
    gen = link_gen_from_speed(spd)
    cur = (
        f"PCIe {gen.gen_label} x{wid}, {spd.removesuffix(' PCIe')}"
        if gen is not None
        else f"{spd} x{wid}"
    )
    max_spd = pcie.get("max_link_speed")
    max_wid = pcie.get("max_link_width")
    if (
        isinstance(max_spd, str)
        and isinstance(max_wid, str)
        and (max_spd != spd or max_wid != wid)
    ):
        max_gen = link_gen_from_speed(max_spd)
        cap = (
            f"{max_gen.gen_label} x{max_wid}"
            if max_gen is not None
            else f"{max_spd.removesuffix(' PCIe')} x{max_wid}"
        )
        return f" ({cur}; device max {cap})"
    return f" ({cur})"


def _parse_nvme_devs(machine: Mapping[str, object]) -> tuple[str, ...]:
    """Summarize NVMe PCIe controllers from a machine object, if present."""
    raw = machine.get("nvme")
    if not isinstance(raw, list):
        return ()
    found: list[str] = []
    for raw_item in cast("list[object]", raw):
        if not isinstance(raw_item, dict):
            continue
        item = cast("dict[str, object]", raw_item)
        model = item.get("model") or item.get("name")
        if not isinstance(model, str) or not model:
            continue
        desc = model
        product = item.get("product")
        if isinstance(product, str) and product and product not in desc:
            desc += f" ({product})"
        raw_pcie = item.get("pcie")
        if isinstance(raw_pcie, dict):
            desc += _format_nvme_pcie(cast("dict[str, object]", raw_pcie))
        found.append(desc)
    return tuple(found)


def _parse_host(machine: Mapping[str, object]) -> Host:
    """Parse a machine or physical host JSON object into a Host dataclass."""
    raw_mhz = machine.get("cpu_max_mhz")
    max_mhz = (
        float(raw_mhz)
        if isinstance(raw_mhz, (int, float)) and not isinstance(raw_mhz, bool)
        else None
    )
    return Host(
        machine=want(machine, "arch", str, "a string"),
        cpu=want(machine, "cpu", str, "a string"),
        cpus=want(machine, "cpus", int, "an integer"),
        memory=want(machine, "memory", int, "an integer"),
        virtual=virtual_of(machine),
        device=parse_device(machine["device"]) if "device" in machine else None,
        caches=parse_caches(machine),
        numa_nodes=optional(machine, "numa_nodes", int, "an integer"),
        smt=virtual_of(machine, "smt"),
        governor=optional(machine, "governor", str, "a string"),
        gpu=parse_gpu(machine),
        os=parse_os(machine),
        cmdline=optional(machine, "cmdline", str, "a string"),
        page_size=optional(machine, "page_size", int, "an integer"),
        swap=optional(machine, "swap", int, "an integer"),
        mm=parse_mm(machine),
        cpu_max_mhz=max_mhz,
        memory_hw=_parse_memory_hw(machine),
        nvme_devs=_parse_nvme_devs(machine),
    )


def parse_invocation(data: object) -> Invocation:
    fields = json_object(data, "an invocation is not a JSON object")
    producer = json_object(member(fields, "producer"), "producer is not a JSON object")
    machine = json_object(member(fields, "machine"), "machine is not a JSON object")
    phys = (
        _parse_host(json_object(fields["host"], "host is not a JSON object"))
        if "host" in fields
        else None
    )
    resources, resources_meta = parse_resources(fields, "resources")
    server, server_meta = parse_resources(fields, "server")
    return Invocation(
        producer=Producer(
            name=want(producer, "name", str, "a string"),
            version=want(producer, "version", str, "a string"),
        ),
        origin=want(fields, "origin", str, "a string"),
        run=want(fields, "run", str, "a string"),
        started=want(fields, "started", str, "a string"),
        seconds=seconds_of(fields),
        host=_parse_host(machine),
        physical_host=phys,
        resources=resources,
        server=server,
        resources_meta=resources_meta,
        server_meta=server_meta,
        metrics=(
            tuple(map(parse_metric, items(fields, "metrics")))
            if "metrics" in fields
            else ()
        ),
        histograms=(
            tuple(map(parse_histogram, items(fields, "histograms")))
            if "histograms" in fields
            else ()
        ),
        fingerprint=(
            strings(fields, "fingerprint") if "fingerprint" in fields else None
        ),
        kmsg=optional(fields, "kmsg", str, "a string"),
        crash=optional(fields, "crash", str, "a string"),
        line=optional(fields, "line", str, "a string"),
        job_url=optional(fields, "job_url", str, "a string"),
    )


def latest[T](found: Sequence[T], when: Callable[[T], str]) -> T:
    """The item that started last; of those that started together, the last."""
    return max(reversed(found), key=when)


# A Message-ID as a directory names it: an "@", and nothing that reads as a
# path (README.md).
MESSAGE_ID = re.compile(r"[^<>\s/]+@[^<>\s/]+")


@dataclass(frozen=True, slots=True)
class Subject:
    """What a record is of: a commit, or what narrows it, or a series."""

    project: str
    # The commit, whole; "" for a series, which message_id names.
    commit: str = ""
    message_id: str = ""
    file: str | None = None
    test: str | None = None
    # BASE..COMMIT, for a tool that read the commits as patches.
    range: str | None = None


def parse_build(data: object) -> Build:
    """A build as an entry names it, which the directories of a page can hold."""
    fields = json_object(data, "build is not a JSON object")
    configuration = strings(fields, "configuration")
    if not configuration:
        raise RecordError("configuration is empty")
    if not all(PROFILE.fullmatch(name) for name in configuration):
        raise RecordError("configuration names what is no profile")
    if len(JOIN.join(configuration).encode()) > NAME_MAX:
        raise RecordError(f"configuration is longer than {NAME_MAX} bytes")
    arch = want(fields, "arch", str, "a string")
    if arch not in ARCHES:
        raise RecordError("arch is no ARCH of kbuild's")
    compiler = want(fields, "compiler", str, "a string")
    if compiler not in COMPILERS:
        raise RecordError("compiler is not clang or gcc")
    return Build(configuration, arch, compiler)


def build_of(data: object) -> Build | None:
    """The build an entry names; None for none."""
    fields = json_object(data, "an entry is not a JSON object")
    return parse_build(fields["build"]) if "build" in fields else None


def parse_subject(data: object) -> Subject:
    """A record's subject: a series' when it names a Message-ID, else a commit's."""
    fields = json_object(data, "subject is not a JSON object")
    project = want(fields, "project", str, "a string")
    if "message_id" in fields:
        message_id = want(fields, "message_id", str, "a string")
        if not MESSAGE_ID.fullmatch(message_id):
            raise RecordError("message_id is not a Message-ID")
        return Subject(project, message_id=message_id)
    return Subject(
        project,
        commit=want(fields, "commit", str, "a string"),
        file=optional(fields, "file", str, "a string"),
        test=optional(fields, "test", str, "a string"),
        range=optional(fields, "range", str, "a string"),
    )


def expected_of(fields: Mapping[str, object], status: Status) -> bool | None:
    """Whether an entry's skip was expected; None where its producer gave no list."""
    if "expected" not in fields:
        return None
    expected = fields["expected"]
    if not isinstance(expected, bool):
        raise RecordError("expected is not a boolean")
    if status is not Status.SKIPPED:
        raise RecordError("expected is given of no skip")
    return expected


def parse_entry(data: object, subject: Subject | None = None) -> Record:
    """An entry of a record of subject, with its latest invocation."""
    fields = json_object(data, "an entry is not a JSON object")
    try:
        status = Status(want(fields, "status", str, "a string"))
    except ValueError as error:
        raise RecordError("status is not pass, fail, skip or error") from error
    seen = items(fields, "invocations", empty=False)
    invoked = list(map(parse_invocation, seen))
    last = latest(invoked, lambda invocation: invocation.started)
    # by_build() sorts the entry into its build's tree by it; here it is
    # only read.
    build_of(fields)
    return Record(
        status=status,
        exit=want(fields, "exit", int, "an integer"),
        output=optional(fields, "output", str, "a string") or "",
        command=want(fields, "command", str, "a string"),
        env=parse_env(member(fields, "env")),
        tools=tuple(map(parse_tool, items(fields, "tools", empty=False))),
        config=optional(fields, "config", str, "a string"),
        job=optional(fields, "job", str, "a string"),
        shape=optional(fields, "shape", str, "a string"),
        expected=expected_of(fields, status),
        seconds=last.seconds,
        crash=last.crash,
        line=last.line,
        job_url=last.job_url,
        started=last.started,
        first=min(invocation.started for invocation in invoked),
        producer=last.producer,
        host=last.host,
        origin=last.origin,
        run=last.run,
        resources=last.resources,
        server=last.server,
        resources_meta=last.resources_meta,
        server_meta=last.server_meta,
        file=subject.file if subject else None,
        test=subject.test if subject else None,
        range=subject.range if subject else None,
        series_check=subject is not None and subject.range is not None,
        runs=len(invoked),
        invocations=tuple(sorted(invoked, key=lambda invocation: invocation.started)),
    )


def parse_entries(data: object) -> tuple[Record, ...]:
    """Every entry of a record file from its decoded JSON, or RecordError."""
    fields = schema(data)
    subject = parse_subject(member(fields, "subject"))
    found: list[Record] = []
    for number, entry in enumerate(items(fields, "entries", empty=False), 1):
        try:
            found.append(parse_entry(entry, subject))
        except RecordError as error:
            raise RecordError(f"entry {number}: {error}") from error
    return tuple(found)


def representative(entries: Sequence[Record]) -> Record:
    """The entry a page shows of its record: the one run last."""
    return latest(entries, lambda entry: entry.started)


def parse_record(data: object) -> Record:
    """A record file's representative entry, or RecordError naming what is wrong."""
    return representative(parse_entries(data))


def parse_commit(data: object) -> Commit:
    fields = json_object(data, "a commit is not a JSON object")
    return Commit(
        commit=want(fields, "commit", str, "a string"),
        subject=want(fields, "subject", str, "a string"),
        author=want(fields, "author", str, "a string"),
        link=want(fields, "link", str, "a string"),
    )


def parse_base_tree(data: object) -> BaseTree:
    fields = json_object(data, "a tree is not a JSON object")
    return BaseTree(
        remote=want(fields, "remote", str, "a string"),
        url=want(fields, "url", str, "a string"),
    )


def parse_series(data: object) -> Series:
    fields = schema(data)
    message_id = want(fields, "message_id", str, "a string")
    if message_id and not MESSAGE_ID.fullmatch(message_id):
        raise RecordError("message_id is not a Message-ID")
    return Series(
        base=want(fields, "base", str, "a string"),
        base_name=want(fields, "base_name", str, "a string"),
        commits=tuple(map(parse_commit, items(fields, "commits"))),
        unbuilt=(),
        sources=strings(fields, "sources"),
        docs=strings(fields, "docs"),
        added=strings(fields, "added"),
        base_trees=tuple(map(parse_base_tree, items(fields, "base_trees"))),
        commit=want(fields, "commit", str, "a string"),
        message_id=message_id,
        ref=want(fields, "ref", str, "a string"),
        trees=tuple(map(parse_base_tree, items(fields, "trees"))),
        lists=by_list_name(strings(fields, "lists")),
    )


def parse_objects(data: object) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """What a .config compiles of a series: the objects, and the C files not.

    It names its commit and its .config as well, which its path already gives.
    """
    fields = schema(data)
    want(fields, "commit", str, "a string")
    want(fields, "config", str, "a string")
    return strings(fields, "objects"), strings(fields, "unbuilt")


def local_cover(data: object) -> Cover | None:
    """The cover letter a series.json holds, its date as a mail gives one."""
    if "cover" not in (series := json_object(data, "not a JSON object")):
        return None
    return cover_from(json_object(series["cover"], "cover is not a JSON object"))


def cover_from(fields: Mapping[str, object]) -> Cover:
    """A cover letter, or a series' own series.json, which has its fields and more."""
    posted = "message_id" in fields
    try:
        date = want(fields, "date", str, "a string")
        when = datetime.strptime(date, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError as error:
        raise RecordError("the cover's date is no time in UTC") from error
    return Cover(
        subject=want(fields, "subject", str, "a string"),
        author=want(fields, "author", str, "a string"),
        date=format_datetime(when),
        message_id=want(fields, "message_id", str, "a string") if posted else "",
        change_id=want(fields, "change_id", str, "a string"),
        revision=want(fields, "revision", int, "an integer"),
        text=want(fields, "text", str, "a string"),
        patches=want(fields, "patches", int, "an integer") if posted else 0,
        prefixes=strings(fields, "prefixes") if "prefixes" in fields else (),
    )


def load_cover(records: Path, file: Path | None) -> Cover | Unreadable | None:
    """What a series' own series.json says of the message it was posted as."""
    if file is None or not regular(file):
        return None
    try:
        return cover_from(schema(read_json(file)))
    except RecordError as error:
        return Unreadable(file.relative_to(records).as_posix(), str(error))


def read_json(file: Path) -> object:
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except UnicodeDecodeError as error:
        raise RecordError(f"not UTF-8 at byte {error.start}") from error
    except json.JSONDecodeError as error:
        where = f"line {error.lineno} column {error.colno}"
        raise RecordError(f"not JSON: {error.msg} at {where}") from error
    except ValueError as error:
        raise RecordError("an integer too long to read") from error
    except RecursionError as error:
        raise RecordError("nested too deeply to read") from error
    except OSError as error:
        raise RecordError(error.strerror or "cannot be read") from error


def regular(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def inside(top: Path, relative: str) -> Path | None:
    """The path relative under top, when nothing on the way is a symbolic link."""
    path = top
    for name in relative.split("/"):
        path /= name
        if path.is_symlink():
            return None
    return path


def json_files(root: Path) -> list[Path]:
    """The regular .json files under root; symbolic links are skipped."""
    found = [
        file
        for directory, _, names in root.walk()
        for name in names
        if name.endswith(".json") and regular(file := directory / name)
    ]
    return sorted(found, key=lambda file: file.relative_to(root).parts)


def read_config(file: Path) -> bytes | None:
    if not regular(file):
        return None
    try:
        return file.read_bytes()
    except OSError:
        return None


def subdirs(path: Path) -> list[Path]:
    """The directories of path, and none of one that is no directory."""
    if path.is_symlink() or not path.is_dir():
        return []
    return sorted(p for p in path.iterdir() if p.is_dir() and not p.is_symlink())


def load_entry(records: Path, file: Path) -> Entry:
    try:
        return parse_record(read_json(file))
    except RecordError as error:
        return Unreadable(file.relative_to(records).as_posix(), str(error))


def load_log(records: Path, file: Path | None) -> str | Unreadable | None:
    """What b4 printed applying a series: its shazam.json's output."""
    if file is None or not regular(file):
        return None
    entry = load_entry(records, file)
    return entry if isinstance(entry, Unreadable) else entry.output


@dataclass(frozen=True, slots=True)
class Came:
    """How a commit came, which each of its builds shares.

    That is its series.json, and the cover letter of the series it came from
    and what b4 printed applying it.
    """

    series: Series | Unreadable | None = None
    cover: Cover | Unreadable | None = None
    b4_log: str | Unreadable | None = None
    report: str = ""


def load_came(records: Path, commit: Path) -> Came:
    file = commit / SERIES_JSON
    if not regular(file):
        return Came()
    try:
        series = parse_series(data := read_json(file))
        cover = local_cover(data)
    except RecordError as error:
        return Came(Unreadable(file.relative_to(records).as_posix(), str(error)))
    # A commit lies in the directory of the series it came from.
    if not series.message_id or commit.parent.name != series.message_id:
        return Came(series, cover)
    posted = inside(commit.parent, SERIES_JSON)
    shazam = inside(commit.parent, "b4/shazam.json")
    # The letter the commit holds is the tree's own; one posted is of its time.
    return Came(series, cover or load_cover(records, posted), load_log(records, shazam))


def commit_files(commit: Path) -> list[Path]:
    """The records under a commit: no series.json, nor the files of its builds.

    Nor a suite's whole run, as that of a blktests group: a producer reads
    it to reuse a base, and its tests' own records show what it holds
    (designs/format.md).
    """
    kept = (CONFIGS, OBJECTS, KMSG, JOBS)
    return [
        file
        for file in json_files(commit)
        if (parts := file.relative_to(commit).parts) != (SERIES_JSON,)
        and parts[0] not in kept
        and not (len(parts) == GROUP_DEPTH and parts[0] in TESTS)
    ]


type Built = tuple[Record, ...] | Unreadable


def _target_key(host: Host) -> tuple[object, ...]:
    """Target configuration key on one commit: Host.kind plus device queue."""
    queue = tuple(sorted(host.device.queue)) if host.device else ()
    return (host.kind, queue)


def split_targets(entry: Record) -> tuple[Record, ...]:
    """Split a measured entry whose invocations span distinct target configs."""
    if not any(inv.metrics or inv.histograms for inv in entry.invocations):
        return (entry,)
    groups: dict[tuple[object, ...], list[Invocation]] = {}
    for inv in entry.invocations:
        groups.setdefault(_target_key(inv.host), []).append(inv)
    if len(groups) <= 1:
        return (entry,)
    slices: list[Record] = []
    for invoked in groups.values():
        last = latest(invoked, lambda invocation: invocation.started)
        slices.append(
            dataclasses.replace(
                entry,
                seconds=last.seconds,
                crash=last.crash,
                line=last.line,
                job_url=last.job_url,
                started=last.started,
                first=min(invocation.started for invocation in invoked),
                producer=last.producer,
                host=last.host,
                origin=last.origin,
                run=last.run,
                resources=last.resources,
                server=last.server,
                resources_meta=last.resources_meta,
                server_meta=last.server_meta,
                runs=len(invoked),
                invocations=tuple(
                    sorted(invoked, key=lambda invocation: invocation.started)
                ),
            )
        )
    return tuple(slices)


def by_build(records: Path, file: Path) -> dict[Build | None, Built]:
    """The entries of a record file by the build each names, None for none.

    A build any of whose entries cannot be read has the file unreadable, and
    so does None of a file whose builds cannot be read.
    """
    where = file.relative_to(records).as_posix()
    try:
        fields = schema(read_json(file))
        subject = parse_subject(member(fields, "subject"))
        entries = items(fields, "entries", empty=False)
    except RecordError as error:
        return {None: Unreadable(where, str(error))}
    found: dict[Build | None, list[Record] | Unreadable] = {}
    for number, data in enumerate(entries, 1):
        build = None
        try:
            build = build_of(data)
            entry = parse_entry(data, subject)
        except RecordError as error:
            if not isinstance(found.get(build), Unreadable):
                found[build] = Unreadable(where, f"entry {number}: {error}")
            continue
        if isinstance(held := found.setdefault(build, []), list):
            held.extend(split_targets(entry))
    return {
        build: held if isinstance(held, Unreadable) else tuple(held)
        for build, held in found.items()
    }


def kept_by(runs: Mapping[str, Sequence[Record]]) -> list[str]:
    """The SHA-256 of each .config a build's runs name, the latest run's first."""
    named = sorted(
        (
            (run.started, found[1])
            for one in runs.values()
            for run in one
            if run.config and (found := DIGEST.fullmatch(run.config))
        ),
        reverse=True,
    )
    return list(dict.fromkeys(digest for _, digest in named))


def kept_file(directory: Path, kind: str, digests: Sequence[str]) -> Path | None:
    """The first file under a commit's config/ or objects/ of the digests given."""
    suffix = ".config" if kind == CONFIGS else ".json"
    for digest in digests:
        file = inside(directory, f"{kind}/{digest}{suffix}")
        if file is not None and regular(file):
            return file
    return None


def load_tree(
    records: Path, directory: Path, key: Key, found: Mapping[str, Built], came: Came
) -> tuple[Tree, list[str]]:
    """A build's records, with the .config and the objects of its latest run.

    directory is the commit's, and found the build's records by name. Of
    no build, the commit's entries that name none. With the tree, the paths
    under the commit of the files it was read from.
    """
    project, commit, build = key
    runs = {name: one for name, one in found.items() if not isinstance(one, Unreadable)}
    entries: dict[str, Entry] = {
        name: one if isinstance(one, Unreadable) else representative(one)
        for name, one in found.items()
    }
    files = [f"{name}.json" for name in found]
    series = came.series
    config = None
    if build:
        digests = kept_by(runs)
        if file := kept_file(directory, CONFIGS, digests):
            config = read_config(file)
            files.append(file.relative_to(directory).as_posix())
        objects = kept_file(directory, OBJECTS, digests)
        if objects and isinstance(series, Series):
            files.append(objects.relative_to(directory).as_posix())
            try:
                compiled, unbuilt = parse_objects(read_json(objects))
                series = dataclasses.replace(series, objects=compiled, unbuilt=unbuilt)
            except RecordError as error:
                where = objects.relative_to(records).as_posix()
                entries[OBJECTS] = Unreadable(where, str(error))
    logs = kmsg_of(directory, runs)
    files += [f"{KMSG}/{digest.removeprefix('sha256:')}.log" for digest in logs]
    jobs = jobs_of(directory, runs)
    files += [f"{JOBS}/{digest.removeprefix('sha256:')}.job" for digest in jobs]
    report_file = directory / "report.md"
    report_text = ""
    if report_file.is_file():
        report_text = report_file.read_text("utf-8", errors="replace")
        files.append("report.md")
    entry_reports: dict[str, str] = {}
    for name in found:
        md = inside(directory, f"{name}.md")
        if md is not None and regular(md):
            entry_reports[name] = md.read_text("utf-8", errors="replace")
            files.append(f"{name}.md")
    tree = Tree(
        project,
        commit,
        build,
        records=entries,
        series=series,
        config=config,
        recorded=None,
        cover=came.cover,
        b4_log=came.b4_log,
        report=report_text,
        reports=entry_reports,
        runs=runs,
        kmsg=logs,
        jobs=jobs,
    )
    return tree, files


def jobs_of(directory: Path, runs: Mapping[str, Sequence[Record]]) -> dict[str, str]:
    """The job files a commit keeps of the runs given, by the hash each names."""
    jobs: dict[str, str] = {}
    for one in runs.values():
        for entry in one:
            if not entry.job or entry.job in jobs:
                continue
            if not (found := DIGEST.fullmatch(entry.job)):
                continue
            file = inside(directory, f"{JOBS}/{found[1]}.job")
            if file is not None and (text := read_config(file)) is not None:
                jobs[entry.job] = text.decode(errors="replace")
    return jobs


def kmsg_of(directory: Path, runs: Mapping[str, Sequence[Record]]) -> dict[str, str]:
    """The kernel logs a commit keeps of the runs given, by the hash each names."""
    logs: dict[str, str] = {}
    for one in runs.values():
        for invocation in (i for entry in one for i in entry.invocations):
            if not (found := DIGEST.fullmatch(invocation.kmsg or "")):
                continue
            file = inside(directory, f"{KMSG}/{found[1]}.log")
            if file is not None and (text := read_config(file)) is not None:
                logs[invocation.kmsg or ""] = text.decode(errors="replace")
    return logs


def last_of(
    history: Mapping[tuple[str, ...], Recorded], tree: Tree, files: Iterable[str]
) -> Recorded | None:
    """The last commit of the records that changed a file a tree was read from.

    A run of one build changes the records its builds share, so it dates
    each of them.
    """
    found = [one for file in files if (one := history.get((*tree.key[:2], file)))]
    return max(found, key=lambda one: one.when, default=None)


def projects(records: Path) -> list[Path]:
    return [
        path
        for path in subdirs(records)
        if not path.name.startswith(".") and path.name != COMPARISONS
    ]


def directories(project: Path) -> list[Path]:
    """The directories of a project's commits and series, by name.

    They lie under its days, YYYY/MM/DD, and its releases, and each commit
    a series became in the series' directory, where a commit's alone holds
    series.json.
    """
    found: list[Path] = []
    for top in subdirs(project):
        homes = [top]
        if YEAR.fullmatch(top.name):
            homes = [day for month in subdirs(top) for day in subdirs(month)]
        for path in (path for home in homes for path in subdirs(home)):
            found.append(path)
            if is_message(path.name):
                found += [one for one in subdirs(path) if regular(one / SERIES_JSON)]
    return sorted(found, key=lambda path: path.name)


def load(records: Path, history: Mapping[tuple[str, ...], Recorded]) -> list[Tree]:
    """Every commit's records, of no build first, then of each of its builds.

    The directory of a series, its Message-ID, is no commit. A build's
    records are its entries in each record file under the commit.
    """
    trees: list[Tree] = []
    for project in projects(records):
        for commit in directories(project):
            if is_message(commit.name):
                continue
            builds: dict[Build | None, dict[str, Built]] = {}
            for file in commit_files(commit):
                name = file.relative_to(commit).with_suffix("").as_posix()
                for build, found in by_build(records, file).items():
                    builds.setdefault(build, {})[name] = found
            if not builds:
                continue
            came = load_came(records, commit)
            # By their directories, no build first.
            for build in sorted(builds, key=lambda one: one.parts if one else ()):
                key = (project.name, commit.name, build)
                tree, files = load_tree(records, commit, key, builds[build], came)
                recorded = last_of(history, tree, files)
                trees.append(dataclasses.replace(tree, recorded=recorded))
    return trees


def fold_earlier(trees: list[Tree]) -> list[Tree]:
    """The trees, the build of each series' earlier commits folded into its tree.

    An earlier commit's tree is one whose series.json lists no commits, names
    that commit and is no series' base; a tree with changes not committed is
    not its commit's.
    """
    earlier: dict[Key, Key] = {}
    bases: set[Key] = set()
    for tree in trees:
        if isinstance(series := tree.series, Series) and series.commits:
            bases.add((tree.project, series.base_name, tree.build))
            for commit in series.commits[:-1]:
                earlier[tree.project, commit.commit, tree.build] = tree.key
    folded: dict[Key, dict[str, Entry]] = {}
    kept: list[Tree] = []
    for tree in trees:
        came = tree.series
        own = isinstance(came, Series) and not came.commits
        clean = not tree.commit.endswith(DIRTY)
        commit = came.commit if isinstance(came, Series) else ""
        key = earlier.get((tree.project, commit, tree.build)) if own and clean else None
        build = tree.records.get(BUILD)
        if key is None or tree.key in bases or not build:
            kept.append(tree)
            continue
        if isinstance(build, Record):
            build = dataclasses.replace(build, series_check=True)
        folded.setdefault(key, {})[f"{BISECT}/{commit}"] = build
    return [
        (
            dataclasses.replace(tree, records={**tree.records, **folded[tree.key]})
            if tree.key in folded
            else tree
        )
        for tree in kept
    ]


def load_unapplied(
    records: Path,
    history: Mapping[tuple[str, ...], Recorded],
    trees: Iterable[Tree] = (),
) -> list[Unapplied]:
    """Each series by its Message-ID that no commit of trees came from.

    Its last record, of APPLIERS, did not pass, or is of fetching it alone.
    """
    named = {
        (tree.project, series.message_id)
        for tree in trees
        if isinstance(series := tree.series, Series)
    }
    found: list[Unapplied] = []
    for project in projects(records):
        for directory in directories(project):
            if (
                not is_message(directory.name)
                or (project.name, directory.name) in named
            ):
                continue
            for applier, key in APPLIERS:
                file = inside(directory, f"{key}.json")
                if file is None or not regular(file):
                    continue
                entry = load_entry(records, file)
                applied = isinstance(entry, Record) and entry.status is Status.PASSED
                if key == FETCH or not applied:
                    cover = load_cover(records, inside(directory, SERIES_JSON))
                    recorded = history.get((project.name, directory.name))
                    found.append(
                        Unapplied(
                            project.name,
                            applier,
                            directory.name,
                            key,
                            entry,
                            cover,
                            recorded,
                        )
                    )
                break
    return found


def run_git(git: str, records: Path, *args: str) -> bytes | None:
    # git is the absolute path shutil.which found, args are this file's own
    # literals, and no shell runs.
    done = subprocess.run(  # noqa: S603
        [git, "-C", str(records), *args],
        capture_output=True,
        check=False,
    )
    return done.stdout if done.returncode == 0 else None


def git_of(records: Path) -> str | None:
    """The path of git when records is the top of its own checkout, else None."""
    git = shutil.which("git")
    if git is None:
        return None
    top = run_git(git, records, "rev-parse", "--show-toplevel")
    if top is None:
        return None
    if Path(os.fsdecode(top.rstrip(b"\n"))).resolve() != records.resolve():
        return None
    return git


def head_of(git: str, records: Path) -> Head | None:
    out = run_git(
        git, records, "log", "--max-count=1", "--abbrev=12", "--format=%h%x09%cI"
    )
    if not out:
        return None
    commit, _, when = out.decode().strip().partition("\t")
    return Head(commit, datetime.fromisoformat(when).astimezone(UTC))


def tree_of(
    parts: Sequence[str], is_commit: Callable[[tuple[str, ...]], bool]
) -> tuple[str, ...] | None:
    """What a file of the records is of, or None.

    A file of a series is its project and Message-ID's, and a file under a
    commit its project's, commit's and own path below the commit: a tree is
    of its builds' files there. The day, the release or the series they lie
    in is no part of a page's address. is_commit tells a commit in a series
    from a tool's directory there, by its directories from the top of the
    records.
    """
    project, *rest = parts
    dated = bool(rest) and YEAR.fullmatch(rest[0]) is not None
    home, rest = (rest[:3], rest[3:]) if dated else (rest[:1], rest[1:])
    within = dated and bool(rest[2:]) and is_message(rest[0])
    if within and is_commit((project, *home, *rest[:2])):
        rest = rest[1:]
    match rest:
        case [name, *below] if below and is_message(name):
            return (project, name)
        case [commit, *below] if below and below != [SERIES_JSON]:
            return (project, commit, "/".join(below))
        case _:
            return None


def history_of(git: str, records: Path) -> dict[tuple[str, ...], Recorded]:
    """When each file's records were last committed, and by which run.

    A file of a series is its series', and git commits no directory.
    """
    out = run_git(
        git,
        records,
        "log",
        "--no-renames",
        "--name-only",
        "--format=%x01%cI%x09%s",
        "-z",
    )
    history: dict[tuple[str, ...], Recorded] = {}
    current = None

    @functools.cache
    def is_commit(directory: tuple[str, ...]) -> bool:
        return regular(records.joinpath(*directory, SERIES_JSON))

    for token in (out or b"").split(b"\0"):
        if token.startswith(b"\x01"):
            when, _, subject = token[1:].decode("utf-8", "replace").partition("\t")
            current = Recorded(datetime.fromisoformat(when).astimezone(UTC), subject)
            continue
        parts = os.fsdecode(token.removeprefix(b"\n")).split("/")
        found = tree_of(parts, is_commit)
        if current is not None and found is not None:
            history.setdefault(found, current)
    return history


# Compare: how a series' records stand against its base's.


class Change(Enum):
    """How a series' record compares with its base's, in its badge's words.

    Where the series changed nothing they say little more than its verdict
    (designs/site.md).
    """

    PASSES_ON_BOTH = "pass"
    FIXED = "fixed"
    INTRODUCED = "introduced"
    UNSTABLE = "unstable"
    NEW_LINES = "fails on base and series, with new lines"
    NOTHING_NEW = "fails on base and series"
    SKIPS_ON_BOTH = "skip"
    SKIPS = "skips, runs on the base"
    PASSES_BASE_SKIPS = "passes, skips on the base"
    FAILS_BASE_SKIPS = "fails, skips on the base"
    UNEXPECTED_SKIP = "skips, not expected"
    NO_BASE = "no base record"
    NO_SERIES = "no series record"
    UNREADABLE = "unreadable record"
    UNREADABLE_BASE = "unreadable base record"
    ERRORS = "error, no verdict"
    BASE_ERRORS = "error on the base, no verdict"

    @property
    def kind(self) -> str:
        return KIND[self]


# A badge's colour: what the series changed, not its verdict.
KIND = {
    Change.PASSES_ON_BOTH: "none",
    Change.FIXED: "pass",
    Change.INTRODUCED: "fail",
    Change.UNSTABLE: "warn",
    Change.NEW_LINES: "fail",
    Change.NOTHING_NEW: "none",
    Change.SKIPS_ON_BOTH: "none",
    Change.SKIPS: "warn",
    Change.PASSES_BASE_SKIPS: "pass",
    Change.FAILS_BASE_SKIPS: "fail",
    Change.UNEXPECTED_SKIP: "fail",
    Change.NO_BASE: "none",
    Change.NO_SERIES: "none",
    Change.UNREADABLE: "warn",
    Change.UNREADABLE_BASE: "warn",
    Change.ERRORS: "error",
    Change.BASE_ERRORS: "error",
}
# What a series' own record shows, beside its own, when it changed.
OWN_CHANGES = frozenset({Change.INTRODUCED, Change.ERRORS})
# The changes whose words leave the series' verdict unsaid, so the record's
# own badge shows beside them.
UNSAID = frozenset({Change.NO_BASE, Change.UNREADABLE_BASE, Change.BASE_ERRORS})
# A finding of the series' own failure or error, which its page opens.
FAILURES = frozenset(
    {
        Change.INTRODUCED,
        Change.NEW_LINES,
        Change.FAILS_BASE_SKIPS,
        Change.UNEXPECTED_SKIP,
        Change.ERRORS,
    }
)
# What a comparison says when the base's run it is set against differs.
CONFIGURED_DIFFERENTLY = "configured differently"
RAN_DIFFERENTLY = "ran differently"
TOOLS_DIFFER = "tools differ"
TOOLS_THAT_DIFFER = "Tools that differ from the base:"


class Own(Enum):
    """Why a series' record has no base record, though none is missing."""

    SERIES_ONLY = "series check"
    NEW_IN_SERIES = "new file"


# What a check of a file the series adds is set against: a base record that
# passed and printed nothing, so its failure is introduced and each line new.
NOTHING = Record(Status.PASSED, exit=0, output="", command="")


class Mark(Enum):
    """A line of a diff: in both outputs, new in the series', or gone from it."""

    SAME = "same"
    ADDED = "added"
    GONE = "gone"


@dataclass(frozen=True, slots=True)
class Row:
    """A line of a diff, as the output that holds it printed it."""

    mark: Mark
    text: str


class Unit(Enum):
    """What a comparison counts: output lines, or a compiler's findings."""

    LINE = "line"
    FINDING = "finding"


@dataclass(frozen=True, slots=True)
class PassFail:
    """How many runs of one side's entries that ran the same passed and failed."""

    passed: int = 0
    failed: int = 0

    @property
    def unstable(self) -> bool:
        return bool(self.passed and self.failed)

    @property
    def runs(self) -> int:
        return self.passed + self.failed

    @property
    def text(self) -> str:
        """Its counts but a 0: "3 pass, 2 fail", "5 pass", or ""."""
        counts = ((self.passed, "pass"), (self.failed, "fail"))
        return ", ".join(f"{count} {word}" for count, word in counts if count)


def pass_fail(entries: Iterable[Record]) -> PassFail:
    """The runs of entries that passed and that failed; skips and errors aside."""
    runs = Counter[Status]()
    for entry in entries:
        runs[entry.status] += entry.runs
    return PassFail(runs[Status.PASSED], runs[Status.FAILED])


@dataclass(frozen=True, slots=True)
class Comparison:
    change: Change
    # When both are records: how many of the series' output lines, or
    # findings, the base's lacks and of the base's the series' lacks,
    # counted, and the diff.
    new: int = 0
    gone: int = 0
    rows: tuple[Row, ...] = ()
    # Whether both records name the .config they ran under, and differ.
    reconfigured: bool = False
    # Why the series' record was set against NOTHING, or None.
    own: Own | None = None
    unit: Unit = Unit.LINE
    # Whether no entry of the base's record ran the command and environment
    # the series' did, so it is set against the base's representative
    # instead.
    ran_differently: bool = False
    # Each tool the base's entry and the series' differ in. They are set
    # against each other all the same, and the reader judges whether the
    # comparison holds (designs/format.md).
    tools: tuple[Differing, ...] = ()
    # The samples of the base's entry that ran what the series' ran, on a
    # machine like the one of the series' latest run, and how many of its
    # runs with numbers ran on another.
    against: tuple[Metric, ...] = ()
    unlike: int = 0
    # Each attribute of the device's queue that the latest runs of the two
    # entries differ in: its name, the base's value and the series', None
    # where a side has none.
    queue: tuple[tuple[str, str | None, str | None], ...] = ()
    # The device of the base's entry, as its latest run names it, or None.
    device: Device | None = None
    # What the runs of the base's entry took, and what their servers did,
    # as taken() gathers them.
    resources: tuple[tuple[Figure, ...], ...] = ()
    server: tuple[tuple[Figure, ...], ...] = ()
    # Of an UNSTABLE one: how the runs compare_entry() counts passed and
    # failed, the series', then the base's.
    sides: tuple[PassFail, PassFail] = (PassFail(), PassFail())
    # The seconds of the runs run_times() sets against each other, the
    # series', then the base's; both empty where it sets none.
    took: tuple[tuple[float, ...], tuple[float, ...]] = ((), ())

    @property
    def sampled(self) -> bool:
        """Whether took holds ENOUGH runs a side to judge by their ranges."""
        return min(map(len, self.took)) >= ENOUGH

    @property
    def medians(self) -> tuple[float, float] | None:
        """The medians of took, the series' then the base's, where they lie apart."""
        return apart(*self.took)

    @property
    def kind(self) -> str:
        """Its badge's colour: a series' own record's is plain unless it changed."""
        if self.own is not None and self.change not in OWN_CHANGES:
            return "none"
        return self.change.kind

    @property
    def says_verdict(self) -> bool:
        """Whether its badge gives the series' verdict; UNSTABLE says it has none."""
        if self.own is not None:
            return self.change in OWN_CHANGES
        return self.change not in UNSAID

    @property
    def notes(self) -> list[str]:
        """How the base's run differs from the series': its .config, or what ran."""
        found = [(CONFIGURED_DIFFERENTLY, self.reconfigured)]
        found.append((RAN_DIFFERENTLY, self.ran_differently))
        found.append((TOOLS_DIFFER, bool(self.tools)))
        return [note for note, differs in found if differs]

    @property
    def context(self) -> int:
        """The rows a diff draws either side of a change: no other finding."""
        return 0 if self.unit is Unit.FINDING else CONTEXT

    def counts(self, *, both: bool = True) -> str:
        """The counts new and gone, a 0 only for lines if both, findings named."""
        lines = self.unit is Unit.LINE
        shown = [
            f"{sign}{count}"
            for sign, count in (("+", self.new), ("\N{MINUS SIGN}", self.gone))
            if count or (both and lines)
        ]
        if not lines:
            shown.append("finding" if self.new + self.gone == 1 else "findings")
        return " ".join(shown)

    @property
    def label(self) -> str:
        if self.own is not None:
            found = [self.own.value]
            if self.change in OWN_CHANGES:
                found.append(self.change.value)
            if self.new:
                found.append(self.counts(both=False))
            return ", ".join(found)
        if any(side.runs for side in self.sides):
            named = zip(("series", "base"), self.sides, strict=True)
            said = [f"{side} {runs.text}" for side, runs in named if runs.text]
            return f"{self.change.value}: {'; '.join(said)}"
        if self.change is Change.NEW_LINES:
            return f"{Change.NOTHING_NEW.value}, {self.counts()}"
        if self.change is Change.NOTHING_NEW and (self.new or self.gone):
            return f"{self.change.value}, {self.counts(both=False)}"
        changed = self.new or self.gone
        if changed and self.change in {
            Change.PASSES_ON_BOTH,
            Change.FIXED,
            Change.INTRODUCED,
        }:
            return f"{self.change.value}, {self.counts()}"
        return self.change.value


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def lines(text: str) -> list[str]:
    """The lines of text, split at newlines only; a final newline ends the last."""
    # Not record.lines(): a page draws the lines in order, a lone CR as a picture.
    return text.removesuffix("\n").split("\n") if text else []


def unplaced(line: str) -> str:
    """The line without what moves when a series moves code or a test runs again."""
    # Not record.unmoved() alone: a series moves code, so positions go as well.
    line = GUTTER.sub("|", POSITION.sub(r"\1", unmoved(line)))
    return STORE.sub("/nix/store/-", LINE.sub("line", line))


def added(now: str, then: str) -> frozenset[int]:
    """The indices of the lines of now that then lacks, counted, positions aside."""
    have = Counter(unplaced(line) for line in lines(then))
    new: set[int] = set()
    for index, line in enumerate(lines(now)):
        key = unplaced(line)
        if have[key]:
            have[key] -= 1
        else:
            new.add(index)
    return frozenset(new)


def matched[T](
    old: Sequence[T], new: Sequence[T], key: Callable[[T], Hashable]
) -> list[tuple[Mark, T]]:
    """The items of old set against those of new by their keys, each marked.

    An item left unmatched on both sides only moved, and shows as new holds it.
    """
    old_keys = [key(item) for item in old]
    new_keys = [key(item) for item in new]
    blocks = SequenceMatcher(None, old_keys, new_keys, autojunk=False).get_opcodes()
    unmatched = [block for block in blocks if block[0] != "equal"]
    moved = Counter(old_keys[i] for _, i1, i2, _, _ in unmatched for i in range(i1, i2))
    moved &= Counter(
        new_keys[j] for _, _, _, j1, j2 in unmatched for j in range(j1, j2)
    )
    old_moved, new_moved = moved.copy(), moved.copy()
    marks: list[tuple[Mark, T]] = []
    for op, i1, i2, j1, j2 in blocks:
        if op == "equal":
            marks.extend((Mark.SAME, item) for item in new[j1:j2])
            continue
        for match, item in zip(old_keys[i1:i2], old[i1:i2], strict=True):
            if old_moved[match]:
                old_moved[match] -= 1
            else:
                marks.append((Mark.GONE, item))
        for match, item in zip(new_keys[j1:j2], new[j1:j2], strict=True):
            if new_moved[match]:
                new_moved[match] -= 1
                marks.append((Mark.SAME, item))
            else:
                marks.append((Mark.ADDED, item))
    return marks


def diff(then: str, now: str, key: Callable[[str], str] = unplaced) -> tuple[Row, ...]:
    """The base's output (then) set against the series' (now) by line keys."""
    return tuple(
        Row(mark, line) for mark, line in matched(lines(then), lines(now), key)
    )


@dataclass(frozen=True, slots=True)
class Chunk:
    """A finding, its head and the lines under it, or a line before the first."""

    lines: tuple[str, ...]
    finding: bool

    @property
    def key(self) -> tuple[bool, str]:
        return self.finding, unplaced(self.lines[0])

    @property
    def drawn(self) -> tuple[str, ...]:
        """The lines a diff draws: a finding's head, quote and notes, else all."""
        if not self.finding:
            return self.lines
        head, *rest = self.lines
        quote = list(takewhile(QUOTED.match, rest))
        notes = [
            line
            for line in rest[len(quote) :]
            if NOTE.match(line) and not MACRO.match(line)
        ]
        return (head, *quote, *notes)


def chunks(text: str) -> list[Chunk]:
    """Each line before the first finding alone, then each finding whole."""
    rows = lines(text)
    heads = [index for index, line in enumerate(rows) if DIAGNOSTIC.match(line)]
    first = heads[0] if heads else len(rows)
    alone = [Chunk((line,), finding=False) for line in rows[:first]]
    ends = pairwise([*heads, len(rows)])
    return alone + [Chunk(tuple(rows[start:end]), finding=True) for start, end in ends]


def by_findings(then: str, now: str) -> tuple[int, int, tuple[Row, ...]] | None:
    """The findings new and gone and the diff, or None when neither has one.

    A finding is matched by its head, positions aside, and marked whole; one
    in both shows as the series printed it. The lines before the first diff
    as lines, but for clang's count, and count for nothing.
    """
    old, new = (
        [c for c in chunks(text) if c.finding or not GENERATED.fullmatch(c.lines[0])]
        for text in (then, now)
    )
    if not any(chunk.finding for chunk in (*old, *new)):
        return None
    marks = matched(old, new, lambda chunk: chunk.key)
    counted = Counter(mark for mark, chunk in marks if chunk.finding)
    rows = tuple(Row(mark, line) for mark, chunk in marks for line in chunk.drawn)
    return counted[Mark.ADDED], counted[Mark.GONE], rows


def skip_change(now: Status, then: Status) -> Change:
    """How a test that skipped on the series or on the base compares."""
    if now is Status.SKIPPED:
        return Change.SKIPS_ON_BOTH if then is Status.SKIPPED else Change.SKIPS
    if now is Status.FAILED:
        return Change.FAILS_BASE_SKIPS
    return Change.PASSES_BASE_SKIPS


def compare_records(
    now: Record, then: Record, own: Own | None = None, *, ran_differently: bool = False
) -> Comparison:
    """How now stands against then; ran_differently: then ran something else."""
    if Status.ERROR in (now.status, then.status):
        change = Change.ERRORS if now.status is Status.ERROR else Change.BASE_ERRORS
        return Comparison(change, own=own, ran_differently=ran_differently)
    if Status.SKIPPED in (now.status, then.status):
        change = skip_change(now.status, then.status)
        return Comparison(change, own=own, ran_differently=ran_differently)
    if (found := by_findings(then.output, now.output)) is not None:
        unit = Unit.FINDING
        new, gone, rows = found
    else:
        unit = Unit.LINE
        new = len(added(now.output, then.output))
        gone = len(added(then.output, now.output))
        rows = diff(then.output, now.output)
    if now.status is Status.PASSED:
        both = then.status is Status.PASSED
        change = Change.PASSES_ON_BOTH if both else Change.FIXED
    elif then.status is Status.PASSED:
        change = Change.INTRODUCED
    else:
        change = Change.NEW_LINES if new else Change.NOTHING_NEW
    both = now.config is not None and then.config is not None
    reconfigured = both and now.config != then.config
    return Comparison(change, new, gone, rows, reconfigured, own, unit, ran_differently)


def compare_alone(now: Record, *, new_file: bool) -> Comparison:
    """A series' record with no base record; new_file: it checks a file it adds.

    A check of the series itself counts by its verdict alone, since what it
    prints, such as get_maintainer's maintainers, is a report.
    """
    if now.series_check:
        change = Change.PASSES_ON_BOTH
        if now.status is Status.FAILED:
            change = Change.INTRODUCED
        elif now.status is Status.ERROR:
            change = Change.ERRORS
        return Comparison(change, own=Own.SERIES_ONLY)
    if new_file:
        return compare_records(now, NOTHING, Own.NEW_IN_SERIES)
    return Comparison(Change.NO_BASE)


def compare_entry(
    now: Entry | None,
    then: Entry | None,
    *,
    new_file: bool = False,
    runs: Sequence[Record] = (),
    mine: Sequence[Record] = (),
) -> Comparison:
    """The series' entry now set against then, its base's representative.

    Of runs, the base's entries (then alone when none are given), the one
    that ran what now ran stands in for then, the one with now's .config
    first, then the latest; without one, then does, and the comparison says
    so. unsteady() judges it where one kernel's runs both passed and failed:
    the series' entries in mine (now alone when none are given) that ran
    what now ran under its .config, and the base's in runs that ran it
    under the .config of the one standing in. The times of their runs are
    set against each other as run_times() says.
    """
    if isinstance(now, Unreadable) or now is None:
        return Comparison(Change.NO_SERIES if now is None else Change.UNREADABLE)
    # The producer judged the skip, so the base has no say (designs/site.md).
    if now.unexpected:
        return Comparison(Change.UNEXPECTED_SKIP)
    if then is None:
        return compare_alone(now, new_file=new_file)
    if isinstance(then, Unreadable):
        return Comparison(Change.UNREADABLE_BASE)
    base = runs or (then,)
    ours = [run for run in mine or (now,) if alike(run, now)]
    same = ran_same(now, base)
    if same is None:
        found = compare_records(now, then, ran_differently=True)
        found = dataclasses.replace(found, tools=tools_apart(then.named, now.named))
        return unsteady(found, pass_fail(ours), PassFail(), test=now.test is not None)
    then = same
    theirs = [run for run in base if alike(run, then)]
    found = dataclasses.replace(
        compare_records(now, then),
        tools=tools_apart(then.named, now.named),
        against=samples(then, now.host),
        unlike=len(then.measured) - len(like(then, now.host)),
        queue=requeued(now.host, then.host),
        device=then.host.device if then.host else None,
        resources=taken(then, now.host),
        server=taken(then, now.host, "server"),
    )
    counted = now.test is not None
    found = unsteady(found, pass_fail(ours), pass_fail(theirs), test=counted)
    took = run_times(
        timed(now), list(map(timed, mine or (now,))), list(map(timed, base))
    )
    return dataclasses.replace(found, took=took)


def ran_same(now: Record, base: Iterable[Record]) -> Record | None:
    """The base's entry stand_in() sets now against, whatever its tools."""
    runs = list(base)
    if now.host is not None and len(runs) > 1:
        key = _target_key(now.host)
        exact = [r for r in runs if r.host is not None and _target_key(r.host) == key]
        if exact:
            runs = exact
        else:
            same_kind = [
                r for r in runs if r.host is not None and r.host.kind == now.host.kind
            ]
            if same_kind:
                runs = same_kind
    based = list(map(timed, runs))
    then = stand_in(timed(now), based)
    return next(
        (run for run, one in zip(runs, based, strict=True) if one is then), None
    )


def like(entry: Record, host: Host | None) -> list[Invocation]:
    """An entry's runs with numbers on a machine like host, the oldest first."""
    return [run for run in entry.measured if host and run.host.kind == host.kind]


def samples(entry: Record, host: Host | None) -> tuple[Metric, ...]:
    """What an entry's runs measured on a machine like host, the oldest first."""
    return tuple(metric for run in like(entry, host) for metric in run.metrics)


def taken(
    entry: Record, host: Host | None, field: str = "resources"
) -> tuple[tuple[Figure, ...], ...]:
    """What each run of an entry took, or its server, of the runs that recorded it.

    Of a benchmark's samples, the runs samples() takes; of any other entry,
    its latest run alone.
    """
    runs = like(entry, host) if entry.repeated else (entry,)
    return tuple(found for run in runs if (found := getattr(run, field)))


def requeued(
    now: Host | None, then: Host | None
) -> tuple[tuple[str, str | None, str | None], ...]:
    """Each queue attribute two machines' devices differ in: name, then's, now's."""
    if not (now and then and now.device and then.device):
        return ()
    ours, theirs = dict(now.device.queue), dict(then.device.queue)
    return tuple(
        (name, theirs.get(name), ours.get(name))
        for name in dict.fromkeys([*ours, *theirs])
        if ours.get(name) != theirs.get(name)
    )


def timed(entry: Record) -> Timed:
    """An entry as record.run_times() reads it."""
    runs = tuple((i.started, i.host.label, i.seconds) for i in entry.invocations)
    return Timed(entry.named, entry.ran, entry.config, entry.status.value, runs)


def alike(run: Record, shown: Record) -> bool:
    """Whether run ran what shown ran, on a kernel of the same .config."""
    return timed(run).run == timed(shown).run


# How likely, at most, the two sides' counts of a test whose runs both
# passed and failed may come by chance from one rate of failure, for the
# test to read as introduced or fixed, not unstable (designs/site.md).
CHANCE = 0.01


def unsteady(
    found: Comparison, ours: PassFail, theirs: PassFail, *, test: bool = False
) -> Comparison:
    """found, or with both sides' runs where either passed and failed.

    A test's verdict always says how many runs it rests on: one run a side
    is one sample of a test that may pass and fail on the same kernel. A
    command's does once it was run again.

    It is then INTRODUCED or FIXED where by_chance() is below CHANCE, else
    UNSTABLE.
    """
    if not (ours.unstable or theirs.unstable):
        again = test or max(ours.runs, theirs.runs) > 1
        if again and found.change in {Change.INTRODUCED, Change.FIXED}:
            return dataclasses.replace(found, sides=(ours, theirs))
        return found
    change = Change.UNSTABLE
    if ours.runs and theirs.runs and by_chance(ours, theirs) < CHANCE:
        worse = ours.failed * theirs.runs > theirs.failed * ours.runs
        change = Change.INTRODUCED if worse else Change.FIXED
    return dataclasses.replace(found, change=change, sides=(ours, theirs))


def by_chance(ours: PassFail, theirs: PassFail) -> float:
    """How likely counts as far apart as these are from one rate of failure.

    It is Fisher's exact test, two-sided: of the ways the fails of both
    sides could fall between them, those no likelier than these.
    """
    failed = ours.failed + theirs.failed
    total = math.comb(ours.runs + theirs.runs, failed)

    def likely(fails: int) -> float:
        return (
            math.comb(ours.runs, fails) * math.comb(theirs.runs, failed - fails) / total
        )

    seen = likely(ours.failed)
    least = max(0, failed - theirs.runs)
    ways = range(least, min(failed, ours.runs) + 1)
    return sum(p for p in map(likely, ways) if p <= seen * (1 + 1e-9))


# make's target that builds the Documentation directory after it, which the
# series' docs name.
HTMLDOCS = "htmldocs"


def checked_path(key: str, entry: Entry | None) -> str | None:
    """The path a per-file check looked at, else None.

    It is the file its subject names, or the Documentation directory of
    make/htmldocs/<directory>.
    """
    match key.split("/", 2):
        case [first, second, path] if (first, second) == (MAKE, HTMLDOCS):
            return path
        case _:
            return entry.file if isinstance(entry, Record) else None


def adds_file(series: Series | None, key: str, entry: Entry | None) -> bool:
    """Whether entry checks a file the series adds, an object by its C file."""
    path = checked_path(key, entry)
    if series is None or path is None:
        return False
    if path.endswith(".o"):
        path = path.removesuffix(".o") + ".c"
    return path in series.added


def covers(series: Series | None, key: str, entry: Entry | None) -> bool:
    """Whether the series was checked on what its base's entry of key checks.

    A per-file check's path must be among the series' objects, sources or
    docs; any other record is.
    """
    path = checked_path(key, entry)
    if series is None or path is None:
        return True
    lists = [p for p in (series.objects, series.sources, series.docs) if p is not None]
    return any(path in paths for paths in lists)


def compare(
    tree: Tree, base: Tree | None, series: Series | None = None
) -> dict[str, Comparison]:
    """Every record path of tree and of base, the series' set against the base's.

    A base's per-file check of a path the series was not checked on is left
    out: it belongs to another series on the same base.
    """
    mine = tree.records
    theirs: Mapping[str, Entry] = base.records if base else {}
    runs: Mapping[str, tuple[Record, ...]] = base.runs if base else {}
    keys = mine.keys() | {k for k, e in theirs.items() if covers(series, k, e)}
    found = {
        key: compare_entry(
            mine.get(key),
            theirs.get(key),
            new_file=adds_file(series, key, mine.get(key)),
            runs=runs.get(key, ()),
            mine=tree.runs.get(key, ()),
        )
        for key in sorted(keys, key=lambda key: key.split("/"))
    }
    # A test that fails on both is the base's failure whatever its lines.
    for key, comparison in found.items():
        if comparison.change is Change.NEW_LINES and key.split("/")[0] in TESTS:
            found[key] = dataclasses.replace(comparison, change=Change.NOTHING_NEW)
    # The runs of make/all after its first find the tree built (designs/site.md).
    if BUILD in found:
        found[BUILD] = dataclasses.replace(found[BUILD], took=((), ()))
    return found


class Configured(Enum):
    """How a series build's .config stands against its base build's."""

    SAME = "configured as its base"
    DIFFERENT = "configured differently from its base"
    UNKNOWN = "base configuration not recorded"


@dataclass(frozen=True, slots=True)
class Page:
    """A tree with, for a series, its base and how they compare."""

    tree: Tree
    series: Series | None
    base: Tree | None
    comparisons: Mapping[str, Comparison]
    # For a series build with a .config whose base build exists: how the two
    # .config files stand, and their diff when they differ.
    configured: Configured | None = None
    config_rows: tuple[Row, ...] = ()


def config_text(config: bytes) -> str:
    return config.decode("utf-8", "replace")


def configured(
    tree: Tree, base: Tree | None
) -> tuple[Configured | None, tuple[Row, ...]]:
    """How tree's .config stands against base's, compared line for line."""
    if base is None or tree.config is None:
        return None, ()
    if base.config is None:
        return Configured.UNKNOWN, ()
    if base.config == tree.config:
        return Configured.SAME, ()
    rows = diff(config_text(base.config), config_text(tree.config), key=str)
    return Configured.DIFFERENT, rows


def pages_of(trees: list[Tree]) -> list[Page]:
    by_key = {tree.key: tree for tree in trees}
    pages: list[Page] = []
    for tree in trees:
        series = tree.series
        if not isinstance(series, Series) or not series.commits:
            pages.append(Page(tree, None, None, {}))
            continue
        base = by_key.get((tree.project, series.base_name, tree.build))
        how, rows = configured(tree, base)
        pages.append(Page(tree, series, base, compare(tree, base, series), how, rows))
    return pages


@dataclass(frozen=True, slots=True)
class Overview:
    """A project's commit, with the page of each of its builds."""

    project: str
    commit: str
    builds: tuple[Page, ...]

    @property
    def parts(self) -> tuple[str, str]:
        return (self.project, self.commit)

    @property
    def series(self) -> Series | None:
        """The series of its first build that is one, or None for a base."""
        return next((page.series for page in self.builds if page.series), None)

    @property
    def cover(self) -> Cover | Unreadable | None:
        return self.builds[0].tree.cover

    @property
    def b4_log(self) -> str | Unreadable | None:
        return self.builds[0].tree.b4_log


def overviews_of(pages: list[Page]) -> list[Overview]:
    """The pages, in load order, grouped by commit; a commit without builds has none."""
    return [
        Overview(project, commit, tuple(group))
        for (project, commit), group in groupby(
            pages, key=lambda page: page.tree.parts[:2]
        )
    ]


# Render: HTML from the values above; nothing here reads or writes a file.

# What a count of Change.UNEXPECTED_SKIP says it counts.
UNEXPECTED_SKIPS = "skipped, not expected"
# What a findings line counts in a suite: the changes, the colour of the count
# and what its title says it is.
FINDINGS = (
    ((Change.INTRODUCED, Change.NEW_LINES), "fail", "introduced"),
    ((Change.UNSTABLE,), "warn", Change.UNSTABLE.value),
    ((Change.FAILS_BASE_SKIPS,), "fail", "failed where the base skips"),
    ((Change.UNEXPECTED_SKIP,), "fail", UNEXPECTED_SKIPS),
    ((Change.SKIPS,), "warn", "skipped where the base runs"),
    ((Change.UNREADABLE, Change.UNREADABLE_BASE), "warn", "unreadable"),
    ((Change.ERRORS, Change.BASE_ERRORS), "error", "with no verdict"),
    ((Change.NO_BASE,), "none", "without a base record"),
    ((Change.NO_SERIES,), "none", "without a series record"),
)
CLEAN = "nothing introduced or new, and no record missing a base record"
# The short name sashiko gives a list it knows by more than its local part.
LIST_NAMES = {"linux-kernel@vger.kernel.org": "LKML"}


def url(root: str, *parts: str) -> str:
    """A relative link to parts, percent-encoded so no name reads as a scheme."""
    return (root or "./") + "/".join(quote(part, safe="") for part in parts)


def output_file(key: str) -> tuple[str, ...]:
    """Where a record's whole output goes, relative to its tree's page."""
    *dirs, name = key.split("/")
    return ("output", *dirs, f"{name}.txt")


def suite_of(key: str) -> str:
    return key.partition("/")[0]


def began(tree: Tree) -> dict[str, str]:
    """Per tool, when the first invocation of any of tree's records of it started."""
    found: dict[str, str] = {}
    for key, entries in tree.runs.items():
        first = min(entry.first for entry in entries)
        found[suite_of(key)] = min(first, found.get(suite_of(key), first))
    return found


def suites(page: Page) -> list[str]:
    """A page's tools in the order their work began, then by name.

    A tool is placed by the series' records of it, or by the base's where
    the series has none; one with no record that could be read comes last.
    """
    at = {**(began(page.base) if page.base else {}), **began(page.tree)}
    keys = page.comparisons if page.series else page.tree.records
    names = {suite_of(key) for key in keys}
    return sorted(names, key=lambda name: (name not in at, at.get(name, ""), name))


def stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%d %H:%M")


def badge(kind: str, text: str) -> str:
    return f'<span class="badge {kind}">{escape(text)}</span>'


def small(text: str) -> str:
    return f'<div class="text-muted-sm">{escape(text)}</div>' if text else ""


def mono(text: str) -> str:
    return f'<span class="mono">{escape(text)}</span>'


def html_page(
    title: str, root: str, body: str, footer: str, *, scripts: Sequence[str] = ()
) -> str:
    js = f'\n<script src="{url(root, "theme.js")}"></script>'
    js += "".join(
        f'\n<script src="{url(root, script)}" defer></script>'
        for script in dict.fromkeys((*scripts, "compare.js"))
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{CSP}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<link rel="stylesheet" href="{url(root, "style.css")}?v={STYLE_HASH}">{js}
</head>
<body>
<div class="wrap">
<header><a href="{url(root, "index.html")}">{NAME}</a></header>
{body}
<footer>{escape(footer)}</footer>
</div>
</body>
</html>
"""


# The class of a row's main link, which the whole row of a table.rows follows.
ROW_LINK = "row-link"
CELL = re.compile(r"<td(?:\s[^>]*)?>")


def covered(row: str, href: str) -> str:
    """The row with a row-cover to href in each cell after its main link's first.

    The cells are render's own markup, and recorded text is escaped, so every
    <td is a cell.
    """
    cover = f'<a class="row-cover" href="{href}" tabindex="-1" aria-hidden="true"></a>'
    cells = list(CELL.finditer(row))
    for cell in reversed(cells[1:]):
        row = row[: cell.end()] + cover + row[cell.end() :]
    return row


def tree_link(root: str, tree: Tree, text: str, *, main: bool = False) -> str:
    href = url(root, *tree.parts, "index.html")
    kind = f"mono {ROW_LINK}" if main else "mono"
    return f'<a href="{escape(href)}" class="{kind}">{escape(text)}</a>'


def configuration_html(build: Build) -> str:
    """Its profiles, or its make target, a line breaking only between two."""
    return ", ".join(
        f'<span class="mono nowrap">{escape(name)}</span>'
        for name in build.configuration
    )


def build_texts(tree: Tree) -> tuple[str, str, str]:
    """Its build's configuration, arch and compiler; of no build, its name alone."""
    if (build := tree.build) is None:
        return escape(tree.named), "", ""
    return configuration_html(build), mono(build.arch), mono(build.compiler)


BUILD_HEAD = "<th>Configuration</th><th>Arch</th><th>Compiler</th>"


def build_cells(root: str, tree: Tree) -> str:
    """A row's cells under BUILD_HEAD, the first holding its main link.

    The page of no build spans the three with its name.
    """
    href = escape(url(root, *tree.parts, "index.html"))
    configuration, arch, compiler = build_texts(tree)
    link = f'<a href="{href}" class="mono {ROW_LINK}">{configuration}</a>'
    if tree.build is None:
        return f'<td colspan="3">{link}</td>'
    return f"<td>{link}</td><td>{arch}</td><td>{compiler}</td>"


def build_words(tree: Tree) -> tuple[str, ...]:
    """What a search finds its build by: each profile, its arch and its compiler."""
    if (build := tree.build) is None:
        return (tree.named,)
    return (*build.configuration, build.arch, build.compiler)


def overview_link(
    root: str, overview: Overview, text: str, *, main: bool = False
) -> str:
    href = url(root, *overview.parts, "index.html")
    kind = f"mono {ROW_LINK}" if main else "mono"
    return f'<a href="{escape(href)}" class="{kind}">{escape(text)}</a>'


def muted(text: str) -> str:
    return f'<span class="muted">{escape(text)}</span>'


def title_of(cover: Cover | Unreadable | None, series: Series) -> str:
    """The cover letter's subject, else the first commit's."""
    if isinstance(cover, Cover) and cover.subject:
        return cover.subject
    return series.commits[0].subject


def index_title(cover: Cover | Unreadable | None, series: Series) -> str:
    """The cover letter's subject, else the first commit's and how many follow."""
    if isinstance(cover, Cover) and cover.subject:
        return cover.subject
    more = len(series.commits) - 1
    return series.commits[0].subject + (f" and {more} more" if more else "")


def author_of(cover: Cover | Unreadable | None, series: Series) -> str:
    if isinstance(cover, Cover) and cover.author:
        return cover.author
    return series.commits[0].author


def author_parts(cover: Cover | Unreadable | None, series: Series) -> tuple[str, str]:
    """The name and address of the cover's From, else of the first commit's author."""
    given = series.commits[0].author
    if isinstance(cover, Cover) and cover.author:
        given = cover.author
    return person(given)


def person(given: str) -> tuple[str, str]:
    """The name and address of an author, the whole as the name if neither."""
    name, address = parseaddr(given)
    if name:
        return name, address
    return (address, "") if address else (given, "")


def date_html(cover: Cover | Unreadable | None) -> str:
    """The cover's Date as YYYY-MM-DD over its time and offset, else as given."""
    if cover is None:
        return muted("not recorded")
    if isinstance(cover, Unreadable):
        return muted("unreadable")
    if not cover.date:
        return muted("not given")
    try:
        when = parsedate_to_datetime(cover.date)
    except ValueError:
        return escape(cover.date)
    return escape(when.strftime("%Y-%m-%d")) + small(when.strftime("%H:%M %z").strip())


def web_link(value: str) -> str | None:
    """The value if it is an http or https URL with a host, else None."""
    parts = urlsplit(value)
    if value.strip() != value or parts.scheme not in {"http", "https"}:
        return None
    return value if parts.netloc else None


def thread_url(message_id: str) -> str | None:
    """The thread on lore of a Message-Id, given with or without its <>."""
    bare = bare_id(message_id)
    return f"{LORE}{quote(bare, safe='@+=')}/" if bare else None


def producers(tree: Tree) -> list[Producer]:
    """Each producer that ran the representative of a record of tree."""
    found = {
        entry.producer
        for entry in tree.records.values()
        if isinstance(entry, Record) and entry.producer is not None
    }
    return sorted(found)


def all_producers(trees: Iterable[Tree]) -> list[Producer]:
    return sorted({value for tree in trees for value in producers(tree)})


def revision_html(value: str, commits: str) -> str:
    """A revision linked to its commit, "-dirty" shown but left out of the URL."""
    if match := REVISION.fullmatch(value):
        sha, dirty = match.group(1), match.group(2) or ""
        href = escape(commits + sha)
        return f'<a href="{href}" class="mono">{escape(sha[:12] + dirty)}</a>'
    return mono(value)


def producer_html(producer: Producer) -> str:
    """A producer's name and version, linked where PRODUCER_COMMITS has it."""
    commits = PRODUCER_COMMITS.get(producer.name)
    version = revision_html(producer.version, commits) if commits else None
    return f"{mono(producer.name)} {version or mono(producer.version)}"


def producers_html(values: Iterable[Producer]) -> str:
    return ", ".join(map(producer_html, values)) or muted("not recorded")


def list_name(address: str) -> str:
    """The short name sashiko shows for a list: LKML, else the local part."""
    return LIST_NAMES.get(address.lower()) or address.rpartition("@")[0] or address


def by_list_name(addresses: Iterable[str]) -> tuple[str, ...]:
    """The lists once each, by short name, as the site shows them."""
    found = set(addresses)
    return tuple(sorted(found, key=lambda address: (list_name(address), address)))


def list_tag(address: str) -> str:
    name = escape(list_name(address))
    return f'<span class="tag" title="{escape(address)}">{name}</span>'


def lists_html(cover: Cover | Unreadable | None, lists: Sequence[str]) -> str:
    """A series' lists; without any, whether its cover letter is missing."""
    if lists:
        return "".join(map(list_tag, lists))
    if isinstance(cover, Unreadable):
        return badge("warn", "unreadable cover letter")
    if cover is None:
        return '<span class="text-muted-sm">no cover letter</span>'
    return muted("none")


def base_html(page: Page, series: Series, root: str) -> str:
    """The base's build page, linked when it has records of this build."""
    if page.base:
        return tree_link(root, page.base, series.base_name)
    return f"{mono(series.base_name)} {muted('(no records of this build)')}"


def base_trees_of(project: str, series: Series) -> list[BaseTree]:
    """The trees to link the base in: base_trees, else one by its name."""
    if series.base_trees:
        return list(series.base_trees)
    for pattern, remote, tree in TAG_TREES.get(project, ()):
        if pattern.fullmatch(series.base_name):
            return [BaseTree(remote, tree)]
    host = CODE.get(project)
    # Named as who holds it there: linux-kdevops, qemu-project.
    return [BaseTree(urlsplit(host).path.split("/")[1], host)] if host else []


def commit_url(tree: str, sha: str) -> str | None:
    """A commit on a tree's web page: git.kernel.org's cgit, GitHub's, GitLab's."""
    if web_link(tree) is None:
        return None
    commit = quote(sha, safe="")
    match urlsplit(tree).hostname:
        case "git.kernel.org":
            return f"{tree}/commit/?id={commit}"
        case "github.com":
            return f"{tree.removesuffix('.git')}/commit/{commit}"
        case "gitlab.com":
            return f"{tree.removesuffix('.git')}/-/commit/{commit}"
        case _:
            return None


def base_commit_html(project: str, series: Series) -> str:
    """The base's SHA, linked to it in the first tree that can show it."""
    text = escape(series.base[:12])
    for tree in base_trees_of(project, series):
        if href := commit_url(tree.url, series.base):
            title = escape(tree.remote)
            return f'<a href="{escape(href)}" class="mono" title="{title}">{text}</a>'
    return f'<span class="mono muted">{text}</span>'


def commit_html(overview: Overview, series: Series) -> str:
    """The commit's name, linked to it in the first of its trees that can show it."""
    text = escape(overview.commit)
    for tree in series.trees:
        if href := commit_url(tree.url, series.commit):
            title = escape(tree.remote)
            return f'<a href="{escape(href)}" class="mono" title="{title}">{text}</a>'
    return text


def ref_items(series: Series) -> list[tuple[str, str]]:
    """The ref the run was given, when it was given one."""
    return [("Ref", mono(series.ref))] if series.ref else []


def base_link(root: str, series: Series, base: Overview | None) -> str:
    """The base's overview page, linked when it has records."""
    if base:
        return overview_link(root, base, series.base_name)
    return f"{mono(series.base_name)} {muted('(no records)')}"


def recorded_of(trees: Iterable[Tree]) -> Recorded | None:
    """The latest commit of the records among trees."""
    found = [tree.recorded for tree in trees if tree.recorded]
    return max(found, key=lambda recorded: recorded.when, default=None)


def when_html(recorded: Recorded | None) -> str:
    return escape(stamp(recorded.when)) if recorded else muted("uncommitted")


def recorded_td(recorded: Recorded | None, *, dated: bool) -> str:
    return f"<td>{when_html(recorded)}</td>" if dated else ""


def quiet(text: str, meaning: str) -> str:
    return f'<span class="muted" title="{escape(meaning)}">{escape(text)}</span>'


def count_html(kind: str, total: int, meaning: str) -> str:
    return f'<b class="{kind}" title="{escape(f"{total} {meaning}")}">{total}</b>'


def amount(counts: Counter[Unit]) -> str:
    """The lines and findings counted, in words: "2 lines and 1 finding"."""
    return " and ".join(
        plural(counts[unit], unit.value) for unit in Unit if counts[unit]
    )


def findings_of(comparisons: Iterable[Comparison]) -> list[tuple[str, int, str]]:
    """Each group of FINDINGS among comparisons: its colour, count and meaning."""
    counts = Counter(comparison.change for comparison in comparisons)
    return [
        (kind, total, meaning)
        for changes, kind, meaning in FINDINGS
        if (total := sum(counts[change] for change in changes))
    ]


def suite_findings(page: Page) -> str:
    """Per suite, a check mark when clean, else its counts with their meaning.

    Its new and gone sum the lines and findings, which the title tells apart.
    """
    if not page.series:
        return muted("not set against a base")
    reconfigured = page.configured is Configured.DIFFERENT
    found = [badge("warn", Configured.DIFFERENT.value)] if reconfigured else []
    for name in suites(page):
        mine = [c for key, c in page.comparisons.items() if suite_of(key) == name]
        counts = Counter(comparison.change for comparison in mine)
        new, gone = Counter[Unit](), Counter[Unit]()
        for comparison in mine:
            new[comparison.unit] += comparison.new
            gone[comparison.unit] += comparison.gone
        shown = [
            count_html(kind, total, meaning)
            for kind, total, meaning in findings_of(mine)
        ]
        if not shown and not new.total() and not reconfigured:
            shown.append(f'<span class="pass" title="{CLEAN}">\N{CHECK MARK}</span>')
        elif fixed := counts[Change.FIXED]:
            shown.append(count_html("pass", fixed, "fixed"))
        if more := new.total():
            shown.append(quiet(f"+{more}", f"{amount(new)} new"))
        if less := gone.total():
            shown.append(quiet(f"\N{MINUS SIGN}{less}", f"{amount(gone)} gone"))
        found.append(f'<span class="suite">{" ".join([escape(name), *shown])}</span>')
    return " ".join(found) or muted("no records")


def failures(tree: Tree) -> tuple[int, int, int, int]:
    """Of tree's records: failed, skipped unexpectedly, erred, and unreadable."""
    entries = tree.records.values()
    statuses = Counter(e.status for e in entries if isinstance(e, Record))
    unexpected = sum(isinstance(e, Record) and e.unexpected for e in entries)
    unreadable = sum(isinstance(e, Unreadable) for e in entries)
    unreadable += isinstance(tree.series, Unreadable)
    return statuses[Status.FAILED], unexpected, statuses[Status.ERROR], unreadable


def failing_html(tree: Tree) -> str:
    fails, unexpected, errors, unreadable = failures(tree)
    found = [badge("fail", f"{fails} failing")] if fails else []
    if unexpected:
        found.append(badge("fail", f"{unexpected} {UNEXPECTED_SKIPS}"))
    if errors:
        found.append(badge("error", f"{errors} with no verdict"))
    if unreadable:
        found.append(badge("warn", f"{unreadable} unreadable"))
    return " ".join(found)


def findings_line(page: Page, *, dated: bool) -> str:
    """A build linked, its findings per suite and, muted, when it was recorded."""
    tree = page.tree
    when = ""
    if dated and tree.recorded:
        when = (
            f' <span class="text-muted-sm">{escape(stamp(tree.recorded.when))}</span>'
        )
    return f"<div>{tree_link('', tree, tree.named)} {suite_findings(page)}{when}</div>"


# A subject's bracketed prefix, as [PATCH v3] or [PATCH RFC v2].
PREFIX = re.compile(r"^(?:\s*\[[^\]]*\])+\s*")
RFC = re.compile(r"\bRFC\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Version:
    """A series among the versions of one, as its strip shows it."""

    parts: tuple[str, ...]
    label: str
    title: str


@dataclass(frozen=True, slots=True)
class Marks:
    """What a series' row and page show beside its records: its versions."""

    versions: tuple[Version, ...] = ()


def is_rfc(subject: str, prefixes: Sequence[str] = ()) -> bool:
    """Whether a subject's prefix marks an RFC, or one of a cover's prefixes.

    A commit's letter keeps its subject without the prefixes, and b4 keeps
    those of a branch in its tracking block.
    """
    prefix = PREFIX.match(subject)
    return any(RFC.search(one) for one in (*prefixes, prefix[0] if prefix else ""))


def version_label(number: int, *, rfc: bool) -> str:
    """Sashiko's label: v2, or RFC and RFC v2."""
    if rfc:
        return f"RFC v{number}" if number > 1 else "RFC"
    return f"v{number}"


def version_key(project: str, cover: Cover) -> tuple[str, ...] | None:
    """What links versions: b4's change-id, else the subject and the author."""
    if cover.change_id:
        return (project, "change-id", cover.change_id)
    subject = PREFIX.sub("", cover.subject).strip().lower()
    address = parseaddr(cover.author)[1].lower()
    return (project, "subject", subject, address) if subject and address else None


@dataclass(frozen=True, slots=True)
class Member:
    """A series row, as its versions are grouped and ordered."""

    parts: tuple[str, ...]
    project: str
    cover: Cover | Unreadable | None
    # The message that posted it; "" of a draft, which none did.
    message_id: str = ""
    # Of a draft: when the first run of any of its records started, in UTC
    # as a record gives it, or "" without one.
    began: str = ""


def draft_title(member: Member, cover: Cover) -> str:
    """What tells a draft from another of its revision: its commit and first run.

    The cover commit's date does not, as an amended cover keeps it.
    """
    try:
        when = datetime.strptime(member.began, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        ran = f", first run {stamp(when)}"
    except ValueError:
        ran = ""
    return f"{cover.subject} (not posted: {member.parts[-1]}{ran})"


def version_order(
    one: tuple[Member, Cover],
) -> tuple[int, bool, bool, str, tuple[str, ...]]:
    """A key by revision, drafts first, then by time, one without a time last."""
    member, cover = one
    when = member.began
    if member.message_id:
        sent = posted(cover)
        when = sent.astimezone(UTC).isoformat() if sent else ""
    return cover.revision, bool(member.message_id), not when, when, member.parts


def versions_of(group: Sequence[tuple[Member, Cover]]) -> tuple[Version, ...]:
    """The versions of one series, in order, each with its label and title.

    Two commits one message became are one posting, so neither is a resend
    of the other, and the commit's name tells them apart.
    """
    trees = Counter((cover.revision, member.message_id) for member, cover in group)
    drafts: Counter[int] = Counter()
    sent: dict[int, list[str]] = {}
    versions: list[Version] = []
    for member, cover in sorted(group, key=version_order):
        label = version_label(cover.revision, rfc=is_rfc(cover.subject, cover.prefixes))
        title = f"{cover.subject} ({cover.date})"
        several = trees[cover.revision, member.message_id] > 1
        if not member.message_id:
            drafts[cover.revision] += 1
            label += f" draft {drafts[cover.revision]}" if several else " draft"
            title = draft_title(member, cover)
        else:
            messages = sent.setdefault(cover.revision, [])
            if member.message_id not in messages:
                messages.append(member.message_id)
            if member.message_id != messages[0]:
                label += " resend"
            if several:
                title = f"{cover.subject} ({cover.date}: {member.parts[-1]})"
        versions.append(Version(member.parts, label, title))
    return tuple(versions)


def version_groups(
    members: Iterable[Member],
) -> dict[tuple[str, ...], tuple[Version, ...]]:
    """Each series of a group of two or more versions, with its group.

    A group is ordered by version. The drafts of a version come first, as
    b4 raises the revision of a branch once it is sent, in the order they
    first ran, and are numbered where it has several. Those posted follow
    by date, each after the first marked as a resend.
    """
    groups: dict[tuple[str, ...], list[tuple[Member, Cover]]] = {}
    for member in members:
        cover = member.cover
        if isinstance(cover, Cover) and (key := version_key(member.project, cover)):
            groups.setdefault(key, []).append((member, cover))
    found: dict[tuple[str, ...], tuple[Version, ...]] = {}
    for group in groups.values():
        if len(group) < 2:  # noqa: PLR2004
            continue
        versions = versions_of(group)
        for version in versions:
            found[version.parts] = versions
    return found


def version_pill(version: Version, current: tuple[str, ...], root: str) -> str:
    label, title = escape(version.label), escape(version.title)
    if version.parts == current:
        return f'<span class="lineage-badge current" title="{title}">{label}</span>'
    href = escape(url(root, *version.parts, "index.html"))
    return f'<a class="lineage-badge" href="{href}" title="{title}">{label}</a>'


def versions_html(
    versions: Sequence[Version], current: tuple[str, ...], root: str
) -> str:
    """The versions as sashiko's pills, the current one bold and unlinked."""
    if not versions:
        return ""
    pills = "".join(version_pill(version, current, root) for version in versions)
    return f'<div class="versions">{pills}</div>'


def version_items(
    marks: Marks, current: tuple[str, ...], root: str
) -> list[tuple[str, str]]:
    found = versions_html(marks.versions, current, root)
    return [("Versions", found)] if found else []


class Outcome(Enum):
    """Where a series row stands, as stats.html counts it and search.html filters."""

    INTRODUCED = "introduced"
    CLEAN = "clean"
    UNAPPLIED = "unapplied"
    FETCHED = "fetched"

    @property
    def label(self) -> str:
        return OUTCOME_LABELS[self]


OUTCOME_LABELS = {
    Outcome.INTRODUCED: "Introduced something",
    Outcome.CLEAN: "Nothing introduced",
    Outcome.UNAPPLIED: "Could not apply",
    Outcome.FETCHED: "Fetched only",
}


@dataclass(frozen=True, slots=True)
class Facts:
    """What stats.html counts of a series row, and search.html filters it by."""

    parts: tuple[str, ...]
    title: str
    href: str
    week: str
    outcome: Outcome
    checks: tuple[str, ...] = ()
    lists: tuple[str, ...] = ()


def week_of(cover: Cover | Unreadable | None) -> str:
    """The ISO week, in UTC, of a cover letter's date, or ""."""
    when = posted(cover)
    if when is None:
        return ""
    year, week, _ = when.astimezone(UTC).date().isocalendar()
    return f"{year}-W{week:02}"


def applied_facts(overview: Overview, series: Series) -> Facts:
    checks: set[str] = set()
    introduced = False
    for page in overview.builds:
        for key, comparison in page.comparisons.items():
            if comparison.change in INTRODUCING:
                introduced = True
                checks.add(suite_of(key))
    return Facts(
        overview.parts,
        index_title(overview.cover, series),
        url("", *overview.parts, "index.html"),
        week_of(overview.cover),
        Outcome.INTRODUCED if introduced else Outcome.CLEAN,
        tuple(sorted(checks)),
        series.lists,
    )


def unapplied_facts(item: Unapplied) -> Facts:
    return Facts(
        item.parts,
        unapplied_title(item),
        url("", *item.parts, "index.html"),
        week_of(item.cover),
        Outcome.FETCHED if item.fetched else Outcome.UNAPPLIED,
    )


def facts_attr(facts: Facts) -> str:
    """A row's data attributes for search.html's filters."""
    found = (
        ("lists", " ".join(facts.lists)),
        ("week", facts.week),
        ("outcome", facts.outcome.value),
        ("checks", " ".join(facts.checks)),
    )
    return "".join(f' data-{name}="{escape(value)}"' for name, value in found)


def series_row(
    overview: Overview,
    series: Series,
    base: Overview | None,
    marks: Marks,
    *,
    dated: bool,
) -> str:
    cover = overview.cover
    href = escape(url("", *overview.parts, "index.html"))
    findings = "".join(findings_line(page, dated=dated) for page in overview.builds)
    name, address = author_parts(cover, series)
    found = search_attr(
        overview.commit,
        index_title(cover, series),
        name,
        address,
        cover.message_id if isinstance(cover, Cover) else "",
        series.message_id,
        series.ref,
        *series.lists,
        *map(list_name, series.lists),
        series.base_name,
        series.base,
        *(f"{commit.subject} {commit.author}" for commit in series.commits),
        *(word for page in overview.builds for word in build_words(page.tree)),
    )
    strip = versions_html(marks.versions, overview.parts, "")
    row = (
        f"<tr{found}{facts_attr(applied_facts(overview, series))}>"
        f'<td><a href="{href}" class="{ROW_LINK}">'
        f"{escape(index_title(cover, series))}</a>"
        f'<div class="lists">{lists_html(cover, series.lists)}</div>{strip}</td>'
        f"<td>{escape(name)}{small(address)}</td><td>{date_html(cover)}</td>"
        f'<td class="num">{len(series.commits)}</td>'
        f"<td>{base_link('', series, base)} "
        f"{base_commit_html(overview.project, series)}</td><td>{findings}</td></tr>"
    )
    return covered(row, href)


def search_attr(*fields: str) -> str:
    """A row's data-search: the text the index's search matches words against."""
    return f' data-search="{escape(" ".join(filter(None, fields)).lower())}"'


def base_row(overview: Overview, *, dated: bool) -> str:
    trees = [page.tree for page in overview.builds]
    # A line each, since commas separate a build's profiles.
    shown = (
        f"{tree_link('', tree, tree.named)} {failing_html(tree)}" for tree in trees
    )
    builds = "".join(f"<div>{line.rstrip()}</div>" for line in shown)
    found = all_producers(trees)
    words = search_attr(
        overview.commit,
        *(word for tree in trees for word in build_words(tree)),
        *(producer.label for producer in found),
    )
    row = (
        f"<tr{words}>"
        f"<td>{overview_link('', overview, overview.commit, main=True)}"
        "</td>"
        f"<td>{builds}</td>{recorded_td(recorded_of(trees), dated=dated)}"
        f"<td>{producers_html(found)}</td></tr>"
    )
    return covered(row, escape(url("", *overview.parts, "index.html")))


def unapplied_title(item: Unapplied) -> str:
    """The cover letter's subject, else the Message-ID."""
    if isinstance(item.cover, Cover) and item.cover.subject:
        return item.cover.subject
    return item.name


def state_of(item: Unapplied) -> tuple[str, str]:
    """Its finding, as a badge's kind and words.

    Fetched, cannot apply when the record failed, else the record's own.
    """
    entry = item.record
    if item.fetched:
        return "none", "fetched"
    if isinstance(entry, Unreadable):
        return Change.UNREADABLE.kind, Change.UNREADABLE.value
    if entry.status is Status.FAILED:
        return "fail", "cannot apply"
    return verdict_of(entry)


def applied_html(item: Unapplied) -> str:
    return badge(*state_of(item))


def unapplied_row(item: Unapplied, marks: Marks) -> str:
    """A series row with no patches or base, linked to its own page."""
    cover = item.cover
    href = escape(url("", *item.parts, "index.html"))
    fields = [item.name]
    author = muted("not recorded")
    patches = cover.patches if isinstance(cover, Cover) else 0
    if isinstance(cover, Cover):
        name, address = person(cover.author)
        author = escape(name) + small(address) if cover.author else muted("not given")
        fields += [cover.subject, name, address, cover.message_id]
    strip = versions_html(marks.versions, item.parts, "")
    row = (
        f"<tr{search_attr(*fields)}{facts_attr(unapplied_facts(item))}>"
        f'<td><a href="{href}" class="{ROW_LINK}">{escape(unapplied_title(item))}</a>'
        f'<div class="lists">{lists_html(cover, ())}</div>{strip}</td>'
        f"<td>{author}</td><td>{date_html(cover)}</td>"
        f'<td class="num">{patches or ""}</td><td></td>'
        f"<td>{applied_html(item)}</td></tr>"
    )
    return covered(row, href)


def message_id_of(cover: Cover | Unreadable | None) -> str:
    return bare_id(cover.message_id) if isinstance(cover, Cover) else ""


def item_id(item: Unapplied) -> str:
    """The Message-ID of a series that does not apply: its cover's, else its own."""
    return message_id_of(item.cover) or item.name


def posted(cover: Cover | Unreadable | None) -> datetime | None:
    """The cover letter's Date, UTC when it gives -0000, else None."""
    if not isinstance(cover, Cover) or not cover.date:
        return None
    try:
        when = parsedate_to_datetime(cover.date)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def newest_first(when: datetime | None) -> tuple[bool, timedelta]:
    """A key that sorts later times first, and None after any."""
    return (True, timedelta()) if when is None else (False, EPOCH - when)


type Order = tuple[tuple[bool, timedelta], tuple[bool, timedelta], tuple[str, ...]]


def row_order(
    cover: Cover | Unreadable | None, when: datetime | None, parts: tuple[str, ...]
) -> Order:
    """Where a series sorts, as sashiko's: newest posted first, then by when.

    When is the last commit of its records.
    """
    return newest_first(posted(cover)), newest_first(when), parts


def recorded_when(trees: Iterable[Tree]) -> datetime | None:
    recorded = recorded_of(trees)
    return recorded.when if recorded else None


def page_name(number: int) -> str:
    return "index.html" if number == 1 else f"index-{number}.html"


def pager_html(number: int, count: int, total: int, prefix: str = "") -> str:
    """The pager sashiko shows, as links: First, Prev, where, Next, Last."""
    if count == 1:
        return ""

    def button(text: str, target: int) -> str:
        if 1 <= target <= count and target != number:
            href = escape(url("", prefix + page_name(target)))
            return f'<a class="button" href="{href}">{text}</a>'
        return f'<span class="button disabled">{text}</span>'

    return (
        '<nav class="pagination" id="pager" aria-label="Pages">'
        f"{button('First', 1)}{button('Prev', number - 1)}"
        f"<span>Page {number} of {count} ({total} total)</span>"
        f"{button('Next', number + 1)}{button('Last', count)}</nav>"
    )


class View(Enum):
    """A view of the controls bar: its name and its first page."""

    SERIES = ("Series", "index.html")
    BASES = ("Bases", "bases.html")

    @property
    def label(self) -> str:
        return self.value[0]

    @property
    def page(self) -> str:
        return self.value[1]


@dataclass(frozen=True, slots=True)
class Tally:
    """A count of the status bar, as sashiko's."""

    value: int
    label: str
    sub: str = ""


def tally_html(tally: Tally) -> str:
    sub = f' <span class="stats-sub">({escape(tally.sub)})</span>' if tally.sub else ""
    return (
        '<div class="stats-group">'
        f'<span class="stats-val">{tally.value}</span> {escape(tally.label)}{sub}'
        "</div>"
    )


# The status bar's own pages, as sashiko links them after its name.
PAGES = (
    ("About", "about.html"),
    ("Settings", "settings.html"),
    ("Stats", "stats.html"),
)
# The pages that also open as a popover of every other root page, by its id.
POPOVERS = {"about.html": "about", "settings.html": "settings"}
SEPARATOR = '<span class="stats-sep"></span>'


@dataclass(frozen=True, slots=True)
class StudyRun:
    """One run referenced by a comparison study."""

    label: str
    project: str
    commit: str
    build: str
    record: str
    anchor: str | None = None
    shape: str | None = None


@dataclass(frozen=True, slots=True)
class Study:
    """A saved N-way comparison study under comparisons/<slug>.json."""

    slug: str
    title: str
    summary: str
    baseline: int
    metrics: tuple[str, ...]
    runs: tuple[StudyRun, ...]
    report: str = ""
    histograms: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResolvedRun:
    """A StudyRun resolved to a rendered entry on a build page."""

    index: int
    spec: StudyRun
    page: Page
    key: str
    anchor: str
    entry: Record
    path: str
    config: dict[str, str]
    metrics: dict[str, dict[str, object]]


@dataclass(frozen=True, slots=True)
class Site:
    """Everything the site's pages are rendered from."""

    overviews: list[Overview]
    unapplied: Sequence[Unapplied]
    footer: str
    dated: bool
    # The revision of render that wrote the site, or None when not given.
    revision: str | None = None
    # The site's public address, which a report links to, or None.
    address: str | None = None
    # Of a project's own site (project_sites): the project its rows are of,
    # and what each project's listings put before a root page's name.
    project: str = ""
    prefixes: Mapping[str, str] = dataclasses.field(default_factory=dict[str, str])
    studies: tuple[Study, ...] = ()

    def page(self, name: str) -> str:
        """The file of this project's page that the default project has as name."""
        return self.prefixes.get(self.project, "") + name

    @property
    def members(self) -> list[Member]:
        """Each series row, with what its versions strip needs of it.

        One no commit came from lies under its Message-ID, so was posted.
        """
        found = [
            Member(
                overview.parts,
                overview.project,
                overview.cover,
                message_id=series.message_id,
                began=min(
                    (
                        when
                        for page in overview.builds
                        for when in began(page.tree).values()
                    ),
                    default="",
                ),
            )
            for overview in self.overviews
            if (series := overview.series)
        ]
        return found + [
            Member(item.parts, item.project, item.cover, message_id=item.name)
            for item in self.unapplied
        ]

    @property
    def lists(self) -> tuple[str, ...]:
        """Every mailing list of a series row, by short name, for the filter."""
        found = (
            address
            for overview in self.overviews
            if (series := overview.series)
            for address in series.lists
        )
        return by_list_name(found)

    @property
    def facts(self) -> list[Facts]:
        """The facts of every series row, as stats.html counts them."""
        found = [
            applied_facts(overview, series)
            for overview in self.overviews
            if (series := overview.series)
        ]
        return found + [unapplied_facts(item) for item in self.unapplied]

    @property
    def versions(self) -> dict[tuple[str, ...], tuple[Version, ...]]:
        return version_groups(self.members)

    @property
    def by_parts(self) -> dict[tuple[str, str], Overview]:
        return {overview.parts: overview for overview in self.overviews}

    @property
    def applied(self) -> list[Overview]:
        return [overview for overview in self.overviews if overview.series]

    @property
    def bases(self) -> list[Overview]:
        return [overview for overview in self.overviews if not overview.series]

    @property
    def series_count(self) -> int:
        """Every row of the index's series, applied or not."""
        return len(self.applied) + len(self.unapplied)

    @property
    def entries(self) -> list[Entry]:
        """Every record of the site, a series' that does not apply among them."""
        trees = (page.tree for overview in self.overviews for page in overview.builds)
        found = [entry for tree in trees for entry in tree.records.values()]
        return found + [item.record for item in self.unapplied]

    @property
    def tallies(self) -> tuple[tuple[Tally, ...], ...]:
        """The status bar's groups of counts, each group set apart."""
        records = plural(len(self.entries), "record")
        return (
            (Tally(self.series_count, "Series", records),),
            (Tally(len(self.bases), "Bases"),),
        )


def own_file(name: str, projects: Iterable[str]) -> bool:
    """Whether a project named name would overwrite a page of the site's own."""
    stems = {name, *(name.removeprefix(f"{project}-") for project in projects)}
    return any(stem in RESERVED or PAGED.fullmatch(stem) for stem in stems)


def prefixes_of(site: Site) -> dict[str, str]:
    """Each project with a row, by name, and the prefix of its listings' names.

    DEFAULT's, or without it the first's, are the root pages themselves.
    """
    found = {overview.project for overview in site.overviews}
    names = sorted(found | {item.project for item in site.unapplied})
    first = DEFAULT if DEFAULT in names else next(iter(names), "")
    return {name: "" if name == first else f"{name}-" for name in names}


def project_sites(site: Site) -> list[Site]:
    """The site of each project's rows alone, or of none: a listing is of one.

    A viewer follows one project, and a page of every project's rows has an
    empty Series where only another project, or only bases, have rows.
    """
    prefixes = prefixes_of(site)
    return [
        dataclasses.replace(
            site,
            overviews=[o for o in site.overviews if o.project == name],
            unapplied=[i for i in site.unapplied if i.project == name],
            project=name,
            prefixes=prefixes,
        )
        for name in prefixes
    ] or [site]


def page_link(name: str, href: str, page: str, here: str | None) -> str:
    """The status bar's link to page, and the button to its popover.

    The button is left out on the page itself, and when page has no popover.
    """
    link = f'<a class="stats-link" href="{escape(url("", href))}">{name}</a>'
    target = POPOVERS.get(page)
    if target is None or page == here:
        return link
    return (
        link.replace('"stats-link"', '"stats-link page"', 1)
        + f'<button type="button" class="stats-link" popovertarget="{target}"'
        f" hidden>{name}</button>"
    )


def popover(target: str, title: str, body: str) -> str:
    """A modal as sashiko's: a close button, the title, then body."""
    return (
        f'<div id="{target}" class="modal stack" popover><button type="button"'
        f' class="modal-close" popovertarget="{target}" popovertargetaction="hide"'
        f' aria-label="Close">\N{MULTIPLICATION SIGN}</button>'
        f'<h2 class="modal-title">{title}</h2>{body}</div>'
    )


def status_bar(site: Site, here: str | None = None) -> str:
    """The status bar sashiko shows: name, revision, pages, then the counts.

    The popovers of the pages but here follow it.
    """
    revision = f" {mono(site.revision)}" if site.revision else ""
    links = SEPARATOR.join(
        page_link(name, site.page(page), page, here) for name, page in PAGES
    )
    if site.studies:
        study_href = escape(url("", COMPARISONS, "index.html"))
        links += f'{SEPARATOR}<a class="stats-link" href="{study_href}">Studies</a>'
    contents = {
        "about.html": about_html(site.page("")),
        "settings.html": settings_html(),
    }
    popovers = "".join(
        popover(target, name, contents[page])
        for name, page in PAGES
        if (target := POPOVERS.get(page)) and page != here
    )
    head = (
        f'<div class="stats-group"><span class="stats-label">{NAME}</span>'
        f"{revision}{SEPARATOR}{links}</div>"
    )
    groups = ["".join(map(tally_html, group)) for group in site.tallies]
    sep = '<div class="stats-sep"></div>'
    bar = f'<div class="stats-container" id="stats">{sep.join([head, *groups])}</div>'
    return bar + popovers


def root_page(
    site: Site,
    title: str,
    body: str,
    *,
    script: str | None = None,
    here: str | None = None,
) -> str:
    """A page at the site's root, here: its body, then the status bar."""
    body = f"{body}{status_bar(site, here)}\n"
    scripts = ("settings.js", *((script,) if script else ()))
    return html_page(title, "", body, site.footer, scripts=scripts)


def controls_html(view: View | None, site: Site) -> str:
    """The project, then the controls bar sashiko shows: lists, search, Clear, views.

    Each option of the project select is this page of that project, which
    theme.js opens; the select is no field of the search.
    """
    clear = url("", site.page((view or View.SERIES).page))
    kind = view.page if view else "search.html"
    named = "".join(
        f'<option value="{escape(url("", prefix + kind))}"'
        f"{' selected' if name == site.project else ''}>"
        f"{escape(PROJECTS.get(name, name))}</option>"
        for name, prefix in site.prefixes.items()
    )
    project = (
        '<select id="project" class="button" aria-label="Project"'
        f' autocomplete="off">{named}</select>'
    )
    options = "".join(
        f'<option value="{escape(address)}" title="{escape(address)}">'
        f"{escape(list_name(address))}</option>"
        for address in site.lists
    )
    views = "".join(
        f'<a class="button{" active" if other is view else ""}"'
        f"{' aria-current="page"' if other is view else ''}"
        f' href="{escape(url("", site.page(other.page)))}">{other.label}</a>'
        for other in View
    )
    return (
        f'<form class="controls" action="{escape(url("", site.page("search.html")))}"'
        f' method="get" role="search">{project if named else ""}'
        '<select id="list" name="list" class="button" aria-label="Mailing list">'
        f'<option value="">All lists</option>{options}</select>'
        '<input type="search" id="search" name="q" aria-label="Search"'
        ' placeholder="Search: subject, author, list, Message-ID, base, build">'
        '<button type="submit" class="button">Search</button>'
        f'<a class="button" href="{escape(clear)}">Clear</a>'
        f'<nav class="views" aria-label="Views">{views}</nav></form>'
    )


# Where search.js names the filters a chart's link set, which the form lacks.
FILTERS_NOTE = '\n<p class="muted" id="filters" hidden></p>'


def listing_page(site: Site, view: View | None, sections: str) -> str:
    """A page of the index, bases or search: the controls bar, then sections."""
    body = f"""
<section>
<h1>Results</h1>
<p class="muted">Each series is set against the records of the same build of its
base.</p>
{controls_html(view, site)}{"" if view else FILTERS_NOTE}
</section>
{sections}"""
    script = None if view else "search.js"
    return root_page(site, NAME, body, script=script)


# The columns of the index's series, as col classes and their heads, each
# width in style.css, so that the table looks the same on every page it is on
# whatever its rows hold.
SERIES_COLUMNS = (
    ("subject", "<th>Subject</th>"),
    ("author", "<th>Author</th>"),
    ("date", "<th>Date</th>"),
    ("parts", '<th class="num">Parts</th>'),
    ("base", "<th>Base</th>"),
    ("findings", "<th>Findings</th>"),
)


def fixed_table(columns: Sequence[tuple[str, str]], body: str) -> str:
    """A table of fixed layout: its columns' widths and heads, then body."""
    cols = "".join(f'<col class="{name}">' for name, _ in columns)
    heads = "".join(head for _, head in columns)
    return (
        f'<div class="scroll"><table class="fixed rows"><colgroup>{cols}</colgroup>\n'
        f"<thead><tr>{heads}</tr></thead>\n<tbody>{body}</tbody>\n</table></div>"
    )


def series_section(
    rows: Sequence[str], pager: str = "", bases: str = "", fetched: str = ""
) -> str:
    """The series' table; with no row, a line that links bases, where given.

    fetched, where given, is a line that links the series fetched only.
    """
    none_yet = '<tr><td colspan="6" class="muted">No series yet.</td></tr>'
    table = fixed_table(SERIES_COLUMNS, "".join(rows) or none_yet)
    if bases and not rows and not fetched:
        table = (
            '<p class="muted">No series yet. This project has only base records:'
            f' see <a href="{escape(bases)}">Bases</a>.</p>'
        )
    head = f"<h2>Series</h2>\n{fetched}"
    return f'<section id="series">{head}{table}{pager}</section>\n'


def fetched_line(count: int, search: str) -> str:
    """A line that links the series fetched only, or "" with none."""
    if not count:
        return ""
    href = escape(search_href(search, outcome=Outcome.FETCHED.value))
    said = "series waits" if count == 1 else "series wait"
    return (
        f'<p class="muted">{count} fetched {said} for a build:'
        f' see <a href="{href}">Fetched only</a>.</p>\n'
    )


def bases_section(rows: Sequence[str], *, dated: bool) -> str:
    """The bases' table, one page of it, its columns sized by what they hold."""
    recorded = "<th>Recorded</th>" if dated else ""
    return (
        '<section id="bases"><h2>Bases</h2>\n<div class="scroll">'
        '<table class="rows bases">\n<thead><tr><th>Commit</th><th>Builds</th>'
        f"{recorded}<th>Producer</th></tr></thead>\n<tbody>{''.join(rows)}</tbody>\n"
        "</table></div></section>\n"
    )


def index_pages(site: Site) -> dict[str, str]:
    """A project's root pages by name: the series, the bases and the search.

    The series show PER_PAGE a page, newest first, less those fetched only;
    the search holds them all. Each is written under site.page of its name.
    """
    by_parts, dated, versions = site.by_parts, site.dated, site.versions
    found: list[tuple[Order, str, bool]] = [
        (
            row_order(
                overview.cover,
                recorded_when(page.tree for page in overview.builds),
                overview.parts,
            ),
            series_row(
                overview,
                series,
                by_parts.get((overview.project, series.base_name)),
                Marks(versions.get(overview.parts, ())),
                dated=dated,
            ),
            False,
        )
        for overview in site.overviews
        if (series := overview.series)
    ]
    found += [
        (
            row_order(
                item.cover, item.recorded.when if item.recorded else None, item.parts
            ),
            unapplied_row(item, Marks(versions.get(item.parts, ()))),
            item.fetched,
        )
        for item in site.unapplied
    ]
    found.sort(key=lambda one: one[0])
    rows = [row for _, row, _ in found]
    paged = [row for _, row, fetched in found if not fetched]
    waiting = fetched_line(len(rows) - len(paged), site.page("search.html"))
    bases = bases_section(
        [base_row(overview, dated=dated) for overview in site.bases], dated=dated
    )
    count = max(1, -(-len(paged) // PER_PAGE))
    listed = url("", site.page(View.BASES.page)) if site.bases else ""
    pages = {
        page_name(number): listing_page(
            site,
            View.SERIES,
            series_section(
                paged[(number - 1) * PER_PAGE : number * PER_PAGE],
                pager_html(number, count, len(paged), site.page("")),
                listed,
                waiting,
            ),
        )
        for number in range(1, count + 1)
    }
    pages[View.BASES.page] = listing_page(site, View.BASES, bases)
    series = series_section(rows, bases=listed)
    pages["search.html"] = listing_page(site, None, series + bases)
    pages["about.html"] = about_page(site)
    pages["settings.html"] = settings_page(site)
    pages["stats.html"] = stats_page(site)
    return pages


def back_link(root: str = "", *parts: str) -> str:
    """Sashiko's Back link, to parts under root, the series list by default."""
    href = escape(url(root, *(parts or ("index.html",))))
    return f'<p><a href="{href}">\N{LEFTWARDS ARROW} Back</a></p>'


# GitHub's mark, as sashiko's About shows it: mark-github of Octicons
# (https://github.com/primer/octicons), Copyright (c) GitHub Inc., under the
# MIT license in LICENSES/preferred/MIT.
GITHUB_MARK = (
    '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 0c4.42 0 8 3.58 8 8a8'
    ".013 8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38 0-.27.01-1.13.01-2.2 0-.75"
    "-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 0-.88-.31-1.59-.82-2.15.08-.2.36"
    "-1.02-.08-2.12 0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1"
    ".53-1.03-2.2-.82-2.2-.82-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 "
    "3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46.21-1.61.55-2.33-.66-.15-.24"
    "-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.82 1.13.16.45.68 1.31 2.69.94 "
    "0 .67.01 1.3.01 1.49 0 .21-.15.45-.55.38A7.995 7.995 0 0 1 0 8c0-4.42 3.58-8 "
    '8-8Z"/></svg>'
)


def about_html(prefix: str = "") -> str:
    """What About says, on about.html and in its popover, of prefix's project."""
    return f"""
<p>This site shows what deterministic tools report on the
<a href="https://kernel.org">Linux kernel</a> and
<a href="https://www.qemu.org/">QEMU</a>, for a patch series from a mailing list
or any Git branch: builds of each configuration and architecture, test suites
such as <a href="https://git.kernel.org/pub/scm/fs/xfs/xfstests-dev.git">fstests</a> and
<a href="https://github.com/linux-blktests/blktests">blktests</a>, static analyzers
such as <a href="https://docs.kernel.org/dev-tools/sparse.html">sparse</a> and
<a href="https://github.com/error27/smatch">smatch</a>, and checks such as
<a href="https://docs.kernel.org/dev-tools/checkpatch.html">checkpatch.pl</a>. CI
systems write their results as <a href="{HOME}">{NAME}</a> records, and
<a href="https://github.com/linux-kdevops/kdevops-ng">kdevops-ng</a> is the first
that does.</p>
<h2>Pages</h2>
<p><a href="{escape(url("", prefix + "index.html"))}">Series</a> lists each applied
series, newest first, with a line per build: a check mark where the series
introduced nothing, else counts, each named on hover. A series page shows only
the changes from its base.</p>
<p><a href="{escape(url("", prefix + "bases.html"))}">Bases</a> lists the base
commits of the series. A base page shows each output in full.</p>
<p>The site takes its look from
<a href="https://github.com/sashiko-dev/sashiko">sashiko</a>, and its first version
took its plain, file-based pages from
<a href="https://github.com/moto-timo/bodnuti">bodnuti</a>. kdevops' first dashboard,
with its results, is in <a
href="https://github.com/linux-kdevops/kdevops-results-archive">kdevops-results-archive</a>.</p>
<p class="github"><a href="{HOME}">\
{GITHUB_MARK}View project on GitHub</a></p>
"""


def about_page(site: Site) -> str:
    body = f"""
{back_link("", site.page("index.html"))}
<section class="stack"><h1>About</h1>{about_html(site.page(""))}</section>
"""
    return root_page(site, f"About {NAME}", body, here="about.html")


def settings_html() -> str:
    """What Settings holds, on settings.html and in its popover.

    settings.js shows the form and hides the note that it needs JavaScript.
    """
    options = "".join(
        f'<option value="{value}">{name}</option>'
        for value, name in (
            ("auto", "System default"),
            ("light", "Light"),
            ("dark", "Dark"),
        )
    )
    return f"""
<p class="muted" id="settings-nojs">Settings need JavaScript. Without it the site
follows the system's theme.</p>
<form class="settings" id="settings-form" hidden>
<label for="theme">Theme</label><select id="theme" class="button">{options}</select>
<label for="colorblind">Colorblind mode</label><input type="checkbox" id="colorblind">
</form>
<p class="text-muted-sm">Saved in this browser's storage for the site.</p>
"""


def settings_page(site: Site) -> str:
    body = f"""
{back_link("", site.page("index.html"))}
<section class="stack"><h1>Settings</h1>{settings_html()}</section>
"""
    return root_page(site, "Settings", body, here="settings.html")


# What stats.html counts as a series introducing something in a suite: the
# changes the index counts bold as introduced.
INTRODUCING = frozenset(FINDINGS[0][0])


def suite_outcomes(applied: Iterable[Overview]) -> dict[str, tuple[int, int]]:
    """Per suite, the series with a record in it, and how many introduced one."""
    checked, introduced = Counter[str](), Counter[str]()
    for overview in applied:
        found: dict[str, bool] = {}
        for page in overview.builds:
            for key, comparison in page.comparisons.items():
                name = suite_of(key)
                bad = comparison.change in INTRODUCING
                found[name] = found.get(name, False) or bad
        checked.update(found.keys())
        introduced.update(name for name, bad in found.items() if bad)
    return {name: (checked[name], introduced[name]) for name in sorted(checked)}


def verdicts(entries: Iterable[Entry]) -> Counter[str]:
    """The records by verdict, pass, fail, skip or error, and those unreadable."""
    return Counter(
        "unreadable" if isinstance(entry, Unreadable) else entry.status.value
        for entry in entries
    )


def stat_card(title: str, value: int) -> str:
    return (
        f'<div class="stat-card"><h3>{escape(title)}</h3>'
        f'<div class="value">{value}</div></div>'
    )


def stats_cells(tag: str, cells: Sequence[str], text: int) -> str:
    """A row of cells, the first text of them words and the rest numbers."""
    return "".join(
        f"<{tag}{' class="num"' if n >= text else ''}>{cell}</{tag}>"
        for n, cell in enumerate(cells)
    )


def stats_table(
    head: Sequence[str], rows: Iterable[Sequence[str]], *, text: int = 1
) -> str:
    body = "".join(f"<tr>{stats_cells('td', row, text)}</tr>" for row in rows)
    return (
        f'<div class="scroll"><table><thead><tr>{stats_cells("th", head, text)}</tr>'
        f"</thead><tbody>{body}</tbody></table></div>"
    )


# Charts: inline SVG that render draws whole, so a rerender is identical.
# Every mark is a link to the rows behind it, with a <title> for its
# tooltip; colours come from style.css classes, as the CSP allows no style.

CHART_WIDTH = 960
# The plot's margins in the viewBox: left for the y labels, bottom for x.
LEFT, RIGHT, TOP, BOTTOM = 48, 12, 12, 28
# The widest bar or column, and the gap between touching marks.
THICK, GAP = 24, 2
# What the build time chart colours: a profile's build, allmodconfig, else.
FAMILIES = (("profile", "Profile", "s1"), ("allmodconfig", "allmodconfig", "s2"))
OTHER_FAMILY = ("other", "Other", "s3")
# Lists the per-list chart shows by name; the rest fold into Other.
TOP_LISTS = 8


def num(value: float) -> str:
    """A coordinate, to a tenth, without a trailing .0."""
    return f"{value:.1f}".removesuffix(".0")


def nice_ticks(most: float) -> list[float]:
    """Round ticks from 0 to at least most, five or fewer steps."""
    steps = [m * 10**e for e in range(7) for m in (1, 2, 5)]
    step = next(step for step in steps if most / step <= 5)  # noqa: PLR2004
    return [step * n for n in range(int(-(-most // step)) + 1 or 2)]


def tick_label(value: float) -> str:
    return f"{value:,.0f}" if value >= 1 or value == 0 else f"{value:g}"


def column(x: float, y: float, w: float, h: float, *, rounded: bool) -> str:
    """A column from its baseline, its data end rounded when it is the top."""
    if not rounded or h <= 0:
        return (
            f'<rect x="{num(x)}" y="{num(y)}" width="{num(w)}"'
            f' height="{num(max(h, 0))}"/>'
        )
    r = min(4, w / 2, h)
    return (
        f'<path d="M{num(x)},{num(y + h)}V{num(y + r)}Q{num(x)},{num(y)} '
        f"{num(x + r)},{num(y)}H{num(x + w - r)}Q{num(x + w)},{num(y)} "
        f'{num(x + w)},{num(y + r)}V{num(y + h)}Z"/>'
    )


def bar_shape(x: float, y: float, w: float, h: float, *, rounded: bool) -> str:
    """A bar from its baseline at x, its data end rounded when it is the last."""
    if not rounded or w <= 0:
        return (
            f'<rect x="{num(x)}" y="{num(y)}" width="{num(max(w, 0))}"'
            f' height="{num(h)}"/>'
        )
    r = min(4, h / 2, w)
    return (
        f'<path d="M{num(x)},{num(y)}H{num(x + w - r)}Q{num(x + w)},{num(y)} '
        f"{num(x + w)},{num(y + r)}V{num(y + h - r)}Q{num(x + w)},{num(y + h)} "
        f'{num(x + w - r)},{num(y + h)}H{num(x)}Z"/>'
    )


def mark(href: str, title: str, shape: str, kind: str) -> str:
    """A mark: a link to its rows, its shape in its colour, its tooltip."""
    return (
        f'<a class="mark" href="{escape(href)}"><g class="{kind}">{shape}</g>'
        f"<title>{escape(title)}</title></a>"
    )


def svg(height: float, label: str, body: str) -> str:
    return (
        f'<svg class="chart" viewBox="0 0 {CHART_WIDTH} {num(height)}" role="img"'
        f' aria-label="{escape(label)}">{body}</svg>'
    )


def legend(items: Iterable[tuple[str, str]], *, dot: bool = False) -> str:
    """A legend of colour classes and names: a swatch, then the name."""
    shape = (
        '<circle cx="5" cy="5" r="4"/>'
        if dot
        else '<rect width="10" height="10" rx="2"/>'
    )
    return (
        '<ul class="legend">'
        + "".join(
            f'<li><svg viewBox="0 0 10 10" aria-hidden="true"><g class="{kind}">'
            f"{shape}</g></svg>{escape(name)}</li>"
            for kind, name in items
        )
        + "</ul>"
    )


def table_view(
    head: Sequence[str], rows: Iterable[Sequence[str]], *, text: int = 1
) -> str:
    return (
        '<details class="table-view"><summary>Table</summary>'
        f"{stats_table(head, rows, text=text)}</details>"
    )


def search_href(page: str, **filters: str) -> str:
    """The search page with filters, as the chart marks link it."""
    query = "&".join(
        f"{name}={quote(value, safe='')}" for name, value in filters.items()
    )
    return url("", page) + (f"?{query}" if query else "")


def y_axis(
    ticks: Sequence[float], top: float, bottom: float, labels: Sequence[str]
) -> str:
    """Hairline gridlines at each tick with its label, and the baseline."""
    span = bottom - top
    found: list[str] = []
    for tick, text in zip(ticks, labels, strict=True):
        y = bottom - span * (tick - ticks[0]) / (ticks[-1] - ticks[0])
        kind = "axis" if tick == ticks[0] else "grid"
        found.append(
            f'<line class="{kind}" x1="{LEFT}" x2="{CHART_WIDTH - RIGHT}"'
            f' y1="{num(y)}" y2="{num(y)}"/>'
            f'<text x="{LEFT - 6}" y="{num(y + 4)}" text-anchor="end">'
            f"{escape(text)}</text>"
        )
    return "".join(found)


def weeks_between(first: date, last: date) -> list[date]:
    """Every Monday from first's week to last's, oldest first."""
    monday = first - timedelta(days=first.weekday())
    found: list[date] = []
    while monday <= last:
        found.append(monday)
        monday += timedelta(weeks=1)
    return found


def week_label(monday: date) -> str:
    year, week, _ = monday.isocalendar()
    return f"{year}-W{week:02}"


def weekly_chart(facts: Sequence[Facts], search: str) -> str:
    """Series per ISO week by cover date, stacked by outcome."""
    dated = [
        (date.fromisocalendar(int(f.week[:4]), int(f.week[6:]), 1), f)
        for f in facts
        if f.week
    ]
    if not dated:
        return '<p class="muted">No series has a dated cover letter.</p>'
    mondays = weeks_between(min(d for d, _ in dated), max(d for d, _ in dated))
    counts = Counter((d, f.outcome) for d, f in dated)
    order = [o for o in Outcome if any(o is f.outcome for _, f in dated)]
    totals = [sum(counts[monday, o] for o in Outcome) for monday in mondays]
    ticks = nice_ticks(max(totals))
    height = 240
    bottom = height - BOTTOM
    scale = (bottom - TOP) / ticks[-1]
    band = (CHART_WIDTH - LEFT - RIGHT) / len(mondays)
    width = min(THICK, band * 0.7)
    every = -(-len(mondays) // 12)
    marks: list[str] = []
    labels: list[str] = []
    for n, monday in enumerate(mondays):
        x = LEFT + band * n + (band - width) / 2
        y = bottom
        present = [o for o in order if counts[monday, o]]
        for k, outcome in enumerate(present):
            count = counts[monday, outcome]
            h = count * scale
            y -= h
            shape = column(
                x, y, width, h - (GAP if k else 0), rounded=k == len(present) - 1
            )
            week = week_label(monday)
            title = f"{week}: {count} {outcome.label.lower()}"
            href = search_href(search, week=week, outcome=outcome.value)
            marks.append(mark(href, title, shape, f"o-{outcome.value}"))
        if n % every == 0:
            labels.append(
                f'<text x="{num(x + width / 2)}" y="{height - 8}"'
                f' text-anchor="middle">{week_label(monday)}</text>'
            )
    grid = y_axis(ticks, TOP, bottom, [tick_label(t) for t in ticks])
    body = f'{grid}<g class="marks">{"".join(marks)}</g>{"".join(labels)}'
    rows = [
        [week_label(monday), *(str(counts[monday, o]) for o in order), str(total)]
        for monday, total in zip(mondays, totals, strict=True)
    ]
    undated = len(facts) - len(dated)
    note = (
        f'<p class="note text-muted-sm">{undated} series without a'
        " dated cover letter left out.</p>"
        if undated
        else ""
    )
    return (
        legend((f"o-{o.value}", o.label) for o in order)
        + svg(height, "Series per week by outcome", body)
        + note
        + table_view(["Week", *(o.label for o in order), "Total"], rows)
    )


def hbars(
    rows: Sequence[tuple[str, Sequence[tuple[int, str, str, str]]]], label: str
) -> str:
    """Horizontal bars, one row each: its name, then its stacked segments.

    Each segment is its count, colour class, link and tooltip; the row's
    total is printed at its tip.
    """
    gutter = 200
    pitch = 28
    height = TOP + pitch * len(rows) + BOTTOM
    most = max((sum(c for c, *_ in segments) for _, segments in rows), default=0)
    ticks = nice_ticks(max(most, 1))
    span = CHART_WIDTH - gutter - RIGHT - 40
    scale = span / ticks[-1]
    found: list[str] = []
    grid: list[str] = []
    for tick in ticks:
        x = gutter + tick * scale
        kind = "axis" if tick == 0 else "grid"
        grid.append(
            f'<line class="{kind}" x1="{num(x)}" x2="{num(x)}" y1="{TOP}"'
            f' y2="{num(height - BOTTOM)}"/><text x="{num(x)}"'
            f' y="{num(height - 10)}" text-anchor="middle">{tick_label(tick)}</text>'
        )
    for n, (name, segments) in enumerate(rows):
        y = TOP + pitch * n + (pitch - min(THICK, 18)) / 2
        h = min(THICK, 18)
        x = gutter
        present = [segment for segment in segments if segment[0]]
        for k, (count, kind, href, title) in enumerate(present):
            w = count * scale
            shape = bar_shape(
                x + (GAP if k else 0),
                y,
                w - (GAP if k else 0),
                h,
                rounded=k == len(present) - 1,
            )
            found.append(mark(href, title, shape, kind))
            x += w
        total = sum(c for c, *_ in segments)
        found.append(
            f'<text class="label" x="{gutter - 8}" y="{num(y + h / 2 + 4)}"'
            f' text-anchor="end">{escape(name)}</text>'
            f'<text x="{num(x + 6)}" y="{num(y + h / 2 + 4)}">{total}</text>'
        )
    body = "".join(grid) + f'<g class="marks">{"".join(found)}</g>'
    return svg(height, label, body)


def checks_chart(
    facts: Sequence[Facts], applied: Sequence[Overview], search: str
) -> str:
    """Per tool, the series that introduced something in it."""
    checked = Counter[str]()
    for overview in applied:
        tools = {suite_of(key) for page in overview.builds for key in page.comparisons}
        checked.update(tools)
    introduced = Counter(tool for f in facts for tool in f.checks)
    names = sorted(checked, key=lambda name: (-introduced[name], name))
    if not names:
        return '<p class="muted">No series has a check recorded.</p>'
    rows = [
        (
            name,
            [
                (
                    introduced[name],
                    "s1",
                    search_href(search, check=name),
                    (
                        f"{name}: {introduced[name]} of {checked[name]} series"
                        " introduced something"
                    ),
                )
            ],
        )
        for name in names
    ]
    table = [
        [escape(name), str(introduced[name]), str(checked[name])] for name in names
    ]
    return hbars(rows, "Series that introduced something, by check") + table_view(
        ["Check", "Introduced", "Checked"], table
    )


def lists_chart(facts: Sequence[Facts], search: str) -> str:
    """Per mailing list, the series checked, split by what they introduced."""
    shown = (Outcome.INTRODUCED, Outcome.CLEAN)
    counts = Counter(
        (address, f.outcome) for f in facts if f.outcome in shown for address in f.lists
    )
    totals = Counter[str]()
    for (address, _), count in counts.items():
        totals[address] += count
    ranked = sorted(totals, key=lambda a: (-totals[a], list_name(a), a))
    top, rest = ranked[:TOP_LISTS], ranked[TOP_LISTS:]
    if not top:
        return '<p class="muted">No checked series has a mailing list.</p>'
    rows: list[tuple[str, Sequence[tuple[int, str, str, str]]]] = []
    table: list[list[str]] = []
    for address in top:
        name = list_name(address)
        rows.append(
            (
                name,
                [
                    (
                        counts[address, o],
                        f"o-{o.value}",
                        search_href(search, list=address, outcome=o.value),
                        f"{name}: {counts[address, o]} {o.label.lower()}",
                    )
                    for o in shown
                ],
            )
        )
        table.append([escape(name), *(str(counts[address, o]) for o in shown)])
    if rest:
        other = [sum(counts[a, o] for a in rest) for o in shown]
        rows.append(
            (
                f"Other ({len(rest)} lists)",
                [
                    (
                        count,
                        f"o-{o.value}",
                        search_href(search, outcome=o.value),
                        f"{len(rest)} other lists: {count} {o.label.lower()}",
                    )
                    for o, count in zip(shown, other, strict=True)
                ],
            )
        )
        table.append([f"Other ({len(rest)} lists)", *map(str, other)])
    return (
        legend((f"o-{o.value}", o.label) for o in shown)
        + hbars(rows, "Series checked per mailing list, by outcome")
        + table_view(["List", *(o.label for o in shown)], table)
    )


# The make targets that write a whole .config, which a build's configuration
# names instead of its profiles.
TARGETS = re.compile(r"(?:tiny|def|all(?:no|yes|mod|def)|rand)config|\w+_defconfig")


def family_of(build: Build | None) -> tuple[str, str, str]:
    """The configuration family of a build, by its configuration."""
    configuration = build.configuration if build else ()
    if configuration == ("allmodconfig",):
        return FAMILIES[1]
    if len(configuration) == 1 and TARGETS.fullmatch(configuration[0]):
        return OTHER_FAMILY
    return FAMILIES[0]


@dataclass(frozen=True, slots=True)
class BuildTime:
    tree: Tree
    when: datetime
    minutes: float
    host: Host
    # What the build took of the machine, as resources_text() words it, or "".
    took: str = ""


def build_times(site: Site) -> tuple[list[BuildTime], int]:
    """Each build's time, by make/all, at its cover letter's date or its commit's.

    A base dates by when its records were committed; a build with neither
    date is counted apart.
    """
    found: list[BuildTime] = []
    undated = 0
    for overview in site.overviews:
        for page in overview.builds:
            tree = page.tree
            entry = tree.records.get(BUILD)
            if not isinstance(entry, Record) or entry.host is None:
                continue
            when = posted(overview.cover) if overview.series else None
            if when is None and tree.recorded:
                when = tree.recorded.when
            if when is None:
                undated += 1
                continue
            if entry.seconds is None:
                continue
            took = resources_text(entry.resources)
            minutes = entry.seconds / 60
            found.append(
                BuildTime(tree, when.astimezone(UTC), minutes, entry.host, took)
            )
    found.sort(key=lambda b: (b.when, b.tree.parts))
    return found, undated


def log_ticks(least: float, most: float) -> list[float]:
    """Decades from below least to above most: 0.1, 1, 10, 100 minutes."""
    low = math.floor(math.log10(max(least, 0.01)))
    high = math.ceil(math.log10(max(most, 0.1)))
    return [10.0**e for e in range(low, max(high, low + 1) + 1)]


# A dot's colour class, its legend's name, and what its tooltip calls it.
type Kind = tuple[str, str, str]


def dots_chart(
    timed: tuple[Sequence[BuildTime], int],
    kind_of: Callable[[BuildTime], Kind],
    kinds: Sequence[tuple[str, str]],
    *,
    label: str,
    column: str,
) -> str:
    """Kernel build minutes over time on a log scale, a dot per build.

    timed is build_times': the dated builds and how many are not. kind_of
    colours each dot, and kinds is the legend, in its order.
    """
    times, undated = timed
    height = 280
    bottom = height - BOTTOM
    ticks = log_ticks(min(t.minutes for t in times), max(t.minutes for t in times))
    low, high = math.log10(ticks[0]), math.log10(ticks[-1])
    first, last = times[0].when, times[-1].when
    span = max((last - first).total_seconds(), 1)
    plot = CHART_WIDTH - LEFT - RIGHT - 16

    def x_of(when: datetime) -> float:
        return LEFT + 8 + plot * (when - first).total_seconds() / span

    def y_of(minutes: float) -> float:
        value = math.log10(max(minutes, ticks[0]))
        return bottom - (bottom - TOP) * (value - low) / (high - low)

    labels = [tick_label(t) for t in ticks]
    grid = "".join(
        f'<line class="{"axis" if n == 0 else "grid"}" x1="{LEFT}"'
        f' x2="{CHART_WIDTH - RIGHT}" y1="{num(y_of(t))}" y2="{num(y_of(t))}"/>'
        f'<text x="{LEFT - 6}" y="{num(y_of(t) + 4)}" text-anchor="end">'
        f"{escape(text)}</text>"
        for n, (t, text) in enumerate(zip(ticks, labels, strict=True))
    )
    months: list[str] = []
    month = date(first.year, first.month, 1)
    while month <= last.date():
        moment = datetime(month.year, month.month, 1, tzinfo=UTC)
        if moment >= first:
            months.append(
                f'<text x="{num(x_of(moment))}" y="{height - 8}"'
                f' text-anchor="middle">{month:%Y-%m}</text>'
            )
        month = date(month.year + month.month // 12, month.month % 12 + 1, 1)
    dots: list[str] = []
    for t in times:
        kind, _, name = kind_of(t)
        x, y = num(x_of(t.when)), num(y_of(t.minutes))
        shape = (
            f'<circle class="hit" cx="{x}" cy="{y}" r="12"/>'
            f'<circle class="ring" cx="{x}" cy="{y}" r="4"/>'
        )
        title = (
            f"{t.tree.commit} {t.tree.named} ({name}): {t.minutes:.1f} minutes,"
            f" {stamp(t.when)} UTC{'; ' if t.took else ''}{t.took}"
        )
        dots.append(mark(url("", *t.tree.parts, "index.html"), title, shape, kind))
    body = f'{grid}<g class="marks">{"".join(dots)}</g>{"".join(months)}'
    table = [
        [
            escape(t.tree.commit),
            *build_texts(t.tree),
            escape(kind_of(t)[2]),
            f"{t.minutes:.1f}",
            escape(t.took),
            stamp(t.when),
        ]
        for t in reversed(times)
    ]
    note = (
        f'<p class="note text-muted-sm">{plural(undated, "build")} without a date'
        " left out.</p>"
        if undated
        else ""
    )
    head = [
        "Commit",
        "Configuration",
        "Arch",
        "Compiler",
        column,
        "Minutes",
        "Resource usage",
    ]
    return (
        legend(kinds, dot=True)
        + svg(height, label, body)
        + note
        + table_view([*head, "Date (UTC)"], table, text=4)
    )


def times_chart(site: Site) -> str:
    """Kernel build minutes over time, a dot per build, by family."""
    times, undated = build_times(site)
    if not times:
        return '<p class="muted">No build has a dated build record.</p>'

    def kind_of(t: BuildTime) -> Kind:
        _, name, kind = family_of(t.tree.build)
        return kind, name, name

    used = {family_of(t.tree.build) for t in times}
    families = [
        (kind, name)
        for f in (*FAMILIES, OTHER_FAMILY)
        if f in used
        for _, name, kind in (f,)
    ]
    return dots_chart(
        (times, undated),
        kind_of,
        families,
        label="Kernel build minutes over time, by configuration",
        column="Family",
    )


# The machine types the machine chart names, each its own hue; with more,
# the busiest MACHINES - 1 keep theirs and the rest share the last.
MACHINES = 3


def machines_chart(site: Site) -> str:
    """Kernel build minutes over time, a dot per build, by machine type."""
    times, undated = build_times(site)
    types = Counter(t.host.label for t in times)
    if not types:
        return '<p class="muted">No build has a dated build record.</p>'
    ranked = sorted(types, key=lambda name: (-types[name], name))
    named = ranked if len(ranked) <= MACHINES else ranked[: MACHINES - 1]
    hues = {name: f"s{n}" for n, name in enumerate(named, 1)}
    other = f"Other ({len(ranked) - len(named)} machine types)"

    def kind_of(t: BuildTime) -> Kind:
        name = t.host.label
        if name in hues:
            return hues[name], name, name
        return f"s{MACHINES}", other, name

    kinds = {kind_of(t)[:2] for t in times}
    order = [*((hues[n], n) for n in named), (f"s{MACHINES}", other)]
    return dots_chart(
        (times, undated),
        kind_of,
        [kind for kind in order if kind in kinds],
        label="Kernel build minutes over time, by machine type",
        column="Machine",
    )


RECORDS_HEAD = (
    "Group",
    "Pass",
    "Fail",
    "Skip",
    "Skip, not expected",
    "Error",
    "Unreadable",
    "Total",
)


def stats_page(site: Site) -> str:
    """What the records hold, counted: series, bases, builds, records, weeks."""
    applied, bases = site.applied, site.bases
    fetched = [item for item in site.unapplied if item.fetched]
    failed = [item for item in site.unapplied if not item.fetched]
    builds = sum(len(overview.builds) for overview in site.overviews)
    cards = [
        stat_card("Series", site.series_count),
        stat_card("Applied", len(applied)),
        stat_card("Could not apply", len(failed)),
        stat_card("Fetched only", len(fetched)),
        stat_card("Bases", len(bases)),
        stat_card("Builds", builds),
        stat_card("Records", len(site.entries)),
    ]
    groups = (
        (
            "Series",
            (e for o in applied for p in o.builds for e in p.tree.records.values()),
        ),
        (
            "Bases",
            (e for o in bases for p in o.builds for e in p.tree.records.values()),
        ),
        ("Could not apply", (item.record for item in failed)),
        ("Fetched only", (item.record for item in fetched)),
    )
    kinds = ("pass", "fail", "skip", UNEXPECTED_SKIPS, "error", "unreadable")
    records: list[list[str]] = []
    for name, entries in groups:
        found = list(entries)
        counts = verdicts(found)
        total = counts.total()
        # Of the skips, not a verdict of its own.
        counts[UNEXPECTED_SKIPS] = sum(
            isinstance(entry, Record) and entry.unexpected for entry in found
        )
        records.append([name, *(str(counts[kind]) for kind in kinds), str(total)])
    outcomes = [
        [escape(name), str(checked), str(bad), str(checked - bad)]
        for name, (checked, bad) in suite_outcomes(applied).items()
    ]
    facts, search = site.facts, site.page("search.html")
    body = f"""
{back_link("", site.page("index.html"))}
<section><h1>Stats</h1>
<p class="muted">Counts of the records this site was rendered from. Each mark on a
chart links to its series.</p></section>
<section><div class="stat-card-grid">{"".join(cards)}</div></section>
<section><h2>Series per week</h2><p class="note text-muted-sm">By the ISO week of
the cover letter's date, in UTC, and by outcome.</p>
<div class="chart-card">{weekly_chart(facts, search)}</div></section>
<section><h2>Findings introduced, by tool</h2><p class="note text-muted-sm">The
series that introduced a failure, new lines or new findings in each tool's
records.</p>
<div class="chart-card">{checks_chart(facts, applied, search)}</div></section>
<section><h2>Series per mailing list</h2><p class="note text-muted-sm">The checked
series sent to each list: the {TOP_LISTS} busiest by name, the rest as Other.</p>
<div class="chart-card">{lists_chart(facts, search)}</div></section>
<section><h2>Kernel build time</h2><p class="note text-muted-sm">Kernel build
time in minutes, on a log scale, by cover letter date or, for a base, by the
commit date of its records.</p>
<div class="chart-card">{times_chart(site)}</div></section>
<section><h2>Kernel build time by machine</h2><p class="note text-muted-sm">The
same builds by build machine: CPU model, CPUs available to the build, and
memory.</p>
<div class="chart-card">{machines_chart(site)}</div></section>
<section><h2>Records</h2>
{stats_table(RECORDS_HEAD, records)}
</section>
<section><h2>Suites</h2><p class="note text-muted-sm">The series with a record in
each suite, and those that introduced a failure, new lines or new findings in
it.</p>
{stats_table(["Suite", "Series", "Introduced", "Nothing introduced"], outcomes)}
</section>
"""
    return root_page(site, "Stats", body, script="stats.js")


def builds_table(head: str, rows: Iterable[str]) -> str:
    return (
        '<section><h2>Builds</h2><div class="scroll"><table class="rows">'
        f"<thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody>"
        "</table></div></section>"
    )


def series_overview(
    overview: Overview,
    series: Series,
    base: Overview | None,
    marks: Marks,
    site: Site,
) -> str:
    root, dated = "../" * len(overview.parts), site.dated
    cover = overview.cover
    trees = [page.tree for page in overview.builds]
    base_commit = base_commit_html(overview.project, series)
    items = [
        *version_items(marks, overview.parts, root),
        ("Author", escape(author_of(cover, series))),
        *cover_items(cover, series.message_id, series.lists),
        *ref_items(series),
        ("Patches", str(len(series.commits))),
        ("Base", f"{base_link(root, series, base)} {base_commit}"),
        ("Report", f'<a href="{escape(url("", REPORT))}" class="mono">{REPORT}</a>'),
    ]
    if found := all_producers(trees):
        items.append(("Producer", producers_html(found)))
    when = "<th>Recorded</th>" if dated else ""
    rows = (
        covered(
            f"<tr>{build_cells(root, page.tree)}<td>{suite_findings(page)}</td>"
            f"{recorded_td(page.tree.recorded, dated=dated)}"
            f"<td>{producers_html(producers(page.tree))}</td></tr>",
            escape(url(root, *page.tree.parts, "index.html")),
        )
        for page in overview.builds
    )
    head = f"{BUILD_HEAD}<th>Findings</th>{when}<th>Producer</th>"
    return f"""
{back_link(root, site.page("index.html"))}
<section><h1>{escape(title_of(cover, series))}</h1>
<p class="muted mono">{commit_html(overview, series)}</p></section>
<section>{definitions(items)}</section>
{cover_section(cover)}<section><h2>Patches</h2>{patches_table(series)}</section>
{builds_table(head, rows)}
{b4_section(overview.b4_log)}"""


def b4_section(log: str | Unreadable | None) -> str:
    """What b4 printed applying the series, whole and as written."""
    if log is None:
        return ""
    if isinstance(log, Unreadable):
        shown = f'<p class="note">{unreadable_html(log)}</p>'
    elif rows := lines(log):
        shown = "<pre>" + "\n".join(map(pictured, rows)) + "</pre>"
    else:
        shown = '<p class="note muted">No output from b4.</p>'
    return (
        '<section id="b4"><h2>b4</h2><p class="note text-muted-sm">Output of b4 '
        "applying the series: how it chose the base, and each base the series "
        f"failed to apply onto first.</p>{shown}</section>\n"
    )


def base_overview(overview: Overview, site: Site) -> str:
    root = "../" * len(overview.parts)
    return f"""
{back_link(root, site.page("bases.html"))}
<section><h1 class="mono">{escape(overview.commit)}</h1>
<p class="muted">Records of this commit, one row per build; a series on it is set
against the build of the same name.</p></section>
{plain_builds(overview, root, dated=site.dated)}
"""


def plain_builds(overview: Overview, root: str, *, dated: bool) -> str:
    """The Builds table of builds set against nothing: records and failing."""
    when = "<th>Recorded</th>" if dated else ""
    rows = (
        covered(
            f"<tr>{build_cells(root, tree)}"
            f'<td class="num">{len(tree.records)}</td>'
            f'<td class="num">{failing_html(tree) or "0"}</td>'
            f"{recorded_td(tree.recorded, dated=dated)}"
            f"<td>{producers_html(producers(tree))}</td></tr>",
            escape(url(root, *tree.parts, "index.html")),
        )
        for tree in (page.tree for page in overview.builds)
    )
    head = (
        f'{BUILD_HEAD}<th class="num">Records</th><th class="num">Failing</th>'
        f"{when}<th>Producer</th>"
    )
    return builds_table(head, rows)


def unapplied_page(item: Unapplied, marks: Marks, site: Site) -> str:
    """A series no commit came from: its cover letter, then what the tool printed."""
    root = "../" * len(item.parts)
    cover = item.cover
    if isinstance(cover, Cover):
        author = escape(cover.author) if cover.author else muted("not given")
        items = [("Author", author), *cover_items(cover, item.name)]
    else:
        items = [*cover_items(cover), ("Thread", thread_html(item.name))]
    items[:0] = version_items(marks, item.parts, root)
    record = item.record
    if isinstance(record, Record) and record.producer is not None:
        items.append(("Producer", producer_html(record.producer)))
    anchor = anchors([item.key])[item.key]
    if isinstance(record, Record):
        whole = url("", *output_file(item.key))
        shown = command_html(record) + tools_html(record)
        shown += invocation_html(record, anchor=anchor)
        shown += resources_html(record, None, anchor=anchor)
        shown += resources_html(record, None, "server", anchor=anchor)
        shown += output_html(record, whole)
    else:
        shown = f'<p class="note">{mono(f"{record.path}: {record.reason}")}</p>'
    tool = item.applier.value
    said = f"{tool} could not apply the series, so nothing of it was built or checked."
    if item.fetched:
        said = "The series was fetched and is not applied yet."
    body = f"""
{back_link(root, site.page("index.html"))}
<section><h1>{escape(unapplied_title(item))}</h1>
<p class="muted">{said}</p></section>
<section>{definitions(items)}</section>
{cover_section(cover)}<section><h2>{tool}</h2><details id="{anchor}" open>
<summary>{entry_head(item.key, record, None)}</summary>
{shown}</details></section>
"""
    return html_page(unapplied_title(item), root, body, site.footer)


def overview_page(
    overview: Overview,
    base: Overview | None,
    marks: Marks,
    site: Site,
) -> str:
    """A commit's page, Back to the listing of site, its project's, that has it."""
    root = "../" * len(overview.parts)
    if series := overview.series:
        body = series_overview(overview, series, base, marks, site)
        title = title_of(overview.cover, series)
    else:
        body = base_overview(overview, site)
        title = overview.commit
    return html_page(title, root, body, site.footer)


def definitions(items: Iterable[tuple[str, str]]) -> str:
    return "<dl>" + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in items) + "</dl>"


def unreadable_html(entry: Unreadable) -> str:
    return f"{badge('warn', 'unreadable')} {mono(f'{entry.path}: {entry.reason}')}"


def cover_items(
    cover: Cover | Unreadable | None, message_id: str = "", lists: Sequence[str] = ()
) -> list[tuple[str, str]]:
    """The cover letter's items; its thread by message_id when it names none.

    Then the series' lists: always beside a cover letter, else only when some.
    """
    thread = [("Thread", thread_html(message_id))] if message_id else []
    named = [("Mailing lists", lists_html(cover, lists))] if lists else []
    if cover is None:
        return [("Cover letter", muted("not recorded")), *thread, *named]
    if isinstance(cover, Unreadable):
        return [("Cover letter", unreadable_html(cover)), *thread, *named]
    # A cover letter kept in a commit has no thread.
    change = [("Change-id", mono(cover.change_id))] if cover.change_id else []
    return [("Date", escape(cover.date)), *change, *thread, *named]


def cover_section(cover: Cover | Unreadable | None) -> str:
    """The text of a cover letter series.json holds, open when an output shows whole."""
    if not isinstance(cover, Cover) or not (rows := lines(cover.text)):
        return ""
    opened = "" if len(rows) > CUT else " open"
    shown = "\n".join(map(pictured, rows))
    return (
        f'<section id="cover"><h2>Cover letter</h2><details{opened}>'
        f"<summary>{plural(len(rows), 'line')}</summary>"
        f"<pre>{shown}</pre></details></section>\n"
    )


def thread_html(message_id: str) -> str:
    href = thread_url(message_id)
    if href is None:
        return muted("no Message-Id")
    bare = message_id.strip().removeprefix("<").removesuffix(">")
    return f'<a href="{escape(href)}" class="mono">{escape(bare)}</a>'


def configured_html(how: Configured | None) -> str:
    if how is Configured.DIFFERENT:
        return " " + badge("warn", how.value)
    if how is Configured.UNKNOWN:
        return " " + muted(how.value)
    return ""


def machines(tree: Tree) -> list[str]:
    """The machine types tree's records ran on, the build's first."""
    found = [
        entry.host.label
        for _, entry in sorted(tree.records.items(), key=lambda i: i[0] != BUILD)
        if isinstance(entry, Record) and entry.host
    ]
    return list(dict.fromkeys(found))


def build_items(tree: Tree, how: Configured | None = None) -> list[tuple[str, str]]:
    """Its build in a page's header, the .config under its configuration.

    The page of no build has none of them, and its name instead.
    """
    if (build := tree.build) is None:
        return [("Build", mono(tree.named))]
    configuration = configuration_html(build)
    if tree.config is not None:
        configuration += f'<br><a href="./{CONFIG}">.config</a>{configured_html(how)}'
    return [
        ("Configuration", configuration),
        ("Arch", mono(build.arch)),
        ("Compiler", mono(build.compiler)),
    ]


def tail_items(tree: Tree) -> list[tuple[str, str]]:
    """What both kinds of page end their header with."""
    items: list[tuple[str, str]] = []
    if found := producers(tree):
        items.append(("Producer", producers_html(found)))
    if found := machines(tree):
        items.append(("Machine", "<br>".join(map(escape, found))))
    if tree.recorded:
        subject = muted(tree.recorded.subject)
        items.append(("Recorded", f"{escape(stamp(tree.recorded.when))} {subject}"))
    return items


def subject_html(commit: Commit) -> str:
    href = web_link(commit.link)
    if href is None:
        return escape(commit.subject)
    return f'<a href="{escape(href)}">{escape(commit.subject)}</a>'


def patches_table(series: Series) -> str:
    total = len(series.commits)
    rows = "".join(
        f"<tr><td>{number}/{total}</td><td>{subject_html(commit)}</td>"
        f"<td>{escape(commit.author)}</td><td>{mono(commit.commit[:12])}</td></tr>"
        for number, commit in enumerate(series.commits, start=1)
    )
    return (
        '<div class="scroll"><table><thead><tr><th>Patch</th><th>Subject</th>'
        f"<th>Author</th><th>Commit</th></tr></thead><tbody>{rows}</tbody></table></div>"
    )


def back_html(tree: Tree, root: str) -> str:
    """The commit linked to its overview page, then the build."""
    href = escape(url(root, tree.project, tree.commit, "index.html"))
    return f'<a href="{href}" class="mono">{escape(tree.commit)}</a> {mono(tree.named)}'


def series_head(page: Page, series: Series, root: str) -> str:
    tree = page.tree
    base_commit = base_commit_html(tree.project, series)
    items = [
        ("Author", escape(author_of(tree.cover, series))),
        *cover_items(tree.cover, series.message_id, series.lists),
        *ref_items(series),
        ("Patches", str(len(series.commits))),
        ("Base", f"{base_html(page, series, root)} {base_commit}"),
        *build_items(tree, page.configured),
    ]
    if series.unbuilt:
        items.append(("Not built", escape(", ".join(series.unbuilt))))
    items.extend(tail_items(tree))
    return f"""
<section><h1>{escape(title_of(tree.cover, series))}</h1>
<p class="muted">{back_html(tree, root)}</p></section>
<section>{definitions(items)}</section>
<section><h2>Patches</h2>{patches_table(series)}</section>
{config_section(page, root)}<p class="muted">Each record shows the diff of its
output against the base output, ignoring positions: + a line only in the series
output, - a line only in the base output. A compiler finding is marked whole by
its first line and shown as that line, its source and its notes, except macro
notes. The command after $ runs the same at the top of the tree. For a test it
runs that test alone, where the suite ran it in a group.</p>
"""


def config_section(page: Page, root: str) -> str:
    """The diff of the base build's .config against the series build's."""
    if page.configured is not Configured.DIFFERENT or page.base is None:
        return ""
    href = escape(url(root, *page.base.parts, CONFIG))
    shown = diff_html(page.config_rows) or muted("No line differs.")
    return (
        "<section><h2>Configuration diff against the base</h2>"
        '<p class="note text-muted-sm">Options of this build that differ from '
        f'<a href="{href}">the .config of its base</a>, with the Kconfig '
        f"changes of the series among them.</p>{shown}</section>\n"
    )


def own_commit_html(tree: Tree, series: Series) -> str:
    """A base's commit, linked in one of its trees, and whether the tree had changes."""
    found = (commit_url(public.url, series.commit) for public in series.trees)
    if href := next(filter(None, found), None):
        text = escape(series.commit[:12])
        shown = f'<a href="{escape(href)}" class="mono">{text}</a>'
    else:
        shown = base_commit_html(tree.project, series)
    dirty = tree.commit.endswith(DIRTY)
    return f"{shown} {muted('with uncommitted changes')}" if dirty else shown


def base_head(tree: Tree, root: str) -> str:
    items = [("Project", escape(tree.project)), *build_items(tree)]
    if isinstance(tree.series, Unreadable):
        items.append(("Series", unreadable_html(tree.series)))
    elif tree.series:
        items.append(("Commit", own_commit_html(tree, tree.series)))
        items.extend(ref_items(tree.series))
    items.extend(tail_items(tree))
    return f"""
<section><h1 class="mono">{escape(tree.commit)}</h1>
<p class="muted">{back_html(tree, root)}: records of this commit for this build; a
series based on it is set against them.</p></section>
<section>{definitions(items)}</section>
"""


def verdict_of(record: Record) -> tuple[str, str]:
    """Its verdict's class in style.css, and its words with the exit status."""
    status = record.status.value
    if record.unexpected:
        return Change.UNEXPECTED_SKIP.kind, Change.UNEXPECTED_SKIP.value
    if record.status is Status.SKIPPED:
        return "none", status
    # A test has a verdict and no exit status of its own (README.md), and
    # one the machine crashed in has the console's and none of its own.
    if record.crash:
        return status, "crashed"
    if record.test is not None:
        return status, status
    return status, f"{status}, exit {record.exit}"


def verdict(record: Record) -> str:
    """Its verdict's badge, without the exit status its run's line gives."""
    kind, words = verdict_of(record)
    skipped = record.status is Status.SKIPPED
    return badge(kind, words if skipped else record.status.value)


type Cites = Callable[[str, str], str | None]


def revision(tree: Tree, series: Series | None) -> str:
    """The commit tree's records were made of, whole when a series.json names it.

    That is the tree's own, else series', by the hash in the tree's name;
    without either it is that hash, else the name, less DIRTY.
    """
    if isinstance(tree.series, Series) and tree.series.commit:
        return tree.series.commit
    name = tree.commit.removesuffix(DIRTY)
    found = DESCRIBED.search(name)
    if found is None:
        return name
    known = () if series is None else (series.base, *(c.commit for c in series.commits))
    return next((whole for whole in known if whole.startswith(found[1])), found[1])


def cites(tree: Tree, series: Series | None) -> Cites | None:
    """Where a path:LINE tree's records print shows that line, if anywhere."""
    host = CODE.get(tree.project)
    if host is None:
        return None
    commit = quote(revision(tree, series), safe="")
    blob = "/-/blob" if urlsplit(host).hostname == "gitlab.com" else "/blob"

    def href(path: str, line: str) -> str | None:
        # A file the build writes, which the tree does not hold.
        if "generated" in path.split("/"):
            return None
        return f"{host}{blob}/{commit}/{quote(path)}#L{line}"

    return href


def linked(text: str, cited: Cites) -> str:
    """The text escaped, each path:LINE it prints a link to that line."""
    shown: list[str] = []
    end = 0
    for found in CITED.finditer(text):
        href = cited(found[1], found[2])
        if href is None:
            continue
        shown.append(escape(text[end : found.start()]))
        shown.append(f'<a href="{escape(href)}">{escape(found[0])}</a>')
        end = found.end()
    shown.append(escape(text[end:]))
    return "".join(shown)


def pictured(line: str, cited: Cites | None = None) -> str:
    """The line escaped, its SGR colours as spans and other controls as pictures.

    A colour lasts until a code changes it or the line ends, so that each line
    of a diff stands alone.
    """
    shown: list[str] = []
    colour: str | None = None
    for index, part in enumerate(SGR.split(line)):
        if index % 2:
            for code in part.split(";"):
                if code in FOREGROUND:
                    colour = COLOURS.get(code)
                if code in EXTENDED:
                    break
        elif part:
            text = part.translate(PICTURES)
            text = escape(text) if cited is None else linked(text, cited)
            shown.append(f'<span class="{colour}">{text}</span>' if colour else text)
    return "".join(shown)


def output_html(record: Record, whole: str, cited: Cites | None = None) -> str:
    """The output, cut short with a link to whole, its text file, when long."""
    rows = lines(record.output)
    if not rows:
        return '<p class="note muted">The record holds no output.</p>'
    shown = "\n".join(pictured(row, cited) for row in rows[:CUT])
    note = ""
    if len(rows) > CUT:
        href = escape(whole)
        note = (
            f'<p class="note muted">The first {CUT} of {len(rows)} lines; '
            f'<a href="{href}">full output</a>.</p>'
        )
    return f"{note}<pre>{shown}</pre>"


def hunks(rows: Sequence[Row], context: int = CONTEXT) -> list[range]:
    """Each changed row with context rows either side, merged where they meet."""
    spans: list[range] = []
    for index, row in enumerate(rows):
        if row.mark is Mark.SAME:
            continue
        start, stop = max(0, index - context), min(len(rows), index + context + 1)
        if spans and start <= spans[-1].stop:
            spans[-1] = range(spans[-1].start, max(spans[-1].stop, stop))
        else:
            spans.append(range(start, stop))
    return spans


def diff_html(
    rows: Sequence[Row],
    context: int = CONTEXT,
    cited: Cites | None = None,
    base: Cites | None = None,
) -> str:
    """The hunks of a diff, with "…" where rows are left out.

    style.css draws each row's mark, outside the text a reader copies. A
    path:LINE links by cited, or by base in a row gone from the series.
    """
    skip = '<span class="skip"></span>'
    shown: list[str] = []
    end = 0
    for span in hunks(rows, context):
        if span.start > end:
            shown.append(skip)
        shown.extend(
            f'<span class="{row.mark.value}">'
            f"{pictured(row.text, base if row.mark is Mark.GONE else cited)}</span>"
            for row in rows[span.start : span.stop]
        )
        end = span.stop
    if not shown:
        return ""
    if end < len(rows):
        shown.append(skip)
    note = ""
    if len(shown) > CUT:
        note = f'<p class="note muted">The first {CUT} of {len(shown)} diff lines.</p>'
    return f"{note}<pre>" + "\n".join(shown[:CUT]) + "</pre>"


def anchors(keys: Iterable[str]) -> dict[str, str]:
    """An id per record key: "r-" and the key, other characters as "-", unique."""
    found: dict[str, str] = {}
    taken: set[str] = set()
    for key in sorted(keys, key=lambda key: key.split("/")):
        stem = anchor = "r-" + ANCHOR.sub("-", key)
        number = 1
        while anchor in taken:
            number += 1
            anchor = f"{stem}-{number}"
        taken.add(anchor)
        found[key] = anchor
    return found


def prominent(page: Page, key: str) -> bool:
    """Whether a series' record opens, and first: the series failed in it.

    That is one of FAILURES, or no base record and a verdict of fail or
    error. Any other stays closed whatever its diff (designs/site.md).
    """
    comparison = page.comparisons.get(key)
    if comparison is None:
        return False
    if comparison.change is Change.NO_BASE:
        entry = page.tree.records.get(key)
        return isinstance(entry, Record) and verdict_of(entry)[0] in {"fail", "error"}
    return comparison.change in FAILURES


def whole_output(record: Record) -> bool:
    """Whether a record's whole output goes into a text file beside its page."""
    return len(lines(record.output)) > CUT


def base_output_html(base: Tree, key: str, root: str, cited: Cites | None) -> str:
    entry = base.records[key]
    if isinstance(entry, Unreadable):
        return f'<p class="note">{mono(f"{entry.path}: {entry.reason}")}</p>'
    return output_html(entry, url(root, *base.parts, *output_file(key)), cited)


def outputs_html(anchor: str, outputs: Sequence[tuple[str, str]], base: str) -> str:
    """A button per output that shows it in place, then a link to base.

    Each button is a checkbox's label, so no script runs: style.css shows an
    output while its box is checked.
    """
    boxes = "".join(
        f'<input type="checkbox" class="toggle {name}" id="{name}-{escape(anchor)}">'
        for name, _ in outputs
    )
    labels = "".join(
        f'<label for="{name}-{escape(anchor)}" class="{name}">{name} output</label>'
        for name, _ in outputs
    )
    shown = "".join(
        f'<div class="out {name}"><p class="note text-muted-sm">{name} output</p>'
        f"{html}</div>"
        for name, html in outputs
    )
    link = f'<a href="{escape(base)}">base page</a>'
    return f'<div>{boxes}<p class="note toggles">{labels}{link}</p>{shown}</div>'


def runs_text(entry: Record) -> str:
    """How many runs an entry has and their total time: "10 runs, 5m 00s total"."""
    said = plural(entry.runs, "run")
    return said if entry.total is None else f"{said}, {lasting_html(entry.total)} total"


def entry_head(
    key: str, entry: Entry | None, comparison: Comparison | None, apart: str = ""
) -> str:
    """An entry's line: its name, apart where its record shows several, and badges.

    Its time is the latest run's, or both sides' medians where they lie
    apart. An entry whose runs measured numbers is as many samples, so it
    gives how many ran and their time together first, and no single run's
    (designs/site.md).
    """
    head = [mono(key.partition("/")[2] or key), apart]
    # The record's badge shows where the comparison's leaves its verdict
    # unsaid; an UNSTABLE record has none of its own (designs/site.md).
    said = comparison is not None and comparison.says_verdict
    if isinstance(entry, Record) and not said:
        head.append(verdict(entry))
    if comparison is not None:
        head.append(badge(comparison.kind, comparison.label))
        # No second verdict (designs/site.md).
        head.append(pace(comparison))
        head.extend(badge("warn", note) for note in comparison.notes)
    elif isinstance(entry, Unreadable):
        head.append(badge(Change.UNREADABLE.kind, Change.UNREADABLE.value))
    if isinstance(entry, Record):
        said = [f"on {entry.host.label}"] if entry.host else []
        kind, took = "muted", lasting(entry.seconds)
        if entry.seconds is not None and entry.seconds >= MINUTE_SECONDS:
            said.insert(0, f"{figure(round(entry.seconds, 3))} s")
        if entry.repeated:
            head.append(f'<span class="muted">{runs_text(entry)}</span>')
            took = ""
        if comparison is not None and (medians := comparison.medians):
            ours, theirs = map(lasting, medians)
            kind, took = pace_of(medians), f"{ours}, base {theirs}"
            said.insert(0, f"{kind} than the base")
        title = f' title="{escape(", ".join(said))}"' if said else ""
        if took or not entry.repeated:
            head.append(f'<span class="{kind}"{title}>{took}</span>')
    return "".join(head)


def tool_html(tool: Tool) -> str:
    """A tool as named, then its build, a link where its url is one of the web."""
    build = escape(tool.build)
    if href := web_link(tool.url):
        build = f'<a href="{escape(href)}">{build}</a>'
    return f'{escape(tool.named)} <span class="muted">({build})</span>'


def tools_html(record: Record) -> str:
    """A record's tools as a metadata row, one per line where there are several."""
    items = [tool_html(tool) for tool in record.tools]
    if len(items) == 1:
        body = items[0]
    else:
        body = (
            '<ul class="tools">' + "".join(f"<li>{one}</li>" for one in items) + "</ul>"
        )
    return f'<dl class="meta"><dt>Tools</dt><dd>{body}</dd></dl>'


def tools_differ_html(comparison: Comparison | None) -> str:
    """The tools a series' entry and the base's entry beside it differ in."""
    if comparison is None or not comparison.tools:
        return ""
    said = escape(tools_said(comparison.tools, "\N{RIGHTWARDS ARROW}"))
    return f'<p class="note text-muted-sm">{TOOLS_THAT_DIFFER} {said}</p>'


def shared_differing(comparisons: Iterable[Comparison | None]) -> str:
    """The tools_differ_html() every comparison has, or "" where they differ."""
    lines = {tools_differ_html(comparison) for comparison in comparisons}
    return lines.pop() if len(lines) == 1 else ""


def shared_tools(entries: Iterable[Entry | None]) -> str:
    """The tools line every record among several entries has, or "" otherwise."""
    records = [entry for entry in entries if isinstance(entry, Record)]
    if len(records) <= 1:
        return ""
    lines = {tools_html(entry) for entry in records}
    return lines.pop() if len(lines) == 1 else ""


def job_model(text: str) -> tuple[str | None, str | None]:
    """The model and max-model-len a server job file names, or None."""
    if not text or not (found := JOB_MODEL.search(text)):
        return None, None
    model = found[1].split(" #", 1)[0].strip().strip("\"'")
    if not model:
        return None, None
    length = JOB_MAX_MODEL_LEN.search(text)
    return model, length[1].strip("\"'") if length else None


def model_rows(job: str) -> list[tuple[str, str]]:
    """The model a server job file names, as a metadata row."""
    model, max_len = job_model(job)
    if not model:
        return []
    parts = [mono(model)]
    if max_len:
        parts.append(f"max-model-len {escape(max_len)}")
    return [("Model", joined_parts(parts))]


def command_html(record: Record, job: str = "", *, anchor: str = "") -> str:
    """A record's command as a developer types it, then the line that ran.

    The second is the service manager's own, where an invocation kept it:
    the command with every flag and variable its producer gave it.
    """
    id_attr, link = _section_anchor(anchor, "command", "Command")
    shown = (
        f'<p class="step mono"{id_attr}><span class="prompt">$</span> '
        f"{escape(record.command_line)}{link}</p>"
    )
    if record.job_url:
        url, name = escape(record.job_url), escape(record.job_url.rpartition("/")[2])
        shown += (
            f'<p class="note text-muted-sm">Job file <a href="{url}">{name}</a></p>'
        )
    if record.line:
        shown += '<details class="sub"><summary class="text-muted-sm">'
        shown += "Full command line</summary>"
        shown += f'<p class="code-line mono">{escape(record.line)}</p></details>'
    if job:
        shown += '<details class="sub"><summary class="text-muted-sm">'
        shown += f"Job file</summary><pre>{escape(job)}</pre></details>"
    return shown


def joined_parts(parts: Sequence[str]) -> str:
    """Metadata items joined by a dimmed middle dot."""
    return '<span class="sep">\N{MIDDLE DOT}</span>'.join(parts)


IOPS_K = 1_000
IOPS_M = 1_000_000


def _b_s_to_gib_s(b_s: int) -> float:
    """Convert bytes/second to binary GiB/s (2^30 B/s)."""
    return b_s / 2**30


def _iops_short(iops: int) -> str:
    """Format raw IOPS concisely: 2_000_000 -> '2.00M', 620_000 -> '620K'."""
    if iops >= IOPS_M:
        return f"{iops / IOPS_M:.2f}M"
    if iops >= IOPS_K:
        return f"{iops / IOPS_K:.0f}K"
    return f"{iops:,}"


def _spec_pair(read: str | None, write: str | None, unit: str) -> str | None:
    """Format a read/write pair as 'R/W <unit>', or a single direction."""
    if read and write:
        return f"{read}/{write} {unit}"
    if read:
        return f"{read} {unit} read"
    if write:
        return f"{write} {unit} write"
    return None


def _spec_cond(io_size: int | None, qd: int | None) -> str:
    """Format optional transfer size and queue depth qualifier for tooltips."""
    parts: list[str] = []
    if io_size is not None:
        parts.append(bytes_text(io_size))
    if qd is not None:
        parts.append(f"QD{qd}")
    return f" ({', '.join(parts)})" if parts else ""


def _device_spec_tips(spec: DeviceSpec) -> list[str]:
    """Raw manufacturer B/s, IOPS, paired derived units, and test conditions."""
    seq_cond = _spec_cond(spec.seq_io_size, spec.seq_qd)
    rand_r_cond = _spec_cond(spec.rand_io_size, spec.rand_read_qd)
    rand_w_cond = _spec_cond(spec.rand_io_size, spec.rand_write_qd)
    tips: list[str] = []
    if spec.seq_read_b_s is not None:
        iops = (
            f", {_iops_short(round(spec.seq_read_b_s / spec.seq_io_size))} IOPS"
            if spec.seq_io_size
            else ""
        )
        tips.append(
            f"Seq read {_b_s_to_gib_s(spec.seq_read_b_s):.2f} GiB/s"
            f" ({spec.seq_read_b_s / 1_000_000:,.0f} MB/s{iops}){seq_cond}"
        )
    if spec.seq_write_b_s is not None:
        iops = (
            f", {_iops_short(round(spec.seq_write_b_s / spec.seq_io_size))} IOPS"
            if spec.seq_io_size
            else ""
        )
        tips.append(
            f"Seq write {_b_s_to_gib_s(spec.seq_write_b_s):.2f} GiB/s"
            f" ({spec.seq_write_b_s / 1_000_000:,.0f} MB/s{iops}){seq_cond}"
        )
    if spec.rand_read_iops is not None:
        bw = (
            f", {_b_s_to_gib_s(spec.rand_read_iops * spec.rand_io_size):.2f} GiB/s"
            if spec.rand_io_size
            else ""
        )
        tips.append(f"Rand read {spec.rand_read_iops:,} IOPS{bw}{rand_r_cond}")
    if spec.rand_write_iops is not None:
        bw = (
            f", {_b_s_to_gib_s(spec.rand_write_iops * spec.rand_io_size):.2f} GiB/s"
            if spec.rand_io_size
            else ""
        )
        tips.append(f"Rand write {spec.rand_write_iops:,} IOPS{bw}{rand_w_cond}")
    if spec.lba_size is not None:
        tips.append(f"LBA {bytes_text(spec.lba_size)}")
    if spec.steady_state is not None:
        tips.append("steady state" if spec.steady_state else "peak")
    if spec.dwpd is not None:
        tips.append(f"{spec.dwpd:g} DWPD")
    return tips


def _device_spec_html(spec: DeviceSpec) -> str:
    """Human-readable rated BW (GiB/s) and rand IOPS with raw spec on hover."""
    seq = _spec_pair(
        (
            f"{_b_s_to_gib_s(spec.seq_read_b_s):.2f}"
            if spec.seq_read_b_s is not None
            else None
        ),
        (
            f"{_b_s_to_gib_s(spec.seq_write_b_s):.2f}"
            if spec.seq_write_b_s is not None
            else None
        ),
        (
            "GiB/s seq R/W"
            if spec.seq_read_b_s is not None and spec.seq_write_b_s is not None
            else "GiB/s seq"
        ),
    )
    rand_prefix = f"{bytes_text(spec.rand_io_size)} " if spec.rand_io_size else ""
    rand_unit = (
        f"{rand_prefix}rand R/W IOPS"
        if spec.rand_read_iops is not None and spec.rand_write_iops is not None
        else f"{rand_prefix}rand IOPS"
    )
    rand = _spec_pair(
        (_iops_short(spec.rand_read_iops) if spec.rand_read_iops is not None else None),
        (
            _iops_short(spec.rand_write_iops)
            if spec.rand_write_iops is not None
            else None
        ),
        rand_unit,
    )
    chunks = [c for c in (seq, rand) if c]
    if not chunks:
        return ""
    tips = _device_spec_tips(spec)
    text = escape(f"rated {', '.join(chunks)}")
    title_attr = f' title="{escape(", ".join(tips))}"' if tips else ""
    if spec.source_url:
        href = escape(spec.source_url, quote=True)
        return f'<a href="{href}" target="_blank" rel="noopener"{title_attr}>{text}</a>'
    return f"<span{title_attr}>{text}</span>" if title_attr else text


def _device_parts(device: Device) -> list[str]:
    """Escaped model, product, firmware, transport, size and rated spec of a device."""
    model_html = escape(device.model)
    if device.product:
        prod_html = escape(device.product)
        if device.spec and device.spec.url:
            url = escape(device.spec.url, quote=True)
            prod_html = (
                f'<a href="{url}" target="_blank" rel="noopener">{prod_html}</a>'
            )
        model_html = f"{model_html} ({prod_html})"
    parts = [model_html]
    if device.firmware:
        parts.append(f"firmware {escape(device.firmware)}")
    if device.transport:
        parts.append(escape(device.transport))
    parts.append(bytes_text(device.size))
    if device.spec and (spec_html := _device_spec_html(device.spec)):
        parts.append(spec_html)
    return parts


def device_rows(host: Host) -> list[tuple[str, str]]:
    """A device's hardware and file system as metadata rows."""
    if not (device := host.device):
        return []
    parts = _device_parts(device)
    if host.virtual is not None:
        parts.append("virtual" if host.virtual else "not virtual")
    rows = [("Device", joined_parts(parts))]
    if device.filesystem:
        kind, options = device.filesystem
        rows.append(
            ("Filesystem", joined_parts([escape(kind), *(escape(o) for o in options)]))
        )
    return rows


def memory_rows(host: Host) -> list[tuple[str, str]]:
    """A machine's page size, swap and headline MM settings, as one row where set."""
    mm_map = dict(host.mm)
    memory: list[str] = []
    if host.page_size is not None:
        memory.append(f"{bytes_text(host.page_size)} pages")
    if host.swap is not None:
        memory.append(f"swap {bytes_text(host.swap)}")
    if thp := mm_map.get("thp.enabled"):
        defrag = mm_map.get("thp.defrag")
        suffix = f" (defrag {escape(defrag)})" if defrag else ""
        memory.append(f"THP {escape(thp)}{suffix}")
    if lru := mm_map.get("lru_gen.enabled"):
        memory.append(f"MGLRU {escape(lru)}")
    return [("Memory", joined_parts(memory))] if memory else []


@functools.cache
def _cpu_specs() -> dict[str, dict[str, object]]:
    """Static CPU positioning and reference benchmark table keyed by lscpu model."""
    path = Path(__file__).resolve().with_name("cpus.json")
    if not path.is_file():
        return {}
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, object]] = {}
    for k, v in cast("dict[object, object]", raw).items():
        if isinstance(k, str) and isinstance(v, dict):
            out[k] = cast("dict[str, object]", v)
    return out


def _is_int(val: object) -> TypeIs[int]:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_num(val: object) -> TypeIs[int | float]:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _linked_badge(text: str, tip: str, url: object) -> str:
    """Format an escaped badge with optional tooltip and external link."""
    esc_text = escape(text)
    title_attr = f' title="{escape(tip)}"' if tip else ""
    if isinstance(url, str):
        href = escape(url, quote=True)
        return (
            f'<a href="{href}" target="_blank" rel="noopener"{title_attr}>'
            f"{esc_text}</a>"
        )
    return f"<span{title_attr}>{esc_text}</span>" if title_attr else esc_text


def _cpu_static_parts(spec: Mapping[str, object]) -> list[str]:
    """Static microarchitecture, launch year and TDP tokens for a CPU."""
    parts: list[str] = []
    arch = spec.get("microarch")
    year = spec.get("launch_year")
    if isinstance(arch, str):
        label = f"{arch} ({year})" if _is_int(year) else arch
        tips: list[str] = []
        if isinstance(prod := spec.get("product"), str):
            tips.append(prod)
        cores, threads = spec.get("cores"), spec.get("threads")
        if _is_int(cores) and _is_int(threads):
            tips.append(f"{cores}c/{threads}t")
        base, boost = spec.get("base_ghz"), spec.get("boost_ghz")
        if _is_num(base) and _is_num(boost):
            tips.append(f"{base:g}-{boost:g} GHz")
        parts.append(_linked_badge(label, " · ".join(tips), spec.get("url")))
    if _is_int(tdp := spec.get("tdp_w")):
        parts.append(escape(f"{tdp} W TDP"))
    return parts


def _cpu_mem_parts(cpu: str) -> list[str]:
    """Theoretical DRAM and STREAM Triad bandwidth tokens placed beside memory facts."""
    spec = _cpu_specs().get(cpu)
    if not spec:
        return []
    parts: list[str] = []
    bw = spec.get("memory_bw_gb_s")
    if _is_num(bw):
        gib_s = bw * 1e9 / (2**30)
        tip = escape(f"{bw:g} GB/s theoretical DRAM bandwidth")
        parts.append(f'<span title="{tip}">{gib_s:.1f} GiB/s peak DRAM</span>')
    if _is_num(triad := spec.get("stream_triad_gb_s")):
        gib_s = triad * 1e9 / (2**30)
        pct = f" ({round(100 * triad / bw)}%)" if _is_num(bw) and bw > 0 else ""
        parts.append(
            _linked_badge(
                f"STREAM {gib_s:.1f} GiB/s{pct}",
                f"STREAM Triad sustained memory bandwidth: {triad:g} GB/s",
                spec.get("stream_url"),
            )
        )
    return parts


def _cpu_bench_parts(spec: Mapping[str, object]) -> list[str]:
    """Linked industry reference benchmark badges (SPECrate2017, GB6, PassMark, OB)."""
    parts: list[str] = []
    if _is_num(sr_int := spec.get("specrate2017_int_base")):
        parts.append(
            _linked_badge(
                f"SPECrate2017_int {sr_int:g}",
                f"Published SPECrate2017_int_base reference: {sr_int:g}",
                spec.get("specrate2017_url"),
            )
        )
    gb_st, gb_mt = spec.get("geekbench6_st"), spec.get("geekbench6_mt")
    if _is_int(gb_st) and _is_int(gb_mt):
        parts.append(
            _linked_badge(
                f"GB6 {gb_st}/{gb_mt}",
                f"Geekbench 6 reference: {gb_st} ST / {gb_mt} MT",
                spec.get("geekbench6_url"),
            )
        )
    pm_st, pm_mt = spec.get("passmark_st"), spec.get("passmark_mt")
    if _is_int(pm_st) and _is_int(pm_mt):
        parts.append(
            _linked_badge(
                f"PassMark {pm_st}/{pm_mt}",
                f"PassMark CPU Mark reference: {pm_st} ST / {pm_mt} MT",
                spec.get("passmark_url"),
            )
        )
    if isinstance(ob_url := spec.get("openbenchmarking_url"), str):
        parts.append(
            _linked_badge(
                "OpenBenchmarking",
                "OpenBenchmarking.org (Phoronix Test Suite) Linux results",
                ob_url,
            )
        )
    return parts


def _cpu_spec_parts(cpu: str) -> list[str]:
    """Optional static CPU summary and linked reference scores for a CPU model."""
    spec = _cpu_specs().get(cpu)
    if not spec:
        return []
    return [*_cpu_static_parts(spec), *_cpu_bench_parts(spec)]


def _machine_summary_parts(host: Host) -> list[str]:
    """Headline CPU, memory, OS and platform tokens for a machine row."""
    parts = [
        escape(host.cpu),
        *([] if host.virtual else _cpu_spec_parts(host.cpu)),
        plural(host.cpus, "CPU"),
        f"{round(host.memory / 2**30)} GiB",
    ]
    if host.numa_nodes is not None:
        parts.append(plural(host.numa_nodes, "NUMA node"))
    if host.smt is not None:
        parts.append("SMT" if host.smt else "no SMT")
    if host.governor is not None:
        parts.append(f"governor {escape(host.governor)}")
    if host.cpu_max_mhz is not None:
        parts.append(f"max {host.cpu_max_mhz / 1000:.2f} GHz")
    if host.memory_hw is not None:
        parts.append(escape(host.memory_hw))
    if not host.virtual:
        parts.extend(_cpu_mem_parts(host.cpu))
    if host.os is not None:
        parts.append(escape(" ".join(filter(None, host.os))))
    if not host.device and host.virtual is not None:
        parts.append("virtual" if host.virtual else "not virtual")
    return parts


def machine_rows(host: Host) -> list[tuple[str, str]]:
    """A machine's facts grouped into rows: host, caches, GPUs and device."""
    rows = [("Machine", joined_parts(_machine_summary_parts(host)))]
    if host.nvme_devs:
        rows.append(("NVMe", joined_parts([escape(d) for d in host.nvme_devs])))
    if host.caches:
        caches = [
            f"{escape(level)} {bytes_text(size)} in {count}"
            for level, size, count in host.caches
        ]
        rows.append(("Caches", joined_parts(caches)))
    if host.gpu is not None:
        model, count, driver, cuda = host.gpu
        gpu = [f"{plural(count, 'GPU')} {escape(model)}", f"driver {escape(driver)}"]
        if cuda:
            gpu.append(f"CUDA {escape(cuda)}")
        rows.append(("GPU", joined_parts(gpu)))
    rows.extend(memory_rows(host))
    rows.extend(device_rows(host))
    return rows


def _section_anchor(anchor: str, section: str, label: str) -> tuple[str, str]:
    """Return (id_attr, permalink_html) for a subsection, or ('', '')."""
    if not anchor:
        return "", ""
    href = escape(f"{anchor}-{section}")
    esc_label = escape(label)
    link = (
        f'<a class="entry-link" href="#{href}"'
        f' title="Link to {esc_label}" aria-label="Link to {esc_label}"></a>'
    )
    return f' id="{href}"', link


def _meta_anchor(anchor: str, label: str) -> str:
    """Stable anchor id for a row in invocation_html()'s <dl class="meta">."""
    slug = re.sub(r"-+", "-", ANCHOR.sub("-", label.lower())).strip("-")
    return f"{anchor}-meta-{slug}"


def _cgroup_meta_value(meta: ResourceMeta) -> str:
    """Joined unit, cgroup path and process names for a metadata grid row, or ''."""
    parts: list[str] = []
    if meta.unit:
        parts.append(mono(meta.unit))
    if meta.cgroup:
        parts.append(mono(meta.cgroup))
    if meta.processes:
        parts.append(escape(", ".join(meta.processes)))
    return joined_parts(parts) if parts else ""


def cgroup_rows(record: Record) -> list[tuple[str, str]]:
    """Cgroup metadata rows for client and server when unit/cgroup/processes exist."""
    client_val = _cgroup_meta_value(record.resources_meta)
    server_val = _cgroup_meta_value(record.server_meta)
    has_server = bool(server_val) or bool(
        figures_of(taken(record, record.host, "server"))
    )
    rows: list[tuple[str, str]] = []
    if client_val:
        label = "Cgroup (client)" if has_server else "Cgroup"
        rows.append((label, client_val))
    if server_val:
        rows.append(("Cgroup (server)", server_val))
    return rows


def _meta_dl_html(rows: Sequence[tuple[str, str]], anchor: str) -> str:
    """Metadata grid <dl class="meta">, with linkable rows when anchor is set."""
    if not anchor:
        body = "".join(f"<dt>{label}</dt><dd>{value}</dd>" for label, value in rows)
        return f'<dl class="meta">{body}</dl>'
    parts: list[str] = []
    for label, value in rows:
        rid = escape(_meta_anchor(anchor, label))
        esc_label = escape(label)
        link = (
            f'<a class="field-link" href="#{rid}"'
            f' title="Link to {esc_label}" aria-label="Link to {esc_label}"></a>'
        )
        parts.append(
            f'<div class="meta-row" id="{rid}">'
            f"<dt>{label}{link}</dt><dd>{value}</dd></div>"
        )
    return f'<dl class="meta">{"".join(parts)}</dl>'


def invocation_html(record: Record, job: str = "", *, anchor: str = "") -> str:
    """A record's latest run: its name, lab, start, time, machine and command line.

    The time is that run's own, and the line says of how many runs it is
    the latest where they are a benchmark's samples: entry_head() gives
    their time together. Its exit status ends the run row, and stands alone
    where no producer names the run. resources_html() gives what it took.
    A machine with a device says whether it is virtual in device_html().
    The kernel command line of the machine follows, closed.
    """
    if record.producer is None:
        return f'<p class="note text-muted-sm">Exit {record.exit}</p>'
    run = [mono(record.run), f"lab {mono(record.origin)}"]
    if record.repeated:
        run.append(f"latest of {record.runs} runs")
    run.append(f"started {escape(record.started)}")
    if record.seconds is not None:
        run.append(lasting_html(record.seconds))
    if record.test is None:
        run.append(f"exit {record.exit}")
    rows = [("Run", joined_parts(run)), *model_rows(job)]
    if record.host:
        rows.extend(machine_rows(record.host))
    if record.physical_host:
        rows.extend(
            (
                "Host" if label == "Machine" else f"Host {label.lower()}",
                val,
            )
            for label, val in machine_rows(record.physical_host)
        )
    rows.extend(cgroup_rows(record))
    shown = _meta_dl_html(rows, anchor)
    if record.crash:
        shown += '<p class="note text-muted-sm">The test left no result. '
        shown += f"The machine console shows {mono(record.crash)}, "
        shown += "and the output is the console log.</p>"
    if record.host and record.host.cmdline:
        id_attr, link = _section_anchor(anchor, "cmdline", "Kernel command line")
        shown += f'<details class="sub"{id_attr}><summary class="text-muted-sm">'
        shown += f"Kernel command line{link}</summary>"
        shown += (
            f'<p class="code-line mono">{escape(record.host.cmdline)}</p></details>'
        )
    if record.host and record.host.mm:
        id_attr, link = _section_anchor(anchor, "mm", "Memory settings")
        shown += f'<details class="sub"{id_attr}><summary class="text-muted-sm">'
        shown += f"Memory settings{link}</summary>"
        shown += pairs_table(
            ("Setting", "Value"), record.host.mm, anchor=anchor, section="mm"
        )
        shown += "</details>"
    return shown


def pairs_table(
    head: Sequence[str],
    rows: Iterable[Sequence[object]],
    unlike: Collection[str] = (),
    *,
    anchor: str = "",
    section: str = "",
) -> str:
    """A table of names and their values, a row whose name is in unlike marked."""
    used: set[str] = set()
    body_rows: list[str] = []
    for name, *values in rows:
        name_text = str(name)
        cls = ' class="unlike"' if name in unlike else ""
        row_id = ""
        link = ""
        if (
            anchor
            and section
            and (fid := _unique_anchor(anchor, section, name_text, used))
        ):
            href = escape(fid)
            esc_name = escape(name_text)
            row_id = f' id="{href}"'
            link = (
                f'<a class="field-link" href="#{href}"'
                f' title="Link to {esc_name}" aria-label="Link to {esc_name}"></a>'
            )
        cells = "".join(
            f"<td>{muted('none') if value is None else mono(str(value))}</td>"
            for value in values
        )
        body_rows.append(
            f"<tr{row_id}{cls}><td>{mono(name_text)}{link}</td>{cells}</tr>"
        )
    cls_attr = ' class="pairs"' if anchor and section else ""
    return (
        f'<div class="scroll"><table{cls_attr}><thead><tr>'
        f'{stats_cells("th", head, len(head))}'
        f"</tr></thead><tbody>{''.join(body_rows)}</tbody></table></div>"
    )


def figures_of(
    runs: Iterable[Sequence[Figure]],
) -> dict[str, tuple[Measure, list[float]]]:
    """Each figure runs recorded, by its label: its measure, and each run's value."""
    found: dict[str, tuple[Measure, list[float]]] = {}
    for one in chain.from_iterable(runs):
        found.setdefault(one.label, (one.measure, []))[1].append(one.value)
    return found


def figure_spread(
    held: tuple[Measure, Sequence[float]] | None, *, several: bool
) -> str | None:
    """A figure's values as a cell: their median, and as spread() where several.

    Each end of the range has its unit, since two byte counts may take two.
    """
    if held is None:
        return None
    measure, values = held
    middle = measure_text(measure, median(values))
    if not several:
        return middle
    low, high = (measure_text(measure, end) for end in (min(values), max(values)))
    return f"{middle} ({low}..{high}, {len(values)})"


# What opens each table of resources_html(), by the invocation's field.
TITLES = {"resources": "Resource usage", "server": "Server's resource usage"}
CLIENT_TITLE = "Client's resource usage"
RESOURCE_NOTES = {
    "client": "Cgroup accounting for the benchmark command.",
    "server": (
        "Server cgroup accounting (host RAM only; GPU VRAM is in server_gpu_memory)."
    ),
}


def _resource_notes(
    record: Record,
    field: str,
    meta: ResourceMeta,
    *,
    has_server: bool,
    anchor: str,
) -> list[str]:
    """Scope and deep-link notes for a resources_html() block."""
    has_meta = bool(_cgroup_meta_value(meta))
    if field == "server":
        has_gpu = any(
            m.name in {"server_gpu_memory", "server_gpu_memory_after"}
            for m in samples(record, record.host)
        )
        gpu_ref = (
            f'<a href="#{escape(field_anchor(anchor, "m", "server_gpu_memory"))}">'
            "<code>server_gpu_memory</code></a>"
            if anchor and has_gpu
            else "server_gpu_memory"
        )
        if anchor and has_meta:
            cg_href = escape(_meta_anchor(anchor, "Cgroup (server)"))
            cg_ref = f'<a href="#{cg_href}">Cgroup (server)</a>; '
        else:
            cg_ref = ""
        note = (
            f"Server cgroup accounting ({cg_ref}host RAM only; GPU VRAM is in"
            f" {gpu_ref})."
        )
        return [note]
    if has_server:
        if anchor and has_meta:
            cg_href = escape(_meta_anchor(anchor, "Cgroup (client)"))
            note = (
                "Cgroup accounting for the benchmark command"
                f' (<a href="#{cg_href}">Cgroup (client)</a>).'
            )
            return [note]
        return [RESOURCE_NOTES["client"]]
    if anchor and has_meta:
        cg_href = escape(_meta_anchor(anchor, "Cgroup"))
        note = (
            "Cgroup accounting for the benchmark command"
            f' (<a href="#{cg_href}">Cgroup</a>).'
        )
        return [note]
    return []


def resources_html(
    record: Record,
    comparison: Comparison | None,
    field: str = "resources",
    *,
    anchor: str = "",
) -> str:
    """What a record's run took, closed: the figures of FIRST, then a table of all.

    With "server" as field, what the server the run ran against took.

    Of a benchmark's samples each cell is the median of the runs taken()
    gathers. The base's entry stands beside where it recorded any. No row is
    marked: a figure of the cgroup has no better way (designs/site.md).
    """
    if not (ours := figures_of(taken(record, record.host, field))):
        return ""
    has_server = field == "server" or bool(
        figures_of(taken(record, record.host, "server"))
    )
    meta: ResourceMeta = getattr(record, f"{field}_meta")
    title = CLIENT_TITLE if field == "resources" and has_server else TITLES[field]
    base = getattr(comparison, field) if comparison else ()
    theirs = figures_of(base)
    several = record.repeated or len(base) > 1
    recorded = [label for label in FIGURES if label in ours]
    opening = [label for label in FIRST if label in ours] or recorded[: len(FIRST)]
    said = ", ".join(
        f"{FIRST.get(label, label)} {figure_spread(ours[label], several=False)}"
        for label in opening
    )
    if record.repeated:
        runs = max(len(values) for _, values in ours.values())
        said += f", median of {plural(runs, 'run')}"
    sides = ["Base", "Series"] if theirs else ["Value"]
    rows = [
        (
            label,
            *([figure_spread(theirs.get(label), several=several)] if theirs else []),
            figure_spread(ours.get(label), several=several),
        )
        for label in FIGURES
        if label in ours or label in theirs
    ]
    notes = _resource_notes(record, field, meta, has_server=has_server, anchor=anchor)
    if several:
        notes.append(f'{" and ".join(sides)}: {SPREAD}.')
    note = f'<p class="note text-muted-sm">{" ".join(notes)}</p>' if notes else ""
    id_attr, link = _section_anchor(anchor, field, title)
    return (
        f'<details class="resources"{id_attr}><summary class="text-muted-sm">{title}:'
        f" {said}{link}</summary>"
        f"{pairs_table(['Resource', *sides], rows, anchor=anchor, section=field)}"
        f"{note}</details>"
    )


# SMART log fields mapped to their during-run metric name and whether it is a delta.
SMART_METRICS: dict[str, tuple[str, bool]] = {
    "critical_warning": ("smart_critical_warning", False),
    "temperature": ("smart_temperature", False),
    "avail_spare": ("smart_avail_spare", False),
    "percent_used": ("smart_percent_used", False),
    "data_units_read": ("smart_read_bytes", True),
    "data_units_written": ("smart_write_bytes", True),
    "host_read_commands": ("smart_read_commands", True),
    "host_write_commands": ("smart_write_commands", True),
    "controller_busy_time": ("smart_controller_busy_time", True),
    "power_on_hours": ("smart_power_on_hours", True),
    "unsafe_shutdowns": ("smart_unsafe_shutdowns", True),
    "media_errors": ("smart_media_errors", True),
    "num_err_log_entries": ("smart_num_err_log_entries", True),
}


def _smart_delta_text(field_name: str, metric: Metric) -> str:
    """Format one monotonic SMART counter delta for the SMART log Run column."""
    if metric.unit == "B":
        return f"+{bytes_text(round(metric.value))}" if metric.value > 0 else "0 B"
    if metric.unit == "s":
        scale, unit = (3600, "h") if field_name == "power_on_hours" else (60, "min")
        val = round(metric.value / scale)
        return f"+{val:,} {unit}" if val > 0 else f"0 {unit}"
    return f"+{round(metric.value):,}" if metric.value > 0 else "0"


def _smart_gauge_text(
    metric_name: str, metric: Metric, metrics: Mapping[str, Metric]
) -> str:
    """Format one SMART gauge after-value with its signed delta when non-zero."""
    text = metric_text(metric.value, metric.unit)
    before = metrics.get(f"{metric_name}_before")
    delta_m = metrics.get(f"{metric_name}_delta")
    diff = (
        delta_m.value
        if delta_m is not None
        else (metric.value - before.value if before is not None else 0.0)
    )
    if diff == 0:
        return text
    sign = "+" if diff > 0 else "-"
    if metric.unit == "K":
        return f"{text} ({sign}{round(abs(diff))} K)"
    if metric.unit == "%":
        return f"{text} ({sign}{round(abs(diff))}%)"
    return f"{text} ({sign}{round(abs(diff)):,})"


def smart_during(record: Record) -> dict[str, str]:
    """During-run SMART metrics of the latest run, keyed by SMART log field."""
    if not record.invocations:
        return {}
    metrics = {metric.name: metric for metric in record.invocations[-1].metrics}
    found: dict[str, str] = {}
    for field_name, (metric_name, is_delta) in SMART_METRICS.items():
        metric = (
            metrics.get(f"{metric_name}_after") if not is_delta else None
        ) or metrics.get(metric_name)
        if metric is None:
            continue
        found[field_name] = (
            _smart_delta_text(field_name, metric)
            if is_delta
            else _smart_gauge_text(metric_name, metric, metrics)
        )
    return found


def smart_value(name: str, value: int) -> str:
    """One NVMe SMART log field with a human-readable unit or equivalent."""
    if name == "temperature":
        return f"{value} K ({round(value - 273.15)} \N{DEGREE SIGN}C)"
    if name in ("avail_spare", "spare_thresh", "percent_used"):
        return f"{value}%"
    if name in ("data_units_read", "data_units_written"):
        return f"{value:,} (~{bytes_text(value * 512_000)})"
    if name == "power_on_hours":
        return f"{value:,} h"
    if name == "controller_busy_time":
        return f"{value:,} min"
    return f"{value:,}"


def smart_summary(smart: Sequence[tuple[str, int]], during: Mapping[str, str]) -> str:
    """Key health fields and during-run deltas of a SMART log for its summary."""
    fields = dict(smart)
    parts: list[str] = []
    if warning := fields.get("critical_warning"):
        parts.append(badge("fail", f"warning {warning}"))
    if "temperature" in fields:
        parts.append(f"{round(fields['temperature'] - 273.15)} \N{DEGREE SIGN}C")
    if "percent_used" in fields:
        parts.append(f"{fields['percent_used']}% used")
    if "avail_spare" in fields:
        parts.append(f"{fields['avail_spare']}% spare")
    if "media_errors" in fields:
        errors = fields["media_errors"]
        parts.append(
            badge("fail", f"{errors:,} media errors") if errors else "0 media errors"
        )
    deltas = [
        f"{during[key]} {label}"
        for key, label in (
            ("data_units_written", "written"),
            ("data_units_read", "read"),
        )
        if key in during and during[key].startswith("+")
    ]
    said = ", ".join(parts)
    if deltas:
        said = joined_parts([said, ", ".join(deltas)]) if said else ", ".join(deltas)
    return f": {said}" if said else ""


_IOPS_MILLION = 1e6
_IOPS_THOUSAND = 1e3


def _format_wire_iops(iops_bound: float) -> str:
    """Format a wire IOPS bound as M/K/plain IOPS."""
    if iops_bound >= _IOPS_MILLION:
        return f"{iops_bound / _IOPS_MILLION:.2f}M IOPS"
    if iops_bound >= _IOPS_THOUSAND:
        return f"{iops_bound / _IOPS_THOUSAND:.1f}K IOPS"
    return f"{iops_bound:.0f} IOPS"


def _mdts_bytes_from_nvme(nvme_fields: Sequence[tuple[str, object]]) -> int | None:
    """Return device MDTS in bytes (4096 << mdts) when nvme.mdts > 0."""
    for key, val in nvme_fields:
        if key == "mdts" and isinstance(val, int) and val > 0:
            return 4096 << val
    return None


def _wire_size_tag(size: int) -> str:
    """Short lowercase size tag (e.g. '512b', '4k', '512k', '8m')."""
    if size % (1024 * 1024) == 0:
        return f"{size // (1024 * 1024)}m"
    if size % 1024 == 0:
        return f"{size // 1024}k"
    return f"{size}b"


def _pcie_wire_ceiling_rows(
    pcie_dict: Mapping[str, int | str],
    nvme_fields: Sequence[tuple[str, object]] = (),
) -> tuple[list[tuple[str, str]], set[str]]:
    """Return computed PCIe/NVMe wire ceiling rows for a device.pcie mapping."""
    speed = pcie_dict.get("current_link_speed")
    width_raw = pcie_dict.get("current_link_width")
    mps_raw = pcie_dict.get("mps")
    if not isinstance(speed, str) or width_raw is None or mps_raw is None:
        return [], set()
    try:
        lanes = int(width_raw)
        mps = int(mps_raw)
        mrrs = int(pcie_dict.get("mrrs", DEFAULT_MRRS))
    except (TypeError, ValueError):
        return [], set()
    link = link_gen_from_speed(speed)
    if link is None:
        return [], set()
    cfg = LinkConfig(speed, lanes, mps, mrrs)
    rows: list[tuple[str, str]] = []
    unlike: set[str] = set()
    payloads = {512, 4096, 131072, 8 * 1024 * 1024}
    mdts_bytes = _mdts_bytes_from_nvme(nvme_fields)
    if mdts_bytes is not None:
        payloads.add(mdts_bytes)
    for payload in sorted(payloads):
        tag = _wire_size_tag(payload)
        for io_type in ("read", "write"):
            res = io_overhead_summary(cfg, payload, io_type)
            if res is None:
                continue
            iops_str = _format_wire_iops(res.iops_bound)
            summary = (
                f"{res.bw_bound_gbps:.2f} GB/s bound ({res.bw_gbps:.2f} GB/s est), "
                f"{iops_str}, {res.oh_pct:.1f}% OH ({link.gen_label} x{lanes}, "
                f"MPS {mps}B)"
            )
            rows.append((f"wire_{tag}_{io_type}_ceiling", summary))
    mps_max_raw = pcie_dict.get("mps_max")
    if isinstance(mps_max_raw, int) and mps_max_raw > mps:
        cur = io_overhead_summary(cfg, 131072, "read")
        opt = io_overhead_summary(
            LinkConfig(speed, lanes, mps_max_raw, mrrs), 131072, "read"
        )
        if cur is not None and opt is not None:
            delta_bw = opt.bw_bound_gbps - cur.bw_bound_gbps
            clamp_msg = (
                f"MPS {mps}B < max {mps_max_raw}B "
                f"(+{delta_bw:.2f} GB/s at MPS {mps_max_raw}B, 128K read)"
            )
            rows.append(("wire_mps_clamped", clamp_msg))
            unlike.add("wire_mps_clamped")
    return rows, unlike


def device_html(
    record: Record, comparison: Comparison | None, *, anchor: str = ""
) -> str:
    """The collapsible tables of a device: queue, PCIe, NVMe Identify and SMART log.

    The device's hardware and file system sit in invocation_html()'s metadata
    grid. Its queue is set beside that of the base's device where the entry
    has one, each attribute the two differ in marked, as queue_html() lists
    them. Where the latest run recorded SMART metrics, the SMART table shows
    them beside the before-run counters.
    """
    if not (record.host and (device := record.host.device)):
        return ""
    dev_note = (
        '<p class="note text-muted-sm">Target: '
        f'<a href="#{escape(_meta_anchor(anchor, "Device"))}">Device</a>.</p>'
        if anchor
        else ""
    )
    tables = ""
    if device.queue:
        ours = dict(device.queue)
        rows: list[Sequence[object]] = [*device.queue]
        head, against = ["Attribute", "Value"], ""
        if comparison and (base := comparison.device):
            theirs = dict(base.queue)
            names = dict.fromkeys([*ours, *theirs])
            rows = [(name, theirs.get(name), ours.get(name)) for name in names]
            head = ["Attribute", "Base", "Series"]
            against = ", base and series"
        unlike = {name for name, *_ in comparison.queue} if comparison else ()
        opened = " open" if unlike else ""
        id_attr, link = _section_anchor(anchor, "queue", "Queue attributes in sysfs")
        tables += (
            f'<details{id_attr}{opened}><summary class="text-muted-sm">'
            f"Queue attributes in sysfs{against} ({len(rows)}){link}</summary>"
            f"{dev_note}"
            f"{pairs_table(head, rows, unlike, anchor=anchor, section='queue')}"
            "</details>"
        )
    if device.pcie:
        id_attr, link = _section_anchor(anchor, "pcie", "PCIe link and DMA")
        pcie_dict = dict(device.pcie)
        downgraded = pcie_dict.get("link_downgraded")
        unlike_pcie: set[str] = (
            {"link_downgraded"} if downgraded not in (None, "no") else set()
        )
        pcie_table = pairs_table(
            ["Field", "Value"],
            device.pcie,
            unlike_pcie,
            anchor=anchor,
            section="pcie",
        )
        tables += (
            f'<details{id_attr}><summary class="text-muted-sm">'
            f"PCIe link and DMA ({len(device.pcie)}){link}</summary>"
            f"{dev_note}{pcie_table}</details>"
        )
        emulated = bool(record.host.virtual) and device.model.startswith("QEMU ")
        if not emulated:
            ceiling_rows, ceiling_unlike = _pcie_wire_ceiling_rows(
                pcie_dict, device.nvme
            )
            if ceiling_rows:
                w_id, w_link = _section_anchor(
                    anchor, "wire", "PCIe and NVMe wire ceilings"
                )
                wire_table = pairs_table(
                    ["Field", "Value"],
                    ceiling_rows,
                    ceiling_unlike,
                    anchor=anchor,
                    section="pcie",
                )
                tables += (
                    f'<details{w_id}><summary class="text-muted-sm">'
                    f"PCIe and NVMe wire ceilings ({len(ceiling_rows)}){w_link}"
                    f"</summary>{dev_note}{wire_table}</details>"
                )
    if device.nvme:
        id_attr, link = _section_anchor(anchor, "nvme", "NVMe Identify fields")
        nvme_table = pairs_table(
            ["Field", "Value"], device.nvme, anchor=anchor, section="nvme"
        )
        tables += (
            f'<details{id_attr}><summary class="text-muted-sm">'
            f"NVMe Identify fields ({len(device.nvme)}){link}</summary>"
            f"{dev_note}{nvme_table}</details>"
        )
    if device.smart:
        during = smart_during(record)
        if during:
            smart_head = ["Field", "Before", "Run"]
            smart_rows: list[Sequence[object]] = [
                (name, smart_value(name, value), during.get(name, ""))
                for name, value in device.smart
            ]
            label = "SMART log"
        else:
            smart_head = ["Field", "Value"]
            smart_rows = [
                (name, smart_value(name, value)) for name, value in device.smart
            ]
            label = "SMART log before the run"
        warn = {
            name
            for name, value in device.smart
            if name in ("critical_warning", "media_errors") and value
        }
        id_attr, link = _section_anchor(anchor, "smart", label)
        smart_table = pairs_table(
            smart_head, smart_rows, warn, anchor=anchor, section="smart"
        )
        tables += (
            f'<details{id_attr}><summary class="text-muted-sm">'
            f"{label}{smart_summary(device.smart, during)}{link}</summary>"
            f"{dev_note}{smart_table}</details>"
        )
    return tables


def queue_html(comparison: Comparison | None) -> str:
    """What of its device's queue a series' kernel made otherwise than its base's."""
    if comparison is None or not comparison.queue:
        return ""
    said = "; ".join(
        f"{mono(name)} {mono(ours or 'none')}, base {mono(theirs or 'none')}"
        for name, theirs, ours in comparison.queue
    )
    return (
        '<p class="note text-muted-sm">Queue attributes that differ from the base:'
        f" {said}</p>"
    )


MINUTE_SECONDS = 60
HOUR_SECONDS = 3600


def lasting(seconds: float | None) -> str:
    """How long a run took as a page shows it, and nothing where no one said."""
    if seconds is None:
        return ""
    if seconds < MINUTE_SECONDS:
        return f"{figure(round(seconds, 3))} s"
    whole = round(seconds)
    if whole < HOUR_SECONDS:
        mins, secs = divmod(whole, MINUTE_SECONDS)
        return f"{mins}m {secs:02d}s"
    hours, rem = divmod(whole, HOUR_SECONDS)
    mins, secs = divmod(rem, MINUTE_SECONDS)
    return f"{hours}h {mins:02d}m {secs:02d}s"


def lasting_html(seconds: float | None) -> str:
    """lasting() with the exact raw seconds in title when scaled to minutes/hours."""
    shown = lasting(seconds)
    if seconds is None or seconds < MINUTE_SECONDS:
        return shown
    exact = f"{figure(round(seconds, 3))} s"
    return f'<span title="{exact}">{shown}</span>'


def figure(value: float) -> str:
    """A number of a metric: whole when it is, else to six digits."""
    return str(int(value)) if value.is_integer() else f"{value:.6g}"


# What a cell of spread() holds, for the note under its table.
SPREAD = "median of the runs (lowest..highest, number of runs)"


# Units that metric_text() scales or annotates, keeping the exact value in title.
SCALED_METRICS = frozenset({"B", "B/s", "ns", "K"})


RATE_THOUSAND = 1_000
RATE_MILLION = 1_000_000


def _rate_text(value: float) -> str:
    """Format a per-second rate (e.g. IOPS) with K/M suffix."""
    sign = "-" if value < 0 else ""
    mag = abs(value)
    if mag >= RATE_MILLION:
        return f"{sign}{mag / RATE_MILLION:.2f}M/s"
    if mag >= RATE_THOUSAND:
        return f"{sign}{mag / RATE_THOUSAND:.1f}K/s"
    return figure(value)


def metric_text(value: float, unit: str) -> str:
    """Format a metric value for its unit (B, B/s, 1/s, ns, K or plain)."""
    if unit == "B":
        sign = "-" if value < 0 else ""
        return f"{sign}{bytes_text(round(abs(value)))}"
    if unit == "B/s":
        sign = "-" if value < 0 else ""
        return f"{sign}{bytes_text(round(abs(value)))}/s"
    if unit == "1/s":
        return _rate_text(value)
    if unit == "ns":
        time, named = value, "ns"
        for larger in TIME_UNITS:
            if abs(time) < 10**3:
                break
            time, named = time / 10**3, larger
        return f"{float(f'{time:.3g}'):g} {named}"
    if unit == "K":
        celsius = (
            float(round(value - 273.15))
            if value.is_integer()
            else round(value - 273.15, 1)
        )
        return f"{figure(value)} K ({figure(celsius)} \N{DEGREE SIGN}C)"
    return figure(value)


def _signed_metric_text(delta: float, unit: str) -> str:
    """A signed metric delta formatted for its unit, with '+' for positive."""
    delta += 0.0
    if unit == "K":
        sign = "+" if delta > 0 else ""
        return f"{sign}{figure(delta)} K"
    text = metric_text(delta, unit)
    return f"+{text}" if delta > 0 else text


def paired_spread(
    before: Sequence[float], after: Sequence[float], unit: str = ""
) -> str:
    """Before and after medians with their signed delta and sample count."""
    before_mid, after_mid = median(before), median(after)
    delta = after_mid - before_mid
    count = min(len(before), len(after))
    shown = (
        f"{metric_text(before_mid, unit)} \N{RIGHTWARDS ARROW}"
        f" {metric_text(after_mid, unit)}"
        f" ({_signed_metric_text(delta, unit)}) ({count})"
    )
    if unit in SCALED_METRICS or (
        unit == "1/s" and max(abs(before_mid), abs(after_mid)) >= RATE_THOUSAND
    ):
        delta_val = delta + 0.0
        sign = "+" if delta_val > 0 else ""
        exact = (
            f"{figure(before_mid)} \N{RIGHTWARDS ARROW} {figure(after_mid)}"
            f" ({sign}{figure(delta_val)})"
        )
        return f'<span title="{escape(exact)} {escape(unit)}">{escape(shown)}</span>'
    return escape(shown)


def spread(values: Sequence[float], unit: str = "") -> str:
    """Samples as their median, then their range and how many they are."""
    if not values:
        return muted("none")
    mid = metric_text(median(values), unit)
    if len(values) == 1:
        shown = f"{mid} (1)"
    else:
        low, high = metric_text(min(values), unit), metric_text(max(values), unit)
        shown = f"{mid} ({low}..{high}, {len(values)})"
    if unit in SCALED_METRICS or (
        unit == "1/s" and max(abs(v) for v in values) >= RATE_THOUSAND
    ):
        exact = figure(median(values))
        if len(values) > 1:
            exact += f" ({figure(min(values))}..{figure(max(values))}, {len(values)})"
        return f'<span title="{escape(exact)} {escape(unit)}">{escape(shown)}</span>'
    return shown


# Minimum samples per side to judge a metric, 1/40 = 2.5% per tail (95% CI),
# and exact-vs-normal cutoff for rank counts (designs/site.md).
JUDGED = 5
TAIL = 40
EXACT = 50


def interval_note(base: str, own: str) -> str:
    """What a Change cell holds and when a row is judged, by the sides' names."""
    return (
        f"Change: difference of the {own} median from the {base} median, then the"
        f" 95% confidence interval of the shift between the {base} runs and the"
        f" {own} runs, computed from the ranks of their differences"
        f" (Hodges-Lehmann, Mann-Whitney). Both are in percent of the {base}"
        f" median or, where the {base} median is 0, with no % as a difference in"
        " the metric's unit. A row says better or worse only where the interval"
        f" excludes zero and each side has {JUDGED} runs or more."
    )


# The note under a series' table, and under one of two entries of other tools.
INTERVAL = interval_note("base", "series")
REFERENCE = interval_note("reference", "entry")


@functools.cache
def rank_counts(ours: int, theirs: int) -> tuple[int, ...]:
    """How many rankings of two sides' samples give each U, from 0 to their product.

    U is the Mann-Whitney statistic: the pairs, one sample of each side, where
    ours is the higher. Where the sides do not differ every ranking is as
    likely, so the counts over their sum are U's distribution. They are the
    coefficients of the Gaussian binomial of the two sizes.
    """
    top = ours * theirs
    counts = [1] + [0] * top
    for size in range(1, ours + 1):
        for u in range(top, theirs + size - 1, -1):
            counts[u] -= counts[u - theirs - size]
        for u in range(size, top + 1):
            counts[u] += counts[u - size]
    return tuple(counts)


def depth(ours: int, theirs: int) -> int:
    """How far in from each end of the sorted differences shift()'s interval ends.

    The most whose odds of a U below it, where the sides do not differ, are
    one in TAIL or less: 0 where no interval is that sure.
    """
    pairs = ours * theirs
    if max(ours, theirs) > EXACT:
        spread = math.sqrt(pairs * (ours + theirs + 1) / 12)
        return max(
            0, math.floor(pairs / 2 - NormalDist().inv_cdf(1 - 1 / TAIL) * spread)
        )
    counts = rank_counts(ours, theirs)
    total, below = sum(counts), 0
    for found, count in enumerate(counts):
        below += count
        if below * TAIL > total:
            return found
    return 0


def shift(base: Sequence[float], series: Sequence[float]) -> tuple[float, float] | None:
    """The 95% confidence interval of how far a series' samples lie from its base's.

    Its ends are two of the differences of each sample of the series from
    each of the base, sorted, depth() in from either end: the interval of
    Mann-Whitney's ranks about the Hodges-Lehmann estimate, which assumes no
    distribution. It is closed, which keeps it as sure where samples tie.
    None with fewer than JUDGED samples a side.
    """
    if min(len(base), len(series)) < JUDGED:
        return None
    if not (inward := depth(len(series), len(base))):
        return None
    gaps = sorted(own - other for own in series for other in base)
    return gaps[inward - 1], gaps[-inward]


def moved(ends: tuple[float, float] | None, *, higher: bool) -> str:
    """Whether shift()'s interval says a series' samples changed, and which way.

    Only one that excludes zero says so (designs/site.md).
    """
    if ends is None:
        return badge("none", "too few samples")
    low, high = ends
    if low <= 0 <= high:
        return badge("none", "no difference")
    return badge("pass", "better") if (low > 0) == higher else badge("fail", "worse")


# A badge's colour for what pace_of() says.
PACE = {"slower": "warn", "faster": "pass"}


def pace_of(medians: tuple[float, float]) -> str:
    """Whether the series' median, the first, is slower or faster than the base's."""
    ours, theirs = medians
    return "slower" if ours > theirs else "faster"


def pace(comparison: Comparison) -> str:
    """A badge, slower or faster, where run times lie apart by moved()'s rule."""
    if not comparison.sampled or (medians := comparison.medians) is None:
        return ""
    word = pace_of(medians)
    return badge(PACE[word], word)


def change_figure(base: float, own: float) -> str:
    """How far a series' median lies from its base's, in percent: -50.0%, +8.9%.

    A base of 0 has no percent, and has the difference: +3.
    """
    return distance(own - base, base)


def distance(gap: float, base: float) -> str:
    """A distance from a base's median, signed: in percent of it, or as it is.

    A median of 0 has no percent, and a metric that is 0 on every run of the
    base, as a count of merges is, still has a difference in its own unit.
    """
    if not base:
        return f"{'+' if gap >= 0 else ''}{figure(gap)}"
    # Adding 0.0 makes a -0.0 a 0.0, which reads +0.0%.
    return f"{round(gap / abs(base) * 100, 1) + 0.0:+.1f}%"


def compared_row(
    name: str,
    sides: tuple[Sequence[float], Sequence[float]],
    mark: str,
    *,
    ends: tuple[float, float] | None = None,
    unit: str = "",
) -> list[str]:
    """A row of a series' metrics: each side, how far the medians lie, and mark.

    Ends, shift()'s interval, follows as the change is given: in percent of
    the base's median, or in the metric's unit where that is 0.
    """
    base, own = sides
    change = ""
    if base:
        middle = median(base)
        change = change_figure(middle, median(own))
        if ends:
            change += f" ({distance(ends[0], middle)} to {distance(ends[1], middle)})"
    return [escape(name), spread(base, unit), spread(own, unit), change, mark]


MONITOR_PREFIXES: tuple[tuple[str, str], ...] = (
    ("vmstat_", "vmstat"),
    ("mthp_", "mthp_stats"),
    ("buddyinfo_", "buddyinfo"),
    ("pagetype_", "pagetypeinfo"),
    ("procstat_", "procstat"),
    ("syscall_", "syscall_monitor"),
    ("io_uring_", "iouring_monitor"),
    ("nvme_", "nvme_tp_monitor"),
    ("pgcache_", "mmap_readamp"),
    ("blk_", "blktrace"),
    ("smart_", "nvme_smart_log"),
    ("gpu_", "nvidia-smi"),
    ("server_gpu_", "nvidia-smi"),
    ("blockstat_", "blockstat"),
    ("device_", "block_stat"),
    ("qemu_", "qemu-threads"),
    ("perf_", "perf_stat"),
)
MONITOR_EXACT = {"server_gpu_memory": "nvidia-smi"}
MONITOR_COLORS = 8
MONITOR_SCOPES: dict[str, tuple[str, str]] = {
    "syscall_monitor": ("cgroup", "Syscalls of the {cgroup}."),
    "mmap_readamp": ("cgroup", "Page faults and page-cache fills of the {cgroup}."),
    "iouring_monitor": ("cgroup", "io_uring operations of the {cgroup}."),
    "nvme_tp_monitor": ("device", "NVMe commands on the target block device."),
    "nvme_smart_log": (
        "device",
        "NVMe SMART counter delta on the target block device.",
    ),
    "blockstat": (
        "device",
        "Block layer /sys/block/<dev>/stat delta on the target device.",
    ),
    "block_stat": ("device", "Block layer I/O stats delta on the target device."),
    "blktrace": ("device", "Block layer trace on the target device."),
    "nvidia-smi": ("gpu", "GPU device and server VRAM metrics via nvidia-smi."),
    "vmstat": ("system", "Host-wide /proc/vmstat delta during the run."),
    "mthp_stats": ("system", "Host-wide per-size mTHP sysfs counter delta."),
    "buddyinfo": ("system", "Host-wide /proc/buddyinfo free-block snapshot."),
    "pagetypeinfo": ("system", "Host-wide /proc/pagetypeinfo pageblock snapshot."),
    "procstat": ("system", "Host-wide /proc/stat CPU time delta during the run."),
    "qemu-threads": (
        "system",
        "Host QEMU per-thread vCPU and IOThread CPU accounting from schedstat.",
    ),
    "perf_stat": ("cgroup", "Hardware PMU counters of the {cgroup}."),
}
MONITOR_DOCS: dict[str, str] = {
    "syscall_monitor": "https://github.com/SamsungDS/ebpf-syscall",
    "mmap_readamp": "https://github.com/SamsungDS/ebpf-syscall",
    "iouring_monitor": "https://github.com/SamsungDS/ebpf-syscall",
    "nvme_tp_monitor": "https://github.com/SamsungDS/ebpf-syscall",
    "nvme_smart_log": "https://man7.org/linux/man-pages/man1/nvme-smart-log.1.html",
    "blockstat": "https://docs.kernel.org/block/stat.html",
    "block_stat": "https://docs.kernel.org/block/stat.html",
    "blktrace": "https://man7.org/linux/man-pages/man8/blktrace.8.html",
    "nvidia-smi": "https://docs.nvidia.com/deploy/nvidia-smi/index.html",
    "vmstat": "https://man7.org/linux/man-pages/man5/proc_vmstat.5.html",
    "mthp_stats": "https://docs.kernel.org/admin-guide/mm/transhuge.html",
    "buddyinfo": "https://docs.kernel.org/filesystems/proc.html",
    "pagetypeinfo": "https://docs.kernel.org/filesystems/proc.html",
    "procstat": "https://man7.org/linux/man-pages/man5/proc_stat.5.html",
    "qemu-threads": "https://docs.kernel.org/scheduler/sched-stats.html",
    "perf_stat": "https://man7.org/linux/man-pages/man1/perf-stat.1.html",
}


@dataclass(frozen=True, slots=True)
class ScopeContext:
    """Concrete cgroup, device and GPU context for monitor scope labels."""

    has_server: bool = False
    cgroup: ResourceMeta = ResourceMeta()
    device: str | None = None
    gpu: str | None = None
    anchor: str = ""


def scope_context(entry: Record, *, anchor: str = "") -> ScopeContext:
    """Concrete monitor scope context from an entry's server, resources and host."""
    has_server = bool(figures_of(taken(entry, entry.host, "server"))) or bool(
        _cgroup_meta_value(entry.server_meta)
    )
    cgroup = entry.server_meta if has_server else entry.resources_meta
    device = entry.host.device.model if entry.host and entry.host.device else None
    gpu = entry.host.gpu[0] if entry.host and entry.host.gpu else None
    return ScopeContext(has_server, cgroup, device, gpu, anchor)


def _cgroup_text(meta: ResourceMeta) -> str:
    """Unit, cgroup path and observed processes, or '' when none are recorded."""
    head = " \N{MIDDLE DOT} ".join(part for part in (meta.unit, meta.cgroup) if part)
    procs = ", ".join(meta.processes)
    if head and procs:
        return f"{head} ({procs})"
    return head or procs


def _scope_detail(scope: str, context: ScopeContext) -> str:
    """Concrete detail for a monitor scope ('cgroup', 'device', 'gpu'), or ''."""
    if scope == "cgroup":
        return _cgroup_text(context.cgroup)
    if scope == "device":
        return context.device or ""
    if scope == "gpu":
        return context.gpu or ""
    return ""


def _scope_item_html(scope: str, context: ScopeContext) -> str:
    """One scope label, linked to its top <dl class="meta"> row when available."""
    if scope == "cgroup":
        label = "cgroup (server)" if context.has_server else "cgroup (client)"
        meta_label = "Cgroup (server)" if context.has_server else "Cgroup"
        if context.anchor and _cgroup_meta_value(context.cgroup):
            href = escape(_meta_anchor(context.anchor, meta_label))
            return f'<a href="#{href}">{label}</a>'
        return label
    if scope == "device" and context.anchor and context.device:
        return f'<a href="#{escape(_meta_anchor(context.anchor, "Device"))}">device</a>'
    if scope == "gpu" and context.anchor and context.gpu:
        return f'<a href="#{escape(_meta_anchor(context.anchor, "GPU"))}">gpu</a>'
    return scope


def _scope_context_html(monitors: Iterable[str], context: ScopeContext | None) -> str:
    """Compact muted line of scopes present, linked to top metadata rows."""
    if context is None:
        return ""
    scopes = {
        scope
        for mon in monitors
        if (found := MONITOR_SCOPES.get(mon)) and (scope := found[0])
    }
    items_html = [
        _scope_item_html(scope, context)
        for scope in ("cgroup", "device", "gpu", "system")
        if scope in scopes
    ]
    if not items_html:
        return ""
    return f'<p class="note text-muted-sm">Scopes: {joined_parts(items_html)}</p>'


def monitor_scope(
    monitor: str,
    *,
    has_server: bool = False,
    context: ScopeContext | None = None,
) -> tuple[str, str]:
    """Short scope badge and tooltip text for a monitor, or ('', '')."""
    found = MONITOR_SCOPES.get(monitor)
    if not found:
        return "", ""
    scope, desc = found
    server = context.has_server if context is not None else has_server
    cgroup = "server cgroup" if server else "benchmark cgroup"
    text = desc.format(cgroup=cgroup)
    if context is not None and (detail := _scope_detail(scope, context)):
        text = f"{text} ({detail})"
    badge = (
        ("cgroup (server)" if server else "cgroup (client)")
        if scope == "cgroup"
        else scope
    )
    return badge, text


def _monitor_bar_html(
    counts: Mapping[str, int],
    palette: Mapping[str, int],
    *,
    has_server: bool = False,
    context: ScopeContext | None = None,
) -> str:
    """Selectable monitor filter chips with scope badges and hover descriptions."""
    chips: list[str] = []
    for mon, count in counts.items():
        scope, desc = monitor_scope(mon, has_server=has_server, context=context)
        title = f' title="{escape(desc)}"' if desc else ""
        badge = f' <span class="mon-scope">{escape(scope)}</span>' if scope else ""
        doc_url = MONITOR_DOCS.get(mon)
        doc_link = (
            f'<a class="mon-doc" href="{escape(doc_url)}" target="_blank"'
            f' rel="noopener" title="Upstream documentation for {escape(mon)}"'
            f' aria-label="Upstream documentation for {escape(mon)}">'
            "\N{NORTH EAST ARROW}</a>"
            if doc_url
            else ""
        )
        chips.append(
            f'<span class="mon-chip">'
            f'<button type="button" class="chip mon-pick"'
            f' data-pick="{escape(mon)}" data-mon-i="{palette[mon]}"'
            f' aria-pressed="false"{title}>'
            f'{escape(mon)}{badge} <span class="muted">{count}</span></button>'
            f"{doc_link}</span>"
        )
    ctx_line = _scope_context_html(counts, context)
    return f'<div class="mon-bar">{"".join(chips)}</div>{ctx_line}'


def metric_monitor(name: str) -> str | None:
    """The monitor a metric belongs to, or None for a suite metric."""
    if exact := MONITOR_EXACT.get(name):
        return exact
    for prefix, monitor in MONITOR_PREFIXES:
        if name.startswith(prefix):
            return monitor
    return None


def field_anchor(entry_anchor: str, kind: str, name: str) -> str:
    """Stable anchor id for a metric ('m') or histogram ('h') inside an entry."""
    return f"{entry_anchor}-{kind}-{ANCHOR.sub('-', name)}"


def _unique_anchor(anchor: str, kind: str, name: str, taken: set[str]) -> str:
    """Unique field anchor within taken, or '' when anchor is empty."""
    if not anchor:
        return ""
    stem = fid = field_anchor(anchor, kind, name)
    num_i = 1
    while fid in taken:
        num_i += 1
        fid = f"{stem}-{num_i}"
    taken.add(fid)
    return fid


def _paired_monitor_stems(
    found: Mapping[str, Sequence[Metric]],
) -> dict[str, tuple[str, str]]:
    """Monitor metric stems that have both _before and _after with the same unit."""
    paired: dict[str, tuple[str, str]] = {}
    for name, held in found.items():
        if not name.endswith("_before"):
            continue
        stem = name.removesuffix("_before")
        after_held = found.get(f"{stem}_after")
        if (
            stem
            and after_held
            and (mon := metric_monitor(stem))
            and held[-1].unit == after_held[-1].unit
        ):
            paired[stem] = (mon, held[-1].unit)
    return paired


def _paired_stem_of(
    name: str, unit: str, paired: Mapping[str, tuple[str, str]]
) -> str | None:
    """The paired stem a _before, _after or _delta metric belongs to, or None."""
    for suffix in ("_before", "_after", "_delta"):
        if name.endswith(suffix):
            stem = name.removesuffix(suffix)
            if (info := paired.get(stem)) and info[1] == unit:
                return stem
    return None


def metric_rows(
    entry: Record, against: Sequence[Metric] | None
) -> tuple[list[tuple[str, list[str]]], list[tuple[str, str, list[str]]]]:
    """Suite rows and tagged monitor rows for an entry's samples.

    Judged as moved() says. With None they are set against nothing, and a
    row is the entry's samples alone.
    """
    found: dict[str, list[Metric]] = {}
    for metric in samples(entry, entry.host):
        found.setdefault(metric.name, []).append(metric)
    paired = _paired_monitor_stems(found) if against is None else {}
    emitted: set[str] = set()
    suite_rows: list[tuple[str, list[str]]] = []
    monitor_rows: list[tuple[str, str, list[str]]] = []
    for name, held in found.items():
        last = held[-1]
        if paired and (stem := _paired_stem_of(name, last.unit, paired)):
            if stem in emitted:
                continue
            emitted.add(stem)
            mon, unit = paired[stem]
            label = f"{stem} ({unit})" if unit else stem
            before_vals = [m.value for m in found[f"{stem}_before"]]
            after_vals = [m.value for m in found[f"{stem}_after"]]
            row = [escape(label), paired_spread(before_vals, after_vals, unit)]
            monitor_rows.append((mon, stem, row))
            continue
        own = [metric.value for metric in held]
        label = f"{name} ({last.unit})" if last.unit else name
        if against is None:
            row = [escape(label), spread(own, last.unit)]
        else:
            base = [metric.value for metric in against if metric.name == name]
            ends = shift(base, own)
            row = compared_row(
                label,
                (base, own),
                moved(ends, higher=last.higher),
                ends=ends,
                unit=last.unit,
            )
        if monitor := metric_monitor(name):
            monitor_rows.append((monitor, name, row))
        else:
            suite_rows.append((name, row))
    return suite_rows, monitor_rows


METRIC_HINTS: dict[str, str] = {
    "perf_ipc": (
        "Instructions per cycle (instructions / cycles). Rough guide on "
        "out-of-order CPUs: <0.5 stall-heavy, 0.5-1.0 mixed, 1.0-2.0 healthy, "
        ">2.0 compute-bound. Ceilings depend on core width and instruction "
        "mix; read with LLC, TLB, and branch misses."
    ),
}


def _metric_row_html(
    name: str,
    row: Sequence[str],
    *,
    anchor: str,
    taken: set[str],
    attrs: str = "",
) -> str:
    """One metric <tr>, with an anchor id and permalink when anchor is given."""
    cells = list(row)
    row_title = ""
    if hint := METRIC_HINTS.get(name):
        esc_hint = escape(hint)
        cells[0] = f'<abbr title="{esc_hint}">{cells[0]}</abbr>'
        row_title = f' title="{esc_hint}"'
    row_id = ""
    if fid := _unique_anchor(anchor, "m", name, taken):
        href = escape(fid)
        label = escape(name)
        row_id = f' id="{href}"'
        cells[0] = (
            f'{cells[0]}<a class="field-link" href="#{href}"'
            f' title="Link to {label}" aria-label="Link to {label}"></a>'
        )
    return f"<tr{row_id}{attrs}{row_title}>{stats_cells('td', cells, 1)}</tr>"


_METRIC_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "iops",
        (
            ("iops_mean", "mean"),
            ("iops_p50", "p50"),
            ("iops_p10", "p10"),
            ("iops_min", "min"),
            ("iops_max", "max"),
        ),
    ),
    (
        "bw",
        (
            ("bw_mean", "mean"),
            ("bw_p50", "p50"),
            ("bw_p10", "p10"),
            ("bw_min", "min"),
            ("bw_max", "max"),
        ),
    ),
    (
        "lat",
        (
            ("lat_p50", "p50"),
            ("lat_p90", "p90"),
            ("lat_p95", "p95"),
            ("lat_p99", "p99"),
            ("lat_p99_9", "p99.9"),
            ("lat_p99_99", "p99.99"),
        ),
    ),
)

_METRIC_HEAD_RE = re.compile(
    r"^(?:<span[^>]*>)?([^<(]+?)(?:\s*\(([^)]*)\))?(?:</span>)?$"
)
SINGLE_SIDE_COLS = 2
MIN_GROUP_MEMBERS = 2


def _row_unit_label(cell0: str, group: str) -> str:
    """Extract '(unit)' suffix from a metric label cell when present."""
    match = _METRIC_HEAD_RE.match(cell0.strip())
    if match and match.group(2):
        return f"{group} ({match.group(2)})"
    return group


def _compact_suite_rows(
    suite_rows: Sequence[tuple[str, Sequence[str]]],
    *,
    anchor: str,
    taken: set[str],
) -> list[tuple[str, Sequence[str]]]:
    """Collapse sibling iops_*, bw_* and lat_* single-side rows into compact rows."""
    by_name = dict(suite_rows)
    grouped: dict[str, tuple[str, list[tuple[str, str, Sequence[str]]]]] = {}
    member_of: dict[str, str] = {}
    for group, members in _METRIC_GROUPS:
        present = [
            (m_name, label, by_name[m_name])
            for m_name, label in members
            if m_name in by_name and len(by_name[m_name]) == SINGLE_SIDE_COLS
        ]
        if len(present) >= MIN_GROUP_MEMBERS:
            grouped[group] = (
                _row_unit_label(present[0][2][0], group),
                present,
            )
            for m_name, _, _ in present:
                member_of[m_name] = group
    if not grouped:
        return list(suite_rows)
    out: list[tuple[str, Sequence[str]]] = []
    emitted: set[str] = set()
    for name, row in suite_rows:
        group = member_of.get(name)
        if group is None:
            out.append((name, row))
            continue
        if group in emitted:
            continue
        emitted.add(group)
        label_cell, members = grouped[group]
        bits: list[str] = []
        for m_name, short, m_row in members:
            val_html = m_row[1]
            # Strip trailing '(low..high, n)' from display text when a title holds it,
            # or show compact headline value with full spread in tooltip.
            plain_val = re.sub(r"<[^>]+>", "", val_html)
            headline = plain_val.split(" (", 1)[0]
            mid_attr = ""
            if fid := _unique_anchor(anchor, "m", m_name, taken):
                mid_attr = f' id="{escape(fid)}"'
            tip = escape(f"{m_name}: {plain_val}")
            bits.append(
                f'<span{mid_attr} title="{tip}">'
                f'<span class="text-muted-sm">{escape(short)}</span> '
                f"{escape(headline)}</span>"
            )
        out.append((group, (label_cell, joined_parts(bits))))
    return out


def metric_tables_html(
    head: Sequence[str],
    suite_rows: Sequence[tuple[str, Sequence[str]]],
    monitor_rows: Sequence[tuple[str, str, Sequence[str]]],
    *,
    anchor: str = "",
    scope: ScopeContext | None = None,
) -> str:
    """Suite metrics in the main table and monitor metrics in a selectable block."""
    parts: list[str] = []
    taken: set[str] = set()
    if suite_rows:
        rendered_suite = (
            _compact_suite_rows(suite_rows, anchor=anchor, taken=taken)
            if len(head) == SINGLE_SIDE_COLS
            else suite_rows
        )
        body = "".join(
            _metric_row_html(name, row, anchor=anchor, taken=taken)
            for name, row in rendered_suite
        )
        parts.append(
            f'<div class="scroll"><table class="metrics"><thead><tr>'
            f'{stats_cells("th", head, 1)}</tr></thead><tbody>{body}</tbody>'
            "</table></div>"
        )
    if monitor_rows:
        counts: dict[str, int] = {}
        for monitor, _, _ in monitor_rows:
            counts[monitor] = counts.get(monitor, 0) + 1
        palette = {mon: idx % MONITOR_COLORS for idx, mon in enumerate(counts)}
        bar = _monitor_bar_html(counts, palette, context=scope)
        body = "".join(
            _metric_row_html(
                name,
                row,
                anchor=anchor,
                taken=taken,
                attrs=f' data-monitor="{escape(mon)}" data-mon-i="{palette[mon]}"',
            )
            for mon, name, row in monitor_rows
        )
        id_attr, link = _section_anchor(anchor, "monitors", "Monitor metrics")
        parts.append(
            f'<details class="sub"{id_attr} data-monitors>'
            f'<summary class="text-muted-sm">Monitor metrics ({len(monitor_rows)})'
            f"{link}</summary>{bar}"
            f'<div class="scroll"><table class="metrics"><thead><tr>'
            f'{stats_cells("th", head, 1)}</tr></thead><tbody>{body}</tbody>'
            "</table></div></details>"
        )
    return "".join(parts)


def left_out(entry: Record, theirs: int, where: str) -> str:
    """The note of the runs with numbers that samples() leaves out, or "".

    Those of the entry on a machine unlike its latest run's, and theirs of
    the side named by where. Samples of two types of machine are not one
    spread (designs/site.md).
    """
    left = [(len(entry.measured) - len(like(entry, entry.host)), "here")]
    left.append((theirs, where))
    counts = " and ".join(f"{count} {where}" for count, where in left if count)
    if not counts:
        return ""
    return f" Runs on another machine type than the latest run are left out: {counts}."


def metrics_html(
    entry: Record,
    comparison: Comparison | None,
    *,
    series: bool,
    anchor: str = "",
) -> str:
    """The numbers an entry's runs measured, a series' beside its base's.

    No verdict comes of them: a record's status says whether its benchmark
    ran, and the page's counts are of that. A series' run time is a row
    where each side has ENOUGH runs and its head gives the base's.
    """
    against = (comparison.against if comparison else ()) if series else None
    suite_rows, monitor_rows = metric_rows(entry, against)
    found = bool(suite_rows or monitor_rows)
    if series and comparison and comparison.sampled and comparison.medians:
        ours, theirs = comparison.took
        # The head's badge, not a benchmark's better or worse (designs/site.md).
        suite_rows.append(
            ("run_time", compared_row("run time (s)", (theirs, ours), pace(comparison)))
        )
    if not suite_rows and not monitor_rows:
        return ""
    sides = ["Base", "Series"] if series else ["Samples"]
    head = ["Metric", *sides, "Change", ""] if series else ["Metric", *sides]
    note = f"{' and '.join(sides)}: {SPREAD}."
    if series and found:
        note += f" {INTERVAL}"
    note += left_out(
        entry, comparison.unlike if series and comparison else 0, "on the base"
    )
    return (
        metric_tables_html(
            head,
            suite_rows,
            monitor_rows,
            anchor=anchor,
            scope=scope_context(entry, anchor=anchor),
        )
        + f'<p class="note text-muted-sm">{note}</p>'
    )


def reference_of(entries: Sequence[Record]) -> list[Record | None]:
    """Per entry: the entry of other tools its samples are set against, or None.

    Entries with numbers that ran the same under one .config, and so differ
    in their tools alone, are set against one of them, which has None: the
    one whose tools every other ran too, as a benchmark alone is to the
    same benchmark beside a monitor, and else the first (designs/site.md).
    """
    groups: dict[Hashable, list[Record]] = {}
    for entry in entries:
        if entry.measured:
            groups.setdefault((entry.ran, entry.config), []).append(entry)
    references: dict[Hashable, Record] = {}
    for ran, group in groups.items():
        tools = [frozenset(one.named) for one in group]
        least = (
            one
            for one, own in zip(group, tools, strict=True)
            if all(own <= other for other in tools)
        )
        references[ran] = next(least, group[0])
    found: list[Record | None] = []
    for entry in entries:
        key = (entry.ran, entry.config)
        reference = references.get(key) if entry.measured else None
        # Entries of the same tools differ in what they printed, not in a tool.
        same = reference is None or set(reference.named) == set(entry.named)
        found.append(None if same else reference)
    return found


def reference_html(entry: Record, reference: Record | None, anchor: str) -> str:
    """An entry's samples set against those of reference_of()'s entry, or "".

    The table of metrics_html(), of two entries of one commit: each side is
    named by the tools the two differ in, as a head names them, and the
    samples of both are of machines like the entry's latest run. Those
    tools can name a third entry as well, and anchor is the id of the
    reference, which the line over the table links. Where no run of the
    reference is on a like machine, the note alone shows.
    """
    if reference is None:
        return ""
    theirs_tools, ours_tools = tools_unlike([reference, entry])
    theirs = " ".join(f"{name} {value}" for name, value in theirs_tools)
    ours = " ".join(f"{name} {value}" for name, value in ours_tools)
    # tools_unlike() names a tool once: two builds of one name in an entry
    # can leave it no tool to head the sides by.
    if not theirs:
        return ""
    against = samples(reference, entry.host)
    link = f'<a href="#{escape(anchor)}">{mono(theirs)}</a>'
    dropped = left_out(
        entry,
        len(reference.measured) - len(like(reference, entry.host)),
        "on the reference",
    )
    if not against:
        return (
            f'<p class="note text-muted-sm">Set against the entry {link} on this'
            f" page, the reference: it ran the same job with other tools.{dropped}</p>"
        )
    suite_rows, monitor_rows = metric_rows(entry, against)
    if not suite_rows and not monitor_rows:
        return ""
    head = [
        "Metric",
        chips_html(theirs_tools),
        chips_html(ours_tools),
        "Change",
        "",
    ]
    note = f"{escape(theirs)} and {escape(ours)}: {SPREAD}. {REFERENCE}{dropped}"
    ctx = scope_context(entry)
    return (
        f'<p class="note text-muted-sm">Set against the entry {link} on this'
        " page, the reference: it ran the same job with other tools.</p>"
        f"{metric_tables_html(head, suite_rows, monitor_rows, scope=ctx)}"
        f'<p class="note text-muted-sm">{note}</p>'
    )


TIME_UNITS = ("\u00b5s", "ms", "s")
# The units bound_text() gives a bound in a larger one of.
SCALED = frozenset({"B", "ns"})
# The width of a bar in its viewBox, which the stylesheet stretches to its cell.
BAR = 100


def bound_text(value: int, unit: str) -> str:
    """A bucket's bound as a cell gives it, with its unit where it has one.

    Bytes are in the largest binary unit that holds them whole, so that no
    bound is rounded: 4 KiB, and 4097 B. Nanoseconds are in the largest
    unit they fill, to three digits. A number of any other unit is as it
    is, and its histogram's line names the unit.
    """
    if unit == "B":
        named = "B"
        for larger in BYTE_UNITS:
            if not value or value % 2**10:
                break
            value, named = value // 2**10, larger
        return f"{value} {named}"
    if unit == "ns":
        time, named = float(value), "ns"
        for larger in TIME_UNITS:
            if abs(time) < 10**3:
                break
            time, named = time / 10**3, larger
        return f"{float(f'{time:.3g}'):g} {named}"
    return str(value)


def bucket_text(start: int, end: int | None, unit: str) -> str:
    """A bucket's values: the one it counts, or [start, end) of those it does."""
    if end is None:
        return bound_text(start, unit)
    return f"[{bound_text(start, unit)}, {bound_text(end, unit)})"


def summed(runs: Iterable[Invocation]) -> dict[tuple[str, str], Counter[Bucket]]:
    """The histograms of runs by name and unit, each bucket's counts added.

    Buckets are one where both bounds are the same, and any other stays
    as its run counted it (README.md).
    """
    found: dict[tuple[str, str], Counter[Bucket]] = {}
    for run in runs:
        for histogram in run.histograms:
            counts = found.setdefault((histogram.name, histogram.unit), Counter())
            for start, end, count in histogram.buckets:
                counts[start, end] += count
    return found


def histogram_html(
    name: str,
    unit: str,
    counts: Mapping[Bucket, int],
    *,
    attrs: str = "",
    anchor: str = "",
) -> str:
    """One histogram, closed: a row for each bucket with its count, share and bar.

    A bar is as long as its bucket's count is to the largest of them.
    """
    total, most = sum(counts.values()), max(counts.values())
    rows = ""
    # A bucket of one value comes before a range that starts at it.
    ordered = sorted(counts, key=lambda bucket: (bucket[0], bucket[1] or bucket[0]))
    for start, end in ordered:
        count = counts[start, end]
        # A bound given in a larger unit keeps the number its record has.
        exact = f"{bucket_text(start, end, '')} {unit}"
        title = f' title="{exact}"' if unit in SCALED else ""
        share = f"{100 * count / total:.1f}%"
        rows += (
            f"<tr><td{title}>{bucket_text(start, end, unit)}</td>"
            f'<td class="num">{count}</td>'
            f'<td class="num">{"&lt;0.1%" if share == "0.0%" else share}</td>'
            f'<td class="bar"><progress class="bar s1" max="{BAR}"'
            f' value="{num(BAR * count / most)}" aria-hidden="true"></progress>'
            "</td></tr>"
        )
    label = f"{name} ({unit})" if unit else name
    head = stats_cells("th", ["Bucket", "Count", "Share", ""], 1)
    id_attr = f' id="{escape(anchor)}"' if anchor else ""
    escaped_name = escape(name)
    link = (
        f'<a class="entry-link" href="#{escape(anchor)}"'
        f' title="Link to {escaped_name}" aria-label="Link to {escaped_name}"></a>'
        if anchor
        else ""
    )
    return (
        f'<details{id_attr}{attrs}><summary class="text-muted-sm">{mono(label)}'
        f" {total} in {plural(len(counts), 'bucket')}{link}</summary>"
        f'<template><div class="scroll"><table><thead><tr>{head}</tr></thead>'
        f"<tbody>{rows}</tbody></table></div></template></details>"
    )


SYSCALL_CALL_MIN_LEN = len("syscall_") + len("_calls")


def syscall_calls_counts(runs: Iterable[Invocation]) -> dict[str, int]:
    """Positive syscall_<name>_calls metric counts summed across runs."""
    totals: dict[str, int] = {}
    for run in runs:
        for metric in run.metrics:
            if (
                len(metric.name) > SYSCALL_CALL_MIN_LEN
                and metric.name.startswith("syscall_")
                and metric.name.endswith("_calls")
            ):
                count = round(metric.value)
                if count > 0:
                    sc = metric.name[8:-6]
                    totals[sc] = totals.get(sc, 0) + count
    return totals


def _has_syscall_calls(run: Invocation) -> bool:
    """True when run holds at least one positive syscall_<name>_calls metric."""
    return any(
        len(metric.name) > SYSCALL_CALL_MIN_LEN
        and metric.name.startswith("syscall_")
        and metric.name.endswith("_calls")
        and round(metric.value) > 0
        for metric in run.metrics
    )


def category_histogram_html(
    label: str,
    col_head: str,
    counts: Mapping[str, int],
    *,
    attrs: str = "",
    anchor: str = "",
) -> str:
    """One categorical count histogram sorted descending by count."""
    total, most = sum(counts.values()), max(counts.values())
    rows = ""
    for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        share = f"{100 * count / total:.1f}%"
        rows += (
            f"<tr><td>{mono(name)}</td>"
            f'<td class="num">{count}</td>'
            f'<td class="num">{"&lt;0.1%" if share == "0.0%" else share}</td>'
            f'<td class="bar"><progress class="bar s1" max="{BAR}"'
            f' value="{num(BAR * count / most)}" aria-hidden="true"></progress>'
            "</td></tr>"
        )
    head = stats_cells("th", [col_head, "Count", "Share", ""], 1)
    id_attr = f' id="{escape(anchor)}"' if anchor else ""
    escaped_label = escape(label)
    link = (
        f'<a class="entry-link" href="#{escape(anchor)}"'
        f' title="Link to {escaped_label}" aria-label="Link to {escaped_label}"></a>'
        if anchor
        else ""
    )
    noun = col_head.lower()
    return (
        f'<details{id_attr}{attrs}><summary class="text-muted-sm">{mono(label)}'
        f" {total} in {plural(len(counts), noun)}{link}</summary>"
        f'<template><div class="scroll"><table><thead><tr>{head}</tr></thead>'
        f"<tbody>{rows}</tbody></table></div></template></details>"
    )


def _signed_int(delta: int) -> str:
    """An integer delta with '+' for positive, '-' for negative, '0' for zero."""
    return f"+{delta:,}" if delta > 0 else f"{delta:,}"


def _signed_bytes(delta: int) -> str:
    """A signed byte delta formatted with bytes_text, e.g. '+4.4 MiB', '0 B'."""
    if delta > 0:
        return f"+{bytes_text(delta)}"
    if delta < 0:
        return f"-{bytes_text(-delta)}"
    return bytes_text(0)


def _byte_share(part: int, total: int) -> str:
    """Percentage share of total bytes, preserving '<0.1%' for small positive shares."""
    if total <= 0 or part <= 0:
        return "0.0%"
    text = f"{100 * part / total:.1f}%"
    return "&lt;0.1%" if text == "0.0%" else text


def histogram_diff_html(
    spec: tuple[str, str],
    sides: tuple[Mapping[Bucket, int], Mapping[Bucket, int]],
    *,
    attrs: str = "",
    anchor: str = "",
    budget_bytes: int = 0,
) -> str:
    """One paired before/after histogram diff, closed."""
    name, unit = spec
    before, after = sides
    total_before, total_after = sum(before.values()), sum(after.values())
    total_delta = _signed_int(total_after - total_before)
    ordered = sorted(
        set(before) | set(after),
        key=lambda bucket: (bucket[0], bucket[1] or bucket[0]),
    )
    show_size = unit == "B" and bool(ordered) and all(end is None for _, end in ordered)
    total_before_bytes = (
        sum(before.get(bucket, 0) * bucket[0] for bucket in ordered) if show_size else 0
    )
    total_after_bytes = (
        sum(after.get(bucket, 0) * bucket[0] for bucket in ordered) if show_size else 0
    )
    max_after_bytes = (
        max((after.get(bucket, 0) * bucket[0] for bucket in ordered), default=0)
        if show_size
        else 0
    )
    rows = ""
    for start, end in ordered:
        b_count = before.get((start, end), 0)
        a_count = after.get((start, end), 0)
        delta = a_count - b_count
        exact = f"{bucket_text(start, end, '')} {unit}"
        title = f' title="{exact}"' if unit in SCALED else ""
        if show_size:
            b_bytes = b_count * start
            a_bytes = a_count * start
            d_bytes = a_bytes - b_bytes
            bar_val = BAR * a_bytes / max_after_bytes if max_after_bytes > 0 else 0.0
            d_sign = "+" if d_bytes > 0 else ""
            rows += (
                f"<tr><td{title}>{bucket_text(start, end, unit)}</td>"
                f'<td class="num" title="{b_count:,} blocks ({b_bytes} B)">'
                f"{bytes_text(b_bytes)}</td>"
                f'<td class="num" title="{a_count:,} blocks ({a_bytes} B)">'
                f"{bytes_text(a_bytes)}</td>"
                f'<td class="num" title="{_signed_int(delta)} blocks'
                f' ({d_sign}{d_bytes} B)">{_signed_bytes(d_bytes)}</td>'
                f'<td class="num">{_byte_share(a_bytes, total_after_bytes)}</td>'
                f'<td class="bar"><progress class="bar s1" max="{BAR}"'
                f' value="{num(bar_val)}" aria-hidden="true"></progress></td></tr>'
            )
        else:
            rows += (
                f"<tr><td{title}>{bucket_text(start, end, unit)}</td>"
                f'<td class="num">{b_count:,}</td>'
                f'<td class="num">{a_count:,}</td>'
                f'<td class="num">{_signed_int(delta)}</td></tr>'
            )
    label = f"{name} ({unit})" if unit else name
    cols = ["Bucket", "Before", "After", "Delta"]
    if show_size:
        cols.extend(["After share", ""])
    head = stats_cells("th", cols, 1)
    foot = ""
    if show_size:
        total_delta_bytes = total_after_bytes - total_before_bytes
        td_sign = "+" if total_delta_bytes > 0 else ""
        total_share = "100.0%" if total_after_bytes > 0 else "0.0%"
        foot = (
            f"<tfoot><tr><th>Total</th>"
            f'<td class="num" title="{total_before:,} blocks ({total_before_bytes} B)">'
            f"{bytes_text(total_before_bytes)}</td>"
            f'<td class="num" title="{total_after:,} blocks ({total_after_bytes} B)">'
            f"{bytes_text(total_after_bytes)}</td>"
            f'<td class="num" title="{total_delta} blocks'
            f' ({td_sign}{total_delta_bytes} B)">'
            f"{_signed_bytes(total_delta_bytes)}</td>"
            f'<td class="num">{total_share}</td><td></td></tr></tfoot>'
        )
    budget_note = ""
    if show_size and budget_bytes > 0:
        b_pct = _byte_share(total_before_bytes, budget_bytes)
        a_pct = _byte_share(total_after_bytes, budget_bytes)
        budget_note = (
            f'<p class="note text-muted-sm">RAM budget: {bytes_text(budget_bytes)}'
            f" (free: {b_pct} \N{RIGHTWARDS ARROW} {a_pct}).</p>"
        )
    size_summary = (
        f" {bytes_text(total_before_bytes)} \N{RIGHTWARDS ARROW}"
        f" {bytes_text(total_after_bytes)}"
        f" ({_signed_bytes(total_after_bytes - total_before_bytes)})"
        " \N{MIDDLE DOT}"
        if show_size
        else ""
    )
    id_attr = f' id="{escape(anchor)}"' if anchor else ""
    escaped_name = escape(name)
    link = (
        f'<a class="entry-link" href="#{escape(anchor)}"'
        f' title="Link to {escaped_name}" aria-label="Link to {escaped_name}"></a>'
        if anchor
        else ""
    )
    return (
        f'<details{id_attr}{attrs}><summary class="text-muted-sm">{mono(label)}'
        f"{size_summary}"
        f" {total_before:,} \N{RIGHTWARDS ARROW} {total_after:,} ({total_delta})"
        f" in {plural(len(ordered), 'bucket')}{link}</summary>"
        f'<div class="scroll"><table><thead><tr>{head}</tr></thead>'
        f"<tbody>{rows}</tbody>{foot}</table></div>{budget_note}</details>"
    )


def _group_histograms(
    found: Mapping[tuple[str, str], Counter[Bucket]],
) -> list[tuple[str, str, str, Mapping[Bucket, int], Mapping[Bucket, int] | None]]:
    """Group summed histograms, pairing <stem>_before and <stem>_after by unit."""
    paired: set[tuple[str, str]] = set()
    items: list[
        tuple[str, str, str, Mapping[Bucket, int], Mapping[Bucket, int] | None]
    ] = []
    for (name, unit), counts in found.items():
        if (
            name.endswith("_before")
            and (stem := name.removesuffix("_before"))
            and (after := found.get((f"{stem}_after", unit))) is not None
        ):
            if (stem, unit) in paired:
                continue
            paired.add((stem, unit))
            items.append((metric_monitor(stem) or "other", stem, unit, counts, after))
            continue
        if (
            name.endswith("_after")
            and (stem := name.removesuffix("_after"))
            and (before := found.get((f"{stem}_before", unit))) is not None
        ):
            if (stem, unit) in paired:
                continue
            paired.add((stem, unit))
            items.append((metric_monitor(stem) or "other", stem, unit, before, counts))
            continue
        items.append((metric_monitor(name) or "other", name, unit, counts, None))
    return items


def histograms_html(entry: Record, *, anchor: str = "") -> str:
    """The histograms an entry's runs counted, closed, each one closed inside.

    The counts are added over the runs on machines like the latest run's,
    as a metric's samples are those runs'. Nothing is set against a base
    or a reference: a distribution has no better way (designs/site.md).
    """
    counted = [
        run for run in entry.invocations if run.histograms or _has_syscall_calls(run)
    ]
    runs = [run for run in counted if entry.host and run.host.kind == entry.host.kind]
    found = summed(runs)
    sc_calls = syscall_calls_counts(runs)
    if not found and not sc_calls:
        return ""
    note = (
        "Counts are added over the runs. [a, b) counts a value from a up to b,"
        " and not b. A bar is as long as its count is to the largest of its"
        " histogram."
        if found
        else "Counts are added over the runs. A bar is as long as its count"
        " is to the largest of its histogram."
    )
    if left := len(counted) - len(runs):
        note += (
            f" Runs on another machine type than the latest run are left out: {left}."
        )
    used: set[str] = set()
    grouped = _group_histograms(found)
    counts_by_mon: dict[str, int] = {"syscall_monitor": 1} if sc_calls else {}
    for mon, _, _, _, _ in grouped:
        counts_by_mon[mon] = counts_by_mon.get(mon, 0) + 1
    multi = len(counts_by_mon) > 1
    palette = (
        {mon: idx % MONITOR_COLORS for idx, mon in enumerate(counts_by_mon)}
        if multi
        else {}
    )
    ctx = scope_context(entry, anchor=anchor)
    bar = (
        _monitor_bar_html(counts_by_mon, palette, context=ctx)
        if multi
        else _scope_context_html(counts_by_mon, ctx)
    )
    parts: list[str] = []
    if sc_calls:
        sc_attrs = (
            f' data-monitor="syscall_monitor" data-mon-i="{palette["syscall_monitor"]}"'
            if multi
            else ""
        )
        parts.append(
            category_histogram_html(
                "syscall_calls (count)",
                "Syscall",
                sc_calls,
                attrs=sc_attrs,
                anchor=_unique_anchor(anchor, "h", "syscall_calls", used),
            )
        )
    for mon, name, unit, counts, after in grouped:
        item_attrs = (
            f' data-monitor="{escape(mon)}" data-mon-i="{palette[mon]}"'
            if multi
            else ""
        )
        item_anchor = _unique_anchor(anchor, "h", name, used)
        if after is not None:
            budget = (
                entry.host.memory
                if name == "buddyinfo_free_blocks"
                and entry.host
                and entry.host.memory > 0
                and len(runs) == 1
                else 0
            )
            parts.append(
                histogram_diff_html(
                    (name, unit),
                    (counts, after),
                    attrs=item_attrs,
                    anchor=item_anchor,
                    budget_bytes=budget,
                )
            )
        else:
            parts.append(
                histogram_html(
                    name,
                    unit,
                    counts,
                    attrs=item_attrs,
                    anchor=item_anchor,
                )
            )
    id_attr, link = _section_anchor(anchor, "histograms", "Histograms")
    head_attr = (
        f' class="histograms"{id_attr} data-monitors'
        if multi
        else f' class="histograms"{id_attr}'
    )
    total_hists = len(grouped) + (1 if sc_calls else 0)
    return (
        f'<details{head_attr}><summary class="text-muted-sm">Histograms:'
        f" {total_hists}, of {plural(len(runs), 'run')}{link}</summary>"
        f'<p class="note text-muted-sm">{note}</p>{bar}{"".join(parts)}</details>'
    )


def kmsg_html(page: Page, key: str) -> str:
    """The kernel log of the series' latest run that regressed, with its new kinds.

    A kind is new when it is in that run's entry and in no run of the
    base's record that kept its kinds.
    """
    kept = [
        invocation
        for entry in page.tree.runs.get(key, ())
        for invocation in entry.invocations
        if invocation.kmsg in page.tree.kmsg
    ]
    if not kept:
        return ""
    invocation = max(kept, key=lambda one: one.started)
    base = page.base.runs.get(key, ()) if page.base else ()
    kinds = [
        one.fingerprint
        for entry in base
        for one in entry.invocations
        if one.fingerprint is not None
    ]
    seen = {kind for found in kinds for kind in found}
    new = [kind for kind in invocation.fingerprint or () if kinds and kind not in seen]
    listed = "".join(f"<li>{mono(kind)}</li>" for kind in new)
    said = f"<p>New in the kernel log:</p><ul>{listed}</ul>" if new else ""
    log = escape(page.tree.kmsg[invocation.kmsg or ""])
    when = escape(invocation.started)
    return (
        f'<details class="kmsg"><summary>Kernel log, run started {when}'
        f"</summary>{said}<pre>{log}</pre></details>"
    )


def measured_entries(tree: Tree, key: str) -> tuple[Record, ...]:
    """The entries of a record that a page shows each on its own, or none.

    Those whose runs measured numbers, and the record's latest entry
    whatever it measured, where they are more than one: the first run of
    each that started first comes first. A benchmark's record has an entry
    for each shape of machine its job ran on, and the latest alone left the
    table of every other off the page (designs/site.md).
    """
    latest = tree.records.get(key)
    found = [
        entry for entry in tree.runs.get(key, ()) if entry.measured or entry is latest
    ]
    if len(found) < 2:  # noqa: PLR2004
        return ()
    return tuple(sorted(found, key=lambda entry: (entry.first, entry.started)))


def short(shape: str | None) -> str:
    """A shape as a page names it: the first 12 digits of its hash, or ""."""
    return (shape or "").rpartition(":")[2][:12]


type Unlike = Sequence[tuple[str, str]]


def told_apart(entries: Sequence[Record]) -> list[tuple[Unlike, Unlike]]:
    """Per entry: the queue attributes of its device that tell the entries apart.

    Each attribute that not every entry's latest run gives the same, with
    this entry's value, by name. Then those of them a head names: the
    first of each way they split the entries, since attributes one setting
    moves all say the same of which entry is which.
    """
    queues = [
        dict(entry.host.device.queue) if entry.host and entry.host.device else {}
        for entry in entries
    ]
    held = {
        name: [queue.get(name) for queue in queues]
        for name in sorted({name for queue in queues for name in queue})
    }
    differ = [name for name, values in held.items() if len(set(values)) > 1]
    splits: dict[tuple[int, ...], str] = {}
    for name in differ:
        splits.setdefault(tuple(map(held[name].index, held[name])), name)
    first = set(splits.values())
    return [
        (
            [(name, queue.get(name, "none")) for name in differ],
            [(name, queue.get(name, "none")) for name in differ if name in first],
        )
        for queue in queues
    ]


def tool_version(tool: Tool | None) -> str:
    """A tool's version, falling back to the version suffix of a Nix store path."""
    if tool is None:
        return ""
    if tool.version:
        return tool.version
    found = NIX_STORE_VER.match(tool.build)
    return found[2] if found else ""


def tool_build_label(tool: Tool) -> str:
    """A tool's build for a chip: version plus short store hash, else 12-char hash."""
    found = NIX_STORE_VER.match(tool.build)
    if found:
        version = tool.version or found[2]
        return f"{version} ({found[1][:6]})"
    return tool.build.rpartition("/")[2][:12]


def tools_unlike(entries: Sequence[Record]) -> Sequence[Unlike]:
    """Per entry: each tool that not every entry ran the same, as its head names it.

    By the version the tool prints (or its Nix store path's version suffix)
    where distinct builds have distinct versions, and otherwise by its build.
    """
    held = [{tool.name: tool for tool in entry.tools} for entry in entries]
    found: list[list[tuple[str, str]]] = [[] for _ in entries]
    for name in sorted({name for tools in held for name in tools}):
        tools = [tools.get(name) for tools in held]
        if len(set(tools)) == 1:
            continue
        present = [tool for tool in tools if tool is not None]
        present_versions = [tool_version(tool) for tool in present]
        versions = all(present_versions) and len(set(present_versions)) == len(
            set(present)
        )
        for said, tool in zip(found, tools, strict=True):
            if tool is None:
                label = "none"
            elif versions:
                label = tool_version(tool)
            else:
                label = tool_build_label(tool)
            said.append((name, label))
    return found


def chips_html(pairs: Unlike) -> str:
    """Name-value pairs as compact chips."""
    chips = "".join(
        f'<span class="chip"><span class="muted">{escape(name)}</span>'
        f" {escape(value)}</span>"
        for name, value in pairs
    )
    return f'<span class="apart">{chips}</span>' if chips else ""


MAX_HEAD_TOOLS = 2


def apart_html(
    entry: Record,
    named: Unlike,
    tools: Unlike = (),
    *,
    model: str = "",
    show_shape: bool = True,
) -> str:
    """What tells an entry from the others of its record, for its head.

    The model of its job file, "shape" where shapes differ, the attributes
    told_apart() names and the tools tools_unlike() does, collapsing several
    differing tools into one chip so the head stays readable.
    """
    pairs: list[tuple[str, str]] = [("model", model)] if model else []
    if show_shape and entry.shape:
        pairs.append(("shape", short(entry.shape)))
    pairs.extend(named)
    extra = ""
    if len(tools) <= MAX_HEAD_TOOLS:
        pairs.extend(tools)
    else:
        active = [(name, value) for name, value in tools if value != "none"]
        if len(active) == 1:
            pairs.extend(active)
        elif active:
            tip = escape(", ".join(f"{name} {value}" for name, value in active))
            extra = (
                f'<span class="chip" title="{tip}">'
                f'<span class="muted">tools</span> +{len(active)}</span>'
            )
    chips = (
        "".join(
            f'<span class="chip"><span class="muted">{escape(name)}</span>'
            f" {escape(value)}</span>"
            for name, value in pairs
        )
        + extra
    )
    return f'<span class="apart">{chips}</span>' if chips else ""


def apart_note(unlike: Unlike) -> str:
    """Every queue attribute an entry's device has unlike another entry's."""
    if not unlike:
        return ""
    said = ", ".join(f"{mono(name)} {mono(value)}" for name, value in unlike)
    return (
        '<p class="note text-muted-sm">Queue attributes that differ from another'
        f" entry: {said}</p>"
    )


def entries_html(  # noqa: PLR0913
    page: Page,
    key: str,
    *,
    anchor: str,
    base_ids: Mapping[str, str],
    shared: str,
    differ: str = "",
    run_studies: Mapping[str, Sequence[Study]] | None = None,
) -> str:
    """A record's entries on a build's page: one, or measured_entries() each.

    shared is the line of tools its section gives once, which an entry of
    other tools does not go by, and differ the section's line of the tools
    that differ from the base. Each of several has entry_anchor()'s id, and
    the record's id stands before the first.
    """
    several = measured_entries(page.tree, key)
    if not several:
        return entry_html(
            page,
            key,
            anchor=anchor,
            base_ids=base_ids,
            tools=not shared,
            differ=differ,
            studies=run_studies.get(anchor, ()) if run_studies else (),
        )
    found = f'<span id="{escape(anchor)}"></span>'
    ran = tools_unlike(several)
    show_shape = len({entry.shape for entry in several}) > 1
    for entry, told, tools, reference in zip(
        several, told_apart(several), ran, reference_of(several), strict=True
    ):
        where = entry_anchor(anchor, several, reference) if reference else ""
        item_anchor = entry_anchor(anchor, several, entry)
        found += entry_html(
            page,
            key,
            anchor=item_anchor,
            base_ids=base_ids,
            tools=tools_html(entry) != shared,
            differ=differ,
            one=entry,
            apart=told,
            ran=tools,
            reference=reference_html(entry, reference, where),
            show_shape=show_shape,
            studies=run_studies.get(item_anchor, ()) if run_studies else (),
        )
    return found


def entry_anchor(anchor: str, several: Sequence[Record], entry: Record) -> str:
    """The id of one of a record's several entries: by its shape, else its place.

    Entries of other tools share a shape: each after the first of a shape
    adds its place among them, and the first keeps the id a link has.
    """
    place = several.index(entry)
    if not entry.shape:
        return f"{anchor}-{place + 1}"
    before = sum(one.shape == entry.shape for one in several[:place])
    return f"{anchor}-{short(entry.shape)}" + (f"-{before + 1}" if before else "")


def own_comparison(page: Page, key: str, entry: Record) -> Comparison | None:
    """How one of a record's several entries stands against the base's entry."""
    if entry is page.tree.records.get(key):
        return page.comparisons.get(key)
    if page.series is None:
        return None
    base = page.base
    return compare_entry(
        entry,
        base.records.get(key) if base else None,
        runs=base.runs.get(key, ()) if base else (),
        mine=page.tree.runs.get(key, ()),
    )


def base_href(
    page: Page, key: str, root: str, ids: Mapping[str, str], one: Record | None = None
) -> str | None:
    """The base build page's anchor of the record of key, when it has one.

    Of one of a record's several entries, the anchor of the base's entry
    that ran the same, where its page shows that one on its own.
    """
    if page.base is None or key not in page.base.records:
        return None
    anchor = ids[key]
    several = measured_entries(page.base, key)
    if one and (same := ran_same(one, several)):
        anchor = entry_anchor(anchor, several, same)
    return url(root, *page.base.parts, "index.html") + "#" + anchor


def outputs_of(
    page: Page, key: str, comparison: Comparison | None, anchor: str, base: str | None
) -> str:
    """The output of a record's latest entry, beside its base's with their diff."""
    entry = page.tree.records[key]
    if not isinstance(entry, Record):
        return ""
    root = "../" * len(page.tree.parts)
    whole = url("", *output_file(key))
    cited = cites(page.tree, page.series)
    if base is None or page.base is None:
        return output_html(entry, whole, cited)
    # With no diff to show, the series' output shows whole instead.
    alone = comparison is not None and comparison.change is Change.UNREADABLE_BASE
    base_cited = cites(page.base, page.series)
    outputs = [("base", base_output_html(page.base, key, root, base_cited))]
    if not alone:
        outputs.insert(0, ("series", output_html(entry, whole, cited)))
    body = outputs_html(anchor, outputs, base)
    if alone:
        body += output_html(entry, whole, cited)
    elif comparison is not None:
        body += diff_html(comparison.rows, comparison.context, cited, base_cited)
    return body


def _compare_device_config(dev: Device) -> dict[str, str]:
    """Flatten device, filesystem, NVMe Identify, and queue fields."""
    cfg: dict[str, str] = {
        "device.model": dev.model,
        "device.size": bytes_text(dev.size),
    }
    if dev.firmware:
        cfg["device.firmware"] = dev.firmware
    if dev.transport:
        cfg["device.transport"] = dev.transport
    if dev.filesystem:
        fs_type, opts = dev.filesystem
        cfg["device.filesystem"] = f"{fs_type} ({','.join(opts)})" if opts else fs_type
    for k, v in dev.pcie:
        cfg[f"pcie.{k}"] = str(v)
    for k, v in dev.nvme:
        cfg[f"nvme.{k}"] = str(v)
    for k, v in dev.queue:
        cfg[f"queue.{k}"] = v
    return cfg


def _compare_host_extras(host: Host) -> dict[str, str]:
    """Flatten optional GPU, cache, NUMA, SMT, and swap fields."""
    cfg: dict[str, str] = {}
    if host.gpu:
        gpu_model, count, driver, cuda = host.gpu
        parts = [f"{count}x {gpu_model}", f"driver {driver}"]
        if cuda:
            parts.append(f"CUDA {cuda}")
        cfg["machine.gpu"] = ", ".join(parts)
    if host.caches:
        cfg["machine.caches"] = ", ".join(
            f"{lvl} {bytes_text(sz)} ({n})" for lvl, sz, n in host.caches
        )
    if host.numa_nodes is not None:
        cfg["machine.numa_nodes"] = str(host.numa_nodes)
    if host.smt is not None:
        cfg["machine.smt"] = "yes" if host.smt else "no"
    if host.swap is not None:
        cfg["machine.swap"] = bytes_text(host.swap)
    return cfg


def _compare_host_config(host: Host) -> dict[str, str]:
    """Flatten host, device, NVMe, queue, and MM fields for A/B config diffing."""
    cfg: dict[str, str] = {
        "machine.arch": host.machine,
        "machine.cpu": host.label,
    }
    if host.virtual is not None:
        cfg["machine.virtual"] = "yes" if host.virtual else "no"
    if host.os:
        cfg["machine.os"] = " ".join(p for p in host.os if p)
    if host.governor:
        cfg["machine.governor"] = host.governor
    if host.cmdline:
        cfg["machine.cmdline"] = host.cmdline
    if host.page_size is not None:
        cfg["machine.page_size"] = str(host.page_size)
    cfg.update(_compare_host_extras(host))
    for k, v in host.mm:
        cfg[f"mm.{k}"] = v
    if host.device:
        cfg.update(_compare_device_config(host.device))
    return cfg


def _compare_config(page: Page, entry: Record, model: str | None) -> dict[str, str]:
    """Non-metric configuration attributes of a rendered entry for A/B diffing."""
    cfg: dict[str, str] = {
        "project": page.tree.project,
        "commit": page.tree.commit,
        "build": page.tree.named,
        "command": entry.command,
        "status": entry.status.value,
        "exit": str(entry.exit),
    }
    if entry.config:
        cfg["config"] = short(entry.config)
    if entry.job:
        cfg["job"] = short(entry.job)
    if entry.shape:
        cfg["shape"] = short(entry.shape)
    if model:
        cfg["model"] = model
    for k, v in entry.env:
        cfg[f"env.{k}"] = v
    for tool in entry.tools:
        ver = tool.version or "-"
        cfg[f"tool.{tool.name}"] = f"{ver} ({tool.build})" if tool.build else ver
    if entry.host:
        cfg.update(_compare_host_config(entry.host))
    return cfg


def _compare_metrics(entry: Record) -> dict[str, dict[str, object]]:
    """Median metric values of a rendered entry, preserving display order."""
    by_name: dict[str, list[Metric]] = {}
    for metric in samples(entry, entry.host):
        if math.isfinite(metric.value):
            by_name.setdefault(metric.name, []).append(metric)
    out: dict[str, dict[str, object]] = {}
    for name, held in by_name.items():
        last = held[-1]
        item: dict[str, object] = {
            "value": median(m.value for m in held),
            "unit": last.unit,
            "better": "higher" if last.higher else "lower",
            "n": len(held),
        }
        if mon := metric_monitor(name):
            item["monitor"] = mon
        out[name] = item
    return out


def _compare_histograms(entry: Record) -> dict[str, dict[str, object]]:
    """Summed histograms for A/B comparison, collapsing before/after pairs to delta."""
    if entry.host is None:
        return {}
    runs = [
        run
        for run in entry.invocations
        if (run.histograms or _has_syscall_calls(run))
        and run.host.kind == entry.host.kind
    ]
    found = summed(runs)
    sc_calls = syscall_calls_counts(runs)
    n_runs = len(runs)
    out: dict[str, dict[str, object]] = {}
    if sc_calls:
        ranked = sorted(sc_calls.items(), key=lambda kv: (-kv[1], kv[0]))
        out["syscall_calls"] = {
            "unit": "count",
            "monitor": "syscall_monitor",
            "kind": "category",
            "runs": n_runs,
            "buckets": [[name, cnt] for name, cnt in ranked],
        }
    for mon, name, unit, primary, after in _group_histograms(found):
        if after is not None:
            keys = sorted(
                primary.keys() | after.keys(),
                key=lambda b: (b[0], -1 if b[1] is None else b[1]),
            )
            buckets = [
                [
                    bucket_text(b[0], b[1], unit),
                    after.get(b, 0) - primary.get(b, 0),
                    b[0],
                    -1 if b[1] is None else b[1],
                ]
                for b in keys
                if primary.get(b, 0) or after.get(b, 0)
            ]
            out[name] = {
                "unit": unit,
                "monitor": mon,
                "kind": "delta",
                "runs": n_runs,
                "buckets": buckets,
            }
        else:
            keys = sorted(
                primary.keys(),
                key=lambda b: (b[0], -1 if b[1] is None else b[1]),
            )
            buckets = [
                [
                    bucket_text(b[0], b[1], unit),
                    primary[b],
                    b[0],
                    -1 if b[1] is None else b[1],
                ]
                for b in keys
                if primary[b]
            ]
            out[name] = {
                "unit": unit,
                "monitor": mon,
                "kind": "counts",
                "runs": n_runs,
                "buckets": buckets,
            }
    return out


def _compare_scopes(
    entry: Record,
    metrics: Mapping[str, Mapping[str, object]],
    histograms: Mapping[str, Mapping[str, object]],
) -> dict[str, str]:
    """Scope label for each monitor present in metrics or histograms."""
    ctx = scope_context(entry)
    scopes: dict[str, str] = {}
    for item in (*metrics.values(), *histograms.values()):
        mon = item.get("monitor")
        if isinstance(mon, str) and mon not in scopes:
            badge = monitor_scope(mon, context=ctx)[0]
            if badge:
                scopes[mon] = badge
    return scopes


def compare_payload_html(  # noqa: PLR0913
    page: Page,
    key: str,
    entry: Record,
    anchor: str,
    model: str | None,
    *,
    root: str = "",
    studies: Sequence[Study] = (),
) -> str:
    """Interactive Pin-A / Compare-B controls and JSON payload for a measured entry."""
    metrics = _compare_metrics(entry)
    histograms = _compare_histograms(entry)
    if not metrics and not histograms:
        return ""
    payload: dict[str, object] = {
        "id": anchor,
        "label": key,
        "page": f"{page.tree.project}/{page.tree.commit}/{page.tree.named}",
        "took": lasting(entry.seconds),
        "config": _compare_config(page, entry, model),
        "metrics": metrics,
        "scopes": _compare_scopes(entry, metrics, histograms),
    }
    if histograms:
        payload["histograms"] = histograms
    raw = json.dumps(payload, separators=(",", ":"), allow_nan=False).replace(
        "<", "\\u003c"
    )
    aid = escape(anchor)
    study_links = "".join(
        f'<a class="chip"'
        f' href="{escape(url(root, COMPARISONS, s.slug, "index.html"))}">'
        f'<span class="muted">study</span> {escape(s.title)}</a>'
        for s in studies
    )
    return (
        f'<div class="compare-actions" data-compare-id="{aid}">'
        '<button type="button" class="compare-btn" data-act="pin"'
        ' aria-pressed="false">Pin as A</button>'
        '<button type="button" class="compare-btn" data-act="cmp" hidden>'
        f"Compare with A</button>{study_links}</div>"
        f'<script type="application/json" class="compare-data">{raw}</script>'
    )


def entry_html(  # noqa: PLR0913
    page: Page,
    key: str,
    *,
    anchor: str,
    base_ids: Mapping[str, str],
    tools: bool,
    differ: str = "",
    one: Record | None = None,
    apart: tuple[Unlike, Unlike] = ((), ()),
    ran: Unlike = (),
    reference: str = "",
    show_shape: bool = True,
    studies: Sequence[Study] = (),
) -> str:
    """An entry of a build's page; tools is whether it names its own.

    differ is the line its section gives once of the tools that differ
    from the base, which an entry with that line does not repeat.

    The record's latest entry, or one of its several, with what tells it
    apart and reference_html()'s table for it. The output, its diff and
    the kernel log are the latest entry's alone, as the files beside the
    page are.
    """
    root = "../" * len(page.tree.parts)
    latest = page.tree.records.get(key)
    entry = one or latest
    comparison = own_comparison(page, key, one) if one else page.comparisons.get(key)
    job = (
        page.tree.jobs.get(entry.job, "")
        if isinstance(entry, Record) and entry.job
        else ""
    )
    model, _ = job_model(job)
    if isinstance(entry, Record):
        body = compare_payload_html(
            page, key, entry, anchor, model, root=root, studies=studies
        )
        if entry_report := page.tree.reports.get(key, ""):
            body += entry_report_html(entry_report, anchor=anchor)
        body += command_html(entry, job, anchor=anchor) + (
            tools_html(entry) if tools else ""
        )
        body += invocation_html(entry, job, anchor=anchor)
        body += resources_html(entry, comparison, anchor=anchor)
        body += resources_html(entry, comparison, "server", anchor=anchor)
        body += device_html(entry, comparison, anchor=anchor)
        differing = tools_differ_html(comparison)
        body += differing if differing != differ else ""
        body += apart_note(apart[0]) + queue_html(comparison)
        body += metrics_html(
            entry, comparison, series=page.series is not None, anchor=anchor
        )
        body += reference + histograms_html(entry, anchor=anchor)
        base = base_href(page, key, root, base_ids, one)
        if entry is latest:
            body += outputs_of(page, key, comparison, anchor, base)
            body += kmsg_html(page, key)
        elif base:
            link = f'<a href="{escape(base)}">base page</a>'
            body += f'<p class="note toggles">{link}</p>'
    elif isinstance(entry, Unreadable):
        body = f'<p class="note">{mono(f"{entry.path}: {entry.reason}")}</p>'
    else:
        body = '<p class="note muted">Only the base has this record.</p>'
    opened = " open" if prominent(page, key) and entry is latest else ""
    if one:
        told = apart_html(one, apart[1], ran, model=model or "", show_shape=show_shape)
    else:
        told = chips_html([("model", model)]) if model else ""
    href = escape(anchor)
    link = (
        f'<a class="entry-link" href="#{href}"'
        f' title="Link to this entry" aria-label="Link to this entry"></a>'
    )
    return (
        f'<details id="{href}"{opened}>'
        f"<summary>{entry_head(key, entry, comparison, told)}{link}</summary>"
        f"{body}</details>"
    )


MD_INLINE = re.compile(r"`([^`]+)`|\[([^\]]+)\]\(([^)\s]+)\)|\*\*([^*]+)\*\*")
MD_CODE = re.compile(r"`([^`]+)`")
MD_TABLE_SEP = re.compile(r"^\|?[\s:-]+(?:\|[\s:-]+)+\|?$")


def _md_inline(text: str) -> str:
    """Render inline code, safe links, and bold spans to escaped HTML."""
    out: list[str] = []
    pos = 0
    for match in MD_INLINE.finditer(text):
        out.append(escape(text[pos : match.start()]))
        code, label, href, bold = match.groups()
        if code is not None:
            out.append(f"<code>{escape(code)}</code>")
        elif label is not None and href is not None:
            safe = href.startswith(("#", "https://", "http://", "/", "./", "../"))
            if safe:
                rendered = MD_CODE.sub(r"<code>\1</code>", escape(label))
                out.append(f'<a href="{escape(href)}">{rendered}</a>')
            else:
                out.append(escape(match.group(0)))
        elif bold is not None:
            out.append(f"<strong>{escape(bold)}</strong>")
        pos = match.end()
    out.append(escape(text[pos:]))
    return "".join(out)


def _md_table(lines: Sequence[str]) -> str:
    """Render a GFM pipe table into a scrollable HTML table."""

    def split(row: str) -> list[str]:
        return [cell.strip() for cell in row.strip().strip("|").split("|")]

    head = "".join(f"<th>{_md_inline(c)}</th>" for c in split(lines[0]))
    body_rows: list[str] = []
    for row in lines[2:]:
        cells = "".join(f"<td>{_md_inline(c)}</td>" for c in split(row))
        body_rows.append(f"<tr>{cells}</tr>")
    return (
        '<div class="scroll"><table><thead>'
        f"<tr>{head}</tr></thead><tbody>{''.join(body_rows)}</tbody></table></div>"
    )


def _md_list(lines: Sequence[str], idx: int, indent: int = -1) -> tuple[str, int]:
    """Parse a Markdown unordered list (with nested sub-lists) from lines[idx]."""
    base = len(lines[idx]) - len(lines[idx].lstrip(" ")) if indent < 0 else indent
    items: list[str] = []
    end = idx
    while end < len(lines) and lines[end].strip().startswith(("- ", "* ")):
        cur_indent = len(lines[end]) - len(lines[end].lstrip(" "))
        if cur_indent != base:
            break
        item = lines[end].strip()[2:]
        end += 1
        while (
            end < len(lines)
            and lines[end].strip()
            and len(lines[end]) - len(lines[end].lstrip(" ")) > base
            and not lines[end].strip().startswith(("- ", "* "))
        ):
            item += " " + lines[end].strip()
            end += 1
        nested = ""
        if (
            end < len(lines)
            and lines[end].strip().startswith(("- ", "* "))
            and len(lines[end]) - len(lines[end].lstrip(" ")) > base
        ):
            nested, end = _md_list(lines, end)
        items.append(f"<li>{_md_inline(item)}{nested}</li>")
    return f"<ul>{''.join(items)}</ul>", end


def _md_block(lines: Sequence[str], idx: int) -> tuple[str, int]:
    """Parse one Markdown block starting at lines[idx], returning (html, next_idx)."""
    line = lines[idx]
    stripped = line.strip()
    if stripped.startswith("```"):
        end = idx + 1
        while end < len(lines) and not lines[end].strip().startswith("```"):
            end += 1
        code = escape("\n".join(lines[idx + 1 : end]))
        return f"<pre><code>{code}</code></pre>", min(end + 1, len(lines))
    if heading := re.match(r"^(#{1,4})\s+(.*)$", stripped):
        level = min(6, len(heading[1]) + 2)
        return f"<h{level}>{_md_inline(heading[2])}</h{level}>", idx + 1
    if (
        "|" in line
        and idx + 1 < len(lines)
        and MD_TABLE_SEP.fullmatch(lines[idx + 1].strip())
    ):
        end = idx + 2
        while end < len(lines) and "|" in lines[end] and lines[end].strip():
            end += 1
        return _md_table(lines[idx:end]), end
    if stripped.startswith(("- ", "* ")):
        return _md_list(lines, idx)
    para: list[str] = []
    end = idx
    while end < len(lines) and lines[end].strip():
        if lines[end].strip().startswith(("```", "#", "- ", "* ")):
            break
        para.append(lines[end].strip())
        end += 1
    return f"<p>{_md_inline(' '.join(para))}</p>", max(end, idx + 1)


def _parse_report_scopes(header: Sequence[str]) -> tuple[str, ...]:
    scopes: list[str] = []
    in_scope = False
    saw_scope = False
    for raw in header:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("scope:"):
            if saw_scope:
                in_scope = False
                continue
            saw_scope = True
            rest = line[6:].strip()
            in_scope = not rest
            if rest:
                scopes.extend(p.strip() for p in rest.split(",") if p.strip())
        elif in_scope and line.startswith(("- ", "-\t")):
            val = line[1:].strip()
            if val:
                scopes.append(val)
        else:
            in_scope = False
    return tuple(scopes)


def parse_report(text: str) -> tuple[tuple[str, ...], str]:
    """Split optional leading --- frontmatter (scope) from a report.md body."""
    cleaned = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL).strip()
    if not cleaned:
        return (), ""
    lines = cleaned.splitlines()
    if lines[0].strip() != "---":
        return (), cleaned
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            body = "\n".join(lines[idx + 1 :]).strip()
            return _parse_report_scopes(lines[1:idx]), body
    return (), cleaned


def report_matches(scopes: Sequence[str], key: str) -> bool:
    """Return True when a report's scope covers a record key (or is unscoped)."""
    if not scopes:
        return True
    return any(key == p or key.startswith(f"{p}/") for p in scopes)


def _md_blocks_html(text: str) -> str:
    """Render cleaned markdown body lines to HTML blocks."""
    lines = text.splitlines()
    blocks: list[str] = []
    idx = 0
    while idx < len(lines):
        if not lines[idx].strip():
            idx += 1
            continue
        html, idx = _md_block(lines, idx)
        blocks.append(html)
    return "".join(blocks)


ENTRY_ANCHOR_LINK = re.compile(
    r'href="#((?:m-|h-|pcie-|nvme-|queue-|meta-|'
    r'cmdline\b|command\b|server\b|resources\b|device\b)[^"]*)"'
)


def entry_report_html(text: str, *, anchor: str = "") -> str:
    """Render an optional per-record <record>.md report at the top of an entry."""
    _, cleaned = parse_report(text)
    if not cleaned:
        return ""
    body = _md_blocks_html(cleaned)
    if anchor:
        prefix = escape(anchor)
        body = ENTRY_ANCHOR_LINK.sub(rf'href="#{prefix}-\1"', body)
    id_attr, link = _section_anchor(anchor, "report", "Report")
    return (
        f'<details class="sub entry-report"{id_attr} open>'
        f'<summary class="text-muted-sm">Report{link}</summary>'
        f'<div class="entry-report-body">{body}</div></details>'
    )


def report_html(
    text: str,
    keys: Sequence[str] | None = None,
    *,
    scoped: bool = True,
) -> str:
    """Render an optional commit report.md into a static HTML section."""
    scopes, cleaned = parse_report(text)
    if not cleaned:
        return ""
    if (
        scoped
        and keys is not None
        and scopes
        and not any(report_matches(scopes, k) for k in keys)
    ):
        return ""
    body = _md_blocks_html(cleaned)
    attrs = (
        f' data-report-scope="{escape(",".join(scopes))}" hidden'
        if scoped and scopes
        else ""
    )
    return f'<section class="report" id="report"{attrs}><h2>Report</h2>{body}</section>'


def tree_page(
    page: Page,
    footer: str,
    run_studies: Mapping[str, Sequence[Study]] | None = None,
) -> str:
    tree = page.tree
    root = "../" * len(tree.parts)
    if page.series:
        head = series_head(page, page.series, root)
        title = f"{title_of(tree.cover, page.series)} ({tree.named})"
    else:
        head = base_head(tree, root)
        title = f"{tree.commit} ({tree.named})"
    keys = list(page.comparisons if page.series else tree.records)
    keys.sort(key=lambda key: not prominent(page, key))
    ids = anchors(keys)
    base_ids = anchors(page.base.records) if page.base else {}
    sections = ""
    for name in suites(page):
        named = [key for key in keys if suite_of(key) == name]
        shared = shared_tools(map(tree.records.get, named))
        differ = shared_differing(map(page.comparisons.get, named))
        entries = "".join(
            entries_html(
                page,
                key,
                anchor=ids[key],
                base_ids=base_ids,
                shared=shared,
                differ=differ,
                run_studies=run_studies,
            )
            for key in named
        )
        sections += f"<section><h2>{escape(name)}</h2>{shared}{differ}"
        sections += f"<div>{entries}</div></section>"
    report = report_html(tree.report, keys=keys)
    body = (
        back_link(root, tree.project, tree.commit, "index.html")
        + head
        + report
        + sections
    )
    return html_page(title, root, body, footer, scripts=("compare.js",))


def footer_text(head: Head | None, epoch: int | None) -> str:
    if head:
        source = f"the records at {head.commit}, committed {stamp(head.when)} UTC"
    elif epoch is not None:
        when = stamp(datetime.fromtimestamp(epoch, UTC))
        source = f"a directory of records on {when} UTC"
    else:
        source = "a directory of records"
    return f"Rendered by krender from {source}."


# Report: a series' reply to its thread, as plain text, from the values above;
# nothing here reads or writes a file.

# Beside a series' overview page. Another tool mails it (designs/site.md).
REPORT = "report.txt"
# The columns of what a report says; what a tool printed keeps its own.
WIDTH = 72
RULE = "-" * WIDTH
# The longest line RFC 5322 allows, in octets, and what ends one cut to fit.
LONGEST = 998
TRUNCATED = " [truncated]"
# A long option, which a command's line keeps beside its value.
OPTION = re.compile(r"--[\w-]+")
# A patch's Link: trailer as b4 and lore write it, and the Message-ID in it.
MSGID_LINK = re.compile(
    r"https://(?:patch\.msgid\.link|lore\.kernel\.org/[^/]+)/([^/]+)/?"
)
MIME = (
    "MIME-Version: 1.0\n"
    "Content-Type: text/plain; charset=utf-8\n"
    "Content-Transfer-Encoding: 8bit\n"
)
SIGNATURE = f"-- \n{NAME} {HOME}"
# What a report gives a section of its own: the groups of FINDINGS where the
# series failed. Every other finding it names by its key.
FAILING = frozenset(
    change for changes, kind, _ in FINDINGS if kind == "fail" for change in changes
)
# kdevops-ng's page, in its checkout, of the tools its tasks call by name.
REQUIREMENTS = "docs/getting-started/requirements.rst"


@dataclass(frozen=True, slots=True)
class Rerun:
    """A producer's task that reruns the records of a key.

    key names the records as commands.json does. Each word is filled by
    format_map() from what fields() reads of a record, and a record that
    cannot fill one shows its command alone. env names the variables of the
    record's env that the task hands its tool, and note says what NAME, which
    no record holds, stands for.
    """

    key: str
    words: tuple[str, ...]
    env: tuple[str, ...] = ()
    note: str = ""


# The variables of the caller's environment that kdevops-ng's kernel tasks
# and its QEMU tasks hand their tools.
KBUILD_ENV = ("ARCH", "LLVM")
QEMU_ENV = ("CC", "CXX")
IN_TREE = ("--directory", "{directory}")
B4_TASKS = tuple(
    Rerun(
        f"b4/{name}",
        (
            f"tasks/b4/{name}",
            *IN_TREE,
            "--message-id",
            "{message_id}",
            "--project",
            "{project}",
        ),
    )
    for name in ("mbox", "shazam")
)
# The task that reruns a record, by the producer that alone ran the series'
# records, its project, and the first key that matches the record's. No
# record names its task (designs/site.md, Open 2).
RERUNS: Mapping[str, Mapping[str, tuple[Rerun, ...]]] = {
    KDEVOPS_NG_NAME: {
        "linux": (
            Rerun(
                f"{MAKE}/*config",
                ("tasks/kernel/kconfig", *IN_TREE, "--target", "{name}"),
                KBUILD_ENV,
            ),
            Rerun(
                "merge_config.sh",
                ("tasks/kernel/merge_config", *IN_TREE, "--profile", "{profiles}"),
                KBUILD_ENV,
            ),
            Rerun(BUILD, ("tasks/kernel/build", *IN_TREE), KBUILD_ENV),
            Rerun(
                "sparse/**",
                ("tasks/kernel/sparse", *IN_TREE, "--object", "{file}"),
                KBUILD_ENV,
            ),
            Rerun(
                "smatch/**",
                ("tasks/kernel/smatch", *IN_TREE, "--object", "{file}"),
                KBUILD_ENV,
            ),
            Rerun(
                "checkpatch.pl",
                ("tasks/kernel/checkpatch", *IN_TREE, "--range", "{range}"),
                KBUILD_ENV,
            ),
            Rerun(
                "blktests/*/**",
                ("tasks/blktests/start", "--machine", "NAME", "--group", "{test}"),
                note="NAME is a guest that boots this build, made as kdevops-ng's"
                " docs/tasks/blktests.rst says. Its blktests config sets the"
                " device and transport {device} names.",
            ),
            Rerun(
                "fio/*/**",
                ("tasks/fio/start", "--machine", "NAME", "--job", "{name}"),
                note="NAME is a guest that boots this build, made as kdevops-ng's"
                " docs/tasks/fio.rst says. Its fio config sets the device {device}.",
            ),
            *B4_TASKS,
        ),
        "qemu": (
            Rerun(
                "configure",
                ("tasks/qemu/configure", *IN_TREE, "--target-list", "{targets}"),
                QEMU_ENV,
            ),
            Rerun(BUILD, ("tasks/qemu/build", *IN_TREE), QEMU_ENV),
            Rerun(
                "checkpatch.pl",
                ("tasks/qemu/checkpatch", *IN_TREE, "--range", "{range}"),
                QEMU_ENV,
            ),
            *B4_TASKS,
        ),
    }
}


def prose(text: str, indent: str = "", hang: str = "") -> str:
    """What a report says, in ASCII and wrapped at WIDTH, words kept whole."""
    plain = text.replace("\N{MINUS SIGN}", "-")
    plain = plain.encode("ascii", "backslashreplace").decode("ascii")
    return textwrap.fill(
        plain,
        WIDTH,
        initial_indent=indent,
        subsequent_indent=hang or indent,
        break_long_words=False,
        break_on_hyphens=False,
    )


def verbatim(line: str) -> str:
    """A line a tool printed, without SGR colours, other controls as pictures.

    A line longer than LONGEST octets is cut short, and says so.
    """
    text = SGR.sub("", line).translate(PICTURES)
    data = text.encode(errors="backslashreplace")
    if len(data) <= LONGEST:
        return text
    return data[: LONGEST - len(TRUNCATED)].decode(errors="ignore") + TRUNCATED


def public(address: str, *parts: str) -> str:
    """The absolute URL of parts on the site published at address."""
    return url(address.rstrip("/") + "/", *parts)


def reply_id(overview: Overview, series: Series) -> str:
    """The bare Message-ID a report replies to: the cover's, else the series'.

    Without either, it is patch 1's, in its Link: trailer when it has one.
    """
    if found := message_id_of(overview.cover) or series.message_id:
        return found
    link = MSGID_LINK.fullmatch(series.commits[0].link)
    return bare_id(unquote(link[1])) if link else ""


def report_headers(subject: str, message_id: str) -> str:
    """A reply's headers, folded and, past ASCII, encoded as RFC 2047 asks.

    The sender adds From, To, Cc, Date and Message-ID.
    """
    subject = " ".join(subject.split())
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    fields = [("Subject", subject)]
    if message_id:
        fields += [(name, f"<{message_id}>") for name in ("In-Reply-To", "References")]
    return "".join(policy.default.fold(name, value) for name, value in fields) + MIME


def report_name(tree: Tree) -> str:
    """Its build as the report names it, by its page's directories."""
    return "/".join(tree.build.parts) if tree.build else tree.named


def build_summary(page: Page) -> str:
    """A build and what the HTML findings line counts of it, in words."""
    if not page.series:
        said = ["not set against a base"]
    elif not page.comparisons:
        said = ["no records"]
    else:
        found = findings_of(page.comparisons.values())
        said = [f"{total} {meaning}" for _, total, meaning in found]
        said = said or ["nothing introduced"]
        if page.configured is Configured.DIFFERENT:
            said.insert(0, Configured.DIFFERENT.value)
    return prose(f"{report_name(page.tree)}: {', '.join(said)}", "  ", "    ")


def printed(comparison: Comparison, record: Record) -> list[str]:
    """The lines the series printed that its base lacks, else all it printed.

    A diff has none when the base printed the same, or there is no base
    output, as for a check of the series itself.
    """
    found = [row.text for row in comparison.rows if row.mark is Mark.ADDED]
    return found or lines(record.output)


def shell(*words: str) -> str:
    """A command as a "$ " line, continued with backslashes past WIDTH.

    An option stays on the line of the value after it, as a task's usage
    writes it, and a word longer than a line stays whole.
    """
    units: list[str] = []
    for word in words:
        if units and OPTION.fullmatch(units[-1]) and not word.startswith("-"):
            units[-1] += f" {word}"
        else:
            units.append(word)
    rows = ["$"]
    for n, word in enumerate(units, 1):
        joined = f"{rows[-1]} {word}"
        room = WIDTH - (len(" \\") if n < len(units) else 0)
        if len(joined) <= room or rows[-1] == "$":
            rows[-1] = joined
        else:
            rows[-1] += " \\"
            rows.append("    " + word)
    return "\n".join(rows)


def ran_by(overview: Overview) -> list[Producer]:
    """Each producer that ran a record of the series, in any of its builds."""
    return all_producers(page.tree for page in overview.builds)


def reruns_of(overview: Overview) -> tuple[Rerun, ...]:
    """The tasks that rerun the series' records, if KDEVOPS_NG_NAME alone ran them."""
    names = {producer.name for producer in ran_by(overview)}
    if names != {KDEVOPS_NG_NAME}:
        return ()
    return RERUNS[KDEVOPS_NG_NAME].get(overview.project, ())


def clone(project: str, suffix: str = "") -> str:
    """Where the commands of a report keep a clone of project, as a shell word."""
    return "~/" + shlex.quote(project + suffix)


def fields(
    tree: Tree, key: str, record: Record | None, message_id: str
) -> dict[str, str]:
    """What a Rerun's words take of a record of key in tree, quoted for a shell.

    name is the key's last part, and device its directory under the tool's.
    """
    parts = key.split("/")
    found = {"name": parts[-1], "project": tree.project, "message_id": message_id}
    if under := parts[1:-1]:
        found["device"] = under[0]
    if tree.build:
        found["profiles"] = JOIN.join(tree.build.configuration)
    if record:
        found |= {
            "file": record.file or "",
            "test": record.test or "",
            "range": record.range or "",
        }
        if targets := TARGET_LIST.match(record.command):
            found["targets"] = targets[1]
    quoted = {name: shlex.quote(value) for name, value in found.items() if value}
    return quoted | {"directory": clone(tree.project)}


def task(
    reruns: Sequence[Rerun],
    key: str,
    values: Mapping[str, str],
    env: Sequence[tuple[str, str]] = (),
) -> list[str]:
    """The task of reruns for a record of key, then its note; none without one.

    values fill its words. Of env, the record's, the variables the task
    hands its tool go before it.
    """
    rerun = next(
        (rerun for rerun in reruns if names_of(rerun.key).fullmatch(key)), None
    )
    if rerun is None:
        return []
    try:
        words = [word.format_map(values) for word in rerun.words]
        note = rerun.note.format_map(values)
    except KeyError:
        return []
    assignments = [
        f"{name}={shlex.quote(value)}" for name, value in env if name in rerun.env
    ]
    said = [shell(*map(verbatim, [*assignments, *words]))]
    return [*said, prose(note)] if note else said


def checkout(overview: Overview) -> str:
    """Where KDEVOPS_NG_NAME comes from, at the revision its records name.

    Several revisions are listed, and one with changes not committed named.
    """
    named = [
        producer.version
        for producer in ran_by(overview)
        if producer.name == KDEVOPS_NG_NAME and producer.version
    ]
    said = (
        f"{KDEVOPS_NG_NAME}'s tasks rerun what it ran. Run them in its checkout,"
        f" with a clone of the project at {clone(overview.project)}"
    )
    commands = [
        shell("git", "clone", f"{KDEVOPS_NG}.git"),
        shell("cd", KDEVOPS_NG_NAME),
    ]
    after = ""
    if len(named) == 1 and not named[0].endswith(DIRTY):
        said += ", at the revision the records name"
        commands.append(shell("git", "checkout", shlex.quote(named[0])))
    elif len(named) == 1:
        after = f"The records name {KDEVOPS_NG_NAME} {named[0]}, with changes"
        after += " not committed. "
    elif named:
        listed = ", ".join(named[:-1]) + f" and {named[-1]}"
        after = f"The records name {len(named)} revisions of {KDEVOPS_NG_NAME}:"
        after += f" {listed}. "
    after += (
        "The tools are yours to install, from your distribution's packages or"
        f" as {REQUIREMENTS} of {KDEVOPS_NG_NAME} says. Each section below"
        " names the versions that ran."
    )
    return block(f"{said}:", commands) + f"\n\n{prose(after)}"


def block(lead: str, commands: Sequence[str]) -> str:
    """What a report says, then the commands it says it of."""
    return prose(lead) + "\n\n" + "\n".join(commands)


def fetched(overview: Overview, series: Series, *, in_clone: bool) -> list[str]:
    """The commands that fetch the commit tested from the first public tree.

    in_clone names the clone the producer's tasks take, since they run in
    the producer's checkout. None unless series.json names the tree, the
    ref and the commit.
    """
    if not (series.trees and series.ref and series.commit):
        return []
    at = ["-C", clone(overview.project)] if in_clone else []
    tree = shlex.quote(series.trees[0].url)
    return [
        shell("git", *at, "fetch", tree, shlex.quote(series.ref)),
        shell("git", *at, "checkout", shlex.quote(series.commit)),
    ]


def report_tree(
    overview: Overview, series: Series, message_id: str, reruns: Sequence[Rerun]
) -> list[str]:
    """How to get the tree tested and its base, by git or by applying the series.

    With reruns, the producer's tasks apply it in their clone and the base
    goes beside it. Without, only what any producer takes: the base and b4.
    """
    base = shlex.quote(series.base)
    fetch = fetched(overview, series, in_clone=bool(reruns))
    tested = ""
    if fetch:
        tested = f"The series as tested is {series.commit} of {series.trees[0].url}:"
    other = "its commits then have other hashes than those tested:"
    said = [block(tested, fetch)] if fetch else []
    if reruns:
        directory = clone(overview.project)
        add = ("git", "-C", directory, "worktree", "add")
        worktree = shell(*add, clone(overview.project, "-base"), base)
        lead = "Each finding is set against the base, here in a worktree beside"
        lead += f" {directory}:"
        said.append(block(lead, [worktree]))
        values = fields(overview.builds[0].tree, FETCH, None, message_id)
        if applied := [
            *task(reruns, FETCH, values),
            *task(reruns, "b4/shazam", values),
        ]:
            lead = f"Apply the series with {KDEVOPS_NG_NAME}'s tasks"
            if fetch:
                lead = (
                    f"Or apply it with {KDEVOPS_NG_NAME}'s tasks, in place of the fetch"
                )
            said.append(block(f"{lead}; {other}", applied))
        return said
    if fetch:
        said[0] = block(f"Run these in a clone of the project. {tested}", fetch)
    applied = [shell("git", "checkout", base), shell("b4", "shazam", message_id)]
    if message_id and fetch:
        lead = f"Or apply it on its base, which each finding is set against; {other}"
        said.append(block(lead, applied))
    elif message_id:
        lead = (
            "Run these in a clone of the project: the base, which each finding"
            " is set against, then the series on it."
        )
        said.append(block(lead, applied))
    elif fetch:
        lead = "Each finding is set against the base:"
        said.append(block(lead, [shell("git", "checkout", base)]))
    return said


def build_config(page: Page, address: str | None, tree: str = "") -> list[str]:
    """How to put a build's .config tested in build/ of tree, which its checks read.

    tree is "" for the one the commands run in.
    """
    if page.tree.config is None:
        return []
    target = f"{tree}/build/.config" if tree else "build/.config"
    if address:
        where = public(address, *page.tree.parts, CONFIG)
        return [shell("curl", "--create-dirs", "--output", target, where)]
    said = f"Its .config is {CONFIG} beside the build's page; copy it to {target}."
    return [prose(said)]


def configure_key(build: Build) -> str:
    """The record of the command that wrote a build's .config."""
    target = build.configuration[0]
    if len(build.configuration) == 1 and TARGETS.fullmatch(target):
        return f"{MAKE}/{target}"
    return "merge_config.sh"


def report_builds(
    overview: Overview, address: str | None, reruns: Sequence[Rerun]
) -> str | None:
    """How each build is configured and built, with the .config tested put in place.

    With reruns, by the producer's tasks in their clone; without, the
    .config alone. None when there is nothing to say.
    """
    directory = clone(overview.project) if reruns else ""
    found: list[str] = []
    for page in overview.builds:
        tree, build = page.tree, page.tree.build
        if build is None:
            continue
        config = build_config(page, address, directory)
        keys = (configure_key(build), BUILD) if reruns else ()
        # Either record names the variables of the build, as ARCH and LLVM.
        made = [
            entry for key in keys if isinstance(entry := tree.records.get(key), Record)
        ]
        steps: list[str] = []
        for key in keys:
            record = tree.records.get(key)
            record = record if isinstance(record, Record) else None
            values = fields(tree, key, record, "")
            env = (record or made[0]).env if record or made else ()
            steps.append("\n".join(task(reruns, key, values, env)))
        rows = [*steps[:1], *config, *steps[1:]] if reruns else config
        if rows := [row for row in rows if row]:
            found.append("\n".join([prose(f"{report_name(tree)}:"), *rows]))
    if not found:
        return None
    if reruns:
        lead = (
            f"{KDEVOPS_NG_NAME} configures and builds each build in {directory},"
            f" and the base's the same way in {clone(overview.project, '-base')}."
        )
        if any(page.tree.config is not None for page in overview.builds):
            lead += (
                " The .config tested goes in place before the build, since another"
                f" revision of {KDEVOPS_NG_NAME} may make another."
            )
    else:
        lead = "The checks of each build read the .config tested in build/:"
    return prose(lead) + "\n\n" + "\n\n".join(found)


def quoted(rows: Sequence[str], seen: dict[str, str], name: str) -> str:
    """Up to CUT lines a tool printed, verbatim, and how many more there are.

    A line an earlier section quoted, as seen names, is not quoted again:
    one note per such section, where its first line was, counts them. seen
    gains the lines quoted here.
    """
    shown: list[str] = []
    repeated: Counter[str] = Counter()
    at: dict[str, int] = {}
    ours: dict[str, str] = {}
    for line in map(verbatim, rows[:CUT]):
        if (first := seen.get(line)) is None:
            shown.append(line)
            ours.setdefault(line, name)
            continue
        if first not in at:
            at[first] = len(shown)
            shown.append("")
        repeated[first] += 1
    for first, count in repeated.items():
        shown[at[first]] = prose(
            f"[{plural(count, 'line')} as quoted above for {first}]"
        )
    if len(rows) > CUT:
        shown.append(f"[{len(rows) - CUT} more lines]")
    seen.update(ours)
    return "\n".join(shown or ["[The record holds no output.]"])


def report_head(
    page: Page, key: str, record: Record, link: str | None, rerun: Sequence[str]
) -> list[str]:
    """Whose a section is, how it stands, where, and the commands that rerun it.

    rerun is the producer's task, which runs the record's command. The tools
    follow, each as named and with its build.
    """
    comparison = page.comparisons[key]
    head = [RULE, prose(f"{key}, {report_name(page.tree)}")]
    head += [prose(", ".join([comparison.label, *comparison.notes]))]
    head += [*filter(None, [link]), *rerun]
    if rerun:
        head.append("The task runs:")
    head.append("$ " + verbatim(record.command_line))
    tools = ", ".join(f"{tool.named} ({tool.build})" for tool in record.tools)
    head.append(prose(f"Tools: {tools}"))
    if comparison.tools:
        head.append(prose(f"{TOOLS_THAT_DIFFER} {tools_said(comparison.tools)}"))
    return head


def by_suite(page: Page) -> list[str]:
    """The keys a build's page compares, by tool in the order suites() gives."""
    order = suites(page)
    return sorted(page.comparisons, key=lambda key: order.index(suite_of(key)))


def page_address(page: Page, address: str | None) -> str | None:
    return public(address, *page.tree.parts, "index.html") if address else None


def report_sections(
    page: Page,
    address: str | None,
    seen: dict[str, str],
    reruns: Sequence[Rerun],
    message_id: str,
) -> list[str]:
    """A section per record a build failed in, by a group of FAILING.

    They come by tool in the order of the build's page. Its anchor is that
    page's, which anchors() keeps by the keys alone. seen is as quoted()
    keeps it.
    """
    ids = anchors(page.comparisons)
    at = page_address(page, address)
    sections: list[str] = []
    for key in by_suite(page):
        comparison = page.comparisons[key]
        record = page.tree.records.get(key)
        if comparison.change not in FAILING or not isinstance(record, Record):
            continue
        link = f"{at}#{ids[key]}" if at else None
        values = fields(page.tree, key, record, message_id)
        rerun = task(reruns, key, values, record.env)
        head = report_head(page, key, record, link, rerun)
        rows = printed(comparison, record)
        name = f"{key}, {report_name(page.tree)}"
        sections.append("\n".join(head) + "\n\n" + quoted(rows, seen, name))
    return sections


def report_others(page: Page, address: str | None) -> str | None:
    """Every other finding of a build by its key, under its group of FINDINGS.

    Each links to its anchor on the build's page where address is given.
    None when the build has no such finding.
    """
    ids = anchors(page.comparisons)
    at = page_address(page, address)
    keys = by_suite(page)
    groups: list[str] = []
    for changes, kind, meaning in FINDINGS:
        found = [key for key in keys if page.comparisons[key].change in changes]
        if kind == "fail" or not found:
            continue
        rows = [f"{len(found)} {meaning}:"]
        for key in found:
            rows.append(prose(key, "  "))
            if at:
                rows.append(f"    {at}#{ids[key]}")
        groups.append("\n".join(rows))
    if not groups:
        return None
    head = prose(f"Other findings, {report_name(page.tree)}")
    return f"{RULE}\n{head}\n\n" + "\n\n".join(groups)


def report(overview: Overview, series: Series, address: str | None = None) -> str:
    """A series' report: a reply to its thread with what it found.

    It depends on the records and address alone, so a rerender is identical;
    without address it links nothing.
    """
    message_id = reply_id(overview, series)
    count = len(series.commits)
    patches = f"{count} patch{'' if count == 1 else 'es'}"
    base = series.base_name
    if not DESCRIBED.search(base):
        base += f" ({series.base[:12]})"
    names = sorted({producer.name for producer in ran_by(overview)})
    by = " and ".join(names) or "A producer"
    said = [
        prose(
            f"{by} built this series of {patches} on {base} and ran the"
            " same builds and checks on the base. Findings by build, set"
            " against the base:"
        ),
        "\n".join(map(build_summary, overview.builds)),
    ]
    if address:
        said.append("Full results:\n" + public(address, *overview.parts, "index.html"))
    reruns = reruns_of(overview)
    if reruns:
        said.append(checkout(overview))
    said += report_tree(overview, series, message_id, reruns)
    if builds := report_builds(overview, address, reruns):
        said.append(builds)
    seen: dict[str, str] = {}
    for page in overview.builds:
        said += report_sections(page, address, seen, reruns, message_id)
    said += filter(None, (report_others(page, address) for page in overview.builds))
    headers = report_headers(title_of(overview.cover, series), message_id)
    return headers + "\n" + "\n\n".join([*said, SIGNATURE]) + "\n"


# Write: the only part that touches the output directory.


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", errors="backslashreplace")


# Marks a site render wrote, which a later render may replace.
MARK = ".render"


def refusal(records: Path, output: Path) -> str | None:
    """Why render will not write into output, or None."""
    if output.resolve().is_relative_to(records.resolve()):
        return f"--output {output} is inside --records {records}"
    if output.is_symlink() or (output.exists() and not output.is_dir()):
        return f"--output {output} is not a directory"
    if output.exists() and any(output.iterdir()) and not (output / MARK).is_file():
        return f"--output {output} is not empty and holds no site render wrote"
    return None


def replace(staging: Path, output: Path) -> None:
    """Put staging at output, in place of an empty dir or render's own site."""
    if not output.exists():
        staging.rename(output)
        return
    old = staging.with_name(staging.name + ".old")
    output.rename(old)
    staging.rename(output)
    shutil.rmtree(old)


# The listing: a project's series as lines of text, for a terminal or a pipe.
LISTED = ("STATE", "DATE", "PATCHES", "MESSAGE-ID", "SUBJECT")


def plain(text: str) -> str:
    """A recorded string less the characters that steer a terminal."""
    # Every control and format character, a tab and a line's end with them.
    return "".join(c for c in text if unicodedata.category(c)[0] != "C")


def day_of(cover: Cover | Unreadable | None) -> str:
    when = posted(cover)
    return when.astimezone(UTC).strftime("%Y-%m-%d") if when else ""


def applied_state(overview: Overview) -> str:
    """What its findings lines count, summed over its builds and their groups.

    Then how many of them the series introduced, and how many are unstable:
    a line has no room for each.
    """
    found = [c for page in overview.builds for c in page.comparisons.values()]
    counts = findings_of(found)
    total = sum(count for _, count, _ in counts)
    said = [plural(len(found), "record"), plural(total, "finding")]
    named = {FINDINGS[0][2], Change.UNSTABLE.value}
    said += [f"{count} {meaning}" for _, count, meaning in counts if meaning in named]
    return ", ".join(said)


def listing(site: Site) -> list[tuple[str, ...]]:
    """The series of site, a project's, in its index's order: each line's fields."""
    found: list[tuple[Order, tuple[str, ...]]] = []
    for overview in site.overviews:
        if series := overview.series:
            cover = overview.cover
            when = recorded_when(page.tree for page in overview.builds)
            fields = (applied_state(overview), day_of(cover), str(len(series.commits)))
            fields += (series.message_id, index_title(cover, series))
            found.append((row_order(cover, when, overview.parts), fields))
    for item in site.unapplied:
        cover = item.cover
        patches = str(cover.patches) if isinstance(cover, Cover) else ""
        fields = (state_of(item)[1], day_of(cover), patches, item.name)
        when = item.recorded.when if item.recorded else None
        fields += (unapplied_title(item),)
        found.append((row_order(cover, when, item.parts), fields))
    rows = [fields for _, fields in sorted(found, key=lambda pair: pair[0])]
    return [tuple(plain(field) or "-" for field in fields) for fields in rows]


def list_text(rows: Sequence[tuple[str, ...]], *, aligned: bool) -> str:
    """The listing under its header: in columns, or its fields apart by tabs."""
    table = [LISTED, *rows]
    if not aligned:
        return "".join("\t".join(row) + "\n" for row in table)
    # The subject comes last and takes what a line has left.
    widths = [max(map(len, column)) for column in zip(*table, strict=True)][:-1]
    return "".join(
        "  ".join([*(f.ljust(w) for f, w in zip(row, widths, strict=False)), row[-1]])
        + "\n"
        for row in table
    )


def print_list(site: Site, project: str | None) -> None:
    """Print the series of a project of site, by default the root pages'."""
    parts = project_sites(site)
    # The root pages are those of the project whose listings take no prefix.
    chosen = [p for p in parts if (p.project == project if project else not p.page(""))]
    if not chosen:
        raise RenderError(f"--project {project} has no record")
    text = list_text(listing(chosen[0]), aligned=sys.stdout.isatty())
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except BrokenPipeError:
        # A pager that quit reads no more: leave nothing for exit to flush.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


STUDY_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
STUDY_BUILD_PARTS = 3
STUDY_MIN_RUNS = 2


def _parse_study_run(raw: object) -> StudyRun | None:
    if not isinstance(raw, dict):
        return None
    obj = cast("dict[str, object]", raw)
    req = [obj.get(k) for k in ("label", "project", "commit", "build", "record")]
    if not all(isinstance(v, str) and v.strip() for v in req):
        return None
    label, project, commit, build, record = cast("list[str]", req)
    parts = build.split("/")
    if len(parts) != STUDY_BUILD_PARTS or any(not p.strip() for p in parts):
        return None
    anchor = obj.get("anchor")
    shape = obj.get("shape")
    if anchor is not None and (not isinstance(anchor, str) or not anchor.strip()):
        return None
    if shape is not None and (not isinstance(shape, str) or not shape.strip()):
        return None
    return StudyRun(
        label=label.strip(),
        project=project.strip(),
        commit=commit.strip(),
        build=build.strip(),
        record=record.strip(),
        anchor=anchor.strip() if isinstance(anchor, str) else None,
        shape=shape.strip() if isinstance(shape, str) else None,
    )


def _parse_study_runs(raw_runs: object) -> tuple[StudyRun, ...] | None:
    if not isinstance(raw_runs, list):
        return None
    parsed_runs: list[StudyRun] = []
    for item in cast("list[object]", raw_runs):
        parsed = _parse_study_run(item)
        if parsed is None:
            return None
        parsed_runs.append(parsed)
    return tuple(parsed_runs) if len(parsed_runs) >= STUDY_MIN_RUNS else None


def _load_one_study(path: Path) -> Study | None:
    slug = path.stem
    if slug == "index" or not STUDY_SLUG.fullmatch(slug):
        return None
    try:
        raw_data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(raw_data, dict):
        return None
    data = cast("dict[str, object]", raw_data)
    title = data.get("title")
    runs = _parse_study_runs(data.get("runs"))
    if not isinstance(title, str) or not title.strip() or runs is None:
        return None
    summary = data.get("summary")
    summary_text = summary.strip() if isinstance(summary, str) else ""
    raw_base = data.get("baseline", 0)
    baseline = (
        raw_base
        if isinstance(raw_base, int)
        and not isinstance(raw_base, bool)
        and 0 <= raw_base < len(runs)
        else 0
    )
    raw_metrics = data.get("metrics")
    metrics = (
        tuple(
            m.strip()
            for m in cast("list[object]", raw_metrics)
            if isinstance(m, str) and m.strip()
        )
        if isinstance(raw_metrics, list)
        else ()
    )
    raw_histograms = data.get("histograms")
    histograms = (
        tuple(
            h.strip()
            for h in cast("list[object]", raw_histograms)
            if isinstance(h, str) and h.strip()
        )
        if isinstance(raw_histograms, list)
        else ()
    )
    md_path = path.with_suffix(".md")
    report_text = ""
    if md_path.is_file() and regular(md_path):
        report_text = md_path.read_text("utf-8", errors="replace")
    return Study(
        slug=slug,
        title=title.strip(),
        summary=summary_text,
        baseline=baseline,
        metrics=metrics,
        runs=runs,
        report=report_text,
        histograms=histograms,
    )


def load_studies(records: Path) -> tuple[Study, ...]:
    """Load saved N-way comparison studies from comparisons/*.json."""
    directory = inside(records, COMPARISONS)
    if directory is None or not directory.is_dir():
        return ()
    found: list[Study] = []
    for path in sorted(directory.iterdir()):
        if path.suffix != ".json" or not regular(path):
            continue
        if (study := _load_one_study(path)) is not None:
            found.append(study)
    return tuple(found)


def _page_index(site: Site) -> dict[tuple[str, str, str], Page]:
    index: dict[tuple[str, str, str], Page] = {}
    for overview in site.overviews:
        for build in overview.builds:
            tree = build.tree
            if tree.build is not None:
                build_str = "/".join(tree.build.parts)
                index[(tree.project, tree.commit, build_str)] = build
    return index


def _pick_slice(
    page: Page,
    spec: StudyRun,
    base_anchor: str,
) -> tuple[str, Record] | None:
    several = measured_entries(page.tree, spec.record)
    if several:
        pairs = [(entry_anchor(base_anchor, several, e), e) for e in several]
    else:
        latest = page.tree.records.get(spec.record)
        pairs = [(base_anchor, latest)] if isinstance(latest, Record) else []
    if not pairs:
        return None
    if spec.anchor:
        for aid, entry in pairs:
            if aid == spec.anchor:
                return aid, entry
        return None
    if spec.shape:
        want = spec.shape.rpartition(":")[2]
        for aid, entry in pairs:
            if entry.shape and entry.shape.rpartition(":")[2].startswith(want):
                return aid, entry
        return None
    return pairs[0]


def resolve_study(
    study: Study,
    pages: Mapping[tuple[str, str, str], Page],
) -> list[ResolvedRun]:
    """Resolve a study's runs against the loaded site's build pages."""
    resolved: list[ResolvedRun] = []
    anchor_cache: dict[tuple[str, ...], dict[str, str]] = {}
    for idx, spec in enumerate(study.runs):
        page = pages.get((spec.project, spec.commit, spec.build))
        if page is None:
            continue
        tree = page.tree
        if tree.parts not in anchor_cache:
            keys = list(page.comparisons if page.series else tree.records)
            cur = page
            keys.sort(key=lambda k, p=cur: not prominent(p, k))
            anchor_cache[tree.parts] = anchors(keys)
        base_anchor = anchor_cache[tree.parts].get(spec.record)
        if not base_anchor:
            continue
        picked = _pick_slice(page, spec, base_anchor)
        if picked is None:
            continue
        aid, entry = picked
        job = tree.jobs.get(entry.job, "") if entry.job else ""
        model, _ = job_model(job)
        path = "/".join(quote(p, safe="") for p in (*tree.parts, "index.html"))
        resolved.append(
            ResolvedRun(
                index=idx,
                spec=spec,
                page=page,
                key=spec.record,
                anchor=aid,
                entry=entry,
                path=path,
                config=_compare_config(page, entry, model),
                metrics=_compare_metrics(entry),
            )
        )
    return resolved


def _study_delta_html(
    base_m: Mapping[str, object] | None,
    cur_m: Mapping[str, object] | None,
) -> str:
    if not base_m or not cur_m:
        return ""
    bv = base_m.get("value")
    cv = cur_m.get("value")
    if not isinstance(bv, int | float) or not isinstance(cv, int | float):
        return ""
    diff = float(cv) - float(bv)
    if diff == 0:
        return '<span class="study-delta muted">0%</span>'
    if bv == 0:
        return ""
    pct = (diff / abs(float(bv))) * 100.0
    sign = "+" if pct > 0 else ""
    better = cur_m.get("better") or base_m.get("better")
    cls = "muted"
    if better == "higher":
        cls = "cmp-good" if diff > 0 else "cmp-bad"
    elif better == "lower":
        cls = "cmp-good" if diff < 0 else "cmp-bad"
    return f'<span class="study-delta {cls}">{sign}{pct:.1f}%</span>'


def _study_metric_cell(
    m: Mapping[str, object] | None,
    base_m: Mapping[str, object] | None,
    *,
    is_base: bool,
) -> str:
    if not m or not isinstance(val := m.get("value"), int | float):
        return '<td class="muted">—</td>'
    raw_unit = m.get("unit")
    unit = raw_unit if isinstance(raw_unit, str) else ""
    text = escape(metric_text(float(val), unit))
    delta = "" if is_base else _study_delta_html(base_m, m)
    return f"<td>{text}{delta}</td>"


def _study_metrics_table(
    title: str,
    names: Sequence[str],
    resolved: Sequence[ResolvedRun],
    base_idx: int,
    *,
    collapsible: bool = False,
) -> str:
    if not names:
        return ""
    base = resolved[base_idx]
    base_tag = ' <span class="muted">(baseline)</span>'
    headers = "".join(
        f"<th>{escape(r.spec.label)}{base_tag if i == base_idx else ''}</th>"
        for i, r in enumerate(resolved)
    )
    rows: list[str] = []
    for name in names:
        unit = ""
        for r in resolved:
            m = r.metrics.get(name)
            if m and isinstance(u := m.get("unit"), str) and u:
                unit = u
                break
        label = f"{escape(name)} ({escape(unit)})" if unit else escape(name)
        base_m = base.metrics.get(name)
        cells = "".join(
            _study_metric_cell(r.metrics.get(name), base_m, is_base=(i == base_idx))
            for i, r in enumerate(resolved)
        )
        rows.append(f'<tr><td class="mono">{label}</td>{cells}</tr>')
    table = (
        '<div class="scroll"><table class="study-matrix">'
        f"<thead><tr><th>Metric</th>{headers}</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )
    if collapsible:
        return (
            '<details class="cmp-details">'
            f"<summary>{escape(title)} ({len(names)})</summary>{table}</details>"
        )
    return f"<section><h2>{escape(title)} ({len(names)})</h2>{table}</section>"


def _study_config_diff_html(
    resolved: Sequence[ResolvedRun],
    base_idx: int,
) -> str:
    all_keys: list[str] = []
    seen: set[str] = set()
    for r in resolved:
        for k in r.config:
            if k not in seen:
                seen.add(k)
                all_keys.append(k)
    varying = [k for k in all_keys if len({r.config.get(k, "") for r in resolved}) > 1]
    if not varying:
        return ""
    headers = "".join(
        f"<th>{escape(r.spec.label)}{' (baseline)' if i == base_idx else ''}</th>"
        for i, r in enumerate(resolved)
    )
    rows: list[str] = []
    for k in varying:
        cells = "".join(
            f'<td class="mono">{escape(r.config.get(k, "—") or "—")}</td>'
            for r in resolved
        )
        rows.append(f'<tr><td class="mono">{escape(k)}</td>{cells}</tr>')
    table = (
        '<div class="scroll"><table class="cmp-table">'
        f"<thead><tr><th>Field</th>{headers}</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )
    return (
        '<details class="cmp-details" open>'
        f"<summary>What varies across runs ({len(varying)} fields)</summary>"
        f"{table}</details>"
    )


def _study_run_cards_html(
    resolved: Sequence[ResolvedRun],
    base_idx: int,
    root: str,
) -> str:
    base = resolved[base_idx]
    cross_base = quote(f"/{base.path}#{base.anchor}", safe="")
    local_base = quote(base.anchor, safe="")
    cards: list[str] = []
    for i, r in enumerate(resolved):
        tag = "Baseline" if i == base_idx else f"#{i + 1}"
        status = r.config.get("status", "")
        kind = (
            "pass"
            if status == "pass"
            else "fail" if status in ("fail", "error") else "skip"
        )
        badge = f'<span class="badge {kind}">{escape(status)}</span>' if status else ""
        took = lasting_html(r.entry.seconds)
        took_html = f'<span class="muted">{took}</span>' if took else ""
        href = escape(f"{root}{r.path}#{r.anchor}")
        page_label = escape(
            f"{r.page.tree.project}/{r.page.tree.commit}/{r.page.tree.named}"
        )
        actions = f'<a href="{href}">Open run</a>'
        if i != base_idx:
            base_spec = local_base if r.path == base.path else cross_base
            cmp_spec = quote(r.anchor, safe="")
            cmp_href = escape(f"{root}{r.path}?compare={base_spec},{cmp_spec}")
            actions += f' · <a href="{cmp_href}">Compare with baseline</a>'
        cards.append(
            '<div class="cmp-card">'
            f'<div class="cmp-card-top"><span class="cmp-tag">{escape(tag)}</span>'
            f"{badge}{took_html}</div>"
            f'<div class="cmp-card-title-row">'
            f'<a class="mono cmp-card-title" href="{href}">'
            f"{escape(r.spec.label)}</a></div>"
            f'<div class="mono cmp-card-sub">{page_label}</div>'
            f'<div class="study-card-actions">{actions}</div>'
            "</div>"
        )
    return f'<div class="study-runs">{"".join(cards)}</div>'


STUDY_HIST_WIDTH = 1000.0
STUDY_HIST_HEIGHT = 18
STUDY_HIST_COLORS = 8


def _study_hist_attrs(index: int) -> str:
    """Palette index and secondary tier attributes for a histogram bucket."""
    tier = min(index // STUDY_HIST_COLORS, 2)
    tier_attr = f' data-hist-tier="{tier}"' if tier else ""
    return f'data-mon-i="{index % STUDY_HIST_COLORS}"{tier_attr}'


def _study_hist_units(
    name: str,
    per_run: Sequence[Mapping[tuple[str, str], Counter[Bucket]]],
) -> list[str]:
    """Distinct units for histogram name across runs, in order of appearance."""
    units: list[str] = []
    seen: set[str] = set()
    for found in per_run:
        for hname, hunit in found:
            if hname == name and hunit not in seen:
                seen.add(hunit)
                units.append(hunit)
    return units


def _study_hist_collect(
    name: str,
    unit: str,
    per_run: Sequence[Mapping[tuple[str, str], Counter[Bucket]]],
) -> tuple[list[Counter[Bucket] | None], list[Bucket]]:
    """Collect positive bucket counts per run and sorted union of buckets."""
    run_counts: list[Counter[Bucket] | None] = []
    all_buckets: set[Bucket] = set()
    key = (name, unit)
    for found in per_run:
        raw = found.get(key)
        if raw is None:
            run_counts.append(None)
            continue
        pos = Counter({b: c for b, c in raw.items() if c > 0})
        run_counts.append(pos)
        all_buckets.update(pos)
    ordered = sorted(
        all_buckets,
        key=lambda b: (b[0], b[1] is not None, b[1] if b[1] is not None else 0),
    )
    return run_counts, ordered


def _study_hist_bars_html(
    run_labels: Sequence[str],
    run_counts: Sequence[Counter[Bucket] | None],
    ordered: Sequence[Bucket],
    labels: Mapping[Bucket, str],
) -> str:
    """Render CSP-safe 100%-stacked SVG bars for every run of a histogram."""
    rows: list[str] = []
    for display, counts in zip(run_labels, run_counts, strict=True):
        total = sum(counts.values()) if counts is not None else 0
        rects: list[str] = []
        if counts is not None and total > 0:
            x = 0.0
            for i, b in enumerate(ordered):
                if (c := counts[b]) <= 0:
                    continue
                w = STUDY_HIST_WIDTH * c / total
                pct = f"{100.0 * c / total:.1f}%"
                share = "<0.1%" if pct == "0.0%" else pct
                tip = f"{display}: {labels[b]} — {c:,} ({share})"
                rects.append(
                    f'<rect class="study-hist-seg" {_study_hist_attrs(i)}'
                    f' x="{x:.3f}" width="{w:.3f}" height="{STUDY_HIST_HEIGHT}">'
                    f"<title>{escape(tip)}</title></rect>"
                )
                x += w
        aria = (
            f"{display}: no data" if counts is None else f"{display}: {total:,} samples"
        )
        total_html = (
            '<div class="study-hist-total muted">—</div>'
            if counts is None
            else f'<div class="study-hist-total">{total:,}</div>'
        )
        rows.append(
            f'<div class="study-hist-label" title="{escape(display)}">'
            f"{escape(display)}</div>"
            f'<svg class="study-hist-bar" viewBox="0 0 {int(STUDY_HIST_WIDTH)}'
            f' {STUDY_HIST_HEIGHT}" preserveAspectRatio="none" role="img"'
            f' aria-label="{escape(aria)}">{"".join(rects)}</svg>'
            f"{total_html}"
        )
    return f'<div class="study-hist-rows">{"".join(rows)}</div>'


def _study_hist_table_html(
    run_labels: Sequence[str],
    run_counts: Sequence[Counter[Bucket] | None],
    ordered: Sequence[Bucket],
    labels: Mapping[Bucket, str],
    unit: str,
) -> str:
    """Render collapsible lazy-hydrated exact bucket-counts table."""
    th = "".join(f"<th>{escape(display)}</th>" for display in run_labels)
    trows: list[str] = []
    for b in ordered:
        exact = f"{bucket_text(b[0], b[1], '')} {unit}"
        title = f' title="{escape(exact)}"' if unit in SCALED else ""
        cells: list[str] = []
        for counts in run_counts:
            if counts is None:
                cells.append('<td class="num muted">—</td>')
            elif (c := counts[b]) > 0:
                cells.append(f'<td class="num">{c:,}</td>')
            else:
                cells.append('<td class="num muted">0</td>')
        trows.append(f"<tr><td{title}>{escape(labels[b])}</td>{''.join(cells)}</tr>")
    return (
        '<details class="cmp-details">'
        '<summary class="text-muted-sm">Exact bucket counts</summary>'
        '<template><div class="scroll"><table class="study-matrix"><thead>'
        f"<tr><th>Bucket</th>{th}</tr></thead>"
        f"<tbody>{''.join(trows)}</tbody></table></div></template></details>"
    )


def _study_one_histogram_html(
    name: str,
    unit: str,
    run_labels: Sequence[str],
    per_run: Sequence[Mapping[tuple[str, str], Counter[Bucket]]],
) -> str:
    """Render one multi-run 100%-stacked comparison histogram and counts table."""
    run_counts, ordered = _study_hist_collect(name, unit, per_run)
    if not ordered:
        return ""
    labels = {b: bucket_text(b[0], b[1], unit) for b in ordered}
    legend = "".join(
        '<span class="study-hist-leg">'
        f'<span class="study-hist-swatch" {_study_hist_attrs(i)}'
        f' aria-hidden="true"></span>{escape(labels[b])}</span>'
        for i, b in enumerate(ordered)
    )
    bars = _study_hist_bars_html(run_labels, run_counts, ordered, labels)
    table = _study_hist_table_html(run_labels, run_counts, ordered, labels, unit)
    title = f"{name} ({unit})" if unit else name
    return (
        '<div class="study-hist">'
        f"<h3>{mono(title)}</h3>"
        f'<div class="study-hist-legend">{legend}</div>'
        f"{bars}{table}</div>"
    )


def _study_histograms_html(
    histograms: Sequence[str],
    resolved: Sequence[ResolvedRun],
    base_idx: int,
) -> str:
    """Render multi-run comparison histograms listed in study.histograms."""
    if not histograms:
        return ""
    run_labels = [
        f"{r.spec.label} (baseline)" if i == base_idx else r.spec.label
        for i, r in enumerate(resolved)
    ]
    per_run = [summed(r.entry.invocations) for r in resolved]
    blocks = [
        block
        for name in dict.fromkeys(histograms)
        for unit in _study_hist_units(name, per_run)
        if (block := _study_one_histogram_html(name, unit, run_labels, per_run))
    ]
    if not blocks:
        return ""
    return f"<section><h2>Histograms ({len(blocks)})</h2>{''.join(blocks)}</section>"


def study_page(study: Study, resolved: Sequence[ResolvedRun], footer: str) -> str:
    """Render a static N-way comparison study page at comparisons/<slug>/index.html."""
    root = "../../"
    back = (
        f'<p class="back"><a href="{escape(url(root, COMPARISONS, "index.html"))}">'
        "\N{LEFTWARDS ARROW} Studies</a></p>"
    )
    summary = f'<p class="muted">{escape(study.summary)}</p>' if study.summary else ""
    head = f"<h1>{escape(study.title)}</h1>{summary}"
    if len(resolved) < STUDY_MIN_RUNS:
        body = (
            back
            + head
            + '<p class="note muted">Fewer than two runs of this study were found'
            " in the current records.</p>"
        )
        return html_page(study.title, root, body, footer, scripts=("compare.js",))
    base_idx = next((i for i, r in enumerate(resolved) if r.index == study.baseline), 0)
    cards = _study_run_cards_html(resolved, base_idx, root)
    report_sec = report_html(study.report, scoped=False) if study.report else ""
    cfg_diff = _study_config_diff_html(resolved, base_idx)

    all_metrics: list[str] = []
    seen_m: set[str] = set()
    for r in resolved:
        for k in r.metrics:
            if k not in seen_m:
                seen_m.add(k)
                all_metrics.append(k)
    key_metrics = list(dict.fromkeys(m for m in study.metrics if m in seen_m))
    suite_metrics = [
        m for m in all_metrics if metric_monitor(m) is None and m not in key_metrics
    ]
    mon_metrics = [
        m for m in all_metrics if metric_monitor(m) is not None and m not in key_metrics
    ]
    hist_sec = _study_histograms_html(study.histograms, resolved, base_idx)
    tables = (
        _study_metrics_table("Key metrics", key_metrics, resolved, base_idx)
        + hist_sec
        + _study_metrics_table("Suite metrics", suite_metrics, resolved, base_idx)
        + _study_metrics_table(
            "Monitor metrics", mon_metrics, resolved, base_idx, collapsible=True
        )
    )
    body = back + head + cards + report_sec + cfg_diff + tables
    return html_page(study.title, root, body, footer, scripts=("compare.js",))


def studies_index_page(
    site: Site,
    resolved_map: Mapping[str, Sequence[ResolvedRun]],
) -> str:
    """Render comparisons/index.html listing all saved comparison studies."""
    root = "../"
    back = (
        f'<p class="back"><a href="{escape(url(root, "index.html"))}">'
        f"\N{LEFTWARDS ARROW} {NAME}</a></p>"
    )
    items: list[str] = []
    for study in site.studies:
        runs = resolved_map.get(study.slug, ())
        href = escape(url("", study.slug, "index.html"))
        labels = " · ".join(escape(r.spec.label) for r in runs)
        summary = (
            f'<p class="muted">{escape(study.summary)}</p>' if study.summary else ""
        )
        noun = "run" if len(runs) == 1 else "runs"
        items.append(
            '<li class="study-item">'
            f'<div class="study-item-head">'
            f'<a class="study-item-title" href="{href}">{escape(study.title)}</a>'
            f'<span class="chip">{len(runs)} {noun}</span></div>'
            f"{summary}"
            f'<div class="mono cmp-card-sub">{labels}</div>'
            "</li>"
        )
    listing = (
        f'<ul class="study-list">{"".join(items)}</ul>'
        if items
        else '<p class="note muted">No comparison studies recorded.</p>'
    )
    body = f"{back}<h1>Comparison studies</h1>{listing}"
    return html_page(
        "Comparison studies", root, body, site.footer, scripts=("compare.js",)
    )


def load_site(
    records: Path,
    epoch: int | None = None,
    revision: str | None = None,
    address: str | None = None,
) -> Site:
    """Everything the records hold, or RenderError of a tree no site can show."""
    git = git_of(records)
    history = history_of(git, records) if git else {}
    trees = fold_earlier(load(records, history))
    unapplied = load_unapplied(records, history, trees)
    named = {tree.project for tree in trees} | {item.project for item in unapplied}
    if clash := sorted(n for n in named if own_file(n, named)):
        raise RenderError(f"a project named {clash[0]} would overwrite the site's own")
    if clash := sorted({t.parts[2] for t in trees} & {"index.html", REPORT}):
        raise RenderError(f"a build under {clash[0]} would overwrite its commit's")
    return Site(
        overviews_of(pages_of(trees)),
        unapplied,
        footer_text(head_of(git, records) if git else None, epoch),
        dated=git is not None,
        revision=revision,
        address=address,
        studies=load_studies(records),
    )


def make_site(
    records: Path,
    output: Path,
    epoch: int | None = None,
    revision: str | None = None,
    address: str | None = None,
) -> None:
    """Write the site into output; on RenderError, nothing is written."""
    if reason := refusal(records, output):
        raise RenderError(reason)
    site = load_site(records, epoch, revision, address)
    parent = output.absolute().parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=parent))
    try:
        write_site(staging, site)
        replace(staging, output)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def write_site(output: Path, site: Site) -> None:
    """Write every page of the site into output, project by project."""
    write(output / MARK, "A site render wrote; the next render replaces it.\n")
    write(output / "style.css", STYLE)
    write(output / "theme.js", THEME)
    write(output / "search.js", SEARCH)
    write(output / "settings.js", SETTINGS)
    write(output / "stats.js", STATS)
    write(output / "compare.js", COMPARE)
    pages = _page_index(site)
    resolved_map: dict[str, list[ResolvedRun]] = {}
    by_page: dict[tuple[str, ...], dict[str, list[Study]]] = {}
    for study in site.studies:
        runs = resolve_study(study, pages)
        resolved_map[study.slug] = runs
        for r in runs:
            page_map = by_page.setdefault(r.page.tree.parts, {})
            dest = page_map.setdefault(r.anchor, [])
            if study not in dest:
                dest.append(study)
    if site.studies:
        write(
            output / COMPARISONS / "index.html",
            studies_index_page(site, resolved_map),
        )
        for study in site.studies:
            write(
                output / COMPARISONS / study.slug / "index.html",
                study_page(study, resolved_map.get(study.slug, ()), site.footer),
            )
    for part in project_sites(site):
        for name, page in index_pages(part).items():
            write(output / part.page(name), page)
        write_project(output, part, by_page)


def write_project(
    output: Path,
    site: Site,
    studies_by_page: (
        Mapping[tuple[str, ...], Mapping[str, Sequence[Study]]] | None
    ) = None,
) -> None:
    """Write the pages of each commit and series of site, a project's."""
    by_parts, footer, versions = site.by_parts, site.footer, site.versions
    for item in site.unapplied:
        out = output.joinpath(*item.parts)
        marks = Marks(versions.get(item.parts, ()))
        write(out / "index.html", unapplied_page(item, marks, site))
        if isinstance(item.record, Record) and whole_output(item.record):
            write(out.joinpath(*output_file(item.key)), item.record.output)
    for overview in site.overviews:
        series = overview.series
        base = by_parts.get((overview.project, series.base_name)) if series else None
        marks = Marks(versions.get(overview.parts, ()))
        page = overview_page(overview, base, marks, site)
        write(output.joinpath(*overview.parts, "index.html"), page)
        if series:
            text = report(overview, series, site.address)
            write(output.joinpath(*overview.parts, REPORT), text)
        for build in overview.builds:
            tree = build.tree
            out = output.joinpath(*tree.parts)
            run_studies = studies_by_page.get(tree.parts) if studies_by_page else None
            write(out / "index.html", tree_page(build, footer, run_studies))
            if tree.config is not None:
                (out / CONFIG).write_bytes(tree.config)
            for key, entry in tree.records.items():
                if isinstance(entry, Record) and whole_output(entry):
                    write(out.joinpath(*output_file(key)), entry.output)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="render",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--records", type=Path, required=True, metavar="DIR")
    parser.add_argument("--output", type=Path, metavar="DIR")
    parser.add_argument(
        "--list", action="store_true", help="print a project's series and write no site"
    )
    parser.add_argument(
        "--project", metavar="NAME", help="the project --list prints the series of"
    )
    parser.add_argument(
        "--revision", metavar="REV", help="the revision of render the site names"
    )
    parser.add_argument(
        "--url", metavar="URL", help="the site's public address, which reports link"
    )
    args = parser.parse_args()
    records: Path = args.records
    output: Path | None = args.output
    if args.list == (output is not None):
        parser.error("give --output, for a site, or --list, and not both")
    address: str | None = args.url
    if address is not None and web_link(address) is None:
        parser.error(f"--url {address} is not an http or https URL")
    if not records.is_dir():
        parser.error(f"--records {records} is not a directory")
    epoch = os.environ.get("SOURCE_DATE_EPOCH") or None
    if epoch is not None and not (epoch.isascii() and epoch.isdigit()):
        parser.error("SOURCE_DATE_EPOCH is not a whole number of seconds")
    try:
        revision: str | None = args.revision
        if output is None:
            print_list(load_site(records), args.project)
        else:
            make_site(records, output, int(epoch) if epoch else None, revision, address)
    except RenderError as error:
        sys.exit(f"render: {error}")


if __name__ == "__main__":
    main()
