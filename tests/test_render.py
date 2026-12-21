# SPDX-License-Identifier: copyleft-next-0.3.1
"""Tests of render: matching, comparison, loading, escaping and writing."""

import contextlib
import dataclasses
import functools
import hashlib
import io
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from http.client import HTTPConnection
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from itertools import takewhile
from pathlib import Path
from typing import Any, TypedDict, cast
from urllib.parse import unquote, urljoin

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

import render
import series
import test_validate
import validate
from record import PERCENT_APART, SECONDS_ALONE, SECONDS_APART, release_of
from render import Change

FIXTURES = Path(__file__).resolve().parent
LINK = "https://patch.msgid.link/20260101-topic-v1-1-0123456789ab@example.org"
SHA = "0123456789abcdef" * 2 + "01234567"
CHECK = f'<span class="pass" title="{render.CLEAN}">\u2713</span>'
SERIES = render.Series("b" * 40, "v1", (render.Commit("c" * 40, "s", "A B <a@x>"),), ())
# A build as a page's address names it: its configuration, ARCH and
# compiler.
B = "b/x86_64/clang"
TIP = "c" * 40
RANGE = f"{'b' * 40}..{TIP}"
CLANG = {"name": "clang", "version": "21.1.8", "build": "/nix/store/x-clang-21.1.8"}
KBUILD = {"ARCH": "x86_64", "LLVM": "1"}
MACHINE = {"arch": "x86_64", "cpu": "AMD Ryzen 9", "cpus": 32, "memory": 2**37}
PRODUCER = {"name": "kdevops-ng", "version": "30335b9"}
STARTED = "2026-11-10T09:12:03Z"
# The fields record() puts in the invocation, and in the subject.
INVOKED = frozenset(
    {
        "producer",
        "origin",
        "run",
        "started",
        "seconds",
        "machine",
        "resources",
        "server",
        "metrics",
        "histograms",
        "fingerprint",
        "kmsg",
    }
)
SUBJECT = frozenset({"file", "test", "range", "commit"})
# B as an entry names it, and a .config an entry names.
BUILT = {"configuration": ["b"], "arch": "x86_64", "compiler": "clang"}
CONFIGURED = "sha256:" + 64 * "c"
# Where the site links a revision of the producer in PRODUCER.
COMMITS = "https://github.com/linux-kdevops/kdevops-ng/commit/"
# What a report says of CLANG, under the command.
WITH = "Tools: clang 21.1.8 (/nix/store/x-clang-21.1.8)"


def kdevops_ng(version: str) -> dict[str, str]:
    return {"name": "kdevops-ng", "version": version}


def invocation(**extra: object) -> dict[str, object]:
    return {
        "producer": PRODUCER,
        "origin": "lab-a",
        "run": "Gn7rQ4G1Nsn",
        "started": STARTED,
        "seconds": 1,
        "machine": MACHINE,
        **extra,
    }


def entry(
    status: str = "pass", output: object = "", **extra: object
) -> dict[str, object]:
    """An entry of make -s; extra sets its fields, or its invocation's."""
    found: dict[str, object] = {
        "tools": [CLANG],
        "command": "make -s",
        "env": KBUILD,
        "status": status,
        "exit": 0 if status in {"pass", "skip"} else 1,
    }
    if output != "":
        found["output"] = output
    found.update((k, v) for k, v in extra.items() if k not in INVOKED)
    invoked = {k: v for k, v in extra.items() if k in INVOKED}
    return {**found, "invocations": [invocation(**invoked)]}


def record(
    status: str = "pass", output: object = "", **extra: object
) -> dict[str, object]:
    """A record of one entry.

    extra sets its schema, its subject's fields, or its entry's as entry()
    does.
    """
    subject: dict[str, object] = {"project": "linux", "commit": TIP}
    subject.update((k, v) for k, v in extra.items() if k in SUBJECT)
    rest = {k: v for k, v in extra.items() if k not in SUBJECT | {"schema"}}
    return {
        "schema": extra.get("schema", 1),
        "subject": subject,
        "entries": [entry(status, output, **rest)],
    }


def parsed(status: str = "pass", output: str = "") -> render.Record:
    return render.parse_record(record(status, output))


def tree(records: dict[str, render.Entry], commit: str = "c") -> render.Tree:
    return render.Tree("p", commit, as_build(B), records, None, None, None)


def commit(subject: str = "s", author: str = "A <a@x>", **extra: str) -> dict[str, str]:
    return {"commit": TIP, "subject": subject, "author": author, "link": "", **extra}


def series_json(*commits: Mapping[str, str], **extra: object) -> dict[str, object]:
    """A series.json of a series of commits on v1; extra sets its fields."""
    return {
        "schema": 1,
        "commit": TIP,
        "message_id": "",
        "ref": "",
        "trees": [],
        "base": "b" * 40,
        "base_name": "v1",
        "base_trees": [],
        "commits": list(commits),
        "sources": [],
        "docs": [],
        "added": [],
        "lists": [],
        **extra,
    }


COVER = re.compile(
    r'<a class="row-cover" href="[^"]*" tabindex="-1" aria-hidden="true"></a>'
)


def uncovered(html: str) -> str:
    """A page without its row covers, which every cell of a linked row has."""
    return COVER.sub("", html)


def put(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data)
    path.write_text(text, encoding="utf-8")


def build_of(build: str) -> dict[str, object]:
    """A build a page's address names, as an entry names it."""
    configuration, arch, compiler = build.split("/")
    return {
        "configuration": configuration.split("+"),
        "arch": arch,
        "compiler": compiler,
    }


def as_build(build: str) -> render.Build:
    """A build a page's address names, as render holds it."""
    return render.parse_build(build_of(build))


def label(build: str) -> str:
    """A build a page's address names, in the words of a title."""
    return as_build(build).label


def put_built(commit: Path, name: str, data: object, build: str = B) -> None:
    """Write a record under a commit, its entries run in build, after any there.

    What is no record is written as it is.
    """
    file = commit / name
    if not isinstance(data, dict):
        put(file, data)
        return
    data = cast("dict[str, object]", data)
    entries = [
        {**entry, "build": build_of(build)}
        for entry in cast("list[dict[str, object]]", data["entries"])
    ]
    if file.is_file():
        entries = [*json.loads(file.read_text(encoding="utf-8"))["entries"], *entries]
    put(file, {**data, "entries": entries})


# The day the tests' series were posted, which a series' Message-ID and the
# commit it became lie under (format/README.md, "Record paths").
DAY = ("2026", "11", "15")


def dated(records: Path, project: str, name: str) -> Path:
    """The directory of a series under DAY: its Message-ID, or its commit."""
    return records.joinpath(project, *DAY, name)


def released(records: Path, project: str, name: str) -> Path:
    """The directory of a commit that lists no commits, under its release."""
    return records.joinpath(project, release_of(name), name)


def applied(records: Path, project: str, message_id: str, name: str) -> Path:
    """The directory of a commit under DAY, in that of the series it came from."""
    if message_id:
        return dated(records, project, message_id) / name
    return dated(records, project, name)


class Positions(unittest.TestCase):
    def test_dropped(self) -> None:
        for line, key in (
            ("fs/a.c:12: warning: x", "fs/a.c: warning: x"),
            ("fs/a.c:12:5: warning: x", "fs/a.c: warning: x"),
            ("./fs/a.c:12:3-5: WARNING x", "./fs/a.c: WARNING x"),
            (
                "[../scripts/Makefile.build:291: a.o] Error 1",
                "[../scripts/Makefile.build: a.o] Error 1",
            ),
            ("  162 | int f(void)", "| int f(void)"),
        ):
            with self.subTest(line=line):
                self.assertEqual(render.unplaced(line), key)

    def test_addresses_and_store_hashes(self) -> None:
        base = "0xffffffff8171a6f0 mas_wr_store_entry [vmlinux]:\t3760"
        series = "0xffffffff8171a830 mas_wr_store_entry [vmlinux]:\t3760"
        self.assertEqual(render.unplaced(base), render.unplaced(series))
        fragment = "-kfragments/kernel/configs/storage/block-test-devices.config:"
        old = f"by fragment /nix/store/8bixzqcfb7xjrh5crs6r5dnnnsn8npzl{fragment}"
        new = f"by fragment /nix/store/2hb0wngbqg7mzjhmpllsf2snxd5dsnz0{fragment}"
        self.assertEqual(render.unplaced(old), render.unplaced(new))
        self.assertIn("/nix/store/-kfragments/kernel", render.unplaced(old))
        self.assertEqual(
            render.diff_html(render.diff(f"{base}\n{old}\n", f"{series}\n{new}\n")), ""
        )
        self.assertEqual(render.unplaced("mask 0x1234"), "mask 0x1234")

    def test_test_runs(self) -> None:
        base = "[ 6405.509403] XFS (dm-0): log I/O error -5"
        series = "[   12.000001] XFS (dm-0): log I/O error -5"
        self.assertEqual(render.unplaced(base), render.unplaced(series))
        then = "--- tests/generic/794.out\t2026-11-08 14:48:56.194558869 +0000"
        now = "--- tests/generic/794.out\t2026-11-09 05:37:00.864037270 +0000"
        self.assertEqual(render.unplaced(now), "--- tests/generic/794.out")
        self.assertEqual(render.unplaced(then), render.unplaced(now))

    def test_kept(self) -> None:
        for line in ("9d7e163330d8:7: WARNING:X", "      |     ^", "Makefile:12: x"):
            with self.subTest(line=line):
                self.assertEqual(render.unplaced(line), line)


class Added(unittest.TestCase):
    def test_counted(self) -> None:
        self.assertEqual(render.added("A\nA\n", "A\n"), {1})

    def test_positions_aside(self) -> None:
        self.assertEqual(render.added("a.c:5:1: w\n", "a.c:9:3: w\n"), set())

    def test_gutter_aside(self) -> None:
        then = "a.c:162:5: warning: X\n  162 | int f(void)\n      |     ^\n"
        now = "a.c:163:5: warning: X\n  163 | int f(void)\n      |     ^\n"
        self.assertEqual(render.added(now, then), set())

    def test_line_in_prose_aside(self) -> None:
        then = "a.c:4059:3: note: Control jumps to line 4067\n"
        now = "a.c:4082:3: note: Control jumps to line 4090\n"
        self.assertEqual(render.added(now, then), set())

    def test_marks_the_new_occurrence(self) -> None:
        then = "In function f:\nwarning A\n"
        now = then + "In function g:\nwarning A\n"
        self.assertEqual(render.added(now, then), {2, 3})
        self.assertEqual(
            render.diff_html(render.diff(then, now)),
            '<pre><span class="same">In function f:</span>\n'
            '<span class="same">warning A</span>\n'
            '<span class="added">In function g:</span>\n'
            '<span class="added">warning A</span></pre>',
        )

    def test_control_pictures(self) -> None:
        output = "a\rb\x0cc\x7fd\te\x00f\x1b[K\n"
        html = render.output_html(parsed("fail", output), "k.txt")
        self.assertIn("a\u240db\u240cc\u2421d\te\u2400f\u241b[K", html)
        self.assertFalse(set(html) & {chr(c) for c in render.PICTURES})
        self.assertEqual(render.lines(output), [output.removesuffix("\n")])
        self.assertEqual(render.added("a\rb\n", "a\rb\n"), set())
        self.assertEqual(render.added("a\rb\n", "a\u240db\n"), {0})

    def test_split_at_newline_only(self) -> None:
        self.assertEqual(render.lines("50%\r100%\x0cx\n"), ["50%\r100%\x0cx"])
        self.assertEqual(render.lines(""), [])
        self.assertEqual(render.added("a\n", "a"), set())


class Colours(unittest.TestCase):
    def test_b4_marks(self) -> None:
        for sgr, mark, kind in (
            ("32", "\u2713", "pass"),
            ("31", "\u2717", "fail"),
            ("33", "?", "warn"),
            ("90", "\u25cf", "none"),
            ("32", "\u25cf", "pass"),
            ("31", "\u25cf", "fail"),
            ("31;5", "\u25cf", "fail"),
        ):
            with self.subTest(sgr=sgr, mark=mark):
                line = f"  \x1b[{sgr}m{mark}\x1b[0m Signed: DKIM/kernel.org"
                self.assertEqual(
                    render.pictured(line),
                    f'  <span class="{kind}">{mark}</span> Signed: DKIM/kernel.org',
                )

    def test_reset(self) -> None:
        for reset in ("\x1b[0m", "\x1b[m", "\x1b[31;0m", "\x1b[;m"):
            with self.subTest(reset=reset):
                self.assertEqual(
                    render.pictured(f"\x1b[31ma{reset}b"),
                    '<span class="fail">a</span>b',
                )
        self.assertEqual(render.pictured("\x1b[;32ma"), '<span class="pass">a</span>')

    def test_other_codes(self) -> None:
        for line, html in (
            ("\x1b[1ma\x1b[22m", "a"),
            ("\x1b[01;33ma", '<span class="warn">a</span>'),
            ("\x1b[31m\x1b[5ma", '<span class="fail">a</span>'),
            ("\x1b[31ma\x1b[34mb\x1b[39mc", '<span class="fail">a</span>bc'),
            ("\x1b[32ma\x1b[38;5;31mb", '<span class="pass">a</span>b'),
            ("\x1b[48;5;31ma", "a"),
            ("\x1b[32m\x1b[48;5;31ma", '<span class="pass">a</span>'),
        ):
            with self.subTest(line=line):
                self.assertEqual(render.pictured(line), html)

    def test_not_sgr(self) -> None:
        for line, html in (
            ("\x1b[Ka", "\u241b[Ka"),
            ("\x1b]0;t\x07a", "\u241b]0;t\u2407a"),
            ("\x1b[31", "\u241b[31"),
            ("\x1b[3\r1ma", "\u241b[3\u240d1ma"),
            ("\x1b\x1b[31ma", '\u241b<span class="fail">a</span>'),
        ):
            with self.subTest(line=line):
                self.assertEqual(render.pictured(line), html)

    def test_ends_with_its_line(self) -> None:
        html = render.output_html(parsed("fail", "\x1b[31ma\nb\n"), "k.txt")
        self.assertEqual(html, '<pre><span class="fail">a</span>\nb</pre>')
        rows = render.diff("", "\x1b[31ma\nb\n")
        self.assertEqual(
            render.diff_html(rows),
            '<pre><span class="added"><span class="fail">a</span></span>\n'
            '<span class="added">b</span></pre>',
        )

    def test_escaped(self) -> None:
        self.assertEqual(
            render.pictured('<\x1b[31m<a & "b"\r>\x1b[0m&'),
            '&lt;<span class="fail">&lt;a &amp; &quot;b&quot;\u240d&gt;</span>&amp;',
        )

    def test_compared_as_stored(self) -> None:
        green, red = "\x1b[32m\u2713\x1b[0m x\n", "\x1b[31m\u2713\x1b[0m x\n"
        self.assertEqual(render.added(green, red), {0})
        self.assertEqual(render.added("\u2713 x\n", green), {0})
        self.assertEqual(render.added(green, green), set())
        self.assertEqual(
            render.diff(red, green),
            (
                render.Row(render.Mark.GONE, red.removesuffix("\n")),
                render.Row(render.Mark.ADDED, green.removesuffix("\n")),
            ),
        )


class Compare(unittest.TestCase):
    def check(
        self, now: render.Entry | None, then: render.Entry | None, change: Change
    ) -> None:
        self.assertEqual(render.compare_entry(now, then).change, change)

    def test_changes(self) -> None:
        bad = render.Unreadable("p/c/b/x.json", "no exit")
        self.check(parsed("pass"), parsed("pass"), Change.PASSES_ON_BOTH)
        self.check(parsed("pass"), parsed("fail"), Change.FIXED)
        self.check(parsed("fail"), parsed("pass"), Change.INTRODUCED)
        self.check(parsed("fail", "a\nb\n"), parsed("fail", "a\n"), Change.NEW_LINES)
        self.check(parsed("fail", "a\n"), parsed("fail", "a\nb\n"), Change.NOTHING_NEW)
        self.check(parsed("fail"), None, Change.NO_BASE)
        self.check(None, parsed("pass"), Change.NO_SERIES)
        self.check(bad, parsed("pass"), Change.UNREADABLE)
        self.check(parsed("pass"), bad, Change.UNREADABLE_BASE)
        self.check(parsed("skip", "a"), parsed("skip", "b"), Change.SKIPS_ON_BOTH)
        self.check(parsed("skip"), parsed("fail"), Change.SKIPS)
        self.check(parsed("pass"), parsed("skip"), Change.PASSES_BASE_SKIPS)
        self.check(parsed("fail"), parsed("skip"), Change.FAILS_BASE_SKIPS)
        own = render.parse_record(record("fail", "e\nf\n", range=RANGE))
        alone = render.compare_entry(own, None)
        self.assertEqual(
            (alone.change, alone.own, alone.new, alone.gone),
            (Change.INTRODUCED, render.Own.SERIES_ONLY, 0, 0),
        )
        report = render.parse_record(record("pass", "m\n", range=RANGE))
        quiet = render.compare_entry(report, None)
        self.assertEqual(
            (quiet.change, quiet.new, quiet.label),
            (Change.PASSES_ON_BOTH, 0, "series check"),
        )
        added = render.compare_entry(parsed("pass", "w\n"), None, new_file=True)
        self.assertEqual((added.change, added.new), (Change.PASSES_ON_BOTH, 1))
        based = render.compare_entry(own, parsed("fail", "e\nf\n"))
        self.assertEqual((based.change, based.own), (Change.NOTHING_NEW, None))

    def test_error(self) -> None:
        self.check(parsed("error", "oom\n"), parsed("pass"), Change.ERRORS)
        self.check(parsed("error"), parsed("fail", "e\n"), Change.ERRORS)
        self.check(parsed("error"), parsed("skip"), Change.ERRORS)
        self.check(parsed("fail", "e\n"), parsed("error"), Change.BASE_ERRORS)
        self.check(parsed("skip"), parsed("error"), Change.BASE_ERRORS)
        erred = render.compare_entry(parsed("error"), parsed("pass"))
        self.assertEqual(
            (erred.label, erred.kind, erred.new, erred.gone),
            ("error, no verdict", "error", 0, 0),
        )
        self.assertNotIn(Change.ERRORS, render.INTRODUCING)
        self.assertNotIn(Change.BASE_ERRORS, render.INTRODUCING)
        own = render.parse_record(record("error", range=RANGE))
        alone = render.compare_entry(own, None)
        self.assertEqual(
            (alone.change, alone.label, alone.kind),
            (Change.ERRORS, "series check, error, no verdict", "error"),
        )
        added = render.compare_entry(parsed("error"), None, new_file=True)
        self.assertEqual(
            (added.change, added.own), (Change.ERRORS, render.Own.NEW_IN_SERIES)
        )
        self.assertEqual(
            render.verdict(parsed("error")), '<span class="badge error">error</span>'
        )
        self.assertIn(".error { color: var(--status-error); }", render.STYLE)
        with self.assertRaises(render.RecordError) as raised:
            render.parse_record(record("flaky"))
        self.assertEqual(
            str(raised.exception), "entry 1: status is not pass, fail, skip or error"
        )

    def test_union_of_paths(self) -> None:
        series = tree({"make/all": parsed("pass")})
        base = tree({"make/all": parsed("pass"), "sparse/x": parsed("fail")}, "base")
        changes = {k: c.change for k, c in render.compare(series, base).items()}
        self.assertEqual(
            changes, {"make/all": Change.PASSES_ON_BOTH, "sparse/x": Change.NO_SERIES}
        )
        lone = render.compare(series, None)
        self.assertEqual(lone["make/all"].change, Change.NO_BASE)

    def test_label(self) -> None:
        c = render.Comparison
        self.assertEqual(
            c(Change.NEW_LINES, 1, 0).label, "fails on base and series, +1 \u22120"
        )
        self.assertEqual(
            c(Change.NOTHING_NEW, 0, 2).label, "fails on base and series, \u22122"
        )
        self.assertEqual(c(Change.FIXED, 0, 1).label, "fixed, +0 \u22121")
        self.assertEqual(c(Change.FIXED).label, "fixed")
        self.assertEqual(c(Change.NO_BASE).label, "no base record")
        # What the series left as its base had it reads as its verdict, grey.
        for change, label in (
            (Change.PASSES_ON_BOTH, "pass"),
            (Change.SKIPS_ON_BOTH, "skip"),
            (Change.NOTHING_NEW, "fails on base and series"),
        ):
            with self.subTest(change=change):
                self.assertEqual((c(change).label, c(change).kind), (label, "none"))
        self.assertEqual(c(Change.PASSES_ON_BOTH, 1, 0).label, "pass, +1 \u22120")
        own, added = render.Own.SERIES_ONLY, render.Own.NEW_IN_SERIES
        for comparison, label, kind in (
            (c(Change.PASSES_ON_BOTH, own=own), "series check", "none"),
            (c(Change.PASSES_ON_BOTH, 3, own=added), "new file, +3", "none"),
            (c(Change.INTRODUCED, own=own), "series check, introduced", "fail"),
            (
                c(Change.INTRODUCED, 2, own=added),
                "new file, introduced, +2",
                "fail",
            ),
        ):
            with self.subTest(label=label):
                self.assertEqual((comparison.label, comparison.kind), (label, kind))


# A skip's reason as check printed it, and the badge of a skip not expected.
RDMA = "nvme_trtype=rdma is not supported in this test\n"
UNEXPECTED = ("fail", "skips, not expected")


def skipped(*, expected: bool | None) -> render.Record:
    """A skip, judged by the producer's list of expected skips as expected says."""
    judged: dict[str, object] = {} if expected is None else {"expected": expected}
    return render.parse_record(record("skip", RDMA, **judged))


class UnexpectedSkip(unittest.TestCase):
    """A skip the producer's list does not expect is a regression."""

    def test_whatever_the_base_did(self) -> None:
        bad = render.Unreadable("p/c/b/x.json", "no exit")
        for then in (
            parsed("pass"),
            parsed("fail"),
            parsed("error"),
            skipped(expected=None),
            skipped(expected=False),
            bad,
            None,
        ):
            with self.subTest(then=then):
                found = render.compare_entry(skipped(expected=False), then)
                self.assertEqual((found.kind, found.label), UNEXPECTED)
                self.assertEqual(found.change, Change.UNEXPECTED_SKIP)
        self.assertIn(Change.UNEXPECTED_SKIP, render.FAILURES)
        self.assertIn(Change.UNEXPECTED_SKIP, render.FAILING)

    def test_an_expected_skip_is_any_skip(self) -> None:
        for expected in (True, None):
            with self.subTest(expected=expected):
                for then, change in (
                    (skipped(expected=False), Change.SKIPS_ON_BOTH),
                    (parsed("pass"), Change.SKIPS),
                    (None, Change.NO_BASE),
                ):
                    found = render.compare_entry(skipped(expected=expected), then)
                    self.assertEqual(found.change, change)

    def test_of_a_skip_alone(self) -> None:
        judged = (True, False, None)
        self.assertEqual(tuple(skipped(expected=e).expected for e in judged), judged)
        for data, why in (
            (record("pass", expected=True), "expected is given of no skip"),
            (record("skip", RDMA, expected=0), "expected is not a boolean"),
        ):
            with self.subTest(why=why), self.assertRaises(render.RecordError) as raised:
                render.parse_record(data)
            self.assertEqual(str(raised.exception), f"entry 1: {why}")

    def test_counted_where_a_build_is_set_against_nothing(self) -> None:
        base = tree(
            {
                "blktests/a": skipped(expected=False),
                "blktests/b": skipped(expected=True),
            }
        )
        self.assertEqual(render.failures(base), (0, 1, 0, 0))
        self.assertEqual(
            render.failing_html(base),
            '<span class="badge fail">1 skipped, not expected</span>',
        )

    def test_a_finding_with_its_section(self) -> None:
        key = "blktests/nodev_tr_rdma/nvme/002"
        found = render.compare_entry(skipped(expected=False), skipped(expected=None))
        self.assertEqual(
            render.findings_of([found]), [("fail", 1, "skipped, not expected")]
        )
        text = reported({key: skipped(expected=False)}, {key: skipped(expected=None)})
        self.assertIn(f"{key}, {B1}\nskips, not expected\n", text)
        self.assertIn(f"\n{RDMA}", text)


class Badges(unittest.TestCase):
    """An entry's head: one badge where the comparison's gives the verdict."""

    def badges(
        self, entry: render.Entry, comparison: render.Comparison | None
    ) -> list[tuple[str, str]]:
        head = render.entry_head("blktests/t", entry, comparison)
        return re.findall(r'<span class="badge (\w+)">([^<]*)</span>', head)

    def test_coloured_by_what_changed(self) -> None:
        for kind, changes in (
            (
                "fail",
                (
                    Change.INTRODUCED,
                    Change.NEW_LINES,
                    Change.FAILS_BASE_SKIPS,
                    Change.UNEXPECTED_SKIP,
                ),
            ),
            ("warn", (Change.UNSTABLE, Change.SKIPS)),
            ("pass", (Change.FIXED, Change.PASSES_BASE_SKIPS)),
            ("none", (Change.PASSES_ON_BOTH, Change.SKIPS_ON_BOTH, Change.NOTHING_NEW)),
            ("error", (Change.ERRORS, Change.BASE_ERRORS)),
        ):
            for change in changes:
                with self.subTest(change=change):
                    self.assertEqual(render.Comparison(change).kind, kind)

    def test_one_where_the_comparison_says_it(self) -> None:
        c, own = render.Comparison, render.Own.SERIES_ONLY
        unread = "unreadable base record"
        for status, comparison, shown in (
            ("pass", c(Change.PASSES_ON_BOTH), [("none", "pass")]),
            ("skip", c(Change.SKIPS_ON_BOTH), [("none", "skip")]),
            ("fail", c(Change.NOTHING_NEW), [("none", "fails on base and series")]),
            ("pass", c(Change.FIXED), [("pass", "fixed")]),
            ("fail", c(Change.INTRODUCED), [("fail", "introduced")]),
            ("skip", c(Change.SKIPS), [("warn", "skips, runs on the base")]),
            ("skip", c(Change.UNEXPECTED_SKIP), [("fail", "skips, not expected")]),
            ("error", c(Change.ERRORS), [("error", "error, no verdict")]),
            (
                "fail",
                c(Change.INTRODUCED, own=own),
                [("fail", "series check, introduced")],
            ),
            (
                "fail",
                c(Change.UNSTABLE, sides=(render.PassFail(1, 1), render.PassFail(2))),
                [("warn", "unstable: series 1 pass, 1 fail; base 2 pass")],
            ),
            # Words that leave the verdict unsaid keep the record's own badge.
            ("fail", c(Change.NO_BASE), [("fail", "fail"), ("none", "no base record")]),
            ("skip", c(Change.UNREADABLE_BASE), [("none", "skip"), ("warn", unread)]),
            (
                "pass",
                c(Change.BASE_ERRORS),
                [("pass", "pass"), ("error", "error on the base, no verdict")],
            ),
            (
                "pass",
                c(Change.PASSES_ON_BOTH, own=own),
                [("pass", "pass"), ("none", "series check")],
            ),
        ):
            with self.subTest(change=comparison.change, own=comparison.own):
                self.assertEqual(self.badges(parsed(status), comparison), shown)

    def test_base_without_exit_status(self) -> None:
        for status, kind in (
            ("pass", "pass"),
            ("fail", "fail"),
            ("skip", "none"),
            ("error", "error"),
        ):
            with self.subTest(status=status):
                self.assertEqual(self.badges(parsed(status), None), [(kind, status)])
        for expected, shown in ((True, ("none", "skip")), (False, UNEXPECTED)):
            with self.subTest(expected=expected):
                self.assertEqual(self.badges(skipped(expected=expected), None), [shown])

    def test_a_check_that_did_not_run(self) -> None:
        """A skip of a check reads as a test's, with its command's exit status."""
        reason = "make[2]: *** No rule to make target 'headercheck'.  Stop.\n"
        key = "headercheck/block/blk.h"
        skip = render.parse_record(record("skip", reason, file="block/blk.h", exit=2))
        found = render.compare_entry(skip, skip)
        self.assertEqual(found.change, Change.SKIPS_ON_BOTH)
        self.assertEqual(self.badges(skip, found), [("none", "skip")])
        page = render.Page(tree({key: skip}), None, None, {})
        shown = render.entry_html(page, key, anchor="r", base_ids={}, tools=False)
        self.assertIn("exit 2</dd>", shown)
        self.assertIn(f"<pre>{render.escape(reason.rstrip())}</pre>", shown)

    def test_exit_status_in_the_entry(self) -> None:
        sep = '<span class="sep">\N{MIDDLE DOT}</span>'
        self.assertIn(f"{sep}exit 1</dd>", render.invocation_html(parsed("fail")))
        cpus = {
            "caches": {
                "L1d": {"size": 2**18, "instances": 8},
                "L3": {"size": 2**24, "instances": 1},
            },
            "numa_nodes": 1,
            "smt": False,
            "governor": "performance",
        }
        said = render.invocation_html(
            render.parse_record(record(machine=MACHINE | cpus))
        )
        self.assertIn(
            f"<dt>Machine</dt><dd>AMD Ryzen 9{sep}32 CPUs{sep}128 GiB"
            f"{sep}1 NUMA node{sep}no SMT{sep}governor performance</dd>"
            f"<dt>Caches</dt><dd>L1d 256.0 KiB in 8{sep}L3 16.0 MiB in 1</dd>",
            said,
        )
        gpu = {"model": "NVIDIA GB10", "count": 1, "driver": "580.126.09"}
        said = render.invocation_html(
            render.parse_record(
                record(machine=MACHINE | {"gpu": gpu | {"cuda": "13.0"}})
            )
        )
        self.assertIn(
            f"<dt>GPU</dt><dd>1 GPU NVIDIA GB10{sep}driver 580.126.09"
            f"{sep}CUDA 13.0</dd>",
            said,
        )
        said = render.invocation_html(
            render.parse_record(record(machine=MACHINE | {"gpu": gpu}))
        )
        self.assertIn(
            f"<dt>GPU</dt><dd>1 GPU NVIDIA GB10{sep}driver 580.126.09</dd>", said
        )
        booted = "root=/dev/vda rw mitigations=off <quiet>"
        for release, named in (
            ({"id": "debian", "version": "13"}, "debian 13"),
            ({"id": "nixos"}, "nixos"),
        ):
            with self.subTest(release=release):
                facts = cpus | {"os": release, "cmdline": booted}
                run = record(machine=MACHINE | facts)
                said = render.invocation_html(render.parse_record(run))
                self.assertIn(f"{sep}governor performance{sep}{named}</dd>", said)
                self.assertTrue(
                    said.endswith(
                        '</dl><details class="sub"><summary class="text-muted-sm">'
                        'Kernel command line</summary><p class="code-line mono">'
                        "root=/dev/vda rw mitigations=off &lt;quiet&gt;</p></details>"
                    )
                )
        self.assertNotIn("<details", render.invocation_html(parsed()))
        mm_facts = {
            "page_size": 4096,
            "swap": 4 * 2**30,
            "mm": {
                "thp": {"enabled": "always", "defrag": "madvise"},
                "lru_gen": {"enabled": "0x0007"},
                "vm": {"swappiness": 60},
            },
        }
        mm_html = render.invocation_html(
            render.parse_record(record(machine=MACHINE | mm_facts))
        )
        self.assertIn(
            f"<dt>Memory</dt><dd>4.0 KiB pages{sep}swap 4.0 GiB"
            f"{sep}THP always (defrag madvise){sep}MGLRU 0x0007</dd>",
            mm_html,
        )
        self.assertIn("Memory settings</summary>", mm_html)
        self.assertIn("vm.swappiness", mm_html)
        for wrong, why in (
            ({"gpu": {"model": "a", "count": 1}}, "no driver"),
            ({"os": {"version": "13"}}, "no id"),
            ({"cmdline": ["rw"]}, "cmdline is not a string"),
            ({"page_size": "4096"}, "page_size is not an integer"),
            ({"mm": ["bad"]}, "mm is not a JSON object"),
            ({"smt": 1}, "smt is not a boolean"),
            ({"caches": {"L2": {"size": 1}}}, "no instances"),
        ):
            with self.assertRaisesRegex(render.RecordError, why):
                render.parse_record(record(machine=MACHINE | wrong))
        bare = render.Record(render.Status.FAILED, exit=2, output="", command="make")
        self.assertEqual(
            render.invocation_html(bare), '<p class="note text-muted-sm">Exit 2</p>'
        )
        page = render.Page(tree({"make/all": bare}), None, None, {})
        shown = render.entry_html(
            page, "make/all", anchor="r-make-all", base_ids={}, tools=False
        )
        self.assertIn("Exit 2", shown)
        self.assertIn('<a class="entry-link" href="#r-make-all"', shown)

    def test_a_test_has_a_verdict_and_no_exit_status(self) -> None:
        failed = dataclasses.replace(parsed("fail"), test="block/001")
        self.assertEqual(render.verdict_of(failed), ("fail", "fail"))
        self.assertNotIn("exit", render.invocation_html(failed))
        # One the machine crashed in has the console's verdict, and says so.
        sign = "Kernel panic - not syncing"
        crashed = dataclasses.replace(failed, crash=sign, seconds=None)
        self.assertEqual(render.verdict_of(crashed), ("fail", "crashed"))
        said = render.invocation_html(crashed)
        self.assertIn("The test left no result.", said)
        self.assertIn("Kernel panic - not syncing", said)
        self.assertNotIn(" s on ", said)


def ran(*entries: dict[str, object]) -> tuple[render.Record, ...]:
    """The entries of a record file, as render reads them."""
    data = {**record(), "entries": list(entries)}
    return render.parse_entries(data)


class BaseMatching(unittest.TestCase):
    """A series' entry is set against the base's that ran what it ran."""

    def compare(
        self, now: render.Record, runs: tuple[render.Record, ...]
    ) -> render.Comparison:
        base = dataclasses.replace(
            tree({"sparse/x": render.representative(runs)}, "base"),
            runs={"sparse/x": runs},
        )
        return render.compare(tree({"sparse/x": now}), base)["sparse/x"]

    def test_same_run_chosen(self) -> None:
        older = {**CLANG, "version": "20.1.0"}
        runs = ran(
            entry("fail", "w\n", started="2026-11-09T00:00:00Z"),
            entry("pass", tools=[older], started="2026-11-10T00:00:00Z"),
        )
        self.assertEqual(render.representative(runs).tools[0].version, "20.1.0")
        now = render.parse_record(record("fail", "w\nnew\n"))
        found = self.compare(now, runs)
        self.assertEqual(
            (found.change, found.label, found.notes),
            (Change.NEW_LINES, "fails on base and series, +1 \u22120", []),
        )

    def test_same_config_first(self) -> None:
        a, b = "sha256:" + "a" * 64, "sha256:" + "b" * 64
        runs = ran(
            entry("pass", config=a, started="2026-11-08T00:00:00Z"),
            entry("fail", "w\n", config=b, started="2026-11-09T00:00:00Z"),
        )
        now = render.parse_record(record("fail", "w\n", config=a))
        found = self.compare(now, runs)
        self.assertEqual((found.change, found.reconfigured), (Change.INTRODUCED, False))

    def test_ran_differently(self) -> None:
        for name, changed in (
            ("command", {"command": "make -s W=1"}),
            ("env", {"env": {**KBUILD, "KCFLAGS": "-Werror"}}),
        ):
            with self.subTest(differs=name):
                runs = ran(entry("pass", **changed))
                found = self.compare(parsed("fail", "w\n"), runs)
                self.assertEqual(
                    (found.change, found.notes, found.ran_differently),
                    (Change.INTRODUCED, ["ran differently"], True),
                )
        same = ran(entry("pass", env={"LLVM": "1", "ARCH": "x86_64"}))
        self.assertEqual(self.compare(parsed("fail"), same).notes, [])

    def test_a_base_of_other_tools_is_set_beside_the_series(self) -> None:
        fio = {"name": "fio", "version": "3.42", "build": "/nix/store/x-fio-3.42"}
        older = {"name": "fio", "version": "3.39", "build": "debian:fio 3.39-1"}
        rebuilt = {**CLANG, "build": "llvmorg-21.1.8"}
        now = render.parse_record(record("fail", "w\n", tools=[CLANG, fio]))
        only = "fio 3.42 (/nix/store/x-fio-3.42) in the series only"
        for then, said in (
            ([CLANG], only),
            (
                [CLANG, older],
                "fio 3.39 \u2192 3.42 (debian:fio 3.39-1 \u2192 /nix/store/x-fio-3.42)",
            ),
            ([rebuilt, fio], "clang (llvmorg-21.1.8 \u2192 /nix/store/x-clang-21.1.8)"),
        ):
            with self.subTest(then=then):
                found = self.compare(now, ran(entry("pass", tools=then)))
                self.assertEqual(
                    (found.change, found.notes, found.ran_differently),
                    (Change.INTRODUCED, ["tools differ"], False),
                )
                note = f"Tools that differ from the base: {said}"
                note = f'<p class="note text-muted-sm">{note}</p>'
                self.assertEqual(render.tools_differ_html(found), note)
                head = render.entry_head("sparse/x", now, found)
                self.assertIn('<span class="badge warn">tools differ</span>', head)
                self.assertNotIn("ran differently", head)
        same = self.compare(now, ran(entry("pass", tools=[CLANG, fio])))
        self.assertEqual((same.notes, same.tools), ([], ()))
        self.assertEqual(render.tools_differ_html(same), "")
        # Of several, the base's entry of the series' tools stands in.
        runs = ran(
            entry("pass", tools=[CLANG], started="2026-11-12T00:00:00Z"),
            entry("fail", "w\n", tools=[CLANG, fio], started="2026-11-08T00:00:00Z"),
            entry("pass", tools=[CLANG, older], started="2026-11-11T00:00:00Z"),
        )
        found = self.compare(now, runs)
        self.assertEqual((found.change, found.notes), (Change.NOTHING_NEW, []))
        # Then the one that shares the most tools, before a later one.
        later = ran(entry("pass", tools=[rebuilt], started="2026-11-12T00:00:00Z"))
        found = self.compare(now, (*later, runs[2]))
        self.assertEqual([name for name, _, _ in found.tools], ["fio"])
        # A base that ran another command is told apart by its tools as well.
        found = self.compare(now, ran(entry("pass", command="make -s W=1")))
        self.assertEqual(found.notes, ["ran differently", "tools differ"])

    def test_a_section_names_once_the_tools_that_differ(self) -> None:
        fio = {"name": "fio", "version": "3.42", "build": "/nix/store/x-fio-3.42"}
        records: dict[str, render.Entry] = {
            f"blktests/{test}": render.parse_record(record(tools=[CLANG, fio]))
            for test in ("a", "b")
        }
        base: dict[str, render.Entry] = {
            key: render.parse_record(record()) for key in records
        }
        found = render.compare(tree(records), tree(base, "base"))
        page = render.tree_page(render.Page(tree(records), SERIES, None, found), "")
        note = "Tools that differ from the base: fio 3.42"
        self.assertEqual(page.count(note), 1)
        self.assertIn(f'</dl><p class="note text-muted-sm">{note}', page)
        self.assertEqual(page.count('<span class="badge warn">tools differ</span>'), 2)
        # Entries that differ otherwise from the base each say how.
        base["blktests/b"] = records["blktests/b"]
        found = render.compare(tree(records), tree(base, "base"))
        page = render.tree_page(render.Page(tree(records), SERIES, None, found), "")
        self.assertEqual(page.count(note), 1)
        self.assertNotIn(f'</h2><p class="note text-muted-sm">{note}', page)

    def test_url_alone_runs_the_same(self) -> None:
        runs = ran(entry("pass", tools=[{**CLANG, "url": "https://e.org/clang"}]))
        self.assertEqual(runs[0].tools[0].url, "https://e.org/clang")
        self.assertEqual(self.compare(parsed("fail"), runs).notes, [])

    def test_shown(self) -> None:
        runs = ran(entry("pass", command="make -s W=1"))
        page = render.Page(
            tree({"sparse/x": parsed("fail", "w\n")}),
            SERIES,
            None,
            {"sparse/x": self.compare(parsed("fail", "w\n"), runs)},
        )
        self.assertIn(
            '<span class="badge fail">introduced, +1 \u22120</span>'
            '<span class="badge warn">ran differently</span>',
            render.entry_head(
                "sparse/x", parsed("fail", "w\n"), page.comparisons["sparse/x"]
            ),
        )
        reconfigured = dataclasses.replace(
            page.comparisons["sparse/x"], reconfigured=True
        )
        self.assertEqual(
            reconfigured.notes, ["configured differently", "ran differently"]
        )


def repeated(status: str, count: int, day: int, **extra: object) -> dict[str, object]:
    """An entry run count times on day of November 2026; a failure prints e."""
    found = entry(status, "e\n" if status == "fail" else "", **extra)
    times = [
        invocation(started=f"2026-11-{day:02}T{hour:02}:00:00Z")
        for hour in range(count)
    ]
    return {**found, "invocations": times}


class Unstable(unittest.TestCase):
    """A test whose runs on one kernel passed and failed is no change."""

    def compare(
        self, mine: tuple[render.Record, ...], theirs: tuple[render.Record, ...]
    ) -> render.Comparison:
        series, base = (
            dataclasses.replace(
                tree({"blktests/t": render.representative(runs)}, commit),
                runs={"blktests/t": runs},
            )
            for runs, commit in ((mine, "c"), (theirs, "base"))
        )
        return render.compare(series, base)["blktests/t"]

    def test_either_side(self) -> None:
        for name, mine, theirs, label in (
            (
                "both",
                ran(repeated("fail", 2, 1), repeated("pass", 3, 2)),
                ran(repeated("pass", 4, 1), repeated("fail", 1, 2)),
                "unstable: series 3 pass, 2 fail; base 4 pass, 1 fail",
            ),
            (
                "series",
                ran(repeated("pass", 1, 1), repeated("fail", 2, 2)),
                ran(repeated("pass", 5, 1)),
                "unstable: series 1 pass, 2 fail; base 5 pass",
            ),
            (
                "base",
                ran(repeated("fail", 3, 1)),
                ran(repeated("pass", 4, 1), repeated("fail", 1, 2)),
                "unstable: series 3 fail; base 4 pass, 1 fail",
            ),
        ):
            with self.subTest(unstable=name):
                found = self.compare(mine, theirs)
                self.assertEqual(
                    (found.change, found.label, found.kind),
                    (Change.UNSTABLE, label, "warn"),
                )
        # The diff of the two runs shown stays: the base's printed a line.
        both = self.compare(
            ran(repeated("fail", 2, 1), repeated("pass", 3, 2)),
            ran(repeated("pass", 4, 1), repeated("fail", 1, 2)),
        )
        self.assertEqual((both.new, both.gone), (0, 1))
        self.assertNotIn(Change.UNSTABLE, render.INTRODUCING)

    def test_a_verdict_runs_confirmed(self) -> None:
        # nvme/045 of one series: each of 12 runs failed, the base's passed.
        found = self.compare(ran(repeated("fail", 12, 1)), ran(repeated("pass", 12, 1)))
        self.assertEqual(
            (found.change, found.label),
            (Change.INTRODUCED, "introduced: series 12 fail; base 12 pass"),
        )
        once = self.compare(ran(repeated("fail", 1, 1)), ran(repeated("pass", 1, 1)))
        self.assertEqual(once.label, "introduced, +1 \u22120")

    def test_fails_on_both_whatever_its_lines(self) -> None:
        # block/011 timed out on both, its message naming other processes.
        found = self.compare(
            ran(repeated("fail", 1, 2)),
            ran({**repeated("fail", 1, 1), "output": "f\n"}),
        )
        self.assertEqual(
            (found.change, found.kind, found.label),
            (Change.NOTHING_NEW, "none", "fails on base and series, +1 \u22121"),
        )

    def test_a_difference_chance_does_not_explain(self) -> None:
        # nvme/045 of one series: 11 of 12 runs failed, the base's 12 passed.
        for name, mine, theirs, change, label in (
            (
                "introduced",
                ran(repeated("pass", 1, 1), repeated("fail", 11, 2)),
                ran(repeated("pass", 12, 1)),
                Change.INTRODUCED,
                "introduced: series 1 pass, 11 fail; base 12 pass",
            ),
            (
                "fixed",
                ran(repeated("fail", 1, 1), repeated("pass", 11, 2)),
                ran(repeated("pass", 1, 1), repeated("fail", 11, 2)),
                Change.FIXED,
                "fixed: series 11 pass, 1 fail; base 1 pass, 11 fail",
            ),
            (
                "chance",
                ran(repeated("fail", 1, 1), repeated("pass", 10, 2)),
                ran(repeated("pass", 11, 1)),
                Change.UNSTABLE,
                "unstable: series 10 pass, 1 fail; base 11 pass",
            ),
        ):
            with self.subTest(name):
                found = self.compare(mine, theirs)
                self.assertEqual((found.change, found.label), (change, label))

    def test_consistent(self) -> None:
        passes, fails = ran(repeated("pass", 3, 1)), ran(repeated("fail", 2, 1))
        self.assertEqual(self.compare(passes, fails).change, Change.FIXED)
        self.assertEqual(self.compare(fails, passes).change, Change.INTRODUCED)
        # Skips and errors take no part, nor runs of another command or .config.
        a, b = "sha256:" + "a" * 64, "sha256:" + "b" * 64
        two = ran(repeated("pass", 1, 1, config=a), repeated("fail", 1, 2, config=b))
        self.assertEqual(self.compare(two, passes).change, Change.INTRODUCED)
        skipped = ran(repeated("skip", 2, 1), repeated("pass", 1, 2))
        erred = ran(repeated("error", 1, 1), repeated("fail", 1, 2))
        self.assertEqual(self.compare(skipped, erred).change, Change.FIXED)
        other = ran(
            repeated("fail", 1, 1, command="make -s W=1"), repeated("pass", 3, 2)
        )
        self.assertEqual(self.compare(fails, other).change, Change.INTRODUCED)

    def test_ran_differently(self) -> None:
        mine = ran(repeated("pass", 1, 1), repeated("fail", 1, 2))
        theirs = ran(
            repeated("pass", 1, 1, command="make -s W=1"),
            repeated("fail", 1, 2, command="make -s W=1"),
        )
        found = self.compare(mine, theirs)
        self.assertEqual(
            (found.change, found.label, found.notes),
            (Change.UNSTABLE, "unstable: series 1 pass, 1 fail", ["ran differently"]),
        )
        steady = self.compare(ran(repeated("pass", 1, 1)), theirs)
        self.assertEqual(steady.change, Change.FIXED)

    def test_counted(self) -> None:
        shown = ran(repeated("pass", 3, 1))[0]
        self.assertEqual(shown.runs, 3)
        self.assertEqual(dataclasses.replace(shown, runs=1), shown)
        c = render.Comparison
        comparisons = {"blktests/a": c(Change.UNSTABLE), "blktests/b": c(Change.FIXED)}
        page = render.Page(tree({}), SERIES, None, comparisons)
        self.assertEqual(
            render.suite_findings(page),
            '<span class="suite">blktests <b class="warn" title="1 unstable">1</b>'
            ' <b class="pass" title="1 fixed">1</b></span>',
        )
        overview = render.Overview("p", "c", (page,))
        self.assertEqual(
            render.applied_state(overview), "2 records, 1 finding, 1 unstable"
        )
        self.assertIn(f"{B}: 1 unstable", render.build_summary(page))
        facts = render.applied_facts(overview, SERIES)
        self.assertIs(facts.outcome, render.Outcome.CLEAN)

    def test_closed(self) -> None:
        # Each last run failed and printed a line its base's did not.
        passes = ran(repeated("pass", 3, 1))
        shown = {
            "blktests/a": ran(repeated("pass", 3, 1), repeated("fail", 2, 2)),
            "blktests/b": ran(repeated("fail", 2, 1)),
        }
        found = {key: self.compare(runs, passes) for key, runs in shown.items()}
        self.assertEqual(
            [(comparison.change, comparison.new) for comparison in found.values()],
            [(Change.UNSTABLE, 1), (Change.INTRODUCED, 1)],
        )
        records: dict[str, render.Entry] = {
            key: render.representative(runs) for key, runs in shown.items()
        }
        page = render.tree_page(render.Page(tree(records), SERIES, None, found), "")
        self.assertIn('<details id="r-blktests-a"><summary>', page)
        self.assertIn('<details id="r-blktests-b" open><summary>', page)
        self.assertLess(
            page.index('id="r-blktests-b"'), page.index('id="r-blktests-a"')
        )

    def test_no_verdict(self) -> None:
        # Each last run failed; the unstable one's runs disagree.
        passes = ran(repeated("pass", 3, 1))
        shown = {
            "blktests/a": ran(repeated("pass", 3, 1), repeated("fail", 2, 2)),
            "blktests/b": ran(repeated("fail", 2, 1)),
        }
        heads = {
            key: render.entry_head(
                key, render.representative(runs), self.compare(runs, passes)
            )
            for key, runs in shown.items()
        }
        self.assertEqual(
            heads["blktests/a"],
            '<span class="mono">a</span>'
            '<span class="badge warn">unstable: series 3 pass, 2 fail; base 3 pass'
            '</span><span class="muted" title="on AMD Ryzen 9, 32 CPUs, 128 GiB">'
            "1 s</span>",
        )
        self.assertEqual(
            heads["blktests/b"],
            '<span class="mono">b</span>'
            '<span class="badge fail">introduced: series 2 fail; base 3 pass</span>'
            '<span class="muted" title="on AMD Ryzen 9, 32 CPUs, 128 GiB">'
            "1 s</span>",
        )

    def test_fixed_closed(self) -> None:
        # The side that failed printed a line the other's did not.
        passes, fails = ran(repeated("pass", 3, 1)), ran(repeated("fail", 2, 1))
        shown = {"blktests/a": (passes, fails), "blktests/b": (fails, passes)}
        found = {key: self.compare(*runs) for key, runs in shown.items()}
        self.assertEqual(
            [(comparison.change, comparison.gone) for comparison in found.values()],
            [(Change.FIXED, 1), (Change.INTRODUCED, 0)],
        )
        records: dict[str, render.Entry] = {
            key: render.representative(mine) for key, (mine, _) in shown.items()
        }
        page = render.tree_page(render.Page(tree(records), SERIES, None, found), "")
        self.assertIn('<details id="r-blktests-a"><summary>', page)
        self.assertIn('<details id="r-blktests-b" open><summary>', page)
        self.assertLess(
            page.index('id="r-blktests-b"'), page.index('id="r-blktests-a"')
        )


class Representative(unittest.TestCase):
    def test_latest_invocation(self) -> None:
        late = invocation(started="2026-11-10T12:00:00Z", seconds=9)
        runs = ran(
            {**entry("fail", "w\n"), "invocations": [invocation(), late]},
            entry("pass", started="2026-11-10T10:00:00Z", seconds=5),
        )
        shown = render.representative(runs)
        self.assertEqual(
            (shown.status, shown.seconds, shown.started),
            (render.Status.FAILED, 9, "2026-11-10T12:00:00Z"),
        )
        self.assertEqual(
            render.parse_record({**record(), "entries": runs_data()}).seconds, 2
        )

    def test_tie_goes_to_the_later(self) -> None:
        runs = ran(entry("pass", seconds=1), entry("fail", "w\n", seconds=2))
        self.assertIs(render.representative(runs).status, render.Status.FAILED)

    def test_fields(self) -> None:
        shown = render.parse_record(
            record(
                "fail",
                "w\n",
                file="init/main.o",
                command="make -s C=2 init/main.o",
                env={**KBUILD, "KCFLAGS": "-Werror -O2"},
                producer={"name": "other-ci", "version": "4.2"},
            )
        )
        self.assertEqual(
            shown.command_line,
            "ARCH=x86_64 LLVM=1 KCFLAGS='-Werror -O2' make -s C=2 init/main.o",
        )
        self.assertEqual(shown.file, "init/main.o")
        self.assertFalse(shown.series_check)
        self.assertEqual(shown.producer, render.Producer("other-ci", "4.2"))
        self.assertEqual(shown.host, render.Host("x86_64", "AMD Ryzen 9", 32, 2**37))
        self.assertTrue(render.parse_record(record(range=RANGE)).series_check)


def runs_data() -> list[dict[str, object]]:
    """Two entries whose invocations are out of order."""
    return [
        {
            **entry(),
            "invocations": [
                invocation(started="2026-11-10T08:00:00Z", seconds=2),
                invocation(started="2026-11-09T08:00:00Z", seconds=3),
            ],
        },
        entry(started="2026-11-10T07:00:00Z", seconds=4),
    ]


def analyzer(name: str) -> tuple[str, str]:
    """A clang_analyzer output of a base and its series, trimmed from records."""
    found = FIXTURES / "clang_analyzer"
    then = (found / f"{name}-base.txt").read_text(encoding="utf-8")
    return then, (found / f"{name}-series.txt").read_text(encoding="utf-8")


class CompilerFindings(unittest.TestCase):
    def test_heads(self) -> None:
        for line in (
            "../fs/xfs/xfs_rtalloc.c:336:9: error: Assigned value is uninitialized",
            "drivers/x.c:12: warning: no previous prototype for 'f'",
            "../a.c:3:10: fatal error: 'x.h' file not found",
            "../lib/radix-tree.c:267:36: error: incorrect type in assignment",
        ):
            with self.subTest(line=line):
                self.assertTrue(render.DIAGNOSTIC.match(line))
        for line in (
            "../kernel/time/hrtimer.c:2351:38: note: Loop condition is false.",
            "../net/ipv6/route.c:2407:39:    got restricted __be32",
            "./fs/a.c:12:3-5: WARNING x",
            "Warning: drivers/cxl/core/hdm.c:337 No description found",
            "make[4]: *** [../scripts/Makefile.build:290: fs/x.o] Error 1",
            " 2109 |                 restart = fn(timer);",
            "11 warnings generated.",
        ):
            with self.subTest(line=line):
                self.assertFalse(render.DIAGNOSTIC.match(line))

    def test_chunks(self) -> None:
        text = (
            "2 warnings generated.\na.c:1:2: error: x\n 1 | y\nb.c:3: warning: z\nend\n"
        )
        self.assertEqual(
            render.chunks(text),
            [
                render.Chunk(("2 warnings generated.",), finding=False),
                render.Chunk(("a.c:1:2: error: x", " 1 | y"), finding=True),
                render.Chunk(("b.c:3: warning: z", "end"), finding=True),
            ],
        )
        self.assertEqual(
            render.chunks("a\nb\n"),
            [render.Chunk(("a",), finding=False), render.Chunk(("b",), finding=False)],
        )

    def test_series_that_moves_code(self) -> None:
        then, now = analyzer("xfs_rtalloc")
        comparison = render.compare_records(parsed("fail", now), parsed("fail", then))
        self.assertEqual(
            (comparison.label, comparison.new, comparison.gone),
            ("fails on base and series", 0, 0),
        )
        self.assertGreater(len(render.added(now, then)), 0)
        self.assertEqual(render.diff_html(comparison.rows), "")
        shown = [row.text for row in comparison.rows]
        drawn = [line for chunk in render.chunks(now) for line in chunk.drawn]
        self.assertEqual(shown, drawn[1:])
        self.assertEqual(drawn[0], "15 warnings generated.")

    def test_one_new_finding(self) -> None:
        then, now = analyzer("core")
        comparison = render.compare_records(parsed("fail", now), parsed("fail", then))
        self.assertEqual(
            (comparison.label, comparison.new, comparison.gone, comparison.kind),
            ("fails on base and series, +1 finding", 1, 0, "fail"),
        )
        marked = {
            mark: [row.text for row in comparison.rows if row.mark is mark]
            for mark in render.Mark
        }
        head = "../drivers/nvme/host/nvme.h:597:46: error: Access to field 'disk'"
        rows = render.lines(now)
        start = next(i for i, line in enumerate(rows) if line.startswith(head))
        # The head, its source and the note, not the source quoted under it.
        self.assertEqual(marked[render.Mark.ADDED], rows[start : start + 4])
        self.assertEqual(marked[render.Mark.GONE], [])
        html = render.diff_html(comparison.rows, comparison.context)
        self.assertNotIn('class="same"', html)
        self.assertTrue(html.startswith('<pre><span class="skip"></span>\n'))

    def test_introduced(self) -> None:
        then, now = analyzer("hrtimer")
        comparison = render.compare_records(parsed("fail", now), parsed("pass", then))
        self.assertEqual(
            (comparison.label, comparison.new, comparison.gone),
            ("introduced, +1 finding", 1, 0),
        )
        page = render.Page(tree({}), SERIES, None, {"check/x": comparison})
        self.assertTrue(render.prominent(page, "check/x"))

    def test_matched_shows_as_the_series_printed_it(self) -> None:
        then = "a.c:5:1: error: x\na.c:9:1: note: old path\nb.c:2:1: error: gone\n"
        now = "a.c:7:1: error: x\na.c:12:1: note: new path\n 12 | y\n"
        comparison = render.compare_records(parsed("pass", now), parsed("pass", then))
        self.assertEqual(
            render.diff_html(comparison.rows),
            '<pre><span class="same">a.c:7:1: error: x</span>\n'
            '<span class="same">a.c:12:1: note: new path</span>\n'
            '<span class="gone">b.c:2:1: error: gone</span></pre>',
        )
        self.assertEqual(
            render.diff_html(comparison.rows, comparison.context),
            '<pre><span class="skip"></span>\n'
            '<span class="gone">b.c:2:1: error: gone</span></pre>',
        )
        self.assertEqual(comparison.label, "pass, \u22121 finding")

    def test_drawn(self) -> None:
        finding = (
            "a.h:146:9: error: x",
            "  146 |         return per_cpu_ptr(q, cpu);",
            "      |                ^",
            "a.h:235:26: note: expanded from macro 'per_cpu_ptr'",
            "  235 |         SHIFT_PERCPU_PTR((ptr), per_cpu_offset((cpu)));",
            "a.c:760:6: note: Assuming the condition is true",
            "  760 |         if (blk_queue_rq_alloc_time(q))",
            "b.c:3:5: note: in expansion of macro 'Y'",
            "a.c:729:2: note: Assuming 'cpu' is >= 64",
            "2 warnings generated.",
        )
        self.assertEqual(
            render.Chunk(finding, finding=True).drawn,
            (*finding[:3], finding[5], finding[8]),
        )
        self.assertEqual(render.Chunk(finding, finding=False).drawn, finding)

    def test_line_by_line_without_a_head(self) -> None:
        then = "a.c:1:2: note: n\nWARNING: x\n"
        comparison = render.compare_records(
            parsed("fail", then + "y\n"), parsed("fail", then)
        )
        self.assertEqual(
            (comparison.unit, comparison.label),
            (render.Unit.LINE, "fails on base and series, +1 \u22120"),
        )

    def test_labels(self) -> None:
        def c(
            change: Change, new: int, gone: int, own: render.Own | None = None
        ) -> str:
            unit = render.Unit.FINDING
            return render.Comparison(change, new, gone, own=own, unit=unit).label

        added = render.Own.NEW_IN_SERIES
        for label, expected in (
            (
                c(Change.NEW_LINES, 2, 1),
                "fails on base and series, +2 \u22121 findings",
            ),
            (c(Change.NOTHING_NEW, 0, 3), "fails on base and series, \u22123 findings"),
            (c(Change.NOTHING_NEW, 0, 0), "fails on base and series"),
            (c(Change.FIXED, 0, 1), "fixed, \u22121 finding"),
            (c(Change.PASSES_ON_BOTH, 0, 0), "pass"),
            (
                c(Change.INTRODUCED, 2, 0, own=added),
                "new file, introduced, +2 findings",
            ),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(label, expected)

    def test_suite_sums_lines_and_findings(self) -> None:
        c, unit = render.Comparison, render.Unit.FINDING
        comparisons = {
            "check/a": c(Change.NEW_LINES, 3, 0),
            "check/b": c(Change.NEW_LINES, 1, 2, unit=unit),
            "check/c": c(Change.NOTHING_NEW, 0, 1, unit=unit),
        }
        page = render.Page(tree({}), SERIES, None, comparisons)
        self.assertEqual(
            render.suite_findings(page),
            '<span class="suite">check <b class="fail" title="2 introduced">2</b>'
            ' <span class="muted" title="3 lines and 1 finding new">+4</span>'
            ' <span class="muted" title="3 findings gone">\u22123</span></span>',
        )


# What a series checks with no counterpart: its own patches, files it adds, and
# a path the base was checked on for another series.
OWN_SERIES = render.Series(
    "b" * 40,
    "v1",
    SERIES.commits,
    (),
    objects=("drivers/x/new.o", "block/a.o"),
    sources=("drivers/x/new.c", "include/linux/new.h", "block/a.c"),
    docs=("block",),
    added=("drivers/x/new.c", "include/linux/new.h"),
)


def checked(path: str, status: str = "pass", output: str = "") -> render.Record:
    """A record of a check of the file path."""
    return render.parse_record(record(status, output, file=path))


class Coverage(unittest.TestCase):
    def labels(self, series: render.Series) -> dict[str, str]:
        now: dict[str, render.Entry] = {
            "make/all": parsed(),
            "checkpatch.pl": render.parse_record(record(range=RANGE)),
            "clang/drivers/x/new.o": checked("drivers/x/new.o", "fail", "w\n"),
            "kernel-doc/include/linux/new.h": checked("include/linux/new.h"),
            "clang/block/a.o": checked("block/a.o"),
            "sparse/block/a.o": checked("block/a.o"),
        }
        then: dict[str, render.Entry] = {
            "make/all": parsed(),
            "clang/block/a.o": checked("block/a.o"),
            "make/checkstack": parsed(),
            "make/htmldocs/block": parsed(),
            "make/htmldocs/filesystems": parsed(),
            "clang/block/other.o": checked("block/other.o"),
            "kernel-doc/include/linux/other.h": checked("include/linux/other.h"),
            "fstests/xfs/generic/001": parsed(),
        }
        comparisons = render.compare(tree(now), tree(then, "base"), series)
        return {key: comparison.label for key, comparison in comparisons.items()}

    def test_own_and_others(self) -> None:
        self.assertEqual(
            self.labels(OWN_SERIES),
            {
                "checkpatch.pl": "series check",
                "clang/block/a.o": "pass",
                "clang/drivers/x/new.o": "new file, introduced, +1",
                "fstests/xfs/generic/001": "no series record",
                "kernel-doc/include/linux/new.h": "new file",
                "make/all": "pass",
                "make/checkstack": "no series record",
                "make/htmldocs/block": "no series record",
                "sparse/block/a.o": "no base record",
            },
        )

    def test_by_objects_json(self) -> None:
        """Without objects/HEX.json, a build's objects are not the series' own."""
        unbuilt = dataclasses.replace(OWN_SERIES, objects=None)
        labels = self.labels(unbuilt)
        self.assertEqual(labels["clang/block/a.o"], "pass")
        self.assertNotIn("clang/block/other.o", labels)
        nothing = dataclasses.replace(OWN_SERIES, objects=(), sources=(), docs=())
        self.assertNotIn("make/htmldocs/block", self.labels(nothing))

    def test_paths(self) -> None:
        self.assertEqual(render.checked_path("make/htmldocs/block", None), "block")
        self.assertEqual(
            render.checked_path("sparse/init/main.o", checked("init/main.o")),
            "init/main.o",
        )
        for key in ("make/all", "fstests/xfs/generic/001", "checkpatch.pl"):
            with self.subTest(key=key):
                self.assertIsNone(render.checked_path(key, parsed()))


class Diff(unittest.TestCase):
    def case(self, then: render.Record, now: render.Record) -> tuple[str, str]:
        comparison = render.compare_records(now, then)
        return comparison.label, render.diff_html(comparison.rows)

    def test_each_case(self) -> None:
        cases = (
            ("pass", "a.c:1: x\n", "pass", "a.c:2: x\n", "pass", ""),
            ("pass", "x\n", "pass", "x\ny\n", "pass, +1 \u22120", "added"),
            ("fail", "e\n", "pass", "", "fixed, +0 \u22121", "gone"),
            ("pass", "", "fail", "e\n", "introduced, +1 \u22120", "added"),
            ("fail", "e\n", "fail", "e\n", "fails on base and series", ""),
            (
                "fail",
                "a\nb\n",
                "fail",
                "a\n",
                "fails on base and series, \u22121",
                "gone",
            ),
            (
                "fail",
                "a\n",
                "fail",
                "a\nb\n",
                "fails on base and series, +1 \u22120",
                "added",
            ),
        )
        for was, then, status, now, label, mark in cases:
            with self.subTest(label=label):
                shown, html = self.case(parsed(was, then), parsed(status, now))
                self.assertEqual(shown, label)
                if mark:
                    self.assertIn(f'<span class="{mark}">', html)
                else:
                    self.assertEqual(html, "")

    def test_reordered(self) -> None:
        rows = render.diff("a\nb\nc\nd\n", "c\nd\na\nb\n")
        self.assertEqual({row.mark for row in rows}, {render.Mark.SAME})
        self.assertEqual([row.text for row in rows], ["c", "d", "a", "b"])
        self.assertEqual(render.diff_html(rows), "")

    def test_positions_only(self) -> None:
        then = "f.c:10:2: warning: w\n   10 | int x;\nControl jumps to line 12\n"
        now = "f.c:14:2: warning: w\n   14 | int x;\nControl jumps to line 16\n"
        self.assertEqual(render.diff_html(render.diff(then, now)), "")

    def test_counts_agree_with_the_judge(self) -> None:
        # Seeded, to draw outputs, not secrets.
        chance = random.Random(7)  # noqa: S311
        for _ in range(300):
            then = "".join(f"{chance.choice('abcde')}\n" for _ in range(12))
            now = "".join(f"{chance.choice('abcdef')}\n" for _ in range(12))
            rows = render.diff(then, now)
            marks = [row.mark for row in rows]
            self.assertEqual(
                marks.count(render.Mark.ADDED), len(render.added(now, then))
            )
            self.assertEqual(
                marks.count(render.Mark.GONE), len(render.added(then, now))
            )
            shown = [row.text for row in rows if row.mark is not render.Mark.GONE]
            self.assertEqual(shown, render.lines(now))

    def test_hunks(self) -> None:
        same, added = render.Mark.SAME, render.Mark.ADDED
        rows = [render.Row(same, str(n)) for n in range(20)]
        for n in (2, 5, 15):
            rows[n] = render.Row(added, str(n))
        self.assertEqual(render.hunks(rows), [range(9), range(12, 19)])
        html = render.diff_html(rows)
        self.assertEqual(html.count('<span class="skip"></span>'), 2)
        self.assertTrue(html.startswith('<pre><span class="same">0</span>'))
        rows[5], rows[15] = render.Row(same, "5"), render.Row(same, "15")
        rows[9] = render.Row(added, "9")
        self.assertEqual(render.hunks(rows), [range(13)])

    def test_marks_outside_the_text(self) -> None:
        html = render.diff_html(render.diff("a\n", "b <c>\n"))
        gone, added = '<span class="gone">a</span>', '<span class="added">b &lt;c&gt;'
        self.assertEqual(html, f"<pre>{gone}\n{added}</span></pre>")
        self.assertEqual(re.sub(r"<[^>]+>", "", html), "a\nb &lt;c&gt;")
        self.assertIn('pre .added::before { content: "+ "; }', render.CSS)
        self.assertIn('pre .gone::before { content: "- "; }', render.CSS)

    def test_anchors(self) -> None:
        self.assertEqual(
            render.anchors(["check/a b", "check/a-b", "build"]),
            {
                "build": "r-build",
                "check/a b": "r-check-a-b",
                "check/a-b": "r-check-a-b-2",
            },
        )
        self.assertEqual(render.anchors(['x/"<y>']), {'x/"<y>': "r-x---y-"})


class Configuration(unittest.TestCase):
    def test_records(self) -> None:
        def run(config: str | None) -> render.Record:
            extra = {"config": config} if config else {}
            return render.parse_record(record("fail", "e\n", **extra))

        cases = (("sha256:a", "sha256:b", True), ("sha256:a", "sha256:a", False))
        cases += (("sha256:a", None, False), (None, None, False))
        for now, then, reconfigured in cases:
            with self.subTest(now=now, then=then):
                comparison = render.compare_records(run(now), run(then))
                self.assertEqual(comparison.reconfigured, reconfigured)

    def test_config_lines_match_exactly(self) -> None:
        then = render.config_text(b"CONFIG_PHYSICAL_START=0x1000000\n")
        now = render.config_text(b"CONFIG_PHYSICAL_START=0x2000000\n")
        marks = [row.mark for row in render.diff(then, now, key=str)]
        self.assertEqual(marks, [render.Mark.GONE, render.Mark.ADDED])


class ConfiguredSite(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.records = self.dir / "records"
        self.output = self.dir / "public"

    def make(
        self, base: str | None, series: str, *, record_configs: bool = False
    ) -> str:
        """A base v1 and a series on it, built as B with the given .config.

        With record_configs, each ran sparse earlier, under a .config of its
        own that its commit does not keep.
        """
        trees = (
            (released(self.records, "p", "v1"), base, "a"),
            (dated(self.records, "p", "v1-1-gx"), series, "b"),
        )
        for directory, config, digit in trees:
            extra: dict[str, str] = {}
            if config is not None:
                digest = hashlib.sha256(config.encode()).hexdigest()
                put(directory / "config" / f"{digest}.config", config)
                extra = {"config": f"sha256:{digest}"}
            put_built(directory, "make/all.json", record("pass", "", **extra))
            if record_configs:
                earlier = {
                    "config": f"sha256:{digit * 64}",
                    "started": "2026-11-10T08:00:00Z",
                }
                put_built(directory, "sparse/x.json", record("pass", "", **earlier))
        put(dated(self.records, "p", "v1-1-gx") / "series.json", series_json(commit()))
        render.make_site(self.records, self.output)
        page = self.output.joinpath("p", "v1-1-gx", B, "index.html")
        return page.read_text(encoding="utf-8")

    def index(self) -> str:
        return uncovered((self.output / "index.html").read_text(encoding="utf-8"))

    def test_differ(self) -> None:
        page = self.make("A=y\nB=y\nC=0x1000000\n", "A=y\nB=m\nC=0x2000000\n")
        note = '<span class="badge warn">configured differently from its base</span>'
        self.assertIn(
            '<dt>Configuration</dt><dd><span class="mono nowrap">b</span><br>'
            f'<a href="./config.txt">.config</a> {note}</dd>'
            '<dt>Arch</dt><dd><span class="mono">x86_64</span></dd>'
            '<dt>Compiler</dt><dd><span class="mono">clang</span></dd>',
            page,
        )
        self.assertNotIn("<dt>Build</dt>", page)
        self.assertIn("<h2>Configuration diff against the base</h2>", page)
        self.assertIn(f'href="../../../../../p/v1/{B}/config.txt"', page)
        self.assertIn(
            '<span class="same">A=y</span>\n<span class="gone">B=y</span>\n'
            '<span class="gone">C=0x1000000</span>\n<span class="added">B=m</span>\n'
            '<span class="added">C=0x2000000</span>',
            page,
        )
        index = self.index()
        self.assertIn(f'{note} <span class="suite">make</span>', index)
        self.assertNotIn(CHECK, index)

    def test_match(self) -> None:
        page = self.make("A=y\n", "A=y\n")
        self.assertNotIn("Configuration against the base", page)
        self.assertNotIn("configured differently", page)
        self.assertIn(f'<span class="suite">make {CHECK}</span>', self.index())

    def test_base_not_recorded(self) -> None:
        page = self.make(None, "A=y\n")
        self.assertIn(
            '.config</a> <span class="muted">base configuration not recorded</span>',
            page,
        )
        self.assertNotIn("Configuration against the base", page)

    def test_records_configured_differently(self) -> None:
        page = self.make("A=y\n", "A=y\n", record_configs=True)
        self.assertIn(
            '<span class="badge none">pass</span>'
            '<span class="badge warn">configured differently</span>',
            page,
        )


class B4Log(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.records = self.dir / "records"

    def overview(self, log: bytes | None, *, message_id: str = "m@x") -> str:
        """The overview of a series on v1 from the message applied.

        Its b4/shazam.json printed log, if any. The records of an overview
        made before are gone.
        """
        shutil.rmtree(self.records, ignore_errors=True)
        name = applied(self.records, "p", message_id, "v1-1-gx")
        put_built(name, "make/all.json", record())
        put(name / "series.json", series_json(commit(), message_id=message_id))
        if log is not None:
            shazam = dated(self.records, "p", "m@x") / "b4" / "shazam.json"
            shazam.parent.mkdir(parents=True, exist_ok=True)
            try:
                put(shazam, record(output=log.decode()))
            except UnicodeDecodeError:
                shazam.write_bytes(b'{"output": "' + log + b'"}')
        output = self.dir / "public"
        render.make_site(self.records, output)
        return uncovered(
            (output / "p" / "v1-1-gx" / "index.html").read_text(encoding="utf-8")
        )

    def test_as_written(self) -> None:
        page = self.overview(b" Base: v7.4-rc1\nApplying: <x> & \x1b[K\n")
        self.assertIn(
            "<pre> Base: v7.4-rc1\nApplying: &lt;x&gt; &amp; \u241b[K</pre>", page
        )
        self.assertLess(page.index("<h2>Builds</h2>"), page.index("<h2>b4</h2>"))

    def test_coloured(self) -> None:
        log = "  \x1b[32m\u2713\x1b[0m [PATCH 1/2] <x>\n  \x1b[31m\u2717\x1b[0m y\n"
        page = self.overview(log.encode())
        self.assertIn(
            '<pre>  <span class="pass">\u2713</span> [PATCH 1/2] &lt;x&gt;\n'
            '  <span class="fail">\u2717</span> y</pre>',
            page,
        )

    def test_absent(self) -> None:
        self.assertNotIn('id="b4"', self.overview(None))
        self.assertNotIn('id="b4"', self.overview(b"x\n", message_id=""))

    def test_empty(self) -> None:
        self.assertIn("No output from b4.", self.overview(b""))

    def test_not_utf8(self) -> None:
        self.assertIn(
            "p/2026/11/15/m@x/b4/shazam.json: not UTF-8", self.overview(b"\xff\n")
        )


# A series b4 could not apply, as b4 shazam names it, and what b4 printed.
MESSAGE_ID = "20261103-mctp-v1-1-0123abcd+x=y@kernel.org"
NOT_APPLIED = (
    "Applying: mctp: accept MSG_CMSG_COMPAT in recvmsg\n"
    "Patch failed at 0001 mctp: accept MSG_CMSG_COMPAT in recvmsg\n"
    "\x1b[31merror\x1b[0m: patch failed: net/mctp/af_mctp.c:292\n"
    "error: net/mctp/af_mctp.c: patch does not apply\n"
)
# A series from a local mbox, which b4 could not apply either.
MBOX_ID = "20261104-xfs-v1-0-1@local"


def unapplied(
    records: Path, message_id: str, key: str, data: Mapping[str, object]
) -> None:
    """A series by its Message-ID whose record key is data, of that subject."""
    subject = {"project": "linux", "message_id": message_id}
    series = dated(records, "linux", message_id)
    put(series / f"{key}.json", {**data, "subject": subject})


def letter(
    subject: str,
    date: str | None,
    author: str = "A <a@x>",
    change: str = "",
    text: str = "",
) -> dict[str, object]:
    """A series' own series.json, less its Message-ID, from a mail's headers.

    The date is the mail's, written in UTC as krecord does. One that is no
    date, and a mail without one, leave a file no reader accepts.
    """
    try:
        when = parsedate_to_datetime(date or "")
        when = (when if when.tzinfo else when.replace(tzinfo=UTC)).astimezone(UTC)
        dated = {"date": when.strftime("%Y-%m-%dT%H:%M:%SZ")}
    except ValueError:
        dated = {} if date is None else {"date": date}
    counted = re.search(r"/(\d+)\]", subject)
    revision = re.search(r"\bv(\d+)\b", subject.partition("]")[0])
    posted: dict[str, object] = {"schema": 1, "subject": subject, "author": author}
    posted |= dated
    posted |= {"change_id": change, "revision": int(revision[1]) if revision else 1}
    return posted | {"text": text, "patches": int(counted[1]) if counted else 1}


def post(
    records: Path, message_id: str, posted: Mapping[str, object], project: str = "linux"
) -> None:
    """File what a series was posted as, under its Message-ID."""
    file = dated(records, project, message_id) / "series.json"
    put(file, {**posted, "message_id": message_id})


def fixture(message_id: str) -> dict[str, object]:
    """What krecord writes of the cover letter in FIXTURES, posted as a Message-ID."""
    (first,) = series.thread_of(FIXTURES / "cover.mbx")
    return series.posted_of(first, message_id)


class NotApplied(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.records = self.dir / "records"
        self.output = self.dir / "public"
        self.b4 = dated(self.records, "linux", MESSAGE_ID) / "b4"
        command = f"b4 shazam {MESSAGE_ID}"
        shazam = record("fail", NOT_APPLIED, command=command, env={})
        unapplied(self.records, MESSAGE_ID, "b4/shazam", shazam)
        unapplied(self.records, MESSAGE_ID, "b4/mbox", record(env={}))
        post(self.records, MESSAGE_ID, fixture(MESSAGE_ID))
        long = "".join(f"line {n}\n" for n in range(render.CUT + 1))
        local = record("fail", long, command="b4 shazam -m xfs.mbx", env={})
        unapplied(self.records, MBOX_ID, "b4/shazam", local)
        put_built(released(self.records, "linux", "v1"), "make/all.json", record())

    def page(self, *parts: str) -> str:
        render.make_site(self.records, self.output)
        return uncovered(
            self.output.joinpath(*parts, "index.html").read_text(encoding="utf-8")
        )

    def test_not_commits(self) -> None:
        post(self.records, "lonely@x", letter("s", None))
        unapplied(self.records, "fetched@x", "b4/mbox", record())
        unapplied(self.records, "lost@x", "b4/mbox", record("fail", "no message\n"))
        trees = render.load(self.records, {})
        self.assertEqual(
            [tree.parts for tree in trees], [("linux", "v1", *B.split("/"))]
        )
        found = render.load_unapplied(self.records, {}, trees)
        self.assertEqual(
            [(item.applier, item.name, item.key, item.parts) for item in found],
            [
                (
                    render.Applier.B4,
                    MESSAGE_ID,
                    "b4/shazam",
                    ("linux", MESSAGE_ID),
                ),
                (render.Applier.B4, MBOX_ID, "b4/shazam", ("linux", MBOX_ID)),
                (render.Applier.B4, "fetched@x", "b4/mbox", ("linux", "fetched@x")),
                (render.Applier.B4, "lost@x", "b4/mbox", ("linux", "lost@x")),
            ],
        )
        self.assertEqual([item.fetched for item in found], [False, False, True, False])
        self.assertIsInstance(found[0].cover, render.Cover)
        self.assertIsNone(found[1].cover)

    def test_each_state_of_a_series(self) -> None:
        """Fetched only, could not apply, and built, each on its row."""
        name = "20261105-nvme-v1-0-1@example.org"
        tool = {"name": "lorefetch", "version": "", "build": "v0.3-4-g0123456789ab"}
        fetched = record(command="lorefetch --query s:PATCH", env={}, tools=[tool])
        unapplied(self.records, name, "b4/mbox", fetched)
        date = "Thu, 05 Nov 2026 11:00:00 +0100"
        wide = letter("[PATCH 0/2] nvme: <b>wide</b>", date, text="Why <i>wide</i>.")
        post(self.records, name, wide)
        add_series(self.records, "v1-1-gbuilt", None)
        index = self.page()
        search = uncovered((self.output / "search.html").read_text(encoding="utf-8"))
        rows = re.findall(r"<tr data-search.*?</tr>", search, re.DOTALL)
        states = {
            "nvme: &lt;b&gt;wide&lt;/b&gt;</a>": '<span class="badge none">fetched<',
            "Support for wide discards</a>": '<span class="badge fail">cannot apply<',
            ">v1-1-gbuilt</a>": '<span class="suite">make <span class="pass"',
        }
        for title, state in states.items():
            (row,) = (row for row in rows if title in row)
            self.assertIn(state, row.rpartition("<td>")[2])
        self.assertIn(' data-week="2026-W45" data-outcome="fetched"', search)
        # The index leaves out the series fetched only, and links them.
        self.assertNotIn("nvme: &lt;b&gt;wide&lt;/b&gt;</a>", index)
        self.assertIn("Support for wide discards</a>", index)
        waits = (
            '<p class="muted">1 fetched series waits for a build:'
            ' see <a href="./search.html?outcome=fetched">Fetched only</a>.</p>'
        )
        self.assertIn(waits, index)
        page = self.page("linux", name)
        self.assertIn("<h1>[PATCH 0/2] nvme: &lt;b&gt;wide&lt;/b&gt;</h1>", page)
        self.assertIn("The series was fetched and is not applied yet.", page)
        self.assertNotIn("could not apply", page)
        self.assertIn("<dt>Author</dt><dd>A &lt;a@x&gt;</dd>", page)
        self.assertIn("<dt>Date</dt><dd>Thu, 05 Nov 2026 10:00:00 +0000</dd>", page)
        thread = (
            f'<a href="https://lore.kernel.org/all/{name}/" class="mono">{name}</a>'
        )
        self.assertIn(f"<dt>Thread</dt><dd>{thread}</dd>", page)
        self.assertIn(
            "<summary>1 line</summary><pre>Why &lt;i&gt;wide&lt;/i&gt;.<", page
        )
        self.assertIn('<span class="prompt">$</span> lorefetch --query s:PATCH', page)
        self.assertIn(
            '<dt>Tools</dt><dd>lorefetch <span class="muted">(v0.3-4-g0123456789ab)'
            "</span></dd>",
            page,
        )
        stats = (self.output / "stats.html").read_text(encoding="utf-8")
        for card, count in (("Could not apply", 2), ("Fetched only", 1)):
            self.assertIn(f'<h3>{card}</h3><div class="value">{count}<', stats)

    def test_applied(self) -> None:
        unapplied(
            self.records, MESSAGE_ID, "b4/shazam", record("pass", " Base: v7.3\n")
        )
        found = render.load_unapplied(self.records, {})
        self.assertEqual([item.name for item in found], [MBOX_ID])
        self.assertNotIn(MESSAGE_ID, self.page())

    def test_named_by_a_commit(self) -> None:
        name = applied(self.records, "linux", MESSAGE_ID, "v1-1-gx")
        put_built(name, "make/all.json", record())
        put(name / "series.json", series_json(commit(), message_id=MESSAGE_ID))
        trees = render.load(self.records, {})
        found = render.load_unapplied(self.records, {}, trees)
        self.assertEqual([item.name for item in found], [MBOX_ID])
        overview = self.page("linux", "v1-1-gx")
        subject = "[PATCH RFC 0/2] Support for wide discards"
        self.assertIn(f"<h1>{subject}</h1>", overview)
        self.assertIn("<pre>Applying: mctp: accept MSG_CMSG_COMPAT", overview)

    def test_no_lists(self) -> None:
        none = '<span class="muted">none</span>'
        page = self.page("linux", MESSAGE_ID)
        # They are known once the series applies, on a base that names them.
        self.assertNotIn("<dt>Mailing lists</dt>", page)
        subject = "[PATCH RFC 0/2] Support for wide discards"
        index = self.page()
        self.assertIn(f'{subject}</a><div class="lists">{none}</div>', index)
        self.assertNotIn('<option value="linux-', index)
        search = (self.output / "search.html").read_text(encoding="utf-8")
        self.assertIn(
            ' data-lists="" data-week="2026-W01" data-outcome="unapplied"', search
        )

    def test_b4_with_cover(self) -> None:
        page = self.page("linux", MESSAGE_ID)
        subject = "[PATCH RFC 0/2] Support for wide discards"
        self.assertIn(f"<h1>{subject}</h1>", page)
        self.assertIn("b4 could not apply the series", page)
        self.assertIn("<dd>A Developer &lt;dev@example.org&gt;</dd>", page)
        self.assertIn(f'<a href="https://lore.kernel.org/all/{MESSAGE_ID}/"', page)
        self.assertIn('<section id="cover"><h2>Cover letter</h2><details>', page)
        self.assertIn("This series adds a new block layer feature", page)
        self.assertIn(f'<span class="prompt">$</span> b4 shazam {MESSAGE_ID}', page)
        self.assertIn('<section><h2>b4</h2><details id="r-b4-shazam" open>', page)
        self.assertIn('<span class="badge fail">fail</span>', page)
        sep = '<span class="sep">\N{MIDDLE DOT}</span>'
        self.assertIn(
            f"{sep}1 s{sep}exit 1</dd></div>"
            '<div class="meta-row" id="r-b4-shazam-meta-machine">'
            '<dt>Machine<a class="field-link" href="#r-b4-shazam-meta-machine"'
            ' title="Link to Machine" aria-label="Link to Machine"></a></dt>'
            f"<dd>AMD Ryzen 9{sep}32 CPUs{sep}128 GiB</dd></div>",
            page,
        )
        self.assertIn(
            "<pre>Applying: mctp: accept MSG_CMSG_COMPAT in recvmsg\n"
            "Patch failed at 0001 mctp: accept MSG_CMSG_COMPAT in recvmsg\n"
            '<span class="fail">error</span>: patch failed: net/mctp/af_mctp.c:292\n'
            "error: net/mctp/af_mctp.c: patch does not apply</pre>",
            page,
        )
        self.assertIn('<dt>Producer</dt><dd><span class="mono">kdevops-ng</span>', page)

    def test_b4_without_cover(self) -> None:
        (self.b4.parent / "series.json").unlink()
        page = self.page("linux", MESSAGE_ID)
        self.assertIn(f"<h1>{MESSAGE_ID}</h1>", page)
        self.assertIn('<dt>Cover letter</dt><dd><span class="muted">not recorded', page)
        self.assertIn(f'<a href="https://lore.kernel.org/all/{MESSAGE_ID}/"', page)
        index = self.page()
        self.assertIn(
            '<td><span class="muted">not recorded</span></td>'
            '<td><span class="muted">not recorded</span></td>'
            '<td class="num"></td><td></td>'
            '<td><span class="badge fail">cannot apply</span></td>',
            index,
        )

    def test_back_links(self) -> None:
        for name in (MESSAGE_ID, MBOX_ID):
            with self.subTest(name=name):
                page = self.page("linux", name)
                self.assertIn('<p><a href="../../index.html">\u2190 Back</a></p>', page)

    def test_local_mbox(self) -> None:
        page = self.page("linux", MBOX_ID)
        self.assertIn(f"<h1>{MBOX_ID}</h1>", page)
        self.assertIn("b4 could not apply the series", page)
        self.assertIn('<section><h2>b4</h2><details id="r-b4-shazam" open>', page)
        self.assertIn('<span class="prompt">$</span> b4 shazam -m xfs.mbx', page)
        self.assertIn(f"The first {render.CUT} of {render.CUT + 1} lines", page)
        self.assertIn('href="./output/b4/shazam.txt"', page)
        whole = self.output / "linux" / MBOX_ID / "output" / "b4" / "shazam.txt"
        self.assertEqual(whole.read_text(), "".join(f"line {n}\n" for n in range(51)))

    def test_index_rows(self) -> None:
        index = self.page()
        href = "./linux/20261103-mctp-v1-1-0123abcd%2Bx%3Dy%40kernel.org/index.html"
        subject = "[PATCH RFC 0/2] Support for wide discards"
        self.assertIn(f'<td><a href="{href}" class="row-link">{subject}</a>', index)
        self.assertIn(
            '<td>A Developer<div class="text-muted-sm">dev@example.org</div></td>'
            '<td>2026-01-01<div class="text-muted-sm">08:30 +0000</div></td>'
            '<td class="num">2</td><td></td>'
            '<td><span class="badge fail">cannot apply</span></td></tr>',
            index,
        )
        self.assertIn(
            '<td><a href="./linux/20261104-xfs-v1-0-1%40local/index.html"'
            f' class="row-link">{MBOX_ID}</a>'
            '<div class="lists"><span class="text-muted-sm">no cover letter</span>',
            index,
        )
        self.assertNotIn("No series yet.", index)
        searched = re.findall(r'<tr data-search="([^"]*)"', index)
        self.assertIn(MBOX_ID.lower(), searched)
        b4 = next(text for text in searched if MESSAGE_ID.lower() in text)
        for word in (subject.lower(), "a developer", "dev@example.org"):
            self.assertIn(word, b4)
        self.assertNotIn("lkml", b4)

    def test_unreadable(self) -> None:
        put(self.b4 / "shazam.json", "{")
        page = self.page("linux", MESSAGE_ID)
        where = f"linux/2026/11/15/{MESSAGE_ID}/b4/shazam.json"
        self.assertIn(f"{where}: not JSON", page)
        self.assertIn('<span class="badge warn">unreadable record</span>', self.page())

    def test_error(self) -> None:
        unapplied(self.records, MESSAGE_ID, "b4/shazam", record("error", "lore down\n"))
        index = self.page()
        self.assertIn(
            '<td><span class="badge error">error, exit 1</span></td></tr>', index
        )

    def test_every_link_resolves(self) -> None:
        self.page()
        for page in sorted(self.output.rglob("*.html")):
            for href in re.findall(r'href="([^"]+)"', page.read_text(encoding="utf-8")):
                if href.startswith("https://"):
                    continue
                path, _, fragment = unquote(href.replace("&amp;", "&")).partition("#")
                path = path.partition("?")[0]
                target = (page.parent / path).resolve() if path else page
                with self.subTest(page=page, href=href):
                    self.assertTrue(target.is_file())
                    if fragment:
                        self.assertIn(f'id="{fragment}"', target.read_text())


class Findings(unittest.TestCase):
    def test_each_tag(self) -> None:
        c = render.Comparison
        comparisons = {
            "make/all": c(Change.PASSES_ON_BOTH),
            "sparse/a": c(Change.INTRODUCED, 3, 0),
            "sparse/b": c(Change.NEW_LINES, 2, 1),
            "sparse/c": c(Change.NO_BASE),
            "sparse/d": c(Change.FIXED, 0, 4),
            "checkpatch.pl": c(Change.UNREADABLE),
            "make/dir-pkg": c(Change.PASSES_ON_BOTH, 0, 2),
            "fstests/z": c(Change.PASSES_ON_BOTH, 1, 0),
            "kernel-doc/e": c(Change.ERRORS),
            "zz/y": c(Change.NO_SERIES),
        }
        page = render.Page(tree({}), SERIES, None, comparisons)
        self.assertEqual(
            render.suite_findings(page),
            '<span class="suite">checkpatch.pl'
            ' <b class="warn" title="1 unreadable">1</b></span>'
            ' <span class="suite">fstests'
            ' <span class="muted" title="1 line new">+1</span></span>'
            ' <span class="suite">kernel-doc'
            ' <b class="error" title="1 with no verdict">1</b></span>'
            f' <span class="suite">make {CHECK}'
            ' <span class="muted" title="2 lines gone">\u22122</span></span>'
            ' <span class="suite">sparse <b class="fail" title="2 introduced">2</b>'
            ' <b class="none" title="1 without a base record">1</b>'
            ' <b class="pass" title="1 fixed">1</b>'
            ' <span class="muted" title="5 lines new">+5</span>'
            ' <span class="muted" title="5 lines gone">\u22125</span></span>'
            ' <span class="suite">zz'
            ' <b class="none" title="1 without a series record">1</b></span>',
        )
        opened = [key for key in comparisons if render.prominent(page, key)]
        self.assertEqual(opened, ["sparse/a", "sparse/b", "kernel-doc/e"])

    def test_own_records(self) -> None:
        c, own, added = (
            render.Comparison,
            render.Own.SERIES_ONLY,
            render.Own.NEW_IN_SERIES,
        )
        silent = {
            "check/checkpatch": c(Change.PASSES_ON_BOTH, own=own),
            "check/w1/new.o": c(Change.PASSES_ON_BOTH, own=added),
        }
        page = render.Page(tree({}), SERIES, None, silent)
        self.assertEqual(
            render.suite_findings(page), f'<span class="suite">check {CHECK}</span>'
        )
        self.assertEqual([render.prominent(page, key) for key in silent], [False] * 2)
        found = {
            "check/checkpatch": c(Change.INTRODUCED, own=own),
            "check/w1/new.o": c(Change.INTRODUCED, 1, own=added),
            "check/w1/b.o": c(Change.PASSES_ON_BOTH, 2, own=added),
            "check/w1/a.o": c(Change.NO_BASE),
        }
        page = render.Page(tree({"check/w1/a.o": parsed("fail")}), SERIES, None, found)
        self.assertEqual(
            render.suite_findings(page),
            '<span class="suite">check <b class="fail" title="2 introduced">2</b>'
            ' <b class="none" title="1 without a base record">1</b>'
            ' <span class="muted" title="3 lines new">+3</span></span>',
        )
        self.assertEqual(
            [render.prominent(page, key) for key in found], [True, True, False, True]
        )
        passed = render.Page(tree({"check/w1/a.o": parsed()}), SERIES, None, found)
        self.assertFalse(render.prominent(passed, "check/w1/a.o"))
        introduced = render.Page(
            tree({}), SERIES, None, {"make/all": c(Change.INTRODUCED)}
        )
        self.assertTrue(render.prominent(introduced, "make/all"))

    def test_not_a_series(self) -> None:
        page = render.Page(tree({}), None, None, {})
        self.assertIn("not set against a base", render.suite_findings(page))

    def test_index_columns(self) -> None:
        cover = render.cover_from(fixture("m@x"))
        self.assertEqual(
            render.author_parts(cover, SERIES), ("A Developer", "dev@example.org")
        )
        self.assertEqual(render.author_parts(None, SERIES), ("A B", "a@x"))
        three = render.Series("b", "v1", SERIES.commits * 3, ())
        self.assertEqual(render.index_title(None, three), "s and 2 more")
        self.assertEqual(render.index_title(cover, three), cover.subject)

    def test_date_and_time(self) -> None:
        cover = render.cover_from(fixture("m@x"))
        self.assertEqual(
            render.date_html(cover),
            '2026-01-01<div class="text-muted-sm">08:30 +0000</div>',
        )
        unknown = render.Cover("", "", "Tue, 29 Sep 2026 13:17:10 -0000", "")
        self.assertEqual(
            render.date_html(unknown),
            '2026-09-29<div class="text-muted-sm">13:17</div>',
        )
        odd = render.Cover("", "", "<garbage>", "")
        self.assertEqual(render.date_html(odd), "&lt;garbage&gt;")
        self.assertIn("not recorded", render.date_html(None))


class Lists(unittest.TestCase):
    def test_short_names(self) -> None:
        self.assertEqual(render.list_name("linux-kernel@vger.kernel.org"), "LKML")
        self.assertEqual(render.list_name("Linux-Kernel@VGER.kernel.org"), "LKML")
        self.assertEqual(
            render.list_name("linux-nvme@lists.infradead.org"), "linux-nvme"
        )

    def test_tag(self) -> None:
        self.assertEqual(
            render.list_tag("linux-block@vger.kernel.org"),
            '<span class="tag" title="linux-block@vger.kernel.org">linux-block</span>',
        )
        self.assertEqual(
            render.list_tag('<x>"@y'),
            '<span class="tag" title="&lt;x&gt;&quot;@y">&lt;x&gt;&quot;</span>',
        )


def without(data: Mapping[str, object], name: str) -> dict[str, object]:
    return {k: v for k, v in data.items() if k != name}


class Parse(unittest.TestCase):
    def test_reasons(self) -> None:
        one = entry()
        seen = invocation()
        none: list[object] = []
        cases: tuple[tuple[object, str], ...] = (
            (5, "not a JSON object"),
            ("status unknown", "not a JSON object"),
            (["status"], "not a JSON object"),
            (record(schema=2), "schema is not 1"),
            (record(schema=True), "schema is not an integer"),
            (without(record(), "subject"), "no subject"),
            ({**record(), "subject": "s"}, "subject is not a JSON object"),
            ({**record(), "subject": {"commit": TIP}}, "no project"),
            ({**record(), "subject": {"project": "linux"}}, "no commit"),
            (record(file=1), "file is not a string"),
            (record(build="b"), "entry 1: build is not a JSON object"),
            (
                record(build={**BUILT, "compiler": "tcc"}),
                "entry 1: compiler is not clang or gcc",
            ),
            (
                record(build={**BUILT, "configuration": []}),
                "entry 1: configuration is empty",
            ),
            (
                record(build={**BUILT, "arch": "x86_64/x"}),
                "entry 1: arch is no ARCH of kbuild's",
            ),
            (
                {**record(), "subject": {"project": "linux", "message_id": "a/b@c"}},
                "message_id is not a Message-ID",
            ),
            ({**record(), "entries": none}, "entries is empty"),
            ({**record(), "entries": [5]}, "entry 1: an entry is not a JSON object"),
            (
                record(status="flaky"),
                "entry 1: status is not pass, fail, skip or error",
            ),
            (record(exit=True), "entry 1: exit is not an integer"),
            (record(output=None), "entry 1: output is not a string"),
            (record(command=["make"]), "entry 1: command is not a string"),
            (record(env={"A": 1}), "entry 1: env is not a JSON object of strings"),
            (record(tools=[]), "entry 1: tools is empty"),
            (record(tools=[{"name": "x"}]), "entry 1: no version"),
            (record(config=5), "entry 1: config is not a string"),
            (
                {**record(), "entries": [one, without(one, "command")]},
                "entry 2: no command",
            ),
            (
                {**record(), "entries": [{**one, "invocations": none}]},
                "entry 1: invocations is empty",
            ),
            (record(seconds="<x>"), "entry 1: seconds is not a number of seconds"),
            (record(producer="me"), "entry 1: producer is not a JSON object"),
            (
                {
                    **record(),
                    "entries": [{**one, "invocations": [without(seen, "started")]}],
                },
                "entry 1: no started",
            ),
            (
                record(machine={**MACHINE, "cpus": "16"}),
                "entry 1: cpus is not an integer",
            ),
            (
                record(machine={**MACHINE, "memory": True}),
                "entry 1: memory is not an integer",
            ),
            (record(machine=without(MACHINE, "arch")), "entry 1: no arch"),
            (
                {
                    **record(),
                    "entries": [{**one, "invocations": [without(seen, "origin")]}],
                },
                "entry 1: no origin",
            ),
            (record(run=7), "entry 1: run is not a string"),
            (record(resources=[]), "entry 1: resources is not a JSON object"),
            (record(resources={"gpu": {}}), "entry 1: resources has no gpu"),
            (record(server={"gpu": {}}), "entry 1: server has no gpu"),
            (
                record(server={"io": {"read_bytes": -1}}),
                "entry 1: server: io read_bytes is negative",
            ),
            (
                record(resources={"cpu": {"idle_seconds": 1}}),
                "entry 1: resources: cpu has no idle_seconds",
            ),
            (
                record(resources={"memory": {"peak": 1.5}}),
                "entry 1: resources: memory peak is not an integer",
            ),
            (
                record(resources={"cpu": {"seconds": "2"}}),
                "entry 1: resources: cpu seconds is not a number",
            ),
            (
                record(resources={"io": {"read_bytes": -1}}),
                "entry 1: resources: io read_bytes is negative",
            ),
        )
        for data, reason in cases:
            with self.subTest(data=data):
                with self.assertRaises(render.RecordError) as raised:
                    render.parse_record(data)
                self.assertEqual(str(raised.exception), reason)

    def test_optional(self) -> None:
        bare = render.parse_record(record())
        self.assertEqual((bare.output, bare.config, bare.file), ("", None, None))
        self.assertFalse(bare.series_check)
        commit_fields = commit()
        self.assertEqual(render.parse_commit(commit_fields).link, "")
        self.assertEqual(
            render.parse_commit({**commit_fields, "link": LINK}).link, LINK
        )
        for broken, reason in (
            ({**commit_fields, "link": None}, "link is not a string"),
            (without(commit_fields, "link"), "no link"),
        ):
            with self.subTest(reason=reason):
                with self.assertRaises(render.RecordError) as raised:
                    render.parse_commit(broken)
                self.assertEqual(str(raised.exception), reason)

    def test_series(self) -> None:
        series = render.parse_series(
            series_json(
                commit(),
                message_id="m@x",
                ref="xfs-fix",
                added=["a.c"],
                trees=[{"remote": "kdevops", "url": "https://github.com/x/linux"}],
            )
        )
        self.assertEqual(
            (series.message_id, series.ref, series.added, series.objects),
            ("m@x", "xfs-fix", ("a.c",), None),
        )
        self.assertEqual(
            series.trees, (render.BaseTree("kdevops", "https://github.com/x/linux"),)
        )
        lists = ["linux-block@vger.kernel.org", "linux-kernel@vger.kernel.org"]
        self.assertEqual(
            render.parse_series(series_json(lists=lists)).lists,
            ("linux-kernel@vger.kernel.org", "linux-block@vger.kernel.org"),
        )
        for data, reason in (
            (series_json(sources=[1]), "sources is not a list of strings"),
            (without(series_json(), "lists"), "no lists"),
            (series_json(lists=[1]), "lists is not a list of strings"),
            (without(series_json(), "ref"), "no ref"),
            (without(series_json(), "trees"), "no trees"),
            (series_json(message_id="../../x"), "message_id is not a Message-ID"),
            (series_json(message_id="a@b/c"), "message_id is not a Message-ID"),
            (series_json(schema=2), "schema is not 1"),
        ):
            with self.subTest(reason=reason):
                with self.assertRaises(render.RecordError) as raised:
                    render.parse_series(data)
                self.assertEqual(str(raised.exception), reason)

    def test_objects(self) -> None:
        objects: dict[str, object] = {"schema": 1, "commit": TIP, "config": CONFIGURED}
        none: list[str] = []
        self.assertEqual(
            render.parse_objects({**objects, "objects": ["a.o"], "unbuilt": ["b.c"]}),
            (("a.o",), ("b.c",)),
        )
        for data, reason in (
            ({**objects, "objects": none}, "no unbuilt"),
            (without(objects, "commit"), "no commit"),
            ({**without(objects, "config"), "unbuilt": none}, "no config"),
        ):
            with self.subTest(reason=reason):
                with self.assertRaises(render.RecordError) as raised:
                    render.parse_objects(data)
                self.assertEqual(str(raised.exception), reason)


class CoverLetter(unittest.TestCase):
    def test_fixture(self) -> None:
        """What krecord writes of a first message is what the pages show of it."""
        posted = fixture("m@x")
        cover = render.cover_from(posted)
        self.assertEqual(
            dataclasses.replace(cover, text=""),
            render.Cover(
                subject="[PATCH RFC 0/2] Support for wide discards",
                author="A Developer <dev@example.org>",
                date="Thu, 01 Jan 2026 08:30:00 +0000",
                message_id="m@x",
                change_id="20260101-topic-0123456789ab",
                patches=2,
            ),
        )
        self.assertEqual(cover.text, posted["text"])
        self.assertTrue(cover.text)

    def test_fields_a_page_cannot_show(self) -> None:
        for field, value, reason in (
            (
                "date",
                "Thu, 01 Jan 2026 09:30:00 +0100",
                "the cover's date is no time in UTC",
            ),
            ("patches", "2", "patches is not an integer"),
            ("subject", None, "subject is not a string"),
            ("schema", 2, "schema is not 1"),
        ):
            with (
                self.subTest(field=field),
                tempfile.TemporaryDirectory() as records,
            ):
                file = dated(Path(records), "linux", "m@x") / "series.json"
                put(file, fixture("m@x") | {field: value})
                cover = render.load_cover(Path(records), file)
                path = "linux/2026/11/15/m@x/series.json"
                self.assertEqual(cover, render.Unreadable(path, reason))

    def test_thread_url(self) -> None:
        bare = "20260101-topic-v1-0-0123456789ab@example.org"
        self.assertEqual(
            render.thread_url(f"<{bare}>"), f"https://lore.kernel.org/all/{bare}/"
        )
        self.assertEqual(
            render.thread_url(" <a/b c+d=e@f> "),
            "https://lore.kernel.org/all/a%2Fb%20c+d=e@f/",
        )
        self.assertIsNone(render.thread_url(""))
        self.assertIsNone(render.thread_url("<>"))

    def test_thread_from_series(self) -> None:
        bare = "20261104-cache-v8-0-eea5b90e4318@kernel.org"
        thread = f"https://lore.kernel.org/all/{bare}/"
        for cover in (render.Cover("", "", "", ""), None):
            items = dict(render.cover_items(cover, bare))
            self.assertIn(thread, items["Thread"])
        self.assertNotIn("Thread", dict(render.cover_items(None)))


class Links(unittest.TestCase):
    def test_web_link(self) -> None:
        self.assertEqual(render.web_link(LINK), LINK)
        for value in (
            "",
            "javascript:alert(1)",
            f" {LINK}",
            "https://",
            "patch.msgid.link/x",
            "data:text/html,x",
        ):
            with self.subTest(value=value):
                self.assertIsNone(render.web_link(value))

    def test_revision(self) -> None:
        self.assertEqual(
            render.revision_html(f"{SHA}-dirty", COMMITS),
            f'<a href="https://github.com/linux-kdevops/kdevops-ng/commit/{SHA}"'
            f' class="mono">{SHA[:12]}-dirty</a>',
        )
        self.assertEqual(
            render.revision_html("unknown", COMMITS),
            '<span class="mono">unknown</span>',
        )
        self.assertEqual(
            render.revision_html(SHA[:12], COMMITS),
            f'<span class="mono">{SHA[:12]}</span>',
        )

    def test_producer(self) -> None:
        self.assertEqual(
            render.producer_html(render.Producer("kdevops-ng", SHA)),
            '<span class="mono">kdevops-ng</span> <a href="https://github.com/'
            f'linux-kdevops/kdevops-ng/commit/{SHA}" class="mono">{SHA[:12]}</a>',
        )
        self.assertEqual(
            render.producer_html(render.Producer("other-ci", SHA)),
            f'<span class="mono">other-ci</span> <span class="mono">{SHA}</span>',
        )
        self.assertEqual(
            render.producer_html(render.Producer("<x>", "4.2")),
            '<span class="mono">&lt;x&gt;</span> <span class="mono">4.2</span>',
        )

    def test_tools(self) -> None:
        blktests = {"name": "blktests", "version": "", "build": "79c32fb31b7b"}
        tools = [{**blktests, "url": "https://e.org/c?a=1&b=2"}, CLANG]
        self.assertEqual(
            render.command_html(render.parse_record(record(tools=tools))),
            '<p class="step mono"><span class="prompt">$</span>'
            " ARCH=x86_64 LLVM=1 make -s</p>",
        )
        self.assertEqual(
            render.tools_html(render.parse_record(record(tools=tools))),
            '<dl class="meta"><dt>Tools</dt><dd><ul class="tools">'
            '<li>blktests <span class="muted">(<a href='
            '"https://e.org/c?a=1&amp;b=2">79c32fb31b7b</a>)</span></li>'
            '<li>clang 21.1.8 <span class="muted">(/nix/store/x-clang-21.1.8)'
            "</span></li></ul></dd></dl>",
        )
        unsafe = {"name": "<x>", "version": "<v>", "build": "<b>"}
        for url in ("javascript:alert(1)", "data:text/html,x", " https://e.org"):
            with self.subTest(url=url):
                tools = [{**unsafe, "url": url}]
                shown = render.tools_html(render.parse_record(record(tools=tools)))
                self.assertIn(
                    '<dt>Tools</dt><dd>&lt;x&gt; &lt;v&gt; <span class="muted">'
                    "(&lt;b&gt;)</span></dd>",
                    shown,
                )
                self.assertNotIn("href", shown)

    def test_tools_once_a_section(self) -> None:
        linked = render.parse_record(
            record(tools=[{**CLANG, "url": "https://e.org/clang"}])
        )
        records: dict[str, render.Entry] = {
            "make/all": parsed(),
            "make/modules": parsed(),
            "sparse/x": parsed(),
            "sparse/y": linked,
            "b4/am": parsed(),
        }
        page = render.tree_page(render.Page(tree(records), None, None, {}), "")
        line = render.tools_html(parsed())
        self.assertEqual(page.count("<dt>Tools</dt><dd>clang "), 4)
        self.assertEqual(page.count(f"<h2>make</h2>{line}<div><details"), 1)
        self.assertEqual(page.count(f"</p>{line}"), 2)
        self.assertEqual(page.count("</p>" + render.tools_html(linked)), 1)
        self.assertIn("<h2>sparse</h2><div><details", page)
        self.assertIn("<h2>b4</h2><div><details", page)


def linux(commit: str) -> render.Tree:
    return render.Tree("linux", commit, as_build(B), {}, None, None, None)


class CodeLinks(unittest.TestCase):
    CODE = "https://github.com/linux-kdevops/linux/blob"
    SERIES = render.Series(
        "c8c53d669d4e45b3a804013251a34387d7e11bfb",
        "v7.3-13641-gc8c53d669d4e",
        (render.Commit("0bc757dd81463e77fdb63ce9456bfdeff44fffe8", "s", "A <a@x>"),),
        (),
    )

    def test_revision(self) -> None:
        head = linux("v7.3-13642-g0bc757dd8146")
        base = linux(self.SERIES.base_name)
        self.assertEqual(
            render.revision(head, self.SERIES), self.SERIES.commits[0].commit
        )
        self.assertEqual(render.revision(base, self.SERIES), self.SERIES.base)
        self.assertEqual(render.revision(base, None), "c8c53d669d4e")
        self.assertEqual(render.revision(linux("v7.3"), None), "v7.3")

    def test_linked(self) -> None:
        cited = render.cites(linux("v7.3-1-gabcdef012345"), None)
        self.assertIsNotNone(cited)
        code = f"{self.CODE}/abcdef012345"
        self.assertEqual(
            render.pictured("../block/blk-mq.h:146:9: error: x <y>", cited),
            f'<a href="{code}/block/blk-mq.h#L146">../block/blk-mq.h:146</a>'
            ":9: error: x &lt;y&gt;",
        )
        for line, href in (
            ("Warning: block/blk-mq.c:3281 No description", "block/blk-mq.c#L3281"),
            ("#12: FILE: fs/xfs/xfs_rtalloc.c:735:", "fs/xfs/xfs_rtalloc.c#L735"),
            ("./fs/a.c:12:3-5: WARNING x", "fs/a.c#L12"),
            (
                "make[4]: *** [../scripts/Makefile.build:290: x.o]",
                "scripts/Makefile.build#L290",
            ),
        ):
            with self.subTest(line=line):
                self.assertIn(f"{code}/{href}", render.pictured(line, cited))
        for line in (
            "/nix/store/0abc-glibc/include/stdio.h:3:1: note: here",
            "./include/generated/autoconf.h:5:1: warning: x",
            "Execution continues on line 734",
            "17:45:36",
        ):
            with self.subTest(line=line):
                self.assertNotIn("<a ", render.pictured(line, cited))
        self.assertIsNone(render.cites(tree({}), None))

    def test_gone_links_to_the_base(self) -> None:
        cited = render.cites(linux("v7.3-13642-g0bc757dd8146"), self.SERIES)
        base = render.cites(linux(self.SERIES.base_name), self.SERIES)
        rows = (
            render.Row(render.Mark.GONE, "a.c:1:1: error: x"),
            render.Row(render.Mark.ADDED, "a.c:2:1: error: y"),
        )
        html = render.diff_html(rows, 0, cited, base)
        self.assertIn(f"{self.CODE}/{self.SERIES.base}/a.c#L1", html)
        self.assertIn(f"{self.CODE}/{self.SERIES.commits[0].commit}/a.c#L2", html)


B1, B2 = "b1/x86_64/clang", "b2/x86_64/clang"
# The cover letter in FIXTURES, by its Message-ID.
THREAD = "20260101-topic-v1-0-0123456789ab@example.org"
# The lists its Cc names, as series.json holds them.
LISTS = [
    "linux-block@vger.kernel.org",
    "linux-kernel@vger.kernel.org",
    "linux-nvme@lists.infradead.org",
]


class SeriesPage(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.records = self.dir / "records"
        self.output = self.dir / "public"

    def make(
        self, *, cover: bool, link: str | None, revision: str | None, **fields: object
    ) -> None:
        """A base v1 built as B1, and a series on it built as B1 and B2.

        fields go into the series' series.json.
        """
        producer = kdevops_ng(revision) if revision else PRODUCER
        base = released(self.records, "linux", "v1")
        put_built(base, "make/all.json", record(producer=producer), B1)
        put_built(base, "sparse/x.json", record("fail", "w\n", producer=producer), B1)
        patch = commit("nvme: x", link=link or "")
        message_id = fields.pop("message_id", THREAD if cover else "")
        series = applied(self.records, "linux", str(message_id), "v1-1-gabc")
        for build in (B1, B2):
            put_built(series, "make/all.json", record(producer=producer), build)
            put_built(series, "sparse/x.json", record("fail", "w\nnew\n"), build)
        if "cover_kept" in fields:
            fields["cover"] = fields.pop("cover_kept")
        put(series / "series.json", series_json(patch, message_id=message_id, **fields))
        if cover:
            post(self.records, THREAD, fixture(THREAD))
        put(
            dated(self.records, "linux", "v2") / "series.json",
            series_json(commit("lonely")),
        )
        render.make_site(self.records, self.output)

    def page(self, *parts: str) -> str:
        return uncovered(
            self.output.joinpath(*parts, "index.html").read_text(encoding="utf-8")
        )

    def root(self, name: str) -> str:
        return uncovered((self.output / name).read_text(encoding="utf-8"))

    def test_one_row_per_series(self) -> None:
        self.make(cover=False, link=None, revision=None)
        index = self.page()
        self.assertEqual(index.count('href="./linux/v1-1-gabc/index.html"'), 1)
        self.assertIn(
            f'<div><a href="./linux/v1-1-gabc/{B1}/index.html" class="mono">'
            f"{label(B1)}</a>"
            f' <span class="suite">make {CHECK}</span>'
            ' <span class="suite">sparse <b class="fail" title="1 introduced">1</b>'
            ' <span class="muted" title="1 line new">+1</span></span></div>',
            index,
        )
        self.assertIn(
            f'<div><a href="./linux/v1-1-gabc/{B2}/index.html" class="mono">'
            f"{label(B2)}</a>"
            ' <span class="suite">make'
            ' <b class="none" title="1 without a base record">1</b></span>',
            index,
        )
        self.assertIn(
            '<a href="./linux/v1/index.html" class="mono row-link">v1</a></td><td>'
            f'<div><a href="./linux/v1/{B1}/index.html" class="mono">{label(B1)}</a>'
            ' <span class="badge fail">1 failing</span></div></td>',
            self.root("bases.html"),
        )

    def test_back_links(self) -> None:
        self.make(cover=True, link=None, revision=None)
        up = "../../../../../linux"
        for parts, href in (
            (("linux", "v1-1-gabc"), "../../index.html"),
            (("linux", "v1"), "../../bases.html"),
            (("linux", "v1-1-gabc", *B1.split("/")), f"{up}/v1-1-gabc/index.html"),
            (("linux", "v1", *B1.split("/")), f"{up}/v1/index.html"),
        ):
            with self.subTest(page=parts):
                page = self.page(*parts)
                self.assertIn(
                    f'<p><a href="{href}">\u2190 Back</a></p>\n<section>', page
                )
        index = self.page()
        base = render.base_commit_html("linux", render.parse_series(series_json()))
        self.assertIn(f'class="mono">v1</a> {base}</td>', index)
        self.assertIn(f"{base}</dd>", self.page("linux", "v1-1-gabc"))
        self.assertIn(f"{base}</dd>", self.page("linux", "v1-1-gabc", *B1.split("/")))

    def test_row_links(self) -> None:
        self.make(cover=True, link=LINK, revision=SHA)
        raw = {
            name: self.output.joinpath(*name).read_text(encoding="utf-8")
            for name in (
                ("index.html",),
                ("bases.html",),
                ("search.html",),
                ("linux", "v1-1-gabc", "index.html"),
                ("linux", "v1", "index.html"),
            )
        }
        table = re.compile(
            r'<table class="(?:fixed )?rows(?: bases)?">.*?<tbody>(.*?)</tbody>',
            re.DOTALL,
        )
        main = re.compile(r'<a href="([^"]+)" class="(?:mono )?row-link">')
        cover = re.compile(
            r'<a class="row-cover" href="([^"]+)" tabindex="-1" aria-hidden="true">'
        )
        for name, page in raw.items():
            bodies = table.findall(page)
            self.assertTrue(bodies, name)
            for row in re.findall(r"<tr[^>]*>(.*?)</tr>", "".join(bodies)):
                cells = re.findall(r"<td[^>]*>(.*?)</td>", row)
                links = main.findall(cells[0])
                self.assertEqual(len(links), 1, row)
                self.assertNotIn("row-cover", cells[0])
                for cell in cells[1:]:
                    self.assertEqual(cover.findall(cell), links, cell)
                    self.assertNotIn("row-link", cell)
        index = uncovered(raw[("index.html",)])
        self.assertIn('<table class="fixed rows">', index)
        self.assertIn(
            f'<a href="./linux/v1-1-gabc/{B1}/index.html" class="mono">{label(B1)}</a>',
            index,
        )
        self.assertIn(
            f'<a href="../../linux/v1-1-gabc/{B1}/index.html" class="mono row-link">'
            '<span class="mono nowrap">b1</span></a>',
            raw[("linux", "v1-1-gabc", "index.html")],
        )
        for rule in (
            "table.rows tbody tr { cursor: pointer; }",
            "table.rows tbody td { position: relative; }",
            "a.row-link { color: inherit; text-decoration: none; }",
            'a.row-link::after { content: ""; position: absolute; inset: 0; }',
            "a.row-cover { position: absolute; inset: 0; }",
            "a.row-link:focus-visible::after { outline: 2px solid var(--link);",
            "table.rows tbody tr:focus-within { background: var(--hover); }",
            "table.rows a:not(.row-link, .row-cover), table.rows [title] {",
        ):
            self.assertIn(rule, render.STYLE)
        for rule in re.findall(r"([^{}]*)\{([^{}]*)\}", render.STYLE):
            if re.search(r"\btr\b", rule[0]):
                self.assertNotIn("position", rule[1], rule[0])
        for name in (".controls {", ".pagination {"):
            start = render.STYLE.index(name)
            rule = render.STYLE[start : render.STYLE.index("}", start)]
            self.assertIn("position: relative; z-index: 2;", rule)

    def test_diff_page(self) -> None:
        self.make(cover=False, link=None, revision=None)
        page = self.page("linux", "v1-1-gabc", *B1.split("/"))
        self.assertIn('<details id="r-sparse-x" open>', page)
        self.assertIn('<details id="r-make-all"><summary>', page)
        self.assertIn(
            '<input type="checkbox" class="toggle series" id="series-r-sparse-x">'
            '<input type="checkbox" class="toggle base" id="base-r-sparse-x">'
            '<p class="note toggles">'
            '<label for="series-r-sparse-x" class="series">series output</label>'
            '<label for="base-r-sparse-x" class="base">base output</label>'
            f'<a href="../../../../../linux/v1/{B1}/index.html#r-sparse-x">'
            "base page</a></p>"
            '<div class="out series"><p class="note text-muted-sm">series output</p>'
            "<pre>w\nnew</pre></div>"
            '<div class="out base"><p class="note text-muted-sm">base output</p>'
            "<pre>w</pre></div></div>",
            page,
        )
        self.assertIn('<pre><span class="same">w</span>\n<span class="added">new', page)
        self.assertIn("fails on base and series, +1 \u22120", page)
        self.assertIn(
            '<p class="step mono" id="r-make-all-command">'
            '<span class="prompt">$</span> ARCH=x86_64 LLVM=1 make -s'
            '<a class="entry-link" href="#r-make-all-command"'
            ' title="Link to Command" aria-label="Link to Command"></a></p>',
            page,
        )
        self.assertFalse(
            self.output.joinpath("linux", "v1-1-gabc", B1, "output").exists()
        )
        base = self.page("linux", "v1", *B1.split("/"))
        self.assertIn('<details id="r-sparse-x"><summary>', base)
        self.assertIn("<pre>w</pre>", base)
        self.assertNotIn('class="same"', base)
        alone = self.page("linux", "v1-1-gabc", *B2.split("/"))
        self.assertIn('<details id="r-sparse-x" open>', alone)
        self.assertIn("<pre>w\nnew</pre>", alone)
        self.assertNotIn("series output", alone)

    def test_differing_first(self) -> None:
        base = released(self.records, "p", "v1")
        series = dated(self.records, "p", "v1-1-gx")
        for directory, extra in ((base, ""), (series, "z\n")):
            put_built(directory, "sparse/a.json", record("pass", "same\n"))
            put_built(directory, "sparse/b.json", record("fail", "y\n" + extra))
        put(dated(self.records, "p", "v1-1-gx") / "series.json", series_json(commit()))
        render.make_site(self.records, self.output)
        page = self.page("p", "v1-1-gx", *B.split("/"))
        self.assertLess(page.index('id="r-sparse-b"'), page.index('id="r-sparse-a"'))

    def test_own_records_and_others(self) -> None:
        base = released(self.records, "p", "v1")
        tip = dated(self.records, "p", "v1-1-gx")
        put_built(base, "clang/a.o.json", record(file="a.o"))
        put_built(base, "clang/other.o.json", record("fail", "other\n", file="other.o"))
        configured = {"config": CONFIGURED}
        put_built(tip, "clang/a.o.json", record(file="a.o", **configured))
        put_built(
            tip, "clang/new.o.json", record("fail", "w\n", file="new.o", **configured)
        )
        put(tip / "checkpatch.pl.json", record("fail", "e\n", range=RANGE))
        put(tip / "get_maintainer.pl.json", record("pass", "m\n", range=RANGE))
        objects = {"schema": 1, "commit": TIP, "config": CONFIGURED}
        objects |= {"objects": ["a.o", "new.o"], "unbuilt": ["x/y.c"]}
        put(tip / "objects" / f"{CONFIGURED[7:]}.json", objects)
        put(
            tip / "series.json",
            series_json(commit(), sources=["a.c", "new.c"], added=["new.c"]),
        )
        render.make_site(self.records, self.output)
        index = self.page()
        self.assertIn(
            'class="mono">no build</a> <span class="suite">checkpatch.pl'
            ' <b class="fail" title="1 introduced">1</b></span>'
            f' <span class="suite">get_maintainer.pl {CHECK}</span>',
            index,
        )
        self.assertIn(
            f'class="mono">{label(B)}</a>'
            ' <span class="suite">clang <b class="fail" title="1 introduced">1</b>'
            ' <span class="muted" title="1 line new">+1</span></span>',
            index,
        )
        # No build has a row of its own, its name across the three columns.
        self.assertIn(
            '<tr><td colspan="3"><a href="../../p/v1-1-gx/-/index.html"'
            ' class="mono row-link">no build</a></td><td><span class="suite">',
            self.page("p", "v1-1-gx"),
        )
        page = self.page("p", "v1-1-gx", render.NO_BUILD_DIR)
        self.assertIn('<dt>Build</dt><dd><span class="mono">no build</span></dd>', page)
        self.assertNotIn("<dt>Arch</dt>", page)
        self.assertIn(
            '<details id="r-checkpatch.pl" open><summary>'
            '<span class="mono">checkpatch.pl</span>'
            '<span class="badge fail">series check, introduced</span>',
            page,
        )
        # "series check" gives no verdict, so the record's own badge stays.
        self.assertIn(
            '<details id="r-get_maintainer.pl"><summary>'
            '<span class="mono">get_maintainer.pl</span>'
            '<span class="badge pass">pass</span>'
            '<span class="badge none">series check</span>',
            page,
        )
        page = self.page("p", "v1-1-gx", *B.split("/"))
        self.assertNotIn("checkpatch.pl", page)
        self.assertIn(
            '<details id="r-clang-new.o" open><summary>'
            '<span class="mono">new.o</span>'
            '<span class="badge fail">new file, introduced, +1</span>',
            page,
        )
        self.assertIn("<pre>w</pre>", page)
        self.assertNotIn("other", page)
        self.assertNotIn("objects", page)
        self.assertIn("<dt>Not built</dt><dd>x/y.c</dd>", page)

    def test_no_build_named_by_target_list(self) -> None:
        runs = (("softmmu", "pass", 2), ("softmm", "fail", 3), ("user", "fail", 1))
        entries = [
            entry(
                status,
                command=f"configure --target-list=x86_64-{targets}",
                started=f"2026-01-0{day}T00:00:00Z",
            )
            for targets, status, day in runs
        ]
        configure = {**record(), "entries": entries}
        put(released(self.records, "qemu", "v2") / "configure.json", configure)
        put(released(self.records, "p", "v2") / "checkpatch.pl.json", record())
        render.make_site(self.records, self.output)
        page = self.page("qemu", "v2", render.NO_BUILD_DIR)
        self.assertIn("<title>v2 (x86_64-softmmu)</title>", page)
        self.assertIn(
            '<dt>Build</dt><dd><span class="mono">x86_64-softmmu</span></dd>', page
        )
        self.assertIn(">x86_64-softmmu</a>", self.page("qemu", "v2"))
        self.assertIn(">x86_64-softmmu</a>", self.root("qemu-bases.html"))
        self.assertNotIn("no build", page)
        entries[0] |= {"status": "fail", "exit": 1}
        put(released(self.records, "qemu", "v2") / "configure.json", configure)
        kernel, qemu = sorted(render.load(self.records, {}), key=lambda t: t.project)
        self.assertEqual((qemu.named, qemu.build), ("x86_64-softmm", None))
        self.assertEqual(qemu.parts[2:], (render.NO_BUILD_DIR,))
        self.assertEqual(kernel.named, render.NO_BUILD)
        page = self.page("p", "v2", render.NO_BUILD_DIR)
        self.assertIn('<dt>Build</dt><dd><span class="mono">no build</span></dd>', page)

    def test_commit_without_builds_skipped(self) -> None:
        self.make(cover=False, link=None, revision=None)
        self.assertFalse((self.output / "linux" / "v2").exists())
        self.assertNotIn("lonely", self.page())

    def test_overviews(self) -> None:
        self.make(cover=False, link=None, revision=None)
        series = self.page("linux", "v1-1-gabc")
        self.assertIn('<p class="muted mono">v1-1-gabc</p>', series)
        self.assertIn('href="../../linux/v1/index.html" class="mono">v1</a>', series)
        self.assertIn(
            "<th>Configuration</th><th>Arch</th><th>Compiler</th><th>Findings</th>"
            "<th>Producer</th>",
            series,
        )
        self.assertIn(f'href="../../linux/v1-1-gabc/{B2}/index.html"', series)
        self.assertNotIn("<dt>Ref</dt>", series)
        base = self.page("linux", "v1")
        self.assertIn('<h1 class="mono">v1</h1>', base)
        self.assertIn(
            '<td class="num">2</td><td class="num">'
            '<span class="badge fail">1 failing</span></td>',
            base,
        )
        build = self.page("linux", "v1-1-gabc", *B1.split("/"))
        self.assertIn(
            '<a href="../../../../../linux/v1-1-gabc/index.html" class="mono">'
            "v1-1-gabc</a>",
            build,
        )
        self.assertIn(f'href="../../../../../linux/v1/{B1}/index.html"', build)
        self.assertIn(
            "(no records of this build)",
            self.page("linux", "v1-1-gabc", *B2.split("/")),
        )

    def test_build_columns(self) -> None:
        """A table of builds names each by its configuration, arch and compiler."""
        self.make(cover=False, link=None, revision=None)
        head = "<th>Configuration</th><th>Arch</th><th>Compiler</th>"
        for commit, after in (
            ("v1-1-gabc", "<th>Findings</th>"),
            ("v1", '<th class="num">Records</th>'),
        ):
            with self.subTest(commit=commit):
                overview = self.page("linux", commit)
                self.assertIn(f"<thead><tr>{head}{after}", overview)
                self.assertNotIn("<th>Build</th>", overview)
                self.assertIn(
                    f'<tr><td><a href="../../linux/{commit}/{B1}/index.html"'
                    ' class="mono row-link"><span class="mono nowrap">b1</span></a>'
                    '</td><td><span class="mono">x86_64</span></td>'
                    '<td><span class="mono">clang</span></td><td',
                    overview,
                )

    def test_build_header(self) -> None:
        """A build's page names its configuration, arch and compiler apart."""
        self.make(cover=False, link=None, revision=None)
        build = self.page("linux", "v1-1-gabc", *B1.split("/"))
        self.assertIn(
            '<dt>Configuration</dt><dd><span class="mono nowrap">b1</span></dd>'
            '<dt>Arch</dt><dd><span class="mono">x86_64</span></dd>'
            '<dt>Compiler</dt><dd><span class="mono">clang</span></dd>',
            build,
        )
        self.assertNotIn("<dt>Build</dt>", build)
        self.assertIn("<title>nvme: x (b1 for x86_64 with clang)</title>", build)
        self.assertIn(
            'class="mono">v1-1-gabc</a> <span class="mono">b1 for x86_64 with'
            " clang</span></p>",
            build,
        )

    def test_ref_and_trees(self) -> None:
        tree = {"remote": "kdevops", "url": "https://github.com/linux-kdevops/linux"}
        self.make(cover=False, link=None, revision=None, ref="xfs-fix", trees=[tree])
        series = self.page("linux", "v1-1-gabc")
        self.assertIn('<dt>Ref</dt><dd><span class="mono">xfs-fix</span></dd>', series)
        self.assertIn(
            '<p class="muted mono"><a href="https://github.com/linux-kdevops/linux/'
            f'commit/{TIP}" class="mono" title="kdevops">v1-1-gabc</a></p>',
            series,
        )
        build = self.page("linux", "v1-1-gabc", *B1.split("/"))
        self.assertIn('<dt>Ref</dt><dd><span class="mono">xfs-fix</span></dd>', build)
        search = self.root("search.html")
        self.assertIn(" xfs-fix ", search)

    def test_every_link_resolves(self) -> None:
        self.make(cover=True, link=LINK, revision=SHA)
        pages = sorted(self.output.rglob("*.html"))
        self.assertEqual(len(pages), 11)
        for page in pages:
            for href in re.findall(r'href="([^"]+)"', page.read_text(encoding="utf-8")):
                if href.startswith("https://"):
                    continue
                path, _, fragment = unquote(href.replace("&amp;", "&")).partition("#")
                path = path.partition("?")[0]
                target = (page.parent / path).resolve() if path else page
                with self.subTest(page=page, href=href):
                    self.assertTrue(target.is_file())
                    if fragment:
                        self.assertIn(f'id="{fragment}"', target.read_text())

    def test_present(self) -> None:
        self.make(cover=True, link=LINK, revision=f"{SHA}-dirty", lists=LISTS)
        html = self.page("linux", "v1-1-gabc")
        subject = "[PATCH RFC 0/2] Support for wide discards"
        self.assertIn(f"<h1>{subject}</h1>", html)
        self.assertIn("<dd>A Developer &lt;dev@example.org&gt;</dd>", html)
        self.assertIn("<dd>Thu, 01 Jan 2026 08:30:00 +0000</dd>", html)
        self.assertIn(f'<a href="https://lore.kernel.org/all/{THREAD}/"', html)
        lists = (
            '<span class="tag" title="linux-kernel@vger.kernel.org">LKML</span>'
            '<span class="tag" title="linux-block@vger.kernel.org">linux-block</span>'
            '<span class="tag" title="linux-nvme@lists.infradead.org">linux-nvme'
            "</span>"
        )
        self.assertIn(f"<dt>Mailing lists</dt><dd>{lists}</dd>", html)
        self.assertIn(f'<td>1/1</td><td><a href="{LINK}">nvme: x</a></td>', html)
        self.assertIn(f'commit/{SHA}" class="mono">{SHA[:12]}-dirty</a>', html)
        index = self.page()
        self.assertIn(
            f'<a href="./linux/v1-1-gabc/index.html" class="row-link">{subject}</a>'
            f'<div class="lists">{lists}</div></td>',
            index,
        )
        self.assertIn(
            '<td>A Developer<div class="text-muted-sm">dev@example.org</div></td>'
            '<td>2026-01-01<div class="text-muted-sm">08:30 +0000</div></td>'
            '<td class="num">1</td>',
            index,
        )

    def test_lists_of_series_json(self) -> None:
        self.make(cover=True, link=None, revision=None, lists=LISTS[:1])
        tag = '<span class="tag" title="linux-block@vger.kernel.org">linux-block</span>'
        self.assertIn(
            f"<dt>Mailing lists</dt><dd>{tag}</dd>", self.page("linux", "v1-1-gabc")
        )
        index = self.page()
        self.assertIn(f'<div class="lists">{tag}</div>', index)
        self.assertIn('<option value="linux-block@vger.kernel.org"', index)
        for address in LISTS[1:]:
            self.assertNotIn(f'"{address}"', index)
        search = (self.output / "search.html").read_text(encoding="utf-8")
        self.assertIn(' data-lists="linux-block@vger.kernel.org" ', search)
        self.assertNotIn("lkml", search)

    def test_kept_in_a_commit(self) -> None:
        kept = {
            "subject": "Support <FOO> & more",
            "author": "D <d@x>",
            "date": "2026-09-29T10:19:18Z",
            "change_id": "20260101-topic-0123456789ab",
            "revision": 1,
            "text": "A device has <2> modes & more.\n\nTo: A <a@x>",
        }
        self.make(cover=False, link=None, revision=None, cover_kept=kept)
        html = self.page("linux", "v1-1-gabc")
        self.assertIn("<h1>Support &lt;FOO&gt; &amp; more</h1>", html)
        self.assertIn("<dt>Author</dt><dd>D &lt;d@x&gt;</dd>", html)
        self.assertIn("<dt>Date</dt><dd>Tue, 29 Sep 2026 10:19:18 +0000</dd>", html)
        change = '<span class="mono">20260101-topic-0123456789ab</span>'
        self.assertIn(f"<dt>Change-id</dt><dd>{change}</dd>", html)
        self.assertNotIn("<dt>Thread</dt>", html)
        self.assertNotIn("<dt>Cover letter</dt>", html)
        self.assertIn(
            '<section id="cover"><h2>Cover letter</h2><details open>'
            "<summary>3 lines</summary>"
            "<pre>A device has &lt;2&gt; modes &amp; more.\n\nTo: A &lt;a@x&gt;</pre>",
            html,
        )
        self.assertIn("<td>1/1</td><td>nvme: x</td>", html)
        build = self.page("linux", "v1-1-gabc", *B1.split("/"))
        self.assertIn("<h1>Support &lt;FOO&gt; &amp; more</h1>", build)
        self.assertNotIn('id="cover"', build)
        self.assertIn(">Support &lt;FOO&gt; &amp; more</a>", self.page())
        self.assertNotIn("no cover letter", self.page())

    def test_kept_of_a_series_that_was_posted(self) -> None:
        kept = {
            "subject": "Posted",
            "author": "D <d@x>",
            "date": "2026-09-29T10:19:18Z",
        }
        kept |= {"change_id": "", "revision": 2, "text": "Text."}
        # Without the mbox under the Message-ID, and with it.
        for cover in (False, True):
            fields = {"cover_kept": kept, "message_id": THREAD, "lists": LISTS[:1]}
            self.make(cover=cover, link=None, revision=None, **fields)
            html = self.page("linux", "v1-1-gabc")
            self.assertIn("<h1>Posted</h1>", html)
            self.assertIn("<dt>Author</dt><dd>D &lt;d@x&gt;</dd>", html)
            self.assertIn(f'<dt>Thread</dt><dd><a href="{render.LORE}{THREAD}/"', html)
            self.assertIn("<dt>Mailing lists</dt>", html)
            self.assertIn("<summary>1 line</summary><pre>Text.</pre>", html)
            self.assertIn(">Posted</a>", self.page())
            report = self.output.joinpath("linux", "v1-1-gabc", render.REPORT)
            self.assertIn(f"In-Reply-To: <{THREAD}>", report.read_text("utf-8"))
            shutil.rmtree(self.records)
            shutil.rmtree(self.output)

    def test_kept_in_a_commit_and_long(self) -> None:
        kept = {"subject": "s", "author": "D <d@x>", "date": "2026-09-29T10:19:18Z"}
        kept |= {"change_id": "", "revision": 1, "text": "line\n" * 51}
        self.make(cover=False, link=None, revision=None, cover_kept=kept)
        html = self.page("linux", "v1-1-gabc")
        self.assertIn("<details><summary>51 lines</summary><pre>line\n", html)
        self.assertNotIn("<dt>Change-id</dt>", html)

    def test_absent(self) -> None:
        self.make(cover=False, link=None, revision=None)
        html = self.page("linux", "v1-1-gabc")
        self.assertIn("<h1>nvme: x</h1>", html)
        self.assertIn("<dd>A &lt;a@x&gt;</dd>", html)
        self.assertIn('<dt>Cover letter</dt><dd><span class="muted">not recorded', html)
        self.assertIn("<td>1/1</td><td>nvme: x</td>", html)
        producer = (
            '<span class="mono">kdevops-ng</span> <span class="mono">30335b9</span>'
        )
        self.assertIn(f"<dt>Producer</dt><dd>{producer}</dd>", html)
        index = self.page()
        self.assertIn('<span class="text-muted-sm">no cover letter</span>', index)
        self.assertIn(
            '<td>A<div class="text-muted-sm">a@x</div></td>'
            '<td><span class="muted">not recorded</span></td>',
            index,
        )
        self.assertIn(f"<td>{producer}</td></tr>", self.root("bases.html"))

    def test_no_inline_style(self) -> None:
        self.make(cover=True, link=LINK, revision=SHA)
        for page in sorted(self.output.rglob("*.html")):
            text = page.read_text(encoding="utf-8")
            with self.subTest(page=page):
                self.assertNotIn(" style=", text)
                self.assertNotIn("<style", text)
                self.assertIn("style-src 'self'", text)
                self.assertNotIn("<script>", text)

    def test_search(self) -> None:
        self.make(cover=True, link=LINK, revision=SHA, lists=LISTS)
        index = self.root("search.html")
        self.assertIn('<script src="./search.js" defer></script>', index)
        self.assertIn('<input type="search" id="search" name="q"', index)
        self.assertNotIn("search.js", self.page())
        self.assertNotIn("search.js", self.root("bases.html"))
        start = index.index('<tr data-search="') + len('<tr data-search="')
        found = index[start : index.index('"', start)]
        for word in (
            "v1-1-gabc",
            THREAD,
            "linux-nvme@lists.infradead.org",
            "lkml",
            "b" * 40,
            "nvme: x",
            # A build by each of its profiles, its arch and its compiler.
            " b2 x86_64 clang",
        ):
            self.assertIn(word, found)
        self.assertEqual(found, found.lower())
        self.assertIn('<tr data-search="v1 b1 x86_64 clang ', index)
        self.assertEqual((self.output / "search.js").read_text(), render.SEARCH)
        self.assertNotIn("search.js", self.page("linux", "v1-1-gabc"))


class Layout(unittest.TestCase):
    """A commit's entries make a tree for each build; a Message-ID is no commit."""

    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.records = self.dir / "records"

    def test_builds(self) -> None:
        commit_dir = released(self.records, "linux", "v7.3-2-g1da4e6e1d71d")
        for build in (
            "tinyconfig/x86_64/clang",
            "block-layer+nvm-express-driver/x86_64/clang",
            "fstests/arm64/gcc",
            "x86_64/x86_64/gcc",
            "block-layer/x86_64/clang",
        ):
            put_built(commit_dir, "make/all.json", record(), build)
        put(commit_dir / "notes" / "x.json", record())
        # A directory named as a build's was is a tool's.
        put(commit_dir / "a" / "x86_64" / "clang" / "make" / "all.json", record())
        in_series = dated(self.records, "linux", "m@x")
        put_built(in_series, "b4.json", record())
        commit_tree, *trees = render.load(self.records, {})
        self.assertIsNone(commit_tree.build)
        self.assertEqual(commit_tree.parts[2:], (render.NO_BUILD_DIR,))
        self.assertEqual(
            list(commit_tree.records), ["a/x86_64/clang/make/all", "notes/x"]
        )
        # The order of their directories, as when each build had its own.
        self.assertEqual(
            [tree.build for tree in trees],
            [
                render.Build(("block-layer",), "x86_64", "clang"),
                render.Build(("block-layer", "nvm-express-driver"), "x86_64", "clang"),
                render.Build(("fstests",), "arm64", "gcc"),
                render.Build(("tinyconfig",), "x86_64", "clang"),
                render.Build(("x86_64",), "x86_64", "gcc"),
            ],
        )
        self.assertEqual(
            trees[1].parts,
            (
                "linux",
                "v7.3-2-g1da4e6e1d71d",
                "block-layer+nvm-express-driver",
                "x86_64",
                "clang",
            ),
        )
        self.assertEqual(list(trees[1].records), ["make/all"])
        output = self.dir / "public"
        render.make_site(self.records, output)
        page = output.joinpath(*trees[1].parts, "index.html").read_text()
        self.assertIn(
            '<p><a href="../../../../../linux/v7.3-2-g1da4e6e1d71d/index.html">',
            page,
        )

    def test_a_build_that_names_no_page(self) -> None:
        """A build no page's address can name makes its record unreadable."""
        commit_dir = released(self.records, "linux", "v1")
        for name, build, reason in (
            ("a", {**BUILT, "arch": ".."}, "arch is no ARCH of kbuild's"),
            ("b", {**BUILT, "configuration": ["a/b"]}, "configuration names what"),
            ("c", {**BUILT, "configuration": [".."]}, "configuration names what"),
            ("d", {**BUILT, "configuration": ["a" * 128] * 2}, "configuration is"),
        ):
            with self.subTest(build=build):
                put(commit_dir / f"{name}.json", record(build=build))
                (tree,) = render.load(self.records, {})
                self.assertIsNone(tree.build)
                found = tree.records[name]
                self.assertIsInstance(found, render.Unreadable)
                self.assertIn(f"entry 1: {reason}", str(found))
                (commit_dir / f"{name}.json").unlink()

    def test_a_link_to_a_build_of_profiles(self) -> None:
        # A link writes the + between profiles as %2B, which a file server
        # reads back as +. Reading a + as a space is form decoding's alone.
        commit = "v7.3-2-g1da4e6e1d71d"
        put_built(
            released(self.records, "linux", commit),
            "make/all.json",
            record(),
            "a+b/x86_64/gcc",
        )
        output = self.dir / "public"
        render.make_site(self.records, output)
        page = f"/linux/{commit}/index.html"
        overview = (output / page[1:]).read_text()
        links = re.findall(r'href="([^"]*a%2Bb[^"]*)"', overview)
        wanted = f"../../linux/{commit}/a%2Bb/x86_64/gcc/index.html"
        self.assertEqual(set(links), {wanted})
        profiles = (
            '<span class="mono nowrap">a</span>, <span class="mono nowrap">b</span>'
        )
        self.assertIn(f'class="mono row-link">{profiles}</a></td>', overview)
        build = output.joinpath("linux", commit, "a+b", "x86_64", "gcc", "index.html")
        self.assertIn(f"<dt>Configuration</dt><dd>{profiles}</dd>", build.read_text())
        bases = (output / "bases.html").read_text()
        self.assertIn(f'<tr data-search="{commit.lower()} a b x86_64 gcc ', bases)
        files = functools.partial(SimpleHTTPRequestHandler, directory=output)
        with (
            contextlib.redirect_stderr(io.StringIO()),
            ThreadingHTTPServer(("127.0.0.1", 0), files) as server,
        ):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for link in (wanted, wanted.replace("%2B", "+")):
                    with self.subTest(link=link):
                        site = HTTPConnection("127.0.0.1", server.server_port)
                        site.request("GET", urljoin(page, link))
                        got = site.getresponse()
                        self.assertEqual(got.status, HTTPStatus.OK)
                        title = f"<title>{commit} (a, b for x86_64 with gcc)</title>"
                        self.assertIn(title, got.read().decode())
                        site.close()
            finally:
                server.shutdown()

    def test_record_keys(self) -> None:
        commit_dir = released(self.records, "linux", "v1")
        settings = "CONFIG_64BIT=y\n"
        digest = hashlib.sha256(settings.encode()).hexdigest()
        config = f"sha256:{digest}"
        for key in (
            "make/all",
            "sparse/init/main.o",
            "fstests/xfs_bs4k_ss512/generic/001",
        ):
            put_built(commit_dir, f"{key}.json", record(config=config))
        # What reads no build names none, beside the commit's series.json.
        for key in ("make/htmldocs/filesystems", "checkpatch.pl"):
            put(commit_dir / f"{key}.json", record())
        put(commit_dir / "series.json", series_json(base=TIP))
        none: list[str] = []
        objects = {"schema": 1, "commit": TIP, "config": config}
        objects |= {"objects": none, "unbuilt": none}
        put(commit_dir / "objects" / f"{digest}.json", objects)
        put(commit_dir / "config" / f"{digest}.config", settings)
        commit_tree, tree = render.load(self.records, {})
        self.assertEqual(
            list(commit_tree.records), ["checkpatch.pl", "make/htmldocs/filesystems"]
        )
        self.assertIsNone(commit_tree.config)
        self.assertEqual(
            list(tree.records),
            [
                "fstests/xfs_bs4k_ss512/generic/001",
                "make/all",
                "sparse/init/main.o",
            ],
        )
        self.assertEqual(tree.config, settings.encode())
        # Started together, so by name.
        commit_page, page = render.pages_of([commit_tree, tree])
        self.assertEqual(render.suites(page), ["fstests", "make", "sparse"])
        self.assertEqual(render.suites(commit_page), ["checkpatch.pl", "make"])

    def test_the_config_of_the_latest_run_kept(self) -> None:
        """A build's .config is its latest run's that the commit keeps."""
        commit_dir = released(self.records, "linux", "v1")
        kept: list[str] = []
        for hour, text in ((9, "A=y\n"), (10, "A=m\n"), (11, "A=n\n")):
            digest = hashlib.sha256(text.encode()).hexdigest()
            started = f"2026-11-10T{hour:02}:00:00Z"
            ran = record(output=f"{hour}\n", config=f"sha256:{digest}", started=started)
            put_built(commit_dir, "make/all.json", ran)
            kept.append(digest)
            if text != "A=n\n":
                put(commit_dir / "config" / f"{digest}.config", text)
        put(commit_dir / "config" / "x.config", "X=y\n")
        (tree,) = render.load(self.records, {})
        self.assertEqual(tree.config, b"A=m\n")
        self.assertEqual(render.kept_by(tree.runs), kept[::-1])

    def test_suites(self) -> None:
        def at(hour: int) -> str:
            return f"2026-11-10T{hour:02}:00:00Z"

        base = released(self.records, "linux", "v1")
        series = dated(self.records, "linux", "s")
        put(series / "series.json", series_json(commit()))
        # Run again after every other tool: its first invocation places it.
        again = [invocation(started=at(9)), invocation(started=at(20))]
        configured = {**record(), "entries": [{**entry(), "invocations": again}]}
        put_built(series, "merge_config.sh.json", configured)
        for key, hour in (
            ("make/all", 10),
            ("sparse/a.o", 11),
            ("blktests/nodev/loop/001", 11),
        ):
            put_built(series, f"{key}.json", record(started=at(hour)))
        # A blktests group's whole run shows on no page: its tests do.
        group = record("fail", "nodev/loop/001\n", started=at(12), command="check loop")
        put_built(series, "blktests/loop.json", group)
        # The base's make started before any of the series', its kunit too.
        for key, hour in (("make/all", 6), ("kunit/x", 7)):
            put_built(base, f"{key}.json", record(started=at(hour)))
        output = self.dir / "public"
        render.make_site(self.records, output)
        for name, order in (
            ("s", ["kunit", "merge_config.sh", "make", "blktests", "sparse"]),
            ("v1", ["make", "kunit"]),
        ):
            page = output.joinpath("linux", name, B, "index.html").read_text()
            self.assertEqual(
                re.findall(r"<h2>([^<]+)</h2>(?:<dl[^>]*>.*?</dl>)?<div>", page), order
            )
            self.assertNotIn("check loop", page)

    def test_a_series_on_its_day_against_its_base_in_its_release(self) -> None:
        base = released(self.records, "linux", "v7.4-rc2-470-g7e1392a42ea2")
        tip = applied(self.records, "linux", "m@x", "v7.4-rc2-472-gc05380122469")
        self.assertEqual(base.parent.name, "v7.4")
        put_built(base, "make/all.json", record("fail", "old\n"))
        put_built(tip, "make/all.json", record("fail", "old\nnew\n"))
        came = series_json(commit(), message_id="m@x", base_name=base.name)
        put(tip / "series.json", came)
        sent = "Sun, 15 Nov 2026 02:15:37 +0000"
        post(self.records, "m@x", letter("[PATCH 0/1] topic", sent))
        output = self.dir / "public"
        render.make_site(self.records, output)
        # The pages keep the addresses of a project's commits, with no day or
        # release in them.
        page = output.joinpath("linux", tip.name, B, "index.html").read_text()
        self.assertIn("fails on base and series, +1 \u22120", page)
        self.assertIn(f'href="../../../../../linux/{base.name}/{B}/index.html', page)
        overview = output.joinpath("linux", tip.name, "index.html").read_text()
        self.assertIn("<h1>[PATCH 0/1] topic</h1>", overview)
        self.assertTrue(output.joinpath("linux", base.name, B, "index.html").is_file())
        self.assertFalse(output.joinpath("linux", "v7.4").exists())
        self.assertFalse(output.joinpath("linux", "2026").exists())

    def test_a_series_applied_twice(self) -> None:
        """A series applied again on a newer base became a second commit."""
        for name, base in (("v1-1-gx", "v1"), ("v2-1-gy", "v2")):
            tip = applied(self.records, "linux", "m@x", name)
            put_built(tip, "make/all.json", record())
            came = series_json(commit(), message_id="m@x", base_name=base)
            put(tip / "series.json", came)
        sent = "Sun, 15 Nov 2026 02:15:37 +0000"
        post(self.records, "m@x", letter("[PATCH 0/1] topic", sent))
        unapplied(self.records, "m@x", "b4/shazam", record("fail"))
        trees = render.load(self.records, {})
        self.assertEqual([tree.commit for tree in trees], ["v1-1-gx", "v2-1-gy"])
        self.assertEqual(render.load_unapplied(self.records, {}, trees), [])
        output = self.dir / "public"
        render.make_site(self.records, output)
        for name in ("v1-1-gx", "v2-1-gy"):
            overview = output.joinpath("linux", name, "index.html").read_text()
            self.assertIn("<h1>[PATCH 0/1] topic</h1>", overview)

    def test_history(self) -> None:
        series = ("linux", "v1-1-gx")
        inside = "linux/2026/11/15/m@x/v1-1-gx"

        def is_commit(directory: tuple[str, ...]) -> bool:
            return "/".join(directory) == inside

        for path, key in (
            (f"{inside}/checkpatch.pl.json", (*series, "checkpatch.pl.json")),
            (f"{inside}/config/0a.config", (*series, "config/0a.config")),
            (f"{inside}/series.json", None),
            ("linux/2026/11/15/m@x/b4/shazam.json", ("linux", "m@x")),
            ("linux/2026/11/15/m@y/v1-1-gx/a.json", ("linux", "m@y")),
            ("linux/v1/v1/make/all.json", ("linux", "v1", "make/all.json")),
            ("linux/2026/11/15/m@x/series.json", ("linux", "m@x")),
            ("linux/2026/11/15/README", None),
            ("linux/2026/11/15/m@x", None),
            ("linux/v1/v1/series.json", None),
            ("linux/v1/v1/objects/0a.json", ("linux", "v1", "objects/0a.json")),
            ("linux/v1/v1/notes", ("linux", "v1", "notes")),
            ("linux/2026/11/15/v1-1-gx/series.json", None),
            (
                "linux/2026/11/15/v1-1-gx/checkpatch.pl.json",
                (*series, "checkpatch.pl.json"),
            ),
            ("linux/untagged/0123456789ab/a.json", ("linux", "0123456789ab", "a.json")),
            ("linux", None),
            ("", None),
        ):
            with self.subTest(path=path):
                self.assertEqual(render.tree_of(path.split("/"), is_commit), key)


def add_series(
    records: Path, name: str, cover: Mapping[str, object] | None, *lists: str
) -> Path:
    """A series name on v1 to lists, built as B, from <name>@x when it has a cover.

    The directory of the commit it became.
    """
    message_id = f"{name}@x" if cover is not None else ""
    tip = applied(records, "linux", message_id, name)
    put_built(tip, "make/all.json", record())
    put(
        tip / "series.json",
        series_json(commit(name), message_id=message_id, lists=list(lists)),
    )
    if cover is not None:
        post(records, message_id, cover)
    return tip


def base_build(records: Path) -> None:
    """The base v1, built as B."""
    put_built(released(records, "linux", "v1"), "make/all.json", record())


class Index(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.records = self.dir / "records"
        self.output = self.dir / "public"
        base_build(self.records)

    def index(self, name: str = "index.html") -> str:
        render.make_site(self.records, self.output)
        return uncovered((self.output / name).read_text(encoding="utf-8"))

    def test_newest_posted_first(self) -> None:
        add_series(self.records, "old", letter("old", "Mon, 2 Mar 2026 10:00:00 +0000"))
        add_series(self.records, "new", letter("new", "Tue, 3 Mar 2026 01:00:00 +0200"))
        add_series(
            self.records, "zone", letter("zone", "Mon, 2 Mar 2026 12:00:00 -0000")
        )
        add_series(self.records, "bad", letter("bad", "yesterday"))
        add_series(self.records, "none", letter("none", None))
        add_series(self.records, "a-bare", None)
        unapplied(self.records, "m@x", "b4/shazam", record("fail"))
        post(self.records, "m@x", letter("b4", "Mon, 2 Mar 2026 11:00:00 +0000"))
        unapplied(self.records, "f@x", "b4/shazam", record("fail"))
        found = re.findall(
            r'<td><a href="\./linux/([^"]+)/index\.html" class="row-link">',
            self.index(),
        )
        self.assertEqual(
            found,
            ["new", "zone", "m%40x", "old", "a-bare", "bad", "f%40x", "none"],
        )

    def test_undated_by_recorded(self) -> None:
        earlier = datetime(2026, 1, 1, tzinfo=UTC)
        later = datetime(2026, 1, 2, tzinfo=UTC)
        cover = render.Cover("", "", "Thu, 1 Jan 2026 00:00:00 +0000", "")
        orders = {
            "dated": render.row_order(cover, None, ("dated",)),
            "a": render.row_order(None, None, ("a",)),
            "b": render.row_order(None, earlier, ("b",)),
            "c": render.row_order(render.Unreadable("p", "r"), later, ("c",)),
            "d": render.row_order(None, later, ("d",)),
        }
        self.assertEqual(
            sorted(orders, key=orders.__getitem__), ["dated", "c", "d", "b", "a"]
        )

    def test_one_page(self) -> None:
        add_series(self.records, "s", None)
        index = self.index()
        self.assertNotIn('id="pager"', index)
        self.assertNotIn('id="bases"', index)
        self.assertFalse((self.output / "index-2.html").exists())

    def test_pages(self) -> None:
        for day in range(render.PER_PAGE + 1):
            date = f"1 Jan 2026 00:{day:02}:00 +0000"
            add_series(self.records, f"s{day:02}", letter(f"s{day:02}", date))
        first, second = self.index(), self.index("index-2.html")
        self.assertFalse((self.output / "index-3.html").exists())
        names = [f"s{n:02}" for n in range(render.PER_PAGE, -1, -1)]
        for page, shown in ((first, names[:-1]), (second, names[-1:])):
            self.assertNotIn("hidden", page.split('id="stats"')[0])
            self.assertEqual(re.findall(r'<tr data-search="(s\d\d) ', page), shown)
        self.assertIn(
            '<nav class="pagination" id="pager" aria-label="Pages">'
            '<span class="button disabled">First</span>'
            '<span class="button disabled">Prev</span>'
            "<span>Page 1 of 2 (51 total)</span>"
            '<a class="button" href="./index-2.html">Next</a>'
            '<a class="button" href="./index-2.html">Last</a></nav>',
            first,
        )
        self.assertIn(
            '<a class="button" href="./index.html">First</a>'
            '<a class="button" href="./index.html">Prev</a>'
            "<span>Page 2 of 2 (51 total)</span>"
            '<span class="button disabled">Next</span>'
            '<span class="button disabled">Last</span>',
            second,
        )
        for part in ("<title>", "<footer>", "<header>", '<form class="controls"'):
            self.assertEqual(
                *(re.findall(f"{part}.*", page) for page in (first, second))
            )
        search = self.index("search.html")
        self.assertEqual(re.findall(r'<tr data-search="(s\d\d) ', search), names)

    def test_bases_and_search(self) -> None:
        add_series(self.records, "s", None)
        unapplied(self.records, "f@x", "b4/shazam", record("fail"))
        bases = self.index("bases.html")
        self.assertIn('<section id="bases"><h2>Bases</h2>', bases)
        self.assertNotIn('id="series"', bases)
        self.assertEqual(re.findall(r'<tr data-search="([^ "]*)', bases), ["v1"])
        search = self.index("search.html")
        self.assertEqual(
            re.findall(r'<tr data-search="([^ "]*)', search), ["f@x", "s", "v1"]
        )
        self.assertLess(search.index('id="series"'), search.index('id="bases"'))
        self.assertNotIn("<tr hidden", search)
        self.assertNotIn('id="pager"', search)

    def test_controls(self) -> None:
        for name, active, clear in (
            ("index.html", "./index.html", "./index.html"),
            ("bases.html", "./bases.html", "./bases.html"),
            ("search.html", None, "./index.html"),
        ):
            with self.subTest(page=name):
                page = self.index(name)
                self.assertIn(
                    '<form class="controls" action="./search.html" method="get"'
                    ' role="search"><select id="project" class="button"'
                    ' aria-label="Project" autocomplete="off">'
                    f'<option value="./{name}" selected>Linux kernel</option></select>'
                    '<select id="list" name="list" class="button"'
                    ' aria-label="Mailing list"><option value="">All lists</option>',
                    page,
                )
                self.assertIn(
                    '<button type="submit" class="button">Search</button>'
                    f'<a class="button" href="{clear}">Clear</a>',
                    page,
                )
                found = re.findall(
                    r'<a class="button active" aria-current="page" href="([^"]+)"',
                    page,
                )
                self.assertEqual(found, [active] if active else [])
                self.assertIn('href="./index.html">Series</a>', page)
                self.assertIn('href="./bases.html">Bases</a>', page)

    def test_names_reserved(self) -> None:
        for name in sorted(render.RESERVED | {"index-2.html"}):
            with self.subTest(name=name):
                put_built(released(self.records, name, "v1"), "make/all.json", record())
                with self.assertRaises(render.RenderError):
                    self.index()
                shutil.rmtree(self.records / name)
        for name in ("index.html", render.REPORT):
            with self.subTest(build=name):
                base = released(self.records, "linux", "v1")
                put_built(base, "make/all.json", record(), f"{name}/x86_64/clang")
                with self.assertRaisesRegex(render.RenderError, name):
                    self.index()
                (base / "make" / "all.json").unlink()

    def test_layout_shared(self) -> None:
        add_series(self.records, "s", letter("s" * 200, None))
        render.make_site(self.records, self.output)
        table = re.compile(r'<table class="[^"]*">.*?</thead>', re.DOTALL)
        series, bases = (
            render.fixed_table(render.SERIES_COLUMNS, ""),
            render.bases_section([], dated=False),
        )
        heads = {
            name: table.findall(self.index(name))
            for name in ("index.html", "bases.html", "search.html")
        }
        self.assertEqual(heads["index.html"], table.findall(series))
        self.assertEqual(heads["bases.html"], table.findall(bases))
        self.assertEqual(heads["search.html"], table.findall(series + bases))
        self.assertIn(
            '<colgroup><col class="subject"><col class="author"><col class="date">'
            '<col class="parts"><col class="base"><col class="findings"></colgroup>',
            series,
        )
        for name, _ in render.SERIES_COLUMNS:
            self.assertIn(f"col.{name}", render.STYLE)
        self.assertIn('<table class="rows bases">', bases)
        self.assertNotIn("colgroup", bases)
        self.assertIn("table.fixed { table-layout: fixed;", render.STYLE)
        self.assertIn("table.fixed td { overflow-wrap: anywhere; }", render.STYLE)

    def test_status_bar(self) -> None:
        add_series(self.records, "s", None)
        unapplied(self.records, "f@x", "b4/shazam", record("fail"))
        render.make_site(self.records, self.output, revision="abc1234-dirty")
        bar = (
            '<div class="stats-container" id="stats"><div class="stats-group">'
            '<span class="stats-label">kresults</span>'
            ' <span class="mono">abc1234-dirty</span><span class="stats-sep"></span>'
            '<a class="stats-link page" href="./about.html">About</a>'
            '<button type="button" class="stats-link" popovertarget="about" hidden>'
            "About</button>"
            '<span class="stats-sep"></span>'
            '<a class="stats-link page" href="./settings.html">Settings</a>'
            '<button type="button" class="stats-link" popovertarget="settings"'
            " hidden>Settings</button>"
            '<span class="stats-sep"></span>'
            '<a class="stats-link" href="./stats.html">Stats</a></div>'
            '<div class="stats-sep"></div><div class="stats-group">'
            '<span class="stats-val">2</span> Series'
            ' <span class="stats-sub">(3 records)</span></div>'
            '<div class="stats-sep"></div><div class="stats-group">'
            '<span class="stats-val">1</span> Bases</div></div>'
        )
        for name in (
            "index.html",
            "bases.html",
            "search.html",
            "stats.html",
        ):
            with self.subTest(page=name):
                page = (self.output / name).read_text(encoding="utf-8")
                self.assertEqual(page.count(bar), 1)
                self.assertLess(page.index('id="stats"'), page.index("<footer>"))
                self.assertEqual(page.count('<div id="about" class="modal'), 1)
                self.assertEqual(page.count('<div id="settings" class="modal'), 1)
        for name, target in (("about.html", "about"), ("settings.html", "settings")):
            with self.subTest(page=name):
                page = (self.output / name).read_text(encoding="utf-8")
                self.assertEqual(page.count('id="stats"'), 1)
                self.assertNotIn(f'popovertarget="{target}"', page)
                self.assertNotIn(f'<div id="{target}"', page)
                self.assertIn(
                    f'<a class="stats-link" href="./{name}">{target.title()}</a>', page
                )
        overview = (self.output / "linux" / "s" / "index.html").read_text()
        self.assertNotIn('id="stats"', overview)
        render.make_site(self.records, self.output)
        self.assertIn(
            '<span class="stats-label">kresults</span><span class="stats-sep">',
            self.index(),
        )
        self.assertNotIn("status-", render.STYLE.replace("--status-", ""))

    def test_revision_option(self) -> None:
        add_series(self.records, "s", None)
        script = Path(__file__).resolve().parents[1] / "format" / "render.py"
        # The interpreter running the tests and this file; no shell runs.
        subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-E",
                str(script),
                "--records",
                str(self.records),
                "--output",
                str(self.output),
                "--revision",
                "<r>",
            ],
            check=True,
            capture_output=True,
        )
        page = (self.output / "index.html").read_text(encoding="utf-8")
        self.assertIn('<span class="mono">&lt;r&gt;</span>', page)

    def test_scripts(self) -> None:
        add_series(self.records, "s", None)
        self.index()
        self.assertEqual((self.output / "theme.js").read_text(), render.THEME)
        self.assertEqual((self.output / "settings.js").read_text(), render.SETTINGS)
        for page in sorted(self.output.rglob("*.html")):
            text = page.read_text(encoding="utf-8")
            with self.subTest(page=page):
                found = re.findall(r'<script src="([^"]+)"', text)
                self.assertEqual(
                    (page.parent / found[0]).resolve(),
                    (self.output / "theme.js").resolve(),
                )
                self.assertLess(text.index("theme.js"), text.index("</head>"))
        for name in ("index.html", "settings.html", "stats.html", "search.html"):
            with self.subTest(page=name):
                page = self.index(name)
                self.assertIn('<script src="./settings.js" defer></script>', page)
                # One copy of the controls a page: its own, else the popover's.
                for found in (
                    '<p class="muted" id="settings-nojs">Settings need JavaScript',
                    '<form class="settings" id="settings-form" hidden>',
                    '<select id="theme" class="button">',
                    '<input type="checkbox" id="colorblind">',
                ):
                    self.assertEqual(page.count(found), 1)
                for value in ("auto", "light", "dark"):
                    self.assertIn(f'<option value="{value}">', page)
                ids = re.findall(r' id="([^"]+)"', page)
                self.assertEqual(len(ids), len(set(ids)))
        overview = self.index("linux/s/index.html")
        self.assertNotIn("settings.js", overview)
        self.assertNotIn("popover", overview)
        self.assertIn("if (theme && colorblind) {", render.SETTINGS)
        self.assertIn(":root[data-theme=dark] {", render.STYLE)
        self.assertIn(":root:not([data-theme=light])", render.STYLE)
        self.assertIn(":root[data-colorblind][data-theme=dark] {", render.STYLE)

    def test_about(self) -> None:
        about = self.index("about.html")
        self.assertIn("<h1>About</h1>", about)
        self.assertIn('href="https://github.com/linux-kdevops/kresults"', about)
        self.assertIn("<title>About kresults</title>", about)
        self.assertIn('<a href="./index.html">\u2190 Back</a>', about)
        github = (
            '<p class="github"><a href="https://github.com/linux-kdevops/kresults">'
            '<svg viewBox="0 0 16 16" aria-hidden="true">'
        )
        self.assertEqual(about.count(github), 1)
        self.assertIn("</svg>View project on GitHub</a></p>", about)
        index = self.index()
        popover = index.split('<div id="about" class="modal stack" popover>')[1]
        self.assertTrue(
            popover.startswith(
                '<button type="button" class="modal-close" popovertarget="about"'
                ' popovertargetaction="hide" aria-label="Close">\u00d7</button>'
                '<h2 class="modal-title">About</h2>'
            )
        )
        self.assertIn(render.about_html(), popover)
        self.assertIn(render.about_html(), about)
        self.assertIn(render.settings_html(), self.index("settings.html"))
        self.assertIn(render.settings_html(), index)
        for token in (
            ".modal { display: none; }",
            ".modal:popover-open { display: block;",
            ".modal::backdrop {",
            "@supports selector(:popover-open) {",
        ):
            self.assertIn(token, render.STYLE)
        self.assertNotIn(" style=", index)
        self.assertNotIn(" onclick=", index)

    def test_stats(self) -> None:
        base = released(self.records, "linux", "v1")
        put_built(base, "sparse/x.json", record())
        dates = ("Mon, 2 Mar 2026 10:00:00 +0000", "Fri, 13 Mar 2026 23:30:00 -0200")
        tips = {
            name: add_series(self.records, name, letter(name, date))
            for name, date in (("s1", dates[0]), ("s2", dates[1]), ("s3", None))
        }
        # A record of a build that cannot be read is that build's.
        broken = record(exit="x")
        for name, data in (("s1", record("fail")), ("s2", record()), ("s3", broken)):
            put_built(tips[name], "sparse/x.json", data)
        unapplied(self.records, "m@x", "b4/shazam", record("fail"))
        post(self.records, "m@x", letter("b4", "Tue, 3 Mar 2026 11:00:00 +0000"))
        stats = self.index("stats.html")
        cards = dict(
            re.findall(
                r'<div class="stat-card"><h3>([^<]+)</h3><div class="value">(\d+)<',
                stats,
            )
        )
        self.assertEqual(
            cards,
            {
                "Series": "4",
                "Applied": "3",
                "Could not apply": "1",
                "Fetched only": "0",
                "Bases": "1",
                "Builds": "4",
                "Records": "9",
            },
        )
        num = '<td class="num">'

        def row(*cells: str) -> str:
            return (
                f"<tr><td>{cells[0]}</td>"
                + "".join(f"{num}{cell}</td>" for cell in cells[1:])
                + "</tr>"
            )

        self.assertIn(row("Series", "4", "1", "0", "0", "0", "1", "6"), stats)
        self.assertIn(row("Bases", "2", "0", "0", "0", "0", "0", "2"), stats)
        self.assertIn(row("Could not apply", "0", "1", "0", "0", "0", "0", "1"), stats)
        self.assertIn(row("make", "3", "0", "3"), stats)
        self.assertIn(row("sparse", "3", "1", "2"), stats)
        weekly = stats.split("<h2>Series per week</h2>")[1].split("</section>")[0]
        self.assertIn(row("2026-W10", "1", "0", "1", "2"), weekly)
        self.assertIn(row("2026-W11", "0", "1", "0", "1"), weekly)
        self.assertIn("1 series without a dated cover letter left out.", weekly)
        self.assertIn(
            '<a class="mark" href="./search.html?week=2026-W10&amp;outcome=introduced">'
            '<g class="o-introduced">',
            weekly,
        )
        checks = stats.split("<h2>Findings introduced, by tool</h2>")[1]
        checks = checks.split("</section>")[0]
        self.assertIn(row("sparse", "1", "3"), checks)
        self.assertIn(row("make", "0", "3"), checks)
        self.assertIn('<a class="mark" href="./search.html?check=sparse">', checks)
        self.assertIn("No checked series has a mailing list.", stats)
        times = stats.split("<h2>Kernel build time</h2>")[1].split("</section>")[0]
        self.assertEqual(times.count('<a class="mark"'), 2)
        self.assertIn("2 builds without a date left out.", times)
        marks = re.findall(r'<a class="mark"[^>]*>.*?</a>', stats)
        self.assertEqual(len(marks), 3 + 1 + 2 + 2)
        for found in marks:
            self.assertRegex(
                found, r'^<a class="mark" href="[^"]+">.*<title>[^<]+</title></a>$'
            )
        self.assertIn('<script src="./stats.js" defer></script>', stats)
        search = self.index("search.html")
        self.assertIn(
            ' data-week="2026-W10" data-outcome="introduced" data-checks="sparse">',
            search,
        )
        self.assertIn(' data-week="" data-outcome="clean" data-checks="">', search)
        self.assertIn(' data-week="2026-W10" data-outcome="unapplied"', search)
        render.make_site(self.records, self.dir / "again")
        self.assertEqual(stats, (self.dir / "again" / "stats.html").read_text())

    def test_charts(self) -> None:
        self.assertEqual(render.nice_ticks(7), [0, 2, 4, 6, 8])
        self.assertEqual(render.nice_ticks(1), [0, 1])
        self.assertEqual(render.log_ticks(0.1, 172.9), [0.1, 1.0, 10.0, 100.0, 1000.0])
        for build, family in (
            ("allmodconfig/x86_64/clang", "allmodconfig"),
            ("tinyconfig/x86_64/clang", "other"),
            ("x86_64_defconfig/x86_64/gcc", "other"),
            ("block-layer+nvm-express-driver/x86_64/clang", "profile"),
            ("kconfig/x86_64/clang", "profile"),
            ("allmodconfig+block-layer/x86_64/clang", "profile"),
        ):
            with self.subTest(build=build):
                self.assertEqual(render.family_of(as_build(build))[0], family)
        for token in (
            "--series-1: #2a78d6; --series-2: #eb6834; --series-3: #1baf7a;",
            "--series-1: #3987e5; --series-2: #d95926; --series-3: #199e70;",
            ".s1 { fill: var(--series-1); }",
            ".o-introduced { fill: var(--status-failed); }",
            "svg.chart .marks:hover a.mark:not(:hover) { opacity: .35; }",
        ):
            self.assertIn(token, render.STYLE)
        for name in ("week", "outcome", "check", "list"):
            self.assertIn(
                f"{name}: ", render.SEARCH.split("const FILTERS")[1].split("\n")[0]
            )
        self.assertIn("stats.js", render.RESERVED)
        self.assertIn("title.remove();", render.STATS)


HOST = {
    "arch": "x86_64",
    "cpu": "AMD Ryzen 7 PRO 8700GE w/ Radeon 780M Graphics",
    "cpus": 16,
    "memory": 66496024576,
}
RYZEN = "AMD Ryzen 7 PRO 8700GE w/ Radeon 780M Graphics, 16 CPUs, 62 GiB"


class Machines(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.records = self.dir / "records"
        self.output = self.dir / "public"

    def series(self, name: str, day: int, host: Mapping[str, object]) -> None:
        date = f"{day} Mar 2026 10:00:00 +0000"
        tip = add_series(self.records, name, letter(name, date))
        for file, seconds in (("make/all.json", 600 * day), ("sparse/x.json", 1)):
            put_built(tip, file, record(seconds=seconds, machine=host))

    def chart(self) -> str:
        render.make_site(self.records, self.output)
        stats = (self.output / "stats.html").read_text(encoding="utf-8")
        return stats.split("<h2>Kernel build time by machine</h2>")[1].split(
            "</section>"
        )[0]

    def test_label(self) -> None:
        host = render.parse_record(record(machine=HOST)).host
        self.assertEqual(host.label if host else None, RYZEN)
        self.assertEqual(
            render.Host("aarch64", "c", 2, 3 * 2**30 + 2**29 - 1).label,
            "c, 2 CPUs, 3 GiB",
        )
        for bad in (
            "x",
            {**HOST, "cpus": "16"},
            {**HOST, "memory": True},
            {**HOST, "cpu": 1},
        ):
            with self.subTest(host=bad), self.assertRaises(render.RecordError):
                render.parse_record(record(machine=bad))

    def test_by_machine(self) -> None:
        small = {**HOST, "cpu": "Small", "cpus": 4, "memory": 8 * 2**30}
        self.series("s1", 2, HOST)
        self.series("s2", 3, HOST)
        self.series("s3", 4, small)
        chart = self.chart()
        self.assertIn(
            '<ul class="legend">'
            f'<li><svg viewBox="0 0 10 10" aria-hidden="true"><g class="s1">'
            f'<circle cx="5" cy="5" r="4"/></g></svg>{RYZEN}</li>'
            '<li><svg viewBox="0 0 10 10" aria-hidden="true"><g class="s2">'
            '<circle cx="5" cy="5" r="4"/></g></svg>Small, 4 CPUs, 8 GiB</li></ul>',
            chart,
        )
        marks = re.findall(r'<a class="mark" href="([^"]+)"><g class="([^"]+)">', chart)
        self.assertEqual(
            marks,
            [
                (f"./linux/s1/{B}/index.html", "s1"),
                (f"./linux/s2/{B}/index.html", "s1"),
                (f"./linux/s3/{B}/index.html", "s2"),
            ],
        )
        self.assertIn(f"<title>s1 {label(B)} ({RYZEN}): 20.0 minutes,", chart)
        self.assertIn(
            "<th>Commit</th><th>Configuration</th><th>Arch</th><th>Compiler</th>"
            '<th class="num">Machine</th>',
            chart,
        )
        self.assertIn(
            '<tr><td>s1</td><td><span class="mono nowrap">b</span></td>'
            '<td><span class="mono">x86_64</span></td>'
            f'<td><span class="mono">clang</span></td><td class="num">{RYZEN}</td>',
            chart,
        )
        page = self.output.joinpath("linux", "s1", B, "index.html").read_text()
        self.assertIn(f"<dt>Machine</dt><dd>{RYZEN}</dd>", page)
        self.assertIn(
            f'<span class="muted" title="1200 s, on {RYZEN}">20m 00s</span>', page
        )
        render.make_site(self.records, self.dir / "again")
        for name in ("stats.html", f"linux/s1/{B}/index.html"):
            with self.subTest(page=name):
                self.assertEqual(
                    (self.output / name).read_bytes(),
                    (self.dir / "again" / name).read_bytes(),
                )

    def test_other_machines(self) -> None:
        for n in range(4):
            host = {"arch": "x86_64", "cpu": f"C{n}", "cpus": 2, "memory": 2**30}
            for day in range(4 - n):
                self.series(f"s{n}{day}", 2 + day, host)
        chart = self.chart()
        legend = re.findall(
            r'<g class="([^"]+)"><circle cx="5"[^>]*/></g></svg>([^<]+)</li>', chart
        )
        self.assertEqual(
            legend,
            [
                ("s1", "C0, 2 CPUs, 1 GiB"),
                ("s2", "C1, 2 CPUs, 1 GiB"),
                ("s3", "Other (2 machine types)"),
            ],
        )
        self.assertIn(f"<title>s30 {label(B)} (C3, 2 CPUs, 1 GiB): ", chart)


class BaseLinks(unittest.TestCase):
    sha = "d68ce4e71248" + "0" * 28

    def series(self, name: str, trees: object = None) -> render.Series:
        given: object = [] if trees is None else trees
        fields = series_json(base=self.sha, base_name=name, base_trees=given)
        return render.parse_series(fields)

    def link(self, series: render.Series, project: str = "linux") -> str:
        return render.base_commit_html(project, series)

    def test_base_trees(self) -> None:
        torvalds = "https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git"
        trees = [
            {"remote": "torvalds", "url": torvalds},
            {"remote": "mirror", "url": "https://github.com/torvalds/linux.git"},
        ]
        self.assertEqual(
            self.link(self.series("v7.4-rc1-261-gd68ce4e71248", trees)),
            f'<a href="{torvalds}/commit/?id={self.sha}" class="mono"'
            ' title="torvalds">d68ce4e71248</a>',
        )
        github = [{"remote": "gh", "url": "https://github.com/torvalds/linux.git"}]
        self.assertEqual(
            self.link(self.series("x", github)),
            f'<a href="https://github.com/torvalds/linux/commit/{self.sha}"'
            ' class="mono" title="gh">d68ce4e71248</a>',
        )
        bad = [{"remote": "local", "url": "file:///srv/linux.git"}]
        self.assertEqual(
            self.link(self.series("v7.4", bad)),
            '<span class="mono muted">d68ce4e71248</span>',
        )
        with self.assertRaises(render.RecordError):
            self.series("v7.4", [{"remote": "x"}])
        with self.assertRaises(render.RecordError):
            self.series("v7.4", "torvalds")

    def test_fallbacks(self) -> None:
        org = "https://git.kernel.org/pub/scm/linux/kernel/git/"
        for name, remote, tree in (
            ("v7.4", "torvalds", f"{org}torvalds/linux.git"),
            ("v7.4-rc1", "torvalds", f"{org}torvalds/linux.git"),
            ("v7.3.2", "stable", f"{org}stable/linux.git"),
            ("next-20261105", "linux-next", f"{org}next/linux-next.git"),
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    self.link(self.series(name)),
                    f'<a href="{tree}/commit/?id={self.sha}" class="mono"'
                    f' title="{remote}">d68ce4e71248</a>',
                )
        self.assertEqual(
            self.link(self.series("v7.4-rc1-261-gd68ce4e71248")),
            f'<a href="https://github.com/linux-kdevops/linux/commit/{self.sha}"'
            ' class="mono" title="linux-kdevops">d68ce4e71248</a>',
        )
        self.assertEqual(
            self.link(self.series("v7.4-rc1-261-gd68ce4e71248"), "other"),
            '<span class="mono muted">d68ce4e71248</span>',
        )

    def test_qemu(self) -> None:
        for name in ("v11.1.0", "v11.1.0-3011-gd68ce4e71248"):
            with self.subTest(name=name):
                self.assertEqual(
                    self.link(self.series(name), "qemu"),
                    f'<a href="https://gitlab.com/qemu-project/qemu/-/commit/{self.sha}"'
                    ' class="mono" title="qemu-project">d68ce4e71248</a>',
                )
        qemu = dataclasses.replace(linux("v11.1.0"), project="qemu")
        cited = render.cites(qemu, None)
        self.assertEqual(
            render.pictured("../hw/nvme/ctrl.c:12:3: warning: x", cited),
            '<a href="https://gitlab.com/qemu-project/qemu/-/blob/v11.1.0/hw/nvme/'
            'ctrl.c#L12">../hw/nvme/ctrl.c:12</a>:3: warning: x',
        )


class Versions(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.records = self.dir / "records"
        self.output = self.dir / "public"
        base_build(self.records)

    def render(self) -> None:
        render.make_site(self.records, self.output)

    def read(self, *parts: str) -> str:
        return uncovered((self.output.joinpath(*parts)).read_text(encoding="utf-8"))

    def test_parse(self) -> None:
        self.assertFalse(render.is_rfc("[PATCH v3 0/2] x"))
        self.assertTrue(render.is_rfc("[PATCH RFC v2] x"))
        self.assertTrue(render.is_rfc("[RFC PATCH] x"))
        self.assertFalse(render.is_rfc("x RFC y"))
        self.assertTrue(render.is_rfc("x", ("net-next", "rfc")))
        self.assertFalse(render.is_rfc("x", ("net-next", "RESEND")))
        self.assertEqual(render.version_label(1, rfc=True), "RFC")
        self.assertEqual(render.version_label(2, rfc=True), "RFC v2")

    def test_by_change_id(self) -> None:
        change = "20261028-isol-e51694605371"
        add_series(
            self.records,
            "s1",
            letter(
                "[PATCH 0/5] nvme-fabrics: fix connects with isolated CPUs",
                "Mon, 2 Mar 2026 10:00:00 +0000",
                change=change,
            ),
        )
        add_series(
            self.records,
            "s3",
            letter(
                "[PATCH v3] blk-mq: allow passthrough requests on hctxs",
                "Mon, 9 Mar 2026 10:00:00 +0000",
                change=change,
            ),
        )
        add_series(
            self.records,
            "other",
            letter(
                "[PATCH v2] blk-mq: allow passthrough requests on hctxs",
                "Mon, 9 Mar 2026 09:00:00 +0000",
                author="B <b@x>",
            ),
        )
        self.render()
        overview = self.read("linux", "s3", "index.html")
        self.assertIn(
            '<dt>Versions</dt><dd><div class="versions">'
            '<a class="lineage-badge" href="../../linux/s1/index.html"',
            overview,
        )
        self.assertIn('<span class="lineage-badge current" title="[PATCH v3]', overview)
        self.assertNotIn("<dt>Versions</dt>", self.read("linux", "other", "index.html"))
        index = self.read("index.html")
        self.assertIn(
            '<div class="versions"><a class="lineage-badge"'
            ' href="./linux/s1/index.html"',
            index,
        )
        self.assertEqual(index.count('class="versions"'), 2)

    def test_by_subject_and_author(self) -> None:
        for name, subject, date in (
            ("s5", "[PATCH v5 0/2] nvme-tcp: io_cpu", "Mon, 2 Mar 2026 10:00:00 +0000"),
            ("s6", "[PATCH v6 0/2] NVMe-TCP: io_cpu", "Mon, 9 Mar 2026 10:00:00 +0000"),
            (
                "s6b",
                "[PATCH v6 0/2] nvme-tcp: io_cpu",
                "Tue, 10 Mar 2026 10:00:00 +0000",
            ),
        ):
            add_series(self.records, name, letter(subject, date))
        add_series(
            self.records,
            "x",
            letter(
                "[PATCH v4] nvme-tcp: io_cpu",
                "Mon, 2 Mar 2026 10:00:00 +0000",
                author="C <c@x>",
            ),
        )
        unapplied(self.records, "m@x", "b4/shazam", record("fail"))
        seventh = letter(
            "[PATCH v7] nvme-tcp: io_cpu", "Wed, 11 Mar 2026 10:00:00 +0000"
        )
        post(self.records, "m@x", seventh)
        self.render()
        page = self.read("linux", "s6b", "index.html")
        labels = re.findall(r'class="lineage-badge(?: current)?"[^>]*>([^<]+)<', page)
        self.assertEqual(labels, ["v5", "v6", "v6 resend", "v7"])
        self.assertIn(
            '<span class="lineage-badge current" title="[PATCH v6 0/2] nvme-tcp', page
        )
        not_applied = self.read("linux", "m@x", "index.html")
        self.assertIn('class="lineage-badge current"', not_applied)
        self.assertNotIn("<dt>Versions</dt>", self.read("linux", "x", "index.html"))

    def test_by_revision(self) -> None:
        subject = "nvme-multipath: requeue work fixes"
        for message_id, prefix, date in (
            ("v1@x", "[PATCH]", "Mon, 2 Mar 2026 10:00:00 +0000"),
            ("v2@x", "[PATCH v2 0/2]", "Mon, 9 Mar 2026 10:00:00 +0000"),
        ):
            unapplied(self.records, message_id, "b4/shazam", record("fail"))
            post(self.records, message_id, letter(f"{prefix} {subject}", date))
        # An applied series keeps its letter's subject without the prefix.
        kept = {"subject": subject, "author": "A <a@x>", "date": "2026-03-16T10:00:00Z"}
        kept |= {"change_id": "", "revision": 3, "text": ""}
        tip = applied(self.records, "linux", "s3@x", "s3")
        put_built(tip, "make/all.json", record())
        put(
            tip / "series.json",
            series_json(commit("s3"), message_id="s3@x", cover=kept),
        )
        badge = r'class="lineage-badge(?: current)?"[^>]*>([^<]+)<'
        self.render()
        page = self.read("linux", "s3", "index.html")
        self.assertEqual(re.findall(badge, page), ["v1", "v2", "v3"])
        resent = letter(
            f"[PATCH v2 RESEND 0/2] {subject}", "Tue, 10 Mar 2026 10:00:00 +0000"
        )
        unapplied(self.records, "v2b@x", "b4/shazam", record("fail"))
        post(self.records, "v2b@x", resent)
        self.render()
        page = self.read("linux", "s3", "index.html")
        self.assertEqual(re.findall(badge, page), ["v1", "v2", "v2 resend", "v3"])

    def draft(
        self,
        name: str,
        revision: int,
        started: str,
        subject: str = "",
        prefixes: Sequence[str] = (),
    ) -> None:
        """A commit of a b4 prep branch no message posted, first run at started."""
        kept: dict[str, object] = {"subject": subject or "nvme: mam"}
        kept |= {"author": "A <a@x>"}
        kept |= {"date": "2026-03-01T10:00:00Z", "change_id": "20260301-mam-0a1b"}
        kept |= {"revision": revision, "text": ""}
        kept |= {"prefixes": list(prefixes)} if prefixes else {}
        tip = applied(self.records, "linux", "", name)
        put_built(tip, "make/all.json", record(started=started))
        put(tip / "series.json", series_json(commit(name), ref="b4/mam", cover=kept))

    def sent(self, name: str, subject: str, date: str) -> None:
        add_series(
            self.records, name, letter(subject, date, change="20260301-mam-0a1b")
        )

    def pills(self, name: str) -> list[tuple[str, str]]:
        """Each pill of a commit's page: its title and its label."""
        badge = r'class="lineage-badge(?: current)?"[^>]*title="([^"]*)">([^<]+)<'
        return re.findall(badge, self.read("linux", name, "index.html"))

    def test_drafts(self) -> None:
        # By name the three of revision 2 sort c, a, b; they first ran a, b, c.
        self.draft("v1-1-gd", 1, "2026-11-01T08:00:00Z")
        self.draft("v1-3-gc", 2, "2026-11-12T08:00:00Z")
        self.draft("v1-2-ga", 2, "2026-11-10T08:00:00Z")
        self.draft("v1-2-gb", 2, "2026-11-11T09:30:00Z")
        self.render()
        pills = self.pills("v1-2-gb")
        self.assertEqual(
            [label for _, label in pills],
            ["v1 draft", "v2 draft 1", "v2 draft 2", "v2 draft 3"],
        )
        self.assertEqual(
            [title for title, _ in pills],
            [
                "nvme: mam (not posted: v1-1-gd, first run 2026-11-01 08:00)",
                "nvme: mam (not posted: v1-2-ga, first run 2026-11-10 08:00)",
                "nvme: mam (not posted: v1-2-gb, first run 2026-11-11 09:30)",
                "nvme: mam (not posted: v1-3-gc, first run 2026-11-12 08:00)",
            ],
        )
        self.assertNotIn("resend", self.read("index.html"))

    def test_drafts_of_an_rfc(self) -> None:
        # b4 keeps a branch's prefixes in its tracking block, not its subject.
        self.draft("v1-1-gd", 1, "2026-11-01T08:00:00Z", prefixes=["RFC"])
        self.draft("v1-2-ga", 2, "2026-11-10T08:00:00Z", prefixes=["net", "rfc"])
        self.draft("v1-2-gb", 2, "2026-11-11T08:00:00Z", prefixes=["RFC"])
        self.draft("v1-3-gc", 3, "2026-11-12T08:00:00Z", prefixes=["RESEND"])
        self.render()
        self.assertEqual(
            [label for _, label in self.pills("v1-2-gb")],
            ["RFC draft", "RFC v2 draft 1", "RFC v2 draft 2", "v3 draft"],
        )

    def test_an_rfc_applied_from_a_list(self) -> None:
        # Its letter's subject is kept without the prefixes.
        self.sent("s1", "[PATCH 0/2] nvme: mam", "Mon, 2 Mar 2026 10:00:00 +0000")
        kept = {"subject": "nvme: mam", "author": "A <a@x>", "revision": 2}
        kept |= {"date": "2026-03-09T10:00:00Z", "change_id": "20260301-mam-0a1b"}
        tip = applied(self.records, "linux", "s2@x", "s2")
        put_built(tip, "make/all.json", record())
        cover = kept | {"text": "", "prefixes": ["RFC"]}
        put(
            tip / "series.json",
            series_json(commit("s2"), message_id="s2@x", cover=cover),
        )
        self.render()
        self.assertEqual([label for _, label in self.pills("s2")], ["v1", "RFC v2"])

    def test_resend_of_posted(self) -> None:
        self.sent("s2", "[PATCH v2 0/2] nvme: mam", "Mon, 9 Mar 2026 10:00:00 +0000")
        self.sent("s2b", "[PATCH v2 0/2] nvme: mam", "Tue, 10 Mar 2026 10:00:00 +0000")
        self.render()
        self.assertEqual([label for _, label in self.pills("s2")], ["v2", "v2 resend"])

    def test_two_commits_of_one_message(self) -> None:
        self.sent("s1", "[PATCH 0/2] nvme: mam", "Mon, 2 Mar 2026 10:00:00 +0000")
        self.sent("s2", "[PATCH v2 0/2] nvme: mam", "Mon, 9 Mar 2026 10:00:00 +0000")
        again = applied(self.records, "linux", "s2@x", "again")
        put_built(again, "make/all.json", record())
        put(again / "series.json", series_json(commit("again"), message_id="s2@x"))
        self.render()
        when = "Mon, 09 Mar 2026 10:00:00 +0000"
        self.assertEqual(
            self.pills("s2")[1:],
            [
                (f"[PATCH v2 0/2] nvme: mam ({when}: again)", "v2"),
                (f"[PATCH v2 0/2] nvme: mam ({when}: s2)", "v2"),
            ],
        )

    def test_drafts_and_posted(self) -> None:
        self.sent("s1", "[PATCH RFC 0/2] nvme: mam", "Mon, 2 Mar 2026 10:00:00 +0000")
        self.sent("s2", "[PATCH v2 0/2] nvme: mam", "Mon, 9 Mar 2026 10:00:00 +0000")
        self.sent("s2b", "[PATCH v2 0/2] nvme: mam", "Tue, 10 Mar 2026 10:00:00 +0000")
        self.draft("v1-2-ga", 2, "2026-11-10T08:00:00Z")
        self.draft("v1-2-gb", 3, "2026-11-11T08:00:00Z", "[PATCH RFC] nvme: mam")
        self.render()
        pills = self.pills("v1-2-ga")
        self.assertEqual(
            [label for _, label in pills],
            ["RFC", "v2 draft", "v2", "v2 resend", "RFC v3 draft"],
        )
        self.assertEqual(
            pills[2][0], "[PATCH v2 0/2] nvme: mam (Mon, 09 Mar 2026 10:00:00 +0000)"
        )


class ListFilter(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.records = self.dir / "records"
        self.output = self.dir / "public"
        base_build(self.records)

    def test_select_and_rows(self) -> None:
        add_series(
            self.records,
            "s",
            letter(
                "s",
                "Mon, 2 Mar 2026 10:00:00 +0000",
            ),
            "linux-kernel@vger.kernel.org",
            "linux-nvme@lists.infradead.org",
        )
        add_series(
            self.records,
            "t",
            letter(
                "t",
                "Mon, 2 Mar 2026 11:00:00 +0000",
            ),
            "linux-block@vger.kernel.org",
        )
        render.make_site(self.records, self.output)
        options = (
            '<option value="">All lists</option>'
            '<option value="linux-kernel@vger.kernel.org"'
            ' title="linux-kernel@vger.kernel.org">LKML</option>'
            '<option value="linux-block@vger.kernel.org"'
            ' title="linux-block@vger.kernel.org">linux-block</option>'
            '<option value="linux-nvme@lists.infradead.org"'
            ' title="linux-nvme@lists.infradead.org">linux-nvme</option></select>'
            '<input type="search"'
        )
        for name in ("index.html", "bases.html", "search.html", "stats.html"):
            page = (self.output / name).read_text(encoding="utf-8")
            with self.subTest(page=name):
                if name == "stats.html":
                    self.assertNotIn('id="list"', page)
                else:
                    self.assertIn(options, page)
        search = (self.output / "search.html").read_text(encoding="utf-8")
        self.assertIn(
            ' data-lists="linux-kernel@vger.kernel.org'
            ' linux-nvme@lists.infradead.org" data-week=',
            search,
        )
        self.assertIn(' data-lists="linux-block@vger.kernel.org" data-week=', search)
        self.assertNotIn("data-lists", search.split('id="bases"')[1])
        self.assertIn('document.addEventListener("change"', render.THEME)
        self.assertIn(
            'if (event.target.id === "list") event.target.form.submit();', render.THEME
        )
        for part in (
            'list: "lists"',
            "list.value = chosen.list;",
            "bases.hidden = narrowed.length > 0",
        ):
            self.assertIn(part, render.SEARCH)


class Projects(unittest.TestCase):
    def setUp(self) -> None:
        top = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, top)
        self.records, self.output = top / "records", top / "public"

    def read(self, *parts: str) -> str:
        return self.output.joinpath(*parts).read_text(encoding="utf-8")

    def test_a_listing_is_of_one_project(self) -> None:
        base_build(self.records)
        add_series(self.records, "s", None)
        unapplied(self.records, "m@x", "b4/shazam", record("fail"))
        put(released(self.records, "qemu", "v11.1.0") / "configure.json", record())
        put(released(self.records, "other", "v2") / "make" / "all.json", record())
        render.make_site(self.records, self.output)
        pages = {"index.html": 2, "bases.html": 1, "search.html": 3}
        row = re.compile(r'<a href="\./([^/"]+)/[^"]*" class="(?:mono )?row-link">')
        for prefix, project in (("", "linux"), ("other-", "other"), ("qemu-", "qemu")):
            for name, rows in pages.items():
                with self.subTest(page=prefix + name):
                    page = self.read(prefix + name)
                    self.assertNotIn("All projects", page)
                    self.assertIn(
                        f' role="search"><select id="project" class="button"'
                        f' aria-label="Project" autocomplete="off">'
                        f'<option value="./{name}"{" selected" * (not prefix)}>'
                        "Linux kernel</option>"
                        f'<option value="./other-{name}"'
                        f"{' selected' * (project == 'other')}>other</option>"
                        f'<option value="./qemu-{name}"'
                        f"{' selected' * (project == 'qemu')}>QEMU</option>"
                        '</select><select id="list"',
                        page,
                    )
                    self.assertIn(f' action="./{prefix}search.html"', page)
                    self.assertIn(f' href="./{prefix}index.html">Series</a>', page)
                    self.assertIn(f' href="./{prefix}bases.html">Bases</a>', page)
                    self.assertIn(f' href="./{prefix}stats.html">Stats</a>', page)
                    found = row.findall(page)
                    self.assertLessEqual(set(found), {project})
                    if prefix:
                        self.assertEqual(len(found), name != "index.html")
                    else:
                        self.assertEqual(len(found), rows)
                    self.assertNotIn("data-project", page)
        bar = '<span class="stats-val">{}</span> Series'
        self.assertIn(bar.format(2), self.read("index.html"))
        self.assertIn(bar.format(0), self.read("qemu-index.html"))
        self.assertIn(
            'href="../../qemu-bases.html">', self.read("qemu", "v11.1.0", "index.html")
        )
        self.assertIn(
            'href="../../index.html">', self.read("linux", "m@x", "index.html")
        )
        self.assertNotIn("kernel.org", self.read("qemu", "v11.1.0", "index.html"))
        self.assertIn("location.assign(page);", render.THEME)
        self.assertNotIn("project", render.SEARCH)
        self.assertIn("(sought && !base)", render.SEARCH)

    def test_default_is_the_first_without_linux(self) -> None:
        put(released(self.records, "qemu", "v11.1.0") / "configure.json", record())
        put(released(self.records, "other", "v2") / "make" / "all.json", record())
        render.make_site(self.records, self.output)
        self.assertIn(
            '<option value="./index.html" selected>other</option>'
            '<option value="./qemu-index.html">QEMU</option>',
            self.read("index.html"),
        )
        self.assertFalse((self.output / "other-index.html").exists())

    def test_no_series_links_bases(self) -> None:
        put(released(self.records, "qemu", "v11.1.0") / "configure.json", record())
        base_build(self.records)
        add_series(self.records, "s", None)
        render.make_site(self.records, self.output)
        line = (
            '<section id="series"><h2>Series</h2>\n<p class="muted">No series yet.'
            " This project has only base records: see"
            ' <a href="./qemu-bases.html">Bases</a>.</p></section>'
        )
        self.assertIn(line, self.read("qemu-index.html"))
        self.assertIn(line, self.read("qemu-search.html"))
        self.assertNotIn("No series yet.", self.read("index.html"))

    def test_project_named_as_a_listing(self) -> None:
        put(released(self.records, "qemu", "v1") / "configure.json", record())
        listing = released(self.records, "qemu-bases.html", "v1")
        put(listing / "configure.json", record())
        with self.assertRaisesRegex(render.RenderError, "bases.html"):
            render.make_site(self.records, self.output)


class Site(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.records = self.dir / "records"
        self.output = self.dir / "public"
        self.commit = released(self.records, "p", "c")

    def make(self) -> None:
        render.make_site(self.records, self.output)

    def html(self) -> str:
        pages = sorted(self.output.rglob("*.html"))
        return "".join(page.read_text(encoding="utf-8") for page in pages)

    def test_injection(self) -> None:
        project = self.records / "javascript:alert(1)"
        base = released(self.records, project.name, "<x>base")
        tip = applied(self.records, project.name, "m@x", "<x>series")
        x = "<x>\"'&"
        digest = hashlib.sha256(x.encode()).hexdigest()
        bad = {"command": x, "env": {"X": x}, "producer": {"name": x, "version": x}}
        bad |= {"config": f"sha256:{digest}"}
        put_built(base, "make/all.json", record("fail", f"{x}\n", **bad))
        put_built(base, f"sparse/{x}.json", record("fail", x, **bad, exit=x))
        put_built(tip, "make/all.json", record("fail", f"{x} new\n{x}\n", **bad))
        put_built(tip, f"sparse/{x}.json", record("fail", x, **bad))
        patch = {"commit": x, "subject": x, "author": x, "link": "javascript:x"}
        put(
            tip / "series.json",
            series_json(
                patch,
                base=x,
                base_name="<x>base",
                message_id="m@x",
                ref=x,
                trees=[{"remote": x, "url": "javascript:x"}],
            ),
        )
        objects = {"schema": 1, "commit": TIP, "config": f"sha256:{digest}"}
        put(
            tip / "objects" / f"{digest}.json",
            objects | {"objects": [x], "unbuilt": [x]},
        )
        put(tip / "config" / f"{digest}.config", x)
        hostile = letter(x, "Mon, 2 Mar 2026 10:00:00 +0000", x, x, x)
        post(self.records, "m@x", hostile, project.name)
        shazam = dated(self.records, project.name, "m@x") / "b4" / "shazam.json"
        put(shazam, record(output=x))
        self.make()
        html = self.html()
        self.assertIn("&lt;x&gt;", html)
        self.assertIn("fails on base and series, +1 \u22120", html)
        self.assertIn("unreadable base record", html)
        self.assertNotIn("<x", html)
        self.assertNotIn('href="javascript', html)
        self.assertIn('href="./javascript%3Aalert%281%29/', html)
        self.assertNotIn("style=", html)
        self.assertIn("Content-Security-Policy", html)

    def test_unreadable(self) -> None:
        # A file of no build that can be read is its commit's.
        put(self.commit / "a.json", "{")
        put_built(self.commit, "b.json", record(output="\udcff"))
        put(self.commit / "notes.json", {"not": "a record"})
        (self.commit / "c.json").write_bytes(b'{"output": "\xff"}')
        put_built(self.commit, "d.json", record(exit="1"))
        self.make()
        html = self.html()
        self.assertIn("p/untagged/c/a.json: not JSON", html)
        self.assertIn("p/untagged/c/c.json: not UTF-8 at byte 12", html)
        self.assertIn("p/untagged/c/notes.json: no schema", html)
        self.assertIn("3 unreadable", html)
        page = self.output.joinpath("p", "c", B, "index.html").read_text()
        self.assertIn("p/untagged/c/d.json: entry 1: exit is not an integer", page)
        self.assertIn("\\udcff", page)

    def test_series_without_lists(self) -> None:
        put_built(self.commit, "make/all.json", record())
        put(
            released(self.records, "p", "c") / "series.json",
            without(series_json(), "lists"),
        )
        self.make()
        html = self.html()
        self.assertIn("p/untagged/c/series.json: no lists", html)
        self.assertIn('<span class="badge warn">unreadable</span>', html)

    def test_symlinks_skipped(self) -> None:
        digest = 64 * "c"
        put_built(self.commit, "make/all.json", record(config=f"sha256:{digest}"))
        outside = self.dir / "outside"
        put(outside, record(output="outside"))
        (self.commit / "config").mkdir()
        (self.commit / "config" / f"{digest}.config").symlink_to(outside)
        (self.commit / "x.json").symlink_to(outside)
        (self.records / "q").symlink_to(self.records / "p")
        other = released(self.records, "p", "d")
        other.parent.mkdir(parents=True, exist_ok=True)
        other.symlink_to(self.commit)
        message = self.dir / "message"
        put(message / "series.json", letter("outside", None) | {"message_id": "m@x"})
        put(message / "b4" / "shazam.json", record(output="outside"))
        # A commit in a series linked from outside is no part of the records.
        put_built(message / "s", "make/all.json", record(output="outside"))
        put(message / "s" / "series.json", series_json(commit(), message_id="m@x"))
        linked = dated(self.records, "p", "m@x")
        linked.parent.mkdir(parents=True)
        linked.symlink_to(message)
        self.make()
        self.assertFalse(self.output.joinpath("p", "c", B, "config.txt").exists())
        self.assertFalse((self.output / "q").exists())
        self.assertFalse((self.output / "p" / "d").exists())
        self.assertFalse((self.output / "p" / "s").exists())
        self.assertNotIn("outside", self.html())

    def test_cut(self) -> None:
        output = "".join(f"line {n}\r\n" for n in range(render.CUT + 1))
        put_built(self.commit, "sparse/big.json", record("fail", output))
        self.make()
        page = self.output.joinpath("p", "c", B, "index.html").read_text()
        self.assertIn(f"The first {render.CUT} of {render.CUT + 1} lines", page)
        self.assertIn('href="./output/sparse/big.txt"', page)
        self.assertNotIn(f"line {render.CUT}\u240d", page)
        self.assertIn("line 0\u240d\nline 1\u240d", page)
        whole = self.output.joinpath("p", "c", B, "output", "sparse", "big.txt")
        self.assertEqual(whole.read_bytes(), output.encode())

    def test_colours_kept(self) -> None:
        output = "".join(f"\x1b[31m{n}\x1b[0m\n" for n in range(render.CUT + 1))
        put_built(self.commit, "sparse/big.json", record("fail", output))
        self.make()
        page = self.output.joinpath("p", "c", B, "index.html").read_text()
        self.assertIn('<pre><span class="fail">0</span>\n<span class="fail">1', page)
        self.assertNotIn("\x1b", page)
        self.assertNotIn("\u241b", page)
        whole = self.output.joinpath("p", "c", B, "output", "sparse", "big.txt")
        self.assertEqual(whole.read_bytes(), output.encode())

    def test_cut_beside_its_base(self) -> None:
        output = "".join(f"line {n}\n" for n in range(render.CUT + 1))
        base, tip = (
            released(self.records, "p", "v1"),
            dated(self.records, "p", "v1-1-gx"),
        )
        for directory in (base, tip):
            put_built(directory, "big.json", record("fail", output))
        put(tip / "series.json", series_json(commit()))
        self.make()
        page = self.output.joinpath("p", "v1-1-gx", B, "index.html").read_text()
        self.assertIn('href="./output/big.txt"', page)
        self.assertIn(f'href="../../../../../p/v1/{B}/output/big.txt"', page)
        for name in ("v1", "v1-1-gx"):
            whole = self.output.joinpath("p", name, B, "output", "big.txt")
            self.assertEqual(whole.read_text(), output)

    def test_refusals(self) -> None:
        put_built(self.commit, "make/all.json", record())
        with self.assertRaisesRegex(render.RenderError, "inside --records"):
            render.make_site(self.records, self.records / "public")
        put(self.output / "kept", "")
        with self.assertRaisesRegex(render.RenderError, "holds no site render wrote"):
            self.make()
        self.assertEqual([p.name for p in self.output.iterdir()], ["kept"])
        shutil.rmtree(self.output)
        for name in ("style.css", "search.js"):
            put_built(released(self.records, name, "c"), "make/all.json", record())
            with self.assertRaisesRegex(render.RenderError, name):
                self.make()
            self.assertFalse(self.output.exists())
            shutil.rmtree(self.records / name)

    def test_replaces_its_own_site(self) -> None:
        put_built(self.commit, "make/all.json", record())
        self.make()
        put(self.output / "stale.html", "")
        self.make()
        self.assertTrue((self.output / render.MARK).is_file())
        self.assertFalse((self.output / "stale.html").exists())
        self.assertTrue(self.output.joinpath("p", "c", B, "index.html").is_file())
        self.assertEqual(
            [p.name for p in self.output.parent.iterdir() if p.name.startswith(".")],
            [],
        )

    def test_footer(self) -> None:
        put_built(self.commit, "make/all.json", record())
        render.make_site(self.records, self.output, epoch=0)
        self.assertIn("records on 1970-01-01 00:00 UTC", self.html())


class Earlier(unittest.TestCase):
    FIRST, LAST = "1" * 40, "2" * 40
    NAME = "v1-1-g" + FIRST[:12]

    def tip(self) -> render.Tree:
        commits = (
            render.Commit(self.FIRST, "s", "A B <a@x>"),
            render.Commit(self.LAST, "t", "A B <a@x>"),
        )
        series = dataclasses.replace(SERIES, commits=commits)
        return dataclasses.replace(tree({}, "v1-2-g" + self.LAST[:12]), series=series)

    def test_folded(self) -> None:
        tip = self.tip()
        other = tree({"make/all": parsed()}, "v1-1-g" + "3" * 12)
        first = self.own(tree({"make/all": parsed("fail")}, self.NAME))
        dirty = self.own(tree({"make/all": parsed()}, self.NAME + "-dirty"))
        trees = render.fold_earlier([tip, first, other, dirty])
        self.assertEqual(trees[2:], [dirty])
        trees = trees[:2]
        self.assertEqual([t.commit for t in trees], [tip.commit, other.commit])
        key = f"bisect/{self.FIRST}"
        failed = dataclasses.replace(parsed("fail"), series_check=True)
        self.assertEqual(trees[0].records[key], failed)
        compared = render.compare(trees[0], None)[key]
        self.assertIs(compared.change, Change.INTRODUCED)
        self.assertEqual(compared.own, render.Own.SERIES_ONLY)

    def own(self, built: render.Tree) -> render.Tree:
        """A tree of FIRST that came from no message: its own base."""
        came = render.Series(self.FIRST, built.commit, (), (), commit=self.FIRST)
        return dataclasses.replace(built, series=came)

    def test_base_kept(self) -> None:
        on_it = dataclasses.replace(SERIES, base_name=self.NAME)
        other = dataclasses.replace(tree({}, "v1-3-g" + "3" * 12), series=on_it)
        own = self.own(tree({"make/all": parsed()}, self.NAME))
        self.assertIn(own, render.fold_earlier([self.tip(), own, other]))


class Git(unittest.TestCase):
    def setUp(self) -> None:
        git = shutil.which("git")
        if git is None:
            self.skipTest("git is not installed")
        self.path = git
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_COMMITTER_DATE": "2026-11-03T10:07:00+01:00",
        }

    def git(self, cwd: Path, *args: str) -> None:
        # The path is shutil.which's, the args are literals; no shell runs.
        subprocess.run(  # noqa: S603
            [self.path, "-C", str(cwd), *args],
            env=self.env,
            check=True,
            capture_output=True,
        )

    def checkout(self, top: Path, records: Path) -> None:
        put_built(released(records, "p", "c"), "make/all.json", record())
        self.git(top, "init", "--quiet")
        self.git(top, "add", ".")
        self.git(top, "commit", "--quiet", "--message", "run one")

    def test_dated(self) -> None:
        records = self.dir / "records"
        self.checkout(records, records)
        git = render.git_of(records)
        self.assertEqual(git, self.path)
        if git is None:
            self.fail("records is the top of its checkout")
        trees = render.load(records, render.history_of(git, records))
        recorded = trees[0].recorded
        if recorded is None:
            self.fail("the tree has no recorded commit")
        self.assertEqual(render.stamp(recorded.when), "2026-11-03 09:07")
        self.assertEqual(recorded.subject, "run one")

    def test_dated_in_a_series(self) -> None:
        records = self.dir / "records"
        tip = applied(records, "p", "m@x", "v1-1-gx")
        put_built(tip, "make/all.json", record())
        put(tip / "series.json", series_json(commit(), message_id="m@x"))
        self.checkout(records, records)
        trees = render.load(records, render.history_of(self.path, records))
        recorded = {tree.commit: tree.recorded for tree in trees}
        self.assertEqual(sorted(recorded), ["c", "v1-1-gx"])
        found = recorded["v1-1-gx"]
        self.assertEqual(found.subject if found else None, "run one")

    def test_unapplied_dated(self) -> None:
        records = self.dir / "records"
        series = dated(records, "p", "a@x").parent
        put(series / "a@x" / "b4" / "shazam.json", record("fail"))
        put(series / "b@x" / "b4" / "shazam.json", record("fail"))
        self.checkout(records, records)
        put(series / "b@x" / "b4" / "shazam.json", record("fail", "x\n"))
        self.env["GIT_COMMITTER_DATE"] = "2026-11-04T10:07:00+01:00"
        self.git(records, "commit", "--quiet", "--all", "--message", "run two")
        history = render.history_of(self.path, records)
        found = render.load_unapplied(records, history)
        recorded = {item.name: item.recorded for item in found}
        self.assertEqual(
            {name: r.subject if r else None for name, r in recorded.items()},
            {"a@x": "run one", "b@x": "run two"},
        )

    def test_not_the_top(self) -> None:
        records = self.dir / "records"
        self.checkout(self.dir, records)
        self.assertIsNone(render.git_of(records))
        render.make_site(records, self.dir / "public")
        index = (self.dir / "public" / "index.html").read_text()
        self.assertNotIn("Recorded", index)


@dataclasses.dataclass(frozen=True, slots=True)
class Builds:
    """The builds a report's series has, and the .config of each."""

    names: tuple[str, ...] = (B1,)
    config: bytes | None = None


def mailed(
    series: str | Mapping[str, str],
    base: str = "",
    *,
    cover: render.Cover | None = None,
    link: str = "",
    address: str | None = None,
    **extra: object,
) -> str:
    """The report of a series on v1 whose sparse/x printed series, its base base.

    series may instead map each of several keys to what it printed; extra
    goes into each of the series' records, but builds, a Builds.
    """
    builds = extra.pop("builds", Builds())
    if not isinstance(builds, Builds):
        raise TypeError(builds)
    patch = render.Commit("c" * 40, "nvme: x", "A <a@x>", link)
    on = render.Series("b" * 40, "v1", (patch,), ())
    printed = {"sparse/x": series} if isinstance(series, str) else series
    found = {
        key: render.parse_record(record("fail", out, **extra))
        for key, out in printed.items()
    }
    olds = [
        render.Tree(
            "linux",
            "v1",
            as_build(build),
            {key: parsed("pass", base) for key in printed},
            None,
            None,
            None,
        )
        for build in builds.names
    ]
    news = [
        render.Tree(
            "linux", "v1-1-gabc", as_build(build), found, on, builds.config, None, cover
        )
        for build in builds.names
    ]
    overview = render.overviews_of(render.pages_of([*olds, *news]))[1]
    return render.report(overview, on, address)


# A series of one patch on v1.
ON = render.Series("b" * 40, "v1", (render.Commit("c" * 40, "nvme: x", "A <a@x>"),), ())


@dataclasses.dataclass(frozen=True, slots=True)
class Setting:
    """The project, build and series of a report's trees."""

    project: str = "linux"
    build: str | None = B1
    series: render.Series = ON


def reported(
    mine: Mapping[str, render.Entry],
    theirs: Mapping[str, render.Entry],
    *,
    runs: Mapping[str, tuple[render.Record, ...]] | None = None,
    address: str | None = None,
    setting: Setting | None = None,
) -> str:
    """The report of a series with a cover letter, its records mine, its base's theirs.

    runs are the series' entries of a record.
    """
    setting = setting or Setting()
    on = setting.series
    built = as_build(setting.build) if setting.build else None
    old = render.Tree(setting.project, "v1", built, theirs, None, None, None)
    new = render.Tree(
        setting.project,
        "v1-1-gabc",
        built,
        mine,
        on,
        None,
        None,
        cover("x"),
        runs=runs or {},
    )
    overview = render.overviews_of(render.pages_of([old, new]))[1]
    return render.report(overview, on, address)


def made(status: str, **extra: object) -> render.Record:
    """An entry of a record with extra as record() takes it, printing "o"."""
    return render.parse_record(record(status, "o\n", **extra))


def said(text: str) -> list[str]:
    """The lines of a report's body up to its first section or signature."""
    body = text.partition("\n\n")[2].split("\n")
    return list(takewhile(lambda line: line not in {render.RULE, "-- "}, body))


def cover(subject: str, message_id: str = "<m@x>") -> render.Cover:
    return render.Cover(subject, "A <a@x>", "", message_id)


class Report(unittest.TestCase):
    def test_headers_reply_to_the_cover(self) -> None:
        text = mailed("w\n", cover=cover("[PATCH 0/1] nvme: x"))
        self.assertTrue(
            text.startswith(
                "Subject: Re: [PATCH 0/1] nvme: x\n"
                "In-Reply-To: <m@x>\n"
                "References: <m@x>\n"
                "MIME-Version: 1.0\n"
                "Content-Type: text/plain; charset=utf-8\n"
                "Content-Transfer-Encoding: 8bit\n\n"
                "kdevops-ng built this series of 1 patch on v1 ("
            )
        )
        shazam = "tasks/b4/shazam --directory ~/linux --message-id m@x --project linux"
        self.assertIn(f"\n$ {shazam}\n", text)
        reply = mailed("w\n", cover=cover("RE: [PATCH] x"))
        self.assertTrue(reply.startswith("Subject: RE: [PATCH] x\n"))

    def test_headers_without_a_cover(self) -> None:
        text = mailed("w\n")
        self.assertTrue(text.startswith("Subject: Re: nvme: x\nMIME-Version: 1.0\n"))
        self.assertNotIn("In-Reply-To", text)
        self.assertNotIn("b4/shazam", text)
        self.assertNotIn("b4/mbox", text)
        linked = mailed("w\n", link=LINK)
        message_id = "20260101-topic-v1-1-0123456789ab@example.org"
        self.assertIn(f"\nIn-Reply-To: <{message_id}>\n", linked)
        self.assertIn(
            "\n$ tasks/b4/shazam --directory ~/linux \\\n"
            f"    --message-id {message_id} \\\n    --project linux\n",
            linked,
        )
        self.assertNotIn("In-Reply-To", mailed("w\n", link="https://e.org/x@y"))

    def test_non_ascii_subject(self) -> None:
        subject = "[PATCH v2 0/3] nvme: caf\u00e9 for the \u00fcber " + "long " * 12
        text = mailed("w\n", cover=cover(subject))
        head = text.partition("\n\n")[0]
        self.assertTrue(head.isascii())
        self.assertIn("=?utf-8?", head)
        folded = policy.default.max_line_length or 0
        self.assertTrue(all(len(line) <= folded for line in head.split("\n")))
        message = BytesParser(policy=policy.default).parsebytes(text.encode())
        self.assertEqual(message["Subject"], "Re: " + " ".join(subject.split()))
        self.assertEqual(message["In-Reply-To"], "<m@x>")

    def test_prose_wrapped(self) -> None:
        text = render.prose(("word " * 30) + "check/sparse/a-very-long-path-name.o")
        rows = text.split("\n")
        self.assertTrue(all(len(row) <= render.WIDTH for row in rows))
        self.assertEqual(rows[-1].split()[-1], "check/sparse/a-very-long-path-name.o")
        self.assertEqual(render.prose("+1 \u22122 caf\u00e9"), "+1 -2 caf\\xe9")
        many = "\n".join(f"a.c:{n}: warning: w{n}" for n in range(9)) + "\n"
        for line in said(mailed(many, cover=cover("x " * 40), address="https://e.org")):
            if not line.startswith(("https://", "$ ")):
                self.assertLessEqual(len(line), render.WIDTH, line)
                self.assertTrue(line.isascii(), line)

    def test_tool_output_verbatim(self) -> None:
        wide = "x" * 300 + " -- " + "y" * 300
        huge = "\u00e9" * 1000
        text = mailed(f"{wide}\n{huge}\n")
        self.assertIn(f"\n{wide}\n", text)
        cut = next(line for line in text.split("\n") if line.endswith("[truncated]"))
        self.assertLessEqual(len(cut.encode()), render.LONGEST)
        self.assertTrue(cut.startswith("\u00e9" * 400))

    def test_colours_stripped(self) -> None:
        text = mailed("\x1b[1;31mred\x1b[0m: \x1b[Kx\r\ttab\n")
        self.assertIn("\nred: \u241b[Kx\u240d\ttab\n", text)

    def test_only_what_the_base_lacks(self) -> None:
        text = mailed("old\nnew\n", "old\n")
        self.assertIn("\nnew\n", text)
        self.assertNotIn("\nold\n", text)
        self.assertIn(f"\nsparse/x, {B1}\nintroduced, +1 -0\n", text)
        self.assertIn(f"\n$ ARCH=x86_64 LLVM=1 make -s\n{WITH}\n\nnew\n", text)
        both = render.compare_records(parsed("fail", "a\nb\n"), parsed("fail", "c\n"))
        self.assertTrue(render.prose(both.label).isascii())
        self.assertIn(f"  {B1}: 1 introduced\n", text)

    def test_cut(self) -> None:
        text = mailed("".join(f"line {n}\n" for n in range(render.CUT + 10)))
        self.assertIn(f"\nline {render.CUT - 1}\n[10 more lines]\n", text)
        self.assertNotIn(f"line {render.CUT}\n", text)

    def test_clean(self) -> None:
        commit = render.Commit("c" * 40, "nvme: x", "A <a@x>")
        on = render.Series("b" * 40, "v1", (commit,), ())
        built = as_build(B1)
        old = render.Tree("linux", "v1", built, {"build": parsed()}, None, None, None)
        new = render.Tree(
            "linux", "v1-1-gabc", built, {"build": parsed()}, on, None, None
        )
        overview = render.overviews_of(render.pages_of([old, new]))[1]
        text = render.report(overview, on)
        self.assertIn(f"\n  {B1}: nothing introduced\n", text)
        self.assertNotIn(render.RULE, text)
        self.assertTrue(
            text.endswith("\n\n-- \n" + render.SIGNATURE.split("\n")[1] + "\n")
        )

    def test_address(self) -> None:
        text = mailed("w\n", address="https://e.org/r/")
        self.assertIn(
            "\nFull results:\nhttps://e.org/r/linux/v1-1-gabc/index.html\n", text
        )
        self.assertIn(
            f"\nhttps://e.org/r/linux/v1-1-gabc/{B1}/index.html#r-sparse-x\n", text
        )
        bare = mailed("w\n")
        self.assertNotIn("e.org", bare)
        self.assertNotIn("Full results", bare)

    def test_kdevops_ng(self) -> None:
        text = mailed("w\n", cover=cover("x"), producer=kdevops_ng(SHA))
        self.assertIn(
            "\n\nkdevops-ng's tasks rerun what it ran. Run them in its checkout,"
            " with a\nclone of the project at ~/linux, at the revision the records"
            " name:\n\n"
            "$ git clone https://github.com/linux-kdevops/kdevops-ng.git\n"
            "$ cd kdevops-ng\n"
            f"$ git checkout {SHA}\n\n"
            "The tools are yours to install, from your distribution's packages or"
            " as\ndocs/getting-started/requirements.rst of kdevops-ng says. Each"
            " section\nbelow names the versions that ran.\n\n"
            "Each finding is set against the base, here in a worktree beside"
            " ~/linux:\n\n"
            "$ git -C ~/linux worktree add ~/linux-base \\\n"
            f"    {'b' * 40}\n\n"
            "Apply the series with kdevops-ng's tasks; its commits then have other"
            "\nhashes than those tested:\n\n"
            "$ tasks/b4/mbox --directory ~/linux --message-id m@x --project linux\n"
            "$ tasks/b4/shazam --directory ~/linux --message-id m@x --project linux"
            "\n\n",
            text,
        )
        self.assertIn(f"\n{WITH}\n", text)
        for gone in ("nix develop", "GIT_COMMITTER", "GIT_CONFIG", "export", "match"):
            self.assertNotIn(gone, text)

    def test_another_producer(self) -> None:
        other = {"name": "other-ci", "version": SHA}
        builds = Builds(config=b"C=y\n")
        text = mailed(
            "w\n",
            cover=cover("x"),
            producer=other,
            address="https://e.org",
            builds=builds,
        )
        self.assertIn("\n\nother-ci built this series of 1 patch on v1 (", text)
        self.assertIn(
            "\n\nRun these in a clone of the project: the base, which each finding"
            " is set\nagainst, then the series on it.\n\n"
            f"$ git checkout {'b' * 40}\n$ b4 shazam m@x\n\n"
            "The checks of each build read the .config tested in build/:\n\n"
            f"{B1}:\n$ curl --create-dirs --output build/.config \\\n"
            f"    https://e.org/linux/v1-1-gabc/{B1}/config.txt\n\n",
            text,
        )
        self.assertIn(f"\n$ ARCH=x86_64 LLVM=1 make -s\n{WITH}\n", text)
        for gone in ("tasks/", "kdevops-ng", "The task runs", "~/linux", "nix develop"):
            self.assertNotIn(gone, text)
        self.assertTrue(
            text.endswith("-- \nkresults https://github.com/linux-kdevops/kresults\n")
        )

    def test_revisions(self) -> None:
        dirty = mailed("w\n", cover=cover("x"), producer=kdevops_ng(SHA + "-dirty"))
        self.assertIn(
            "\n$ cd kdevops-ng\n\nThe records name kdevops-ng\n"
            f"{SHA}-dirty, with changes not\ncommitted. The tools",
            dirty,
        )
        self.assertNotIn("git checkout 0123", dirty)
        described = mailed("w\n", cover=cover("x"), producer=kdevops_ng("v1-2-gabc"))
        self.assertIn("\n$ git checkout v1-2-gabc\n", described)
        # One record names SHA, another PRODUCER's.
        mine = {"a": made("fail", producer=kdevops_ng(SHA)), "b": made("fail")}
        text = reported(mine, {"a": made("pass"), "b": made("pass")})
        self.assertIn(
            "\n$ cd kdevops-ng\n\nThe records name 2 revisions of kdevops-ng:"
            f"\n{SHA} and 30335b9. The tools",
            text,
        )
        self.assertNotIn("git checkout 30335b9", text)

    def test_published_tree(self) -> None:
        patch = render.Commit(TIP, "nvme: x", "A <a@x>")
        tree = render.BaseTree("pub", "https://e.org/linux.git")
        on = render.Series(
            "b" * 40, "v1", (patch,), (), commit=TIP, ref="b4/x", trees=(tree,)
        )
        text = reported(
            {"sparse/x": made("fail")},
            {"sparse/x": made("pass")},
            setting=Setting(series=on),
        )
        self.assertIn(
            f"\n\nThe series as tested is {TIP} of\nhttps://e.org/linux.git:\n\n"
            "$ git -C ~/linux fetch https://e.org/linux.git b4/x\n"
            f"$ git -C ~/linux checkout {TIP}\n\n"
            "Each finding is set against the base, here in a worktree beside"
            " ~/linux:\n\n"
            "$ git -C ~/linux worktree add ~/linux-base \\\n"
            f"    {'b' * 40}\n\n"
            "Or apply it with kdevops-ng's tasks, in place of the fetch; its commits"
            "\nthen have other hashes than those tested:\n\n"
            "$ tasks/b4/mbox --directory ~/linux --message-id m@x --project linux\n",
            text,
        )
        other = {"producer": {"name": "other-ci", "version": "1"}}
        found = reported(
            {"sparse/x": made("fail", **other)},
            {"sparse/x": made("pass")},
            setting=Setting(series=on),
        )
        self.assertIn(
            "\n\nRun these in a clone of the project. The series as tested is\n"
            f"{TIP} of https://e.org/linux.git:\n\n"
            "$ git fetch https://e.org/linux.git b4/x\n"
            f"$ git checkout {TIP}\n\n"
            "Or apply it on its base, which each finding is set against; its"
            " commits\nthen have other hashes than those tested:\n\n"
            f"$ git checkout {'b' * 40}\n$ b4 shazam m@x\n\n",
            found,
        )
        unnamed = dataclasses.replace(on, ref="")
        bare = reported(
            {"x": made("fail")}, {"x": made("pass")}, setting=Setting(series=unnamed)
        )
        self.assertNotIn("fetch", bare)

    def test_tasks(self) -> None:
        tasks: dict[str, tuple[dict[str, str], str | None]] = {
            "make/tinyconfig": ({}, "tasks/kernel/kconfig --directory ~/linux"),
            "merge_config.sh": (
                {},
                f"tasks/kernel/merge_config --directory ~/linux --profile {B1[:2]}",
            ),
            "make/all": ({}, "tasks/kernel/build --directory ~/linux"),
            "sparse/a/b.o": ({"file": "a/b.o"}, "tasks/kernel/sparse"),
            "smatch/a/b.o": ({"file": "a/b.o"}, "tasks/kernel/smatch"),
            "checkpatch.pl": ({"range": RANGE}, "tasks/kernel/checkpatch"),
            "blktests/nodev_tr_tcp/nvme/006": (
                {"test": "nvme/006"},
                "tasks/blktests/start --machine NAME --group nvme/006",
            ),
            "fio/nvme0n1/atomic-merge": ({}, "tasks/fio/start"),
            "kernel-doc/a/b.c": ({"file": "a/b.c"}, None),
            "clang/a/b.o": ({"file": "a/b.o"}, None),
        }
        mine = {key: made("fail", **subject) for key, (subject, _) in tasks.items()}
        theirs = {key: made("pass") for key in tasks}
        sections = reported(mine, theirs).split(render.RULE + "\n")[1:]
        self.assertEqual(len(sections), len(tasks))
        shown = {section.partition(",")[0]: section for section in sections}
        for key, (_, task) in tasks.items():
            with self.subTest(key=key):
                section = shown[key]
                command = "\n$ ARCH=x86_64 LLVM=1 make -s\n"
                if task is None:
                    self.assertNotIn("tasks/", section)
                    self.assertIn(f"\nintroduced{command}", section)
                    continue
                said = " ".join(section.replace(" \\\n   ", "").split())
                self.assertIn(task, said)
                self.assertIn(f"\nThe task runs:{command}", section)
        joined = {key: " ".join(shown[key].split()) for key in tasks}
        self.assertIn(
            "$ ARCH=x86_64 LLVM=1 tasks/kernel/sparse --directory ~/linux \\"
            " --object a/b.o",
            joined["sparse/a/b.o"],
        )
        self.assertIn(f"--range {RANGE}", joined["checkpatch.pl"])
        self.assertIn("--target tinyconfig", joined["make/tinyconfig"])
        self.assertIn("--job atomic-merge", joined["fio/nvme0n1/atomic-merge"])
        self.assertIn(
            "\nNAME is a guest that boots this build, made as kdevops-ng's\n"
            "docs/tasks/blktests.rst says. Its blktests config sets the device and"
            "\ntransport nodev_tr_tcp names.\nThe task runs:\n",
            shown["blktests/nodev_tr_tcp/nvme/006"],
        )
        self.assertIn(
            "Its fio config sets the device nvme0n1.",
            joined["fio/nvme0n1/atomic-merge"],
        )

    def test_builds(self) -> None:
        records = {"merge_config.sh": made("pass"), "make/all": made("pass")}
        text = reported(
            records, records, setting=Setting(build="guest+nvme/x86_64/clang")
        )
        self.assertIn(
            "\n\nkdevops-ng configures and builds each build in ~/linux, and the"
            " base's\nthe same way in ~/linux-base.\n\n"
            "guest+nvme/x86_64/clang:\n"
            "$ ARCH=x86_64 LLVM=1 tasks/kernel/merge_config --directory ~/linux \\\n"
            "    --profile guest+nvme\n"
            "$ ARCH=x86_64 LLVM=1 tasks/kernel/build --directory ~/linux\n\n",
            text,
        )
        tiny = reported(
            {"make/all": made("pass")},
            {},
            setting=Setting(build="tinyconfig/x86_64/gcc"),
        )
        self.assertIn(
            "\ntinyconfig/x86_64/gcc:\n"
            "$ ARCH=x86_64 LLVM=1 tasks/kernel/kconfig --directory ~/linux \\\n"
            "    --target tinyconfig\n",
            tiny,
        )

    def test_qemu_tasks(self) -> None:
        configure = "configure --target-list=x86_64-softmmu"
        mine = {
            "configure": made("fail", command=configure, env={"CC": "clang"}),
            "make/all": made("fail", command="make", env={"CC": "clang"}),
            "checkpatch.pl": made("fail", range=RANGE),
        }
        theirs = {key: made("pass") for key in mine}
        text = reported(mine, theirs, setting=Setting("qemu", None))
        self.assertIn(
            "\n$ CC=clang tasks/qemu/configure --directory ~/qemu \\\n"
            "    --target-list x86_64-softmmu\nThe task runs:\n"
            f"$ CC=clang {configure}\n",
            text,
        )
        self.assertIn(
            "\n$ CC=clang tasks/qemu/build --directory ~/qemu\nThe task runs:\n",
            text,
        )
        self.assertIn(
            f"tasks/qemu/checkpatch --directory ~/qemu \\\n    --range {RANGE}", text
        )
        self.assertIn("--message-id m@x --project qemu\n", text)
        self.assertNotIn("tasks/kernel", text)

    def test_names_every_other_finding(self) -> None:
        key = "blktests/nodev/loop/00{}".format
        mine = {
            key(1): made("skip"),
            key(2): made("fail", test="loop/002"),
            key(3): made("error"),
            key(4): made("pass"),
            key(6): made("pass"),
            key(7): render.Unreadable("7.json", "bad"),
        }
        theirs = {n: made("pass") for n in map(key, (1, 3, 5, 6, 7))}
        theirs[key(2)] = made("skip")
        runs = {key(6): (made("pass"), made("fail"))}
        text = reported(mine, theirs, runs=runs)
        self.assertIn(
            f"\n  {B1}: 1 unstable, 1 failed where the base skips, 1 skipped\n"
            "    where the base runs, 1 unreadable, 1 with no verdict, 1 without a\n"
            "    base record, 1 without a series record\n",
            text,
        )
        sections = text.split(render.RULE + "\n")[1:]
        self.assertEqual(len(sections), 2)
        self.assertTrue(
            sections[0].startswith(
                f"{key(2)}, {B1}\nfails, skips on the base\n"
                "$ tasks/blktests/start --machine NAME --group loop/002\n"
            )
        )
        self.assertEqual(
            sections[1],
            f"Other findings, {B1}\n\n"
            f"1 unstable:\n  {key(6)}\n\n"
            f"1 skipped where the base runs:\n  {key(1)}\n\n"
            f"1 unreadable:\n  {key(7)}\n\n"
            f"1 with no verdict:\n  {key(3)}\n\n"
            f"1 without a base record:\n  {key(4)}\n\n"
            f"1 without a series record:\n  {key(5)}\n\n"
            "-- \nkresults https://github.com/linux-kdevops/kresults\n",
        )
        linked = reported(mine, theirs, runs=runs, address="https://e.org")
        page = f"https://e.org/linux/v1-1-gabc/{B1}/index.html"
        self.assertIn(
            f"\n1 unstable:\n  {key(6)}\n    {page}#r-blktests-nodev-loop-006\n\n",
            linked,
        )
        self.assertIn(f"\n  {key(5)}\n    {page}#r-blktests-nodev-loop-005\n", linked)

    def test_command(self) -> None:
        make = "make -s C=2 " + "x" * 1000
        text = mailed("w\n", command=make)
        line = render.verbatim(f"ARCH=x86_64 LLVM=1 {make}")
        self.assertIn(f"\nintroduced, +1 -0, ran differently\n$ {line}\n{WITH}", text)
        same = mailed("w\n")
        made = f"\nintroduced, +1 -0\n$ ARCH=x86_64 LLVM=1 make -s\n{WITH}\n\nw\n"
        self.assertIn(made, same)
        # A base of another build of a tool is set beside the series, and
        # the report names the tool.
        text = mailed("w\n", tools=[{**CLANG, "build": "llvmorg-21.1.8"}])
        differ = "Tools that differ from the base: clang (/nix/store/x-clang-21.1.8 ->"
        self.assertIn("\nintroduced, +1 -0, tools differ\n$ ARCH=x86_64", text)
        self.assertIn(f"Tools: clang 21.1.8 (llvmorg-21.1.8)\n{differ}", text)

    def test_config_fetched_once_per_build(self) -> None:
        outputs = {"sparse/x": "a\n", "sparse/y": "b\n", "sparse/z": "c\n"}
        address = "https://e.org/r"
        builds = Builds((B1, B2), b"CONFIG_X=y\n")
        text = mailed(outputs, address=address, builds=builds)
        head = text.split(render.RULE)[0]
        for build in (B1, B2):
            curl = (
                f"\n{build}:\n"
                "$ tasks/kernel/merge_config --directory ~/linux"
                f" --profile {build[:2]}\n"
                "$ curl --create-dirs --output ~/linux/build/.config \\\n"
                f"    {address}/linux/v1-1-gabc/{build}/config.txt\n"
                "$ tasks/kernel/build --directory ~/linux\n"
            )
            self.assertEqual(text.count(curl), 1)
            self.assertIn(curl, head)
        self.assertIn(
            "The .config tested goes in place before\nthe build, since another"
            " revision of kdevops-ng may make another.\n",
            head,
        )
        bare = mailed(outputs, builds=Builds(config=b"CONFIG_X=y\n"))
        self.assertNotIn("curl", bare)
        said_once = (
            "\nIts .config is config.txt beside the build's page; copy it to\n"
            "~/linux/build/.config.\n"
        )
        self.assertEqual(bare.count(said_once), 1)
        self.assertNotIn("curl", mailed(outputs, address=address))
        self.assertNotIn("goes in place", mailed(outputs, address=address))

    def test_quoted_once(self) -> None:
        outputs = {
            "sparse/x": "same\ntotal: 1\n",
            "sparse/y": "same\ntotal: 2\nnew\n",
            "sparse/z": "same\nnew\n",
        }
        text = mailed(outputs, builds=Builds((B1, B2)))
        sections = text.split(render.RULE + "\n")[1:]
        self.assertTrue(sections[0].endswith("\n\nsame\ntotal: 1\n\n"))
        self.assertTrue(
            sections[1].endswith(
                f"\n\n[1 line as quoted above for sparse/x, {B1}]\ntotal: 2\nnew\n\n"
            )
        )
        self.assertTrue(
            sections[2].endswith(
                f"\n\n[1 line as quoted above for sparse/x, {B1}]\n"
                f"[1 line as quoted above for sparse/y, {B1}]\n\n"
            )
        )
        self.assertTrue(
            sections[3].endswith(
                f"\n\n[2 lines as quoted above for sparse/x, {B1}]\n\n"
            ),
            sections[3],
        )
        self.assertEqual(len(sections), 6)

    def test_written_linked_and_reproducible(self) -> None:
        records = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, records)
        base_build(records)
        add_series(records, "v1-1-gabc", letter("[PATCH] x", None))
        out = [records.parent / f"{records.name}-{n}" for n in (1, 2)]
        for output in out:
            self.addCleanup(shutil.rmtree, output, ignore_errors=True)
            render.make_site(records, output, address="https://e.org")
        found = sorted(p.relative_to(out[0]) for p in out[0].rglob(render.REPORT))
        self.assertEqual(found, [Path("linux/v1-1-gabc/report.txt")])
        first, second = (o.joinpath(found[0]).read_bytes() for o in out)
        self.assertEqual(first, second)
        self.assertIn(b"https://e.org/linux/v1-1-gabc/index.html", first)
        page = (out[0] / "linux" / "v1-1-gabc" / "index.html").read_text()
        self.assertIn('<dt>Report</dt><dd><a href="./report.txt"', page)


# Every figure an invocation's resources can give, and how a page words them.
RESOURCES = {
    "cpu": {
        "seconds": 2015.005,
        "user_seconds": 1800,
        "system_seconds": 215.005,
        "stalled_seconds": 0.25,
    },
    "memory": {
        "peak": 2158465024,
        "swap_peak": 0,
        "stalled_seconds": 0,
        "high_events": 0,
        "max_events": 1,
        "oom_kills": 0,
        "major_faults": 12,
    },
    "io": {
        "stalled_seconds": 1.5,
        "read_bytes": 1536,
        "write_bytes": 5368709120,
        "read_operations": 3,
        "write_operations": 40,
    },
    "tasks": {"peak": 153},
}
TOOK = (
    "CPU time 2015.005 s, user 1800.000 s, system 215.005 s, stalled 0.250 s;"
    " memory peak 2.0 GiB, swap peak 0 B, stalled 0.000 s, high events 0,"
    " max events 1, OOM kills 0, major faults 12;"
    " I/O stalled 1.500 s, read 1.5 KiB, written 5.0 GiB, reads 3, writes 40;"
    " tasks peak 153"
)


def cells(shown: str) -> list[list[str]]:
    """The text of each cell of the one table in shown, by row, the head first."""
    return [
        [
            re.sub(r"<[^>]+>", "", cell)
            for cell in re.findall(r"<t[hd]>(.*?)</t[hd]>", row)
        ]
        for row in shown.split("</tr>")[:-1]
    ]


class Resources(unittest.TestCase):
    def test_every_figure(self) -> None:
        took = render.parse_record(record(resources=RESOURCES))
        self.assertEqual(render.resources_text(took.resources), TOOK)
        sep = '<span class="sep">\N{MIDDLE DOT}</span>'
        self.assertEqual(
            render.invocation_html(took),
            '<dl class="meta"><dt>Run</dt><dd><span class="mono">Gn7rQ4G1Nsn</span>'
            f'{sep}lab <span class="mono">lab-a</span>{sep}'
            f"started 2026-11-10T09:12:03Z{sep}1 s{sep}exit 0</dd>"
            f"<dt>Machine</dt><dd>AMD Ryzen 9{sep}32 CPUs{sep}128 GiB</dd></dl>",
        )

    def test_only_those_given(self) -> None:
        some = {"cpu": {"seconds": 2}, "memory": {"peak": 1023}}
        took = render.parse_record(record(resources=some))
        self.assertEqual(
            render.resources_text(took.resources),
            "CPU time 2.000 s; memory peak 1023 B",
        )
        for none in (record(), record(resources={}), record(resources={"io": {}})):
            with self.subTest(none=none):
                bare = render.parse_record(none)
                self.assertEqual(bare.resources, ())
                self.assertEqual(render.resources_html(bare, None), "")

    def test_one_run_alone(self) -> None:
        took = render.parse_record(record(resources=RESOURCES))
        shown = render.resources_html(took, None)
        self.assertTrue(
            shown.startswith(
                '<details class="resources"><summary class="text-muted-sm">Resource'
                " usage: CPU time 2015.005 s, memory peak 2.0 GiB, written 5.0 GiB"
                "</summary>"
            )
        )
        self.assertTrue(shown.endswith("</table></div></details>"))
        self.assertEqual(
            cells(shown),
            [
                ["Resource", "Value"],
                ["CPU time", "2015.005 s"],
                ["CPU user", "1800.000 s"],
                ["CPU system", "215.005 s"],
                ["CPU stalled", "0.250 s"],
                ["memory peak", "2.0 GiB"],
                ["memory swap peak", "0 B"],
                ["memory stalled", "0.000 s"],
                ["memory high events", "0"],
                ["memory max events", "1"],
                ["memory OOM kills", "0"],
                ["memory major faults", "12"],
                ["I/O stalled", "1.500 s"],
                ["I/O read", "1.5 KiB"],
                ["I/O written", "5.0 GiB"],
                ["I/O reads", "3"],
                ["I/O writes", "40"],
                ["tasks peak", "153"],
            ],
        )
        # A base that recorded none is no column.
        bare = render.compare_entry(took, render.parse_record(record()))
        self.assertEqual(render.resources_html(took, bare), shown)

    def test_the_server_of_a_run(self) -> None:
        server = {"memory": {"peak": 2**32}, "io": {"write_bytes": 2**20}}
        took = render.parse_record(record(resources=RESOURCES, server=server))
        shown = render.resources_html(took, None, "server")
        self.assertTrue(
            shown.startswith(
                '<details class="resources"><summary class="text-muted-sm">Server\'s'
                " resource usage: memory peak 4.0 GiB, written 1.0 MiB</summary>"
            )
        )
        self.assertEqual(
            cells(shown),
            [
                ["Resource", "Value"],
                ["memory peak", "4.0 GiB"],
                ["I/O written", "1.0 MiB"],
            ],
        )
        # The base's server stands beside it, and a run without one has no table.
        base = render.parse_record(record(server={"memory": {"peak": 2**31}}))
        beside = render.resources_html(took, render.compare_entry(took, base), "server")
        self.assertIn(["memory peak", "2.0 GiB", "4.0 GiB"], cells(beside))
        bare = render.parse_record(record(resources=RESOURCES))
        self.assertEqual(render.resources_html(bare, None, "server"), "")

    def test_one_run_beside_its_base(self) -> None:
        ours = {"cpu": {"seconds": 2, "user_seconds": 1}, "tasks": {"peak": 3}}
        theirs = {"cpu": {"seconds": 4}, "memory": {"peak": 1023}, "tasks": {"peak": 3}}
        took = render.parse_record(record(resources=ours))
        base = render.parse_record(record(resources=theirs))
        shown = render.resources_html(took, render.compare_entry(took, base))
        self.assertIn(">Resource usage: CPU time 2.000 s</summary>", shown)
        self.assertEqual(
            cells(shown),
            [
                ["Resource", "Base", "Series"],
                ["CPU time", "4.000 s", "2.000 s"],
                ["CPU user", "none", "1.000 s"],
                ["memory peak", "1023 B", "none"],
                ["tasks peak", "3", "3"],
            ],
        )
        # No figure has a better way, so no row is marked.
        for mark in ("unlike", "badge", "better", "worse", "median"):
            self.assertNotIn(mark, shown)
        # An entry that ran something else is not set beside.
        other = render.parse_record(record(resources=theirs, command="make"))
        shown = render.resources_html(took, render.compare_entry(took, other))
        self.assertEqual(cells(shown)[0], ["Resource", "Value"])

    def test_several_runs_beside_their_base(self) -> None:
        def benchmark(*took: Mapping[str, object]) -> render.Record:
            found = entry(command="fio a.fio")
            metric = {"name": "iops", "value": 1, "unit": "1/s", "better": "higher"}
            found["invocations"] = [
                invocation(
                    started=f"2026-11-10T09:12:{number:02}Z",
                    metrics=[metric],
                    **({"resources": resources} if resources else {}),
                )
                for number, resources in enumerate(took)
            ]
            return render.parse_entry(found)

        def run(seconds: float, peak: int, faults: int) -> Mapping[str, object]:
            return {
                "cpu": {"seconds": seconds},
                "memory": {"peak": peak, "major_faults": faults},
            }

        ours = benchmark(
            run(3, 2**20, 1), run(1, 3 * 2**30, 2), {}, run(2, 2**10, 4), run(4, 0, 9)
        )
        base = benchmark(run(5, 2**20, 7), {"io": {"write_bytes": 2**21}})
        shown = render.resources_html(ours, render.compare_entry(ours, base))
        self.assertIn(
            ">Resource usage: CPU time 2.500 s, memory peak 512.5 KiB, median of 4 runs"
            "</summary>",
            shown,
        )
        self.assertEqual(
            cells(shown),
            [
                ["Resource", "Base", "Series"],
                [
                    "CPU time",
                    "5.000 s (5.000 s..5.000 s, 1)",
                    "2.500 s (1.000 s..4.000 s, 4)",
                ],
                [
                    "memory peak",
                    "1.0 MiB (1.0 MiB..1.0 MiB, 1)",
                    "512.5 KiB (0 B..3.0 GiB, 4)",
                ],
                ["memory major faults", "7 (7..7, 1)", "3 (1..9, 4)"],
                ["I/O written", "2.0 MiB (2.0 MiB..2.0 MiB, 1)", "none"],
            ],
        )
        self.assertTrue(
            shown.endswith(
                '</table></div><p class="note text-muted-sm">Base and Series:'
                " median of the runs (lowest..highest, number of runs).</p></details>"
            )
        )
        for mark in ("unlike", "badge", "better", "worse"):
            self.assertNotIn(mark, shown)
        # Without a base, and a count whose median lies between two.
        shown = render.resources_html(benchmark(run(1, 1, 1), run(2, 2, 2)), None)
        self.assertEqual(
            cells(shown),
            [
                ["Resource", "Value"],
                ["CPU time", "1.500 s (1.000 s..2.000 s, 2)"],
                ["memory peak", "1 B (1 B..2 B, 2)"],
                ["memory major faults", "1.5 (1..2, 2)"],
            ],
        )
        self.assertIn('</div><p class="note text-muted-sm">Value: median', shown)
        # One run of a benchmark beside a base of several reads as they do.
        one = benchmark(run(1, 1, 1))
        shown = render.resources_html(one, render.compare_entry(one, ours))
        self.assertIn(
            ">Resource usage: CPU time 1.000 s, memory peak 1 B</summary>", shown
        )
        self.assertEqual(
            cells(shown)[1],
            [
                "CPU time",
                "2.500 s (1.000 s..4.000 s, 4)",
                "1.000 s (1.000 s..1.000 s, 1)",
            ],
        )
        # A test's runs are no samples: its latest run's alone.
        test = entry()
        test["invocations"] = [
            invocation(resources=run(1, 1, 1)),
            invocation(started="2026-11-10T10:00:00Z", resources=run(2, 2, 2)),
        ]
        shown = render.resources_html(render.parse_entry(test), None)
        self.assertEqual(cells(shown)[1], ["CPU time", "2.000 s"])
        self.assertNotIn("median", shown)

    def test_figures_a_run_lacks(self) -> None:
        for resources, said in (
            ({"memory": {"peak": 1023}}, "memory peak 1023 B"),
            (
                {"io": {"write_bytes": 1, "read_bytes": 2}, "cpu": {"seconds": 1}},
                "CPU time 1.000 s, written 1 B",
            ),
            # With none of the three, the first it has.
            (
                {
                    "tasks": {"peak": 12},
                    "io": {"read_operations": 4, "read_bytes": 2},
                    "memory": {"oom_kills": 0},
                    "cpu": {"user_seconds": 1},
                },
                "CPU user 1.000 s, memory OOM kills 0, I/O read 2 B",
            ),
        ):
            with self.subTest(said=said):
                took = render.parse_record(record(resources=resources))
                shown = render.resources_html(took, None)
                self.assertIn(f">Resource usage: {said}</summary>", shown)
                self.assertEqual(
                    len(cells(shown)) - 1,
                    sum(len(group) for group in resources.values()),
                )

    def test_of_the_latest_invocation(self) -> None:
        later = invocation(started="2026-11-10T10:00:00Z", resources=RESOURCES)
        data = {
            **record(),
            "entries": [{**entry(), "invocations": [later, invocation()]}],
        }
        self.assertEqual(
            render.resources_text(render.parse_record(data).resources), TOOK
        )

    def test_bytes(self) -> None:
        for count, text in (
            (0, "0 B"),
            (1023, "1023 B"),
            (1024, "1.0 KiB"),
            (66496024576, "61.9 GiB"),
            (2**50, "1024.0 TiB"),
        ):
            with self.subTest(count=count):
                self.assertEqual(render.bytes_text(count), text)


def sampled(*runs: Mapping[str, float], job: str | None = None) -> render.Record:
    """A benchmark's entry with an invocation per run, each its metrics by name.

    iops is better higher and any other lower.
    """
    found = entry(command="fio a.fio", **({"job": job} if job else {}))
    found["invocations"] = [
        invocation(
            started=f"2026-11-10T09:12:{second:02}Z",
            metrics=[
                {
                    "name": name,
                    "value": value,
                    "unit": "1/s" if name == "iops" else "",
                    "better": "higher" if name == "iops" else "lower",
                }
                for name, value in run.items()
            ],
        )
        for second, run in enumerate(runs)
    ]
    return render.parse_entry(found)


# The device a benchmark ran on, and a machine with it.
DEVICE: dict[str, Any] = {
    "model": "QEMU NVMe <Ctrl>",
    "firmware": "11.1.3",
    "transport": "pcie",
    "size": 2**30,
    "queue": {
        "logical_block_size": "4096",
        "atomic_write_max_bytes": "65536",
        "scheduler": "[none] mq-deadline",
    },
    "nvme": {"nsfeat": 118, "sn": "ascii"},
}
DISK: dict[str, Any] = MACHINE | {"cpus": 2, "memory": 2**31, "device": DEVICE}
MOUNTED: dict[str, Any] = {"type": "ext4", "options": ["rw", "noatime", "stripe=32"]}


def on(
    *runs: Mapping[str, float],
    machine: Mapping[str, object] = MACHINE,
    shape: str | None = None,
    second: int = 0,
) -> render.Record:
    """A benchmark's entry as sampled() makes it, on a machine, of a shape."""
    found = entry(command="fio a.fio", **({"shape": shape} if shape else {}))
    found["invocations"] = [
        invocation(
            started=f"2026-11-10T09:12:{second + number:02}Z",
            machine=machine,
            metrics=[
                {"name": name, "value": value, "unit": "1/s", "better": "higher"}
                for name, value in run.items()
            ],
        )
        for number, run in enumerate(runs)
    ]
    return render.parse_entry(found)


# A benchmark's tool, and a monitor that runs beside it.
FIO = {"name": "fio", "version": "3.41", "build": "/nix/store/aaaabbbbccccdddd-fio"}
MONITOR = {"name": "monitor", "version": "0.3", "build": "/nix/store/m-monitor"}


def measured(
    values: Sequence[float],
    machines: Sequence[Mapping[str, object]] = (),
    second: int = 0,
) -> list[dict[str, object]]:
    """An invocation per value of iops, each a second after the one before."""
    return [
        invocation(
            started=f"2026-11-10T09:12:{second + number:02}Z",
            machine=machines[number] if machines else MACHINE,
            metrics=[
                {"name": "iops", "value": value, "unit": "1/s", "better": "higher"}
            ],
        )
        for number, value in enumerate(values)
    ]


def beside(
    values: Sequence[float],
    *tools: Mapping[str, str],
    machines: Sequence[Mapping[str, object]] = (),
    second: int = 0,
    extra: Mapping[str, object] | None = None,
) -> render.Record:
    """A benchmark's entry of tools, with a run for each value of iops.

    extra sets its other fields.
    """
    found = entry()
    found.update({"command": "fio a.fio", "tools": list(tools), **(extra or {})})
    found["invocations"] = measured(values, machines, second)
    return render.parse_entry(found)


def rows_of(table: str) -> list[list[str]]:
    """The cells of a table's rows as they are written, its head first."""
    return [
        re.findall(r"<t[hd](?: [^>]*)?>(.*?)</t[hd]>", row)
        for row in table.partition("</table>")[0].split("</tr>")[:-1]
    ]


class Metrics(unittest.TestCase):
    def rows(self, now: render.Record, then: render.Record | None) -> list[list[str]]:
        """The cells of each row of the table of now, a series', set against then."""
        comparison = render.compare_entry(now, then)
        if then is not None:
            self.assertIs(comparison.change, Change.PASSES_ON_BOTH)
        table = render.metrics_html(now, comparison, series=True)
        body = table.partition("<tbody>")[2]
        return [
            re.findall(r"<td[^>]*>(.*?)</td>", row) for row in body.split("</tr>")[:-1]
        ]

    def test_rank_counts(self) -> None:
        # 5 samples among 10 rank in C(10, 5) = 252 ways, and one of them puts
        # all 5 lowest and one all 5 highest: for 1..5 against 6..10 the exact
        # two-sided Mann-Whitney p is 2/252.
        counts = render.rank_counts(5, 5)
        self.assertEqual(sum(counts), math.comb(10, 5))
        self.assertEqual(len(counts), 26)
        self.assertEqual((counts[0] + counts[-1], sum(counts)), (2, 252))
        # By hand: U of 1 is one swap of neighbours, of 2 two ways, of 3 three.
        self.assertEqual(counts[:4], (1, 1, 2, 3))
        for ours, theirs in ((5, 5), (5, 9), (7, 6), (20, 20)):
            with self.subTest(ours=ours, theirs=theirs):
                counts = render.rank_counts(ours, theirs)
                self.assertEqual(sum(counts), math.comb(ours + theirs, ours))
                self.assertEqual(counts, counts[::-1])
                self.assertEqual(counts, render.rank_counts(theirs, ours))

    def test_depth(self) -> None:
        # Critical U + 1 from published two-sided 0.05 Mann-Whitney tables
        # (for 5x5: P(U <= 2) = 4/252 = 1.6%, P(U <= 3) = 7/252 = 2.8%).
        for ours, theirs, inward in (
            (5, 5, 3),
            (5, 6, 4),
            (6, 6, 6),
            (7, 7, 9),
            (8, 8, 14),
            (10, 10, 24),
            (15, 15, 65),
            (20, 20, 128),
            # P(U <= 0) is 1/20 for 3 and 3: no interval is 95% sure.
            (3, 3, 0),
        ):
            with self.subTest(ours=ours, theirs=theirs):
                self.assertEqual(render.depth(ours, theirs), inward)
                self.assertEqual(render.depth(theirs, ours), inward)

    def test_depth_of_many_samples(self) -> None:
        # Past EXACT a side: floor(mn/2 - 1.96 * sqrt(mn(m + n + 1)/12)),
        # which for 51 and 51 is floor(1300.5 - 1.96 * 149.47) = 1007.
        self.assertEqual(render.depth(render.EXACT + 1, render.EXACT + 1), 1007)
        # At the largest counted sizes it is the counted depth or one short
        # of it, which makes the interval no narrower.
        for ours, theirs in ((50, 50), (5, 50), (30, 50), (20, 20), (5, 5)):
            with self.subTest(ours=ours, theirs=theirs):
                counted = render.depth(ours, theirs)
                with unittest.mock.patch.object(render, "EXACT", 0):
                    self.assertIn(counted - render.depth(ours, theirs), (0, 1))

    def test_shift(self) -> None:
        # 1..5 against 6..10: the 25 differences are 1, 2 twice, 3 three
        # times, up to 5 five times, then down to 8 twice and 9. The third
        # from each end is 2 and 8.
        self.assertEqual(render.shift([1, 2, 3, 4, 5], [6, 7, 8, 9, 10]), (2, 8))
        self.assertEqual(render.shift([6, 7, 8, 9, 10], [1, 2, 3, 4, 5]), (-8, -2))
        # 1..5 against 3..7: the differences run from -2 to 6, one of -2 and
        # two of -1, so the third is -1; from the top 6, 5, 5.
        self.assertEqual(render.shift([1, 2, 3, 4, 5], [3, 4, 5, 6, 7]), (-1, 5))
        # The order the runs came in takes no part.
        self.assertEqual(render.shift([5, 1, 4, 2, 3], [7, 3, 6, 4, 5]), (-1, 5))
        # 6 and 6 samples, depth 6 of 36: differences of 1..6 from 11..16
        # are 5, 6 twice, 7 three times; the sixth is 7 and from the top 13.
        self.assertEqual(render.shift(range(1, 7), range(11, 17)), (7, 13))

    def test_shift_of_samples_that_tie(self) -> None:
        # Every difference is the one value: an interval of no width.
        self.assertEqual(render.shift([2] * 5, [1] * 5), (-1, -1))
        self.assertEqual(render.shift([0] * 5, [2592220] * 6), (2592220, 2592220))
        self.assertEqual(render.shift([7] * 5, [7] * 5), (0, 0))
        # 1, 1, 1, 2, 2 against 2, 2, 3, 3, 3: the differences are 0 four
        # times, 1 twelve times and 2 nine times; the third is 0, from the
        # top 2.
        self.assertEqual(render.shift([1, 1, 1, 2, 2], [2, 2, 3, 3, 3]), (0, 2))

    def test_shift_of_too_few_samples(self) -> None:
        self.assertIsNone(render.shift([1, 2, 3, 4], [11, 12, 13, 14, 15]))
        self.assertIsNone(render.shift([1, 2, 3, 4, 5], [11, 12, 13, 14]))
        self.assertIsNone(render.shift([], [1, 2, 3, 4, 5]))

    def test_an_interval_about_zero_is_no_difference(self) -> None:
        # The ranges lie apart at 3 and 4, and the interval, -1 to 5 of a
        # base's median of 3 as test_shift() derives it, holds zero.
        base = sampled(*({"iops": n} for n in (1, 2, 3, 4, 5)))
        series = sampled(*({"iops": n} for n in (3, 4, 5, 6, 7)))
        same = '<span class="badge none">no difference</span>'
        row = [
            "iops (1/s)",
            "3 (1..5, 5)",
            "5 (3..7, 5)",
            "+66.7% (-33.3% to +166.7%)",
            same,
        ]
        self.assertEqual(self.rows(series, base), [row])
        # An end at zero does not exclude it: 0 to 2, as the ties' test has.
        base = sampled(*({"iops": n} for n in (1, 1, 1, 2, 2)))
        series = sampled(*({"iops": n} for n in (2, 2, 3, 3, 3)))
        found = self.rows(series, base)[0]
        self.assertEqual(found[3:], ["+200.0% (+0.0% to +200.0%)", same])

    def test_an_interval_off_zero_is_better_or_worse(self) -> None:
        # 101..105 against 106..110 is test_shift()'s 1..5 against 6..10: an
        # interval of 2 to 8, of a base's median of 103.
        base = sampled(*({"iops": n, "errors": n} for n in range(101, 106)))
        series = sampled(*({"iops": n, "errors": n} for n in range(106, 111)))
        better = '<span class="badge pass">better</span>'
        worse = '<span class="badge fail">worse</span>'
        change = "+4.9% (+1.9% to +7.8%)"
        self.assertEqual(
            self.rows(series, base),
            [
                [
                    "iops (1/s)",
                    "103 (101..105, 5)",
                    "108 (106..110, 5)",
                    change,
                    better,
                ],
                ["errors", "103 (101..105, 5)", "108 (106..110, 5)", change, worse],
            ],
        )
        # The other way round, each mark is the other.
        found = self.rows(base, series)
        self.assertEqual([row[-1] for row in found], [worse, better])
        self.assertEqual([row[-2] for row in found], ["-4.6% (-7.4% to -1.9%)"] * 2)

    def test_ranges_that_meet_may_still_differ(self) -> None:
        # 6 and 6 samples that share the value 6: of the 36 differences one
        # is 0, two are 1, and the sixth is 2.
        base = sampled(*({"iops": n} for n in (1, 2, 3, 4, 5, 6)))
        series = sampled(*({"iops": n} for n in (6, 7, 8, 9, 10, 11)))
        found = self.rows(series, base)[0]
        self.assertEqual(render.shift(range(1, 7), range(6, 12)), (2, 8))
        self.assertEqual(
            found[3:],
            ["+142.9% (+57.1% to +228.6%)", '<span class="badge pass">better</span>'],
        )

    def test_samples_all_the_same(self) -> None:
        base = sampled(*({"write_ios": 2, "write_merges": 0, "errors": 7},) * 5)
        series = sampled(*({"write_ios": 1, "write_merges": 2592220, "errors": 7},) * 5)
        better = '<span class="badge pass">better</span>'
        worse = '<span class="badge fail">worse</span>'
        same = '<span class="badge none">no difference</span>'
        found = self.rows(series, base)
        self.assertEqual(
            [row[3:] for row in found],
            [
                ["-50.0% (-50.0% to -50.0%)", better],
                # A base's median of 0 has no percent, and its row is judged.
                ["+2592220 (+2592220 to +2592220)", worse],
                ["+0.0% (+0.0% to +0.0%)", same],
            ],
        )

    def test_four_samples_a_side_are_too_few(self) -> None:
        few = '<span class="badge none">too few samples</span>'
        five = sampled(*({"iops": n} for n in (100, 110, 120, 130, 140)))
        four = sampled(*({"iops": n} for n in (200, 210, 220, 230)))
        row = ["iops (1/s)", "120 (100..140, 5)", "215 (200..230, 4)", "+79.2%", few]
        self.assertEqual(self.rows(four, five), [row])
        row = ["iops (1/s)", "215 (200..230, 4)", "120 (100..140, 5)", "-44.2%", few]
        self.assertEqual(self.rows(five, four), [row])

    def test_the_note_says_what_a_change_holds(self) -> None:
        base = sampled(*({"iops": n} for n in range(100, 105)))
        series = sampled(*({"iops": n} for n in range(106, 111)))
        comparison = render.compare_entry(series, base)
        table = render.metrics_html(series, comparison, series=True)
        self.assertIn("95% confidence interval", table)
        self.assertIn("with no % as a difference in the metric's unit", table)
        self.assertTrue(
            table.endswith(
                "A row says better or worse only where the interval excludes"
                " zero and each side has 5 runs or more.</p>"
            )
        )
        self.assertEqual(table, render.metrics_html(series, comparison, series=True))
        # A base's page sets nothing against anything.
        self.assertNotIn("interval", render.metrics_html(base, None, series=False))

    def test_a_table_is_the_same_whatever_order_its_runs_came_in(self) -> None:
        values = [103.5, 99.25, 101, 100.75, 104, 98.5, 102.125]
        others = [107, 101.5, 109.75, 104, 103.25, 110.5]
        first = self.rows(
            sampled(*({"iops": n} for n in others)),
            sampled(*({"iops": n} for n in values)),
        )
        again = self.rows(
            sampled(*({"iops": n} for n in reversed(others))),
            sampled(*({"iops": n} for n in sorted(values))),
        )
        self.assertEqual(first, again)

    def test_a_base_of_zero_has_the_difference(self) -> None:
        base = sampled(*({"iops": 0, "errors": 4},) * 3)
        series = sampled(*({"iops": 3, "errors": 0},) * 3)
        found = self.rows(series, base)
        self.assertEqual(found[0][1:4], ["0 (0..0, 3)", "3 (3..3, 3)", "+3"])
        self.assertEqual(found[1][3], "-100.0%")
        # The interval is of the same differences, in the metric's unit.
        base = sampled(*({"write_merges": 0, "clat_mean": 0},) * 5)
        merges = (2430036, 2469600, 2565612, 2440000, 2500000)
        latency = (-1.5, -0.25, 0, 0.125, 2)
        series = sampled(
            *(
                {"write_merges": count, "clat_mean": mean}
                for count, mean in zip(merges, latency, strict=True)
            )
        )
        found = self.rows(series, base)
        self.assertEqual(found[0][3], "+2469600 (+2430036 to +2565612)")
        self.assertEqual(found[1][3], "+0 (-1.5 to +2)")
        self.assertIn("no difference", found[1][4])

    def test_change_figure(self) -> None:
        for base, own, text in (
            (2, 1, "-50.0%"),
            (2, 3, "+50.0%"),
            (4000, 4356, "+8.9%"),
            (100, 100, "+0.0%"),
            (3000, 2999, "+0.0%"),
            (1, 369, "+36800.0%"),
            (-2, -1, "+50.0%"),
            (0, 5, "+5"),
            (0, -5, "-5"),
            (0, 0.25, "+0.25"),
            (0, 1234567.5, "+1.23457e+06"),
            (0, 0, "+0"),
        ):
            with self.subTest(base=base, own=own):
                self.assertEqual(render.change_figure(base, own), text)

    def test_a_base_without_the_numbers(self) -> None:
        series = sampled({"iops": 200}, {"<b>": 0})
        none = '<span class="muted">none</span>'
        few = '<span class="badge none">too few samples</span>'
        expected = [
            ["iops (1/s)", none, "200 (1)", "", few],
            ["&lt;b&gt;", none, "0 (1)", "", few],
        ]
        self.assertEqual(self.rows(series, None), expected)
        # A base that ran another job measured something else.
        base = sampled({"iops": 100}, job="sha256:" + "1" * 64)
        comparison = render.compare_entry(series, base)
        self.assertTrue(comparison.ran_differently)
        self.assertEqual(comparison.against, ())

    def test_a_base_shows_its_samples_alone(self) -> None:
        table = render.metrics_html(
            sampled({"iops": 1}, {"iops": 3}), None, series=False
        )
        self.assertIn('<th>Metric</th><th class="num">Samples</th>', table)
        self.assertIn('<td>iops (1/s)</td><td class="num">2 (1..3, 2)</td>', table)
        self.assertTrue(
            table.endswith(
                '<p class="note text-muted-sm">Samples: median of the runs'
                " (lowest..highest, number of runs).</p>"
            )
        )
        self.assertEqual(render.metrics_html(parsed(), None, series=False), "")

    def test_a_base_on_a_machine_of_another_shape(self) -> None:
        one, other = ("sha256:" + digit * 64 for digit in "12")
        series = on({"iops": 200}, shape=one)
        base = on({"iops": 100}, shape=one)
        self.assertEqual(self.rows(series, base)[0][1], "100 (1)")
        for shape in (other, None):
            with self.subTest(shape=shape):
                comparison = render.compare_entry(series, on({"iops": 1}, shape=shape))
                self.assertTrue(comparison.ran_differently)
                self.assertEqual(comparison.against, ())
        # Real hardware has no shape, on either side.
        rows = self.rows(on({"iops": 200}), on({"iops": 100}))
        self.assertEqual(rows[0][1], "100 (1)")
        # The base's entry of the series' shape stands in, not its latest.
        later = on({"iops": 1}, shape=other, second=9)
        theirs = dataclasses.replace(
            tree({"fio/d/a": later}), runs={"fio/d/a": (base, later)}
        )
        comparison = render.compare(tree({"fio/d/a": series}), theirs)["fio/d/a"]
        self.assertEqual([metric.value for metric in comparison.against], [100])

    def test_samples_are_of_like_machines(self) -> None:
        guest = DISK | {"virtual": True}
        series = on({"iops": 200}, {"iops": 210}, machine=guest)
        for unlike in (
            DISK,
            guest | {"virtual": False},
            guest | {"arch": "aarch64"},
            guest | {"cpus": 4},
            guest | {"memory": 2**33},
            MACHINE | {"virtual": True},
            guest | {"device": DEVICE | {"model": "Other"}},
            guest | {"device": DEVICE | {"firmware": "2"}},
            guest | {"device": DEVICE | {"transport": "tcp"}},
            guest | {"device": DEVICE | {"size": 2**31}},
            guest | {"device": DEVICE | {"nvme": {"nsfeat": 0}}},
            guest | {"device": DEVICE | {"filesystem": MOUNTED}},
            guest | {"os": {"id": "debian", "version": "13"}},
            guest | {"cmdline": "rw mitigations=off"},
            guest | {"caches": {"L3": {"size": 2**24, "instances": 1}}},
            guest | {"numa_nodes": 2},
            guest | {"smt": True},
            guest | {"governor": "schedutil"},
            guest | {"gpu": {"model": "NVIDIA GB10", "count": 1, "driver": "580.1"}},
        ):
            with self.subTest(unlike=unlike):
                base = on({"iops": 100}, machine=unlike)
                comparison = render.compare_entry(series, base)
                self.assertFalse(comparison.ran_differently)
                self.assertEqual((comparison.against, comparison.unlike), ((), 1))
        # The memory a kernel leaves and what it makes of the queue differ
        # between a series and its base.
        queue = DEVICE["queue"] | {"atomic_write_max_bytes": "0"}
        alike = guest | {"memory": 2**31 - 2**20, "device": DEVICE | {"queue": queue}}
        base = on({"iops": 100}, machine=alike)
        self.assertEqual(self.rows(series, base)[0][1], "100 (1)")
        # A machine is like another by what each run names, and no SMART log
        # is the same twice.
        mounted = DEVICE | {"filesystem": MOUNTED, "smart": {"power_cycles": 7}}
        said = {"os": {"id": "debian", "version": "13"}, "cmdline": "rw quiet"}
        series = on({"iops": 200}, machine=guest | said | {"device": mounted})
        for unlike in (
            {"os": {"id": "debian", "version": "12"}},
            {"os": {"id": "debian"}},
            {"cmdline": "rw quiet mitigations=off"},
            {"device": mounted | {"filesystem": MOUNTED | {"type": "xfs"}}},
            {"device": mounted | {"filesystem": MOUNTED | {"options": ["rw"]}}},
        ):
            with self.subTest(unlike=unlike):
                base = on({"iops": 100}, machine=guest | said | unlike)
                comparison = render.compare_entry(series, base)
                self.assertEqual((comparison.against, comparison.unlike), ((), 1))
        later = mounted | {"smart": {"power_cycles": 8, "media_errors": 0}}
        base = on({"iops": 100}, machine=guest | said | {"device": later})
        self.assertEqual(self.rows(series, base)[0][1], "100 (1)")

    def test_runs_on_another_machine_are_left_out(self) -> None:
        def runs(*machines: Mapping[str, object]) -> render.Record:
            found = entry(command="fio a.fio")
            found["invocations"] = [
                invocation(
                    started=f"2026-11-10T09:12:{second:02}Z",
                    machine=machine,
                    metrics=[
                        {
                            "name": "iops",
                            "value": second,
                            "unit": "",
                            "better": "higher",
                        }
                    ],
                )
                for second, machine in enumerate(machines, 1)
            ]
            return render.parse_entry(found)

        other = DISK | {"cpus": 4}
        series, base = runs(other, DISK, DISK), runs(DISK, other, other)
        comparison = render.compare_entry(series, base)
        table = render.metrics_html(series, comparison, series=True)
        self.assertIn('<td class="num">1 (1)</td>', table)
        self.assertIn('<td class="num">2.5 (2..3, 2)</td>', table)
        left = " Runs on another machine type than the latest run are left out:"
        self.assertTrue(table.endswith(f"{left} 1 here and 2 on the base.</p>"))
        # The latest run names the machine, on a base's page too.
        table = render.metrics_html(base, None, series=False)
        self.assertIn('<td class="num">2.5 (2..3, 2)</td>', table)
        self.assertTrue(table.endswith(f"{left} 1 here.</p>"))
        alone = render.metrics_html(runs(DISK, DISK), None, series=False)
        self.assertNotIn("left out", alone)

    def test_the_device_of_the_run(self) -> None:
        run = on({"iops": 1}, machine=DISK | {"virtual": True})
        # The device's row says whether the machine is a guest.
        sep = '<span class="sep">\N{MIDDLE DOT}</span>'
        inv = render.invocation_html(run)
        self.assertIn(f"<dt>Machine</dt><dd>AMD Ryzen 9{sep}2 CPUs{sep}2 GiB</dd>", inv)
        self.assertIn(
            f"<dt>Device</dt><dd>QEMU NVMe &lt;Ctrl&gt;{sep}firmware 11.1.3"
            f"{sep}pcie{sep}1.0 GiB{sep}virtual</dd>",
            inv,
        )
        shown = render.device_html(run, None)
        self.assertTrue(
            shown.startswith(
                '<details><summary class="text-muted-sm">'
                "Queue attributes in sysfs (3)</summary>"
            )
        )
        self.assertNotIn(" open", shown)
        queue, nvme = (
            [
                [
                    re.sub(r"<[^>]+>", "", cell)
                    for cell in re.findall(r"<t[hd]>(.*?)</t[hd]>", row)
                ]
                for row in table.split("</tr>")[:-1]
            ]
            for table in shown.split("<table>")[1:]
        )
        self.assertEqual(
            queue,
            [
                ["Attribute", "Value"],
                ["logical_block_size", "4096"],
                ["atomic_write_max_bytes", "65536"],
                ["scheduler", "[none] mq-deadline"],
            ],
        )
        self.assertEqual(nvme, [["Field", "Value"], ["nsfeat", "118"], ["sn", "ascii"]])
        self.assertNotIn("unlike", shown)
        bare = {"model": "Disk", "size": 512}
        run = on({"iops": 1}, machine=DISK | {"virtual": False, "device": bare})
        self.assertIn(
            f"<dt>Device</dt><dd>Disk{sep}512 B{sep}not virtual</dd>",
            render.invocation_html(run),
        )
        self.assertEqual(render.device_html(run, None), "")
        # The file system and its mount options sit in the Filesystem row, and
        # the SMART log is a collapsible table with before-run counters.
        smart = {"critical_warning": 0, "data_units_written": 2**70}
        held = bare | {"filesystem": MOUNTED, "smart": smart}
        run = on({"iops": 1}, machine=DISK | {"device": held})
        self.assertIn(
            f"<dt>Filesystem</dt><dd>ext4{sep}rw{sep}noatime{sep}stripe=32</dd>",
            render.invocation_html(run),
        )
        shown = render.device_html(run, None)
        self.assertTrue(
            shown.startswith(
                '<details><summary class="text-muted-sm">'
                "SMART log before the run</summary>"
            )
        )
        cells = re.findall(r"<td>(.*?)</td>", shown)
        self.assertEqual(
            [re.sub(r"<[^>]+>", "", cell) for cell in cells],
            [
                "critical_warning",
                "0",
                "data_units_written",
                f"{2**70:,} (~{render.bytes_text(2**70 * 512_000)})",
            ],
        )
        # Healthy and warning SMART logs summarise key fields on their line.
        healthy = {
            "critical_warning": 0,
            "temperature": 325,
            "percent_used": 0,
            "avail_spare": 100,
            "media_errors": 0,
        }
        warned = healthy | {"critical_warning": 1, "media_errors": 2}
        self.assertIn(
            "SMART log before the run: 52 \N{DEGREE SIGN}C, 0% used, 100% spare,"
            " 0 media errors</summary>",
            render.device_html(
                on({"iops": 1}, machine=DISK | {"device": bare | {"smart": healthy}}),
                None,
            ),
        )
        bad_smart = render.device_html(
            on({"iops": 1}, machine=DISK | {"device": bare | {"smart": warned}}), None
        )
        self.assertIn('<span class="badge fail">warning 1</span>', bad_smart)
        self.assertIn('<span class="badge fail">2 media errors</span>', bad_smart)
        self.assertIn(
            '<tr class="unlike"><td><span class="mono">critical_warning', bad_smart
        )
        # When the run recorded smart_* metrics, they show beside Before.
        found_smart = entry(command="fio a.fio")
        found_smart["invocations"] = [
            invocation(
                machine=DISK
                | {"device": bare | {"smart": healthy | {"data_units_written": 100}}},
                metrics=[
                    {
                        "name": "smart_write_bytes",
                        "value": 2**30,
                        "unit": "B",
                        "better": "lower",
                    },
                    {
                        "name": "smart_temperature",
                        "value": 326,
                        "unit": "K",
                        "better": "lower",
                    },
                ],
            )
        ]
        with_during = render.device_html(render.parse_entry(found_smart), None)
        self.assertIn("<th>Before</th><th>Run</th>", with_during)
        self.assertIn("+1.0 GiB written</summary>", with_during)
        self.assertIn("326 K (53 \N{DEGREE SIGN}C)", with_during)
        unmounted = bare | {"filesystem": {"type": "tmpfs", "options": list[str]()}}
        run = on({"iops": 1}, machine=DISK | {"device": unmounted})
        self.assertIn("<dt>Filesystem</dt><dd>tmpfs</dd>", render.invocation_html(run))
        self.assertEqual(render.device_html(run, None), "")
        for wrong, why in (
            ({"smart": {"power_cycles": "7"}}, "power_cycles of a device's smart"),
            ({"filesystem": {"type": "ext4"}}, "no options"),
            ({"filesystem": {"type": "ext4", "options": [1]}}, "not a list of strings"),
        ):
            with self.assertRaisesRegex(render.RecordError, why):
                on({"iops": 1}, machine=DISK | {"device": bare | wrong})
        # A run that names neither says neither, and one with no device says
        # of its machine whether it is a guest.
        run = sampled({"iops": 1})
        self.assertIn(
            f"<dt>Machine</dt><dd>AMD Ryzen 9{sep}32 CPUs{sep}128 GiB</dd>",
            render.invocation_html(run),
        )
        self.assertEqual(render.device_html(run, None), "")
        run = on({"iops": 1}, machine=MACHINE | {"virtual": True})
        self.assertIn(f"{sep}128 GiB{sep}virtual</dd>", render.invocation_html(run))

    def test_the_queue_a_series_made_otherwise(self) -> None:
        queue = {"atomic_write_max_bytes": "0", "scheduler": "[none] mq-deadline"}
        queue |= {"gone": "1"}
        base = on({"iops": 1}, machine=DISK | {"device": DEVICE | {"queue": queue}})
        comparison = render.compare_entry(on({"iops": 2}, machine=DISK), base)
        self.assertEqual(
            comparison.queue,
            (
                ("logical_block_size", None, "4096"),
                ("atomic_write_max_bytes", "0", "65536"),
                ("gone", "1", None),
            ),
        )
        said = re.sub(r"<[^>]+>", "", render.queue_html(comparison))
        self.assertEqual(
            said,
            "Queue attributes that differ from the base: logical_block_size 4096,"
            " base none; atomic_write_max_bytes 65536, base 0; gone none, base 1",
        )
        # The table sets every attribute beside the base's, those unlike marked.
        series = on({"iops": 2}, machine=DISK)
        table = render.device_html(series, comparison).partition("</table>")[0]
        rows = [
            (
                'class="unlike"' in row,
                [
                    re.sub(r"<[^>]+>", "", cell)
                    for cell in re.findall(r"<t[hd]>(.*?)</t[hd]>", row)
                ],
            )
            for row in table.split("</tr>")[:-1]
        ]
        self.assertEqual(
            rows,
            [
                (False, ["Attribute", "Base", "Series"]),
                (True, ["logical_block_size", "none", "4096"]),
                (True, ["atomic_write_max_bytes", "0", "65536"]),
                (False, ["scheduler", "[none] mq-deadline", "[none] mq-deadline"]),
                (True, ["gone", "1", "none"]),
            ],
        )
        same = render.compare_entry(base, base)
        self.assertEqual((same.queue, render.queue_html(same)), ((), ""))
        self.assertNotIn("unlike", render.device_html(base, same))
        self.assertEqual(render.queue_html(None), "")

    def test_every_entry_that_measured(self) -> None:
        one, other = ("sha256:" + digit * 64 for digit in "12")
        queue = DEVICE["queue"] | {"max_sectors_kb": "512", "max_segments": "129"}
        wide = queue | {"max_sectors_kb": "2048", "max_segments": "256"}
        first, second = (
            DISK | {"device": DEVICE | {"queue": held, "nvme": {"mdts": mdts}}}
            for held, mdts in ((queue, 7), (wide, 9))
        )

        def side(low: float) -> tuple[render.Record, render.Record]:
            return (
                on({"iops": low}, {"iops": low}, machine=first, shape=one),
                on({"iops": low * 2}, machine=second, shape=other, second=30),
            )

        key = "fio/d/a"
        mine, theirs = side(200), side(100)
        base = dataclasses.replace(tree({key: theirs[1]}, "b"), runs={key: theirs})
        series = dataclasses.replace(tree({key: mine[1]}), runs={key: mine})
        found = render.compare(series, base)
        page = render.tree_page(render.Page(series, SERIES, base, found), "")
        # One record, as the page's counts have it, and an entry for each shape.
        self.assertEqual(list(found), [key])
        blocks = re.split(r'<details id="(?=r-fio-d-a-\d+")', page)[1:]
        blocks = [f'"{block}' for block in blocks]
        self.assertEqual(
            [
                re.sub(r"<[^>]+>", " ", block.partition("</summary>")[0])
                for block in blocks
            ],
            [
                f'"r-fio-d-a-{digit * 12}">  d/a    shape  {digit * 12}   '
                f"max_sectors_kb  {sectors}   pass  {took}   "
                for digit, sectors, took in (
                    ("1", "512", "2 runs, 2 s total"),
                    ("2", "2048", "1 s"),
                )
            ],
        )
        self.assertIn('<span id="r-fio-d-a"></span><details id="r-fio-d-a-1', page)
        # That anchor keeps the first entry apart from the record above it,
        # and the table of numbers stands apart from the device above it.
        self.assertIn("details + span:empty + details", render.STYLE)
        self.assertIn("details + .scroll { margin-top: 4px; }", render.STYLE)
        # Each is set against the base's entry of its shape, and links it.
        for block, base_median, digit in zip(blocks, ("100", "200"), "12", strict=True):
            self.assertIn(f">{base_median} (", block)
            self.assertIn(f'index.html#r-fio-d-a-{digit * 12}">base page</a>', block)
        self.assertIn(
            "Queue attributes that differ from another entry: max_sectors_kb 512,"
            " max_segments 129</p>",
            re.sub(r"</?span[^>]*>", "", blocks[0]),
        )
        # The latest alone has the output, which the files beside the page are of.
        self.assertEqual(["series output" in block for block in blocks], [False, True])
        # An entry with no numbers that is not the latest is none of them.
        bare = dataclasses.replace(
            mine[0], invocations=(), first="2026-01-01T00:00:00Z"
        )
        again = dataclasses.replace(series, runs={key: (bare, *mine)})
        self.assertEqual(render.measured_entries(again, key), mine)
        self.assertEqual(render.measured_entries(tree({key: mine[0]}), key), ())

    def test_attributes_that_tell_entries_apart(self) -> None:
        def held(**queue: str) -> render.Record:
            device = DEVICE | {"queue": {"scheduler": "none", **queue}}
            return on({"iops": 1}, machine=DISK | {"device": device})

        # b splits the entries as a does, and c another way.
        entries = [
            held(a="1", b="2", c="1"),
            held(a="1", b="2", c="2"),
            held(a="2", b="4"),
        ]
        self.assertEqual(
            render.told_apart(entries),
            [
                ([("a", "1"), ("b", "2"), ("c", "1")], [("a", "1"), ("c", "1")]),
                ([("a", "1"), ("b", "2"), ("c", "2")], [("a", "1"), ("c", "2")]),
                ([("a", "2"), ("b", "4"), ("c", "none")], [("a", "2"), ("c", "none")]),
            ],
        )
        self.assertEqual(render.told_apart([sampled({"iops": 1})] * 2), [([], [])] * 2)

    def test_tools_tell_the_entries_of_a_record_apart(self) -> None:
        def ran(*tools: Mapping[str, str]) -> render.Record:
            found = entry(command="fio a.fio", tools=list(tools))
            return render.parse_entry(found)

        store = "/nix/store/"
        fio = {
            "name": "fio",
            "version": "3.41",
            "build": store + "aaaabbbbccccdddd-fio",
        }
        other = fio | {"build": store + "eeeeffffgggghhhh-fio"}
        newer = fio | {"version": "3.42", "build": store + "iiiijjjjkkkkllll-fio"}
        self.assertEqual(
            render.tools_unlike([ran(CLANG, fio), ran(CLANG, other)]),
            [[("fio", "aaaabbbbcccc")], [("fio", "eeeeffffgggg")]],
        )
        self.assertEqual(
            render.tools_unlike([ran(CLANG, fio), ran(CLANG, newer), ran(CLANG)]),
            [[("fio", "3.41")], [("fio", "3.42")], [("fio", "none")]],
        )
        self.assertEqual(render.tools_unlike([ran(fio), ran(fio)]), [[], []])
        head = render.apart_html(ran(fio), (), [("fio", "aaaabbbbcccc")])
        self.assertIn('<span class="muted">fio</span> aaaabbbbcccc', head)

    def test_entries_of_other_tools_are_set_against_one(self) -> None:
        alone = beside(range(106, 111), FIO)
        watched = beside(range(101, 106), FIO, MONITOR, second=10)
        self.assertEqual(render.reference_of([alone, watched]), [None, alone])
        worse = '<span class="badge fail">worse</span>'
        self.assertEqual(
            rows_of(render.reference_html(watched, alone, "r")),
            [
                [
                    "Metric",
                    render.chips_html([("monitor", "none")]),
                    render.chips_html([("monitor", "0.3")]),
                    "Change",
                    "",
                ],
                [
                    "iops (1/s)",
                    "108 (106..110, 5)",
                    "103 (101..105, 5)",
                    "-4.6% (-7.4% to -1.9%)",
                    worse,
                ],
            ],
        )
        key = "fio/d/a"
        mine = dataclasses.replace(tree({key: watched}), runs={key: (alone, watched)})
        page = render.tree_page(render.Page(mine, None, None, {}), "")
        self.assertEqual(page, render.tree_page(render.Page(mine, None, None, {}), ""))
        first, second = page.split("<details id=")[1:]
        self.assertNotIn("Set against", first)
        said = re.sub(r"<[^>]+>", "", second)
        self.assertIn(
            "Set against the entry monitor none on this page, the reference: it"
            " ran the same job with other tools.",
            said,
        )
        self.assertIn(
            "monitor none and monitor 0.3: median of the runs (lowest..highest,"
            " number of runs). Change: difference of the entry median from the"
            " reference median, then the 95% confidence interval of the shift"
            " between the reference runs and the entry runs,",
            said,
        )
        # A series' entry keeps its table against the base's, and that comes first.
        base = dataclasses.replace(tree({key: alone}, "b"), runs={key: (alone,)})
        found = render.compare(mine, base)
        page = render.tree_page(render.Page(mine, SERIES, base, found), "")
        second = page.split("<details id=")[2]
        against = render.metrics_html(
            watched, found[key], series=True, anchor="r-fio-d-a-2"
        )
        self.assertIn(
            against + render.reference_html(watched, alone, "r-fio-d-a-1"), second
        )
        self.assertIn('<th class="num">Base</th><th class="num">Series</th>', against)

    def test_entries_that_ran_something_else_are_not_set_against(self) -> None:
        alone = beside(range(106, 111), FIO)
        others: tuple[dict[str, object], ...] = (
            {"job": "sha256:" + "1" * 64},
            {"env": {"A": "1"}},
            {"config": "sha256:" + "2" * 64},
            {"command": "fio b.fio"},
            {"shape": "sha256:" + "3" * 64},
        )
        for extra in others:
            with self.subTest(extra=extra):
                other = beside(range(101, 106), FIO, MONITOR, second=10, extra=extra)
                self.assertEqual(render.reference_of([alone, other]), [None, None])
                key = "fio/d/a"
                mine = dataclasses.replace(
                    tree({key: other}), runs={key: (alone, other)}
                )
                page = render.tree_page(render.Page(mine, None, None, {}), "")
                self.assertEqual(page.count("<details id="), 2)
                self.assertNotIn("Set against", page)
        # Entries of the same tools differ in what they printed.
        again = beside(range(101, 106), FIO, second=10, extra={"output": "b"})
        self.assertEqual(render.reference_of([alone, again]), [None, None])
        # An entry with no numbers has no samples to set against.
        bare = dataclasses.replace(alone, invocations=())
        watched = beside(range(101, 106), FIO, MONITOR, second=10)
        self.assertEqual(render.reference_of([bare, watched]), [None, None])
        # One entry has no other, and its page is as it was.
        self.assertEqual(render.reference_of([alone]), [None])
        self.assertEqual(render.reference_html(alone, None, ""), "")

    def test_entries_of_two_builds_are_not_set_against(self) -> None:
        def put_runs(build: str) -> str:
            with tempfile.TemporaryDirectory() as tmp:
                records, output = Path(tmp, "records"), Path(tmp, "site")
                commit = released(records, "p", "v1")
                runs = (
                    ([FIO], range(106, 111), B),
                    ([FIO, MONITOR], range(1, 6), build),
                )
                for tools, values, built in runs:
                    one = entry(command="fio a.fio", tools=tools)
                    one["invocations"] = measured(values, second=len(tools) * 10)
                    data = {**record(commit="v1"), "entries": [one]}
                    put_built(commit, "fio/d/a.json", data, built)
                render.make_site(records, output)
                pages = sorted(output.glob("p/v1/*/x86_64/*/index.html"))
                return "".join(page.read_text(encoding="utf-8") for page in pages)

        self.assertIn("Set against the entry", put_runs(B))
        self.assertNotIn("Set against the entry", put_runs("b/x86_64/gcc"))

    def test_fewer_than_five_samples_of_either_tools_are_too_few(self) -> None:
        few = '<span class="badge none">too few samples</span>'
        alone = beside(range(106, 111), FIO)
        watched = beside(range(101, 105), FIO, MONITOR, second=10)
        row = ["iops (1/s)", "108 (106..110, 5)", "102.5 (101..104, 4)", "-5.1%", few]
        self.assertEqual(rows_of(render.reference_html(watched, alone, "r"))[1], row)
        alone = beside(range(106, 110), FIO)
        watched = beside(range(101, 106), FIO, MONITOR, second=10)
        row = ["iops (1/s)", "107.5 (106..109, 4)", "103 (101..105, 5)", "-4.2%", few]
        self.assertEqual(rows_of(render.reference_html(watched, alone, "r"))[1], row)

    def test_the_reference_entry(self) -> None:
        other = {"name": "bpftrace", "version": "0.24", "build": "/nix/store/q-b"}
        rebuilt = FIO | {"build": "/nix/store/eeeeffffgggghhhh-fio"}
        alone = beside([1], FIO, second=20)
        watched = beside([1], FIO, MONITOR)
        traced = beside([1], FIO, MONITOR, other, second=10)
        # The entry whose tools every other ran too, wherever it stands.
        self.assertEqual(
            render.reference_of([watched, traced, alone]), [alone, alone, None]
        )
        self.assertEqual(render.reference_of([watched, traced]), [None, watched])
        # The order an entry lists its tools in is no difference of tools.
        turned = beside([1], MONITOR, FIO, second=5)
        self.assertEqual(
            render.reference_of([alone, watched, turned]), [None, alone, alone]
        )
        self.assertEqual(render.reference_of([watched, turned]), [None, None])
        # No entry's tools are in every other's: the first, as the page has them.
        again = beside([1], rebuilt, second=30)
        both = beside([1], rebuilt, MONITOR, second=40)
        self.assertEqual(render.reference_of([watched, again]), [None, watched])
        self.assertEqual(render.reference_of([again, watched]), [None, again])
        self.assertEqual(
            render.reference_of([alone, watched, again]), [None, alone, alone]
        )
        # Its entries of the same tools are set against none, and the first
        # of them is the reference.
        printed = beside([1], FIO, second=50, extra={"output": "b"})
        self.assertEqual(
            render.reference_of([alone, printed, watched]), [None, None, alone]
        )
        # Each side is named by the tools the two differ in.
        head = rows_of(render.reference_html(both, alone, "r"))[0]
        self.assertEqual(
            head[1:3],
            [
                render.chips_html([("fio", "aaaabbbbcccc"), ("monitor", "none")]),
                render.chips_html([("fio", "eeeeffffgggg"), ("monitor", "0.3")]),
            ],
        )
        # A tool is named once, and two builds of one name in an entry
        # leave nothing to head a side by.
        twice = beside([1], rebuilt, FIO, second=60)
        self.assertEqual(render.reference_of([alone, twice]), [None, alone])
        self.assertEqual(render.reference_html(twice, alone, "r"), "")

    def test_samples_of_the_reference_are_of_like_machines(self) -> None:
        other = MACHINE | {"cpus": 4}
        alone = beside([9, 5, 7], FIO, machines=(other, MACHINE, MACHINE))
        watched = beside([1, 2, 3], FIO, MONITOR, machines=(other, other, MACHINE))
        table = render.reference_html(watched, alone, "r")
        self.assertEqual(rows_of(table)[1][1:3], ["6 (5..7, 2)", "3 (1)"])
        self.assertTrue(
            table.endswith(
                " Runs on another machine type than the latest run are left out:"
                " 2 here and 1 on the reference.</p>"
            )
        )

    def test_a_metric_of_one_entry_of_two(self) -> None:
        few = '<span class="badge none">too few samples</span>'
        none = '<span class="muted">none</span>'
        alone = dataclasses.replace(
            on({"iops": 2, "gone": 1}), tools=beside([1], FIO).tools
        )
        watched = dataclasses.replace(
            on({"iops": 1, "new": 3}, second=10), tools=beside([1], FIO, MONITOR).tools
        )
        self.assertEqual(render.reference_of([alone, watched]), [None, alone])
        # A row is of a metric the entry measured, as a series' row is.
        self.assertEqual(
            rows_of(render.reference_html(watched, alone, "r"))[1:],
            [
                ["iops (1/s)", "2 (1)", "1 (1)", "-50.0%", few],
                ["new (1/s)", none, "3 (1)", "", few],
            ],
        )
        # A reference with no run on a machine like the entry's omits the table.
        apart = beside([9], FIO, machines=[MACHINE | {"cpus": 4}])
        table = render.reference_html(beside([1], FIO, MONITOR, second=10), apart, "r")
        self.assertNotIn("<table>", table)
        self.assertIn("left out: 1 on the reference.</p>", table)
        # Bytes, nanoseconds and Kelvin metrics scale with exact values in title.
        self.assertEqual(
            render.spread([44706988032], "B"),
            '<span title="44706988032 B">41.6 GiB (1)</span>',
        )
        self.assertEqual(
            render.spread([4194304], "ns"),
            '<span title="4194304 ns">4.19 ms (1)</span>',
        )
        self.assertEqual(
            render.spread([325], "K"),
            '<span title="325 K">325 K (52 \N{DEGREE SIGN}C) (1)</span>',
        )

    def test_the_reference_is_linked(self) -> None:
        other = {"name": "bpftrace", "version": "0.24", "build": "/nix/store/q-b"}
        alone = beside([1], FIO)
        watched = beside([1], FIO, MONITOR, second=10)
        traced = beside([1], FIO, other, second=20)
        key = "fio/d/a"
        mine = dataclasses.replace(
            tree({key: traced}), runs={key: (alone, watched, traced)}
        )
        page = render.tree_page(render.Page(mine, None, None, {}), "")
        blocks = re.split(r'<details id="(?=r-fio-d-a-\d+")', page)[1:]
        blocks = [f'"{block}' for block in blocks]
        self.assertTrue(blocks[0].startswith('"r-fio-d-a-1">'))
        # The tools two entries differ in name a third as well: a head has
        # every tool the entries differ in, and "monitor none" is in two.
        heads = [
            re.sub(r"<[^>]+>", "", block.partition("</summary>")[0]) for block in blocks
        ]
        self.assertEqual(
            ["monitor none" in head for head in heads], [True, False, True]
        )
        for block, named in zip(
            blocks[1:], ("monitor none", "bpftrace none"), strict=True
        ):
            self.assertIn(
                'Set against the entry <a href="#r-fio-d-a-1"><span class="mono">'
                f"{named}</span></a> on this page, the reference",
                block,
            )

    def test_entries_of_one_shape_have_ids_of_their_own(self) -> None:
        one, other = ({"shape": "sha256:" + digit * 64} for digit in "34")
        alone = beside([1], FIO, extra=one)
        watched = beside([1], FIO, MONITOR, second=10, extra=one)
        apart = beside([1], FIO, second=20, extra=other)
        several = [alone, watched, apart]
        # The first of a shape keeps the id a base's page is linked by.
        self.assertEqual(
            [render.entry_anchor("r", several, entry) for entry in several],
            ["r-333333333333", "r-333333333333-2", "r-444444444444"],
        )
        key = "fio/d/a"
        mine = dataclasses.replace(tree({key: apart}), runs={key: several})
        page = render.tree_page(render.Page(mine, None, None, {}), "")
        ids = re.findall(r' id="([^"]*)"', page)
        self.assertEqual(len(ids), len(set(ids)))

    def test_the_time_of_a_benchmarks_runs(self) -> None:
        def head(entry: render.Record) -> str:
            return re.sub(r"<[^>]+>", " ", render.entry_head("fio/d/a", entry, None))

        found = entry(command="fio a.fio")
        metric = {"name": "iops", "value": 1, "unit": "1/s", "better": "higher"}
        found["invocations"] = [
            invocation(metrics=[metric], seconds=30, started=f"2026-11-10T10:0{n}:00Z")
            for n in range(3)
        ]
        runs = render.parse_entry(found)
        # The head counts the runs and their time, and the line gives the latest's.
        self.assertTrue(" ".join(head(runs).split()).endswith("3 runs, 1m 30s total"))
        sep = '<span class="sep">\N{MIDDLE DOT}</span>'
        self.assertIn(
            f"{sep}latest of 3 runs{sep}started 2026-11-10T10:02:00Z{sep}30 s{sep}",
            render.invocation_html(runs),
        )
        # Both sides' medians follow where they lie apart.
        del found["invocations"][0]["seconds"]
        slow = render.parse_entry(found)
        found["invocations"] = [invocation(metrics=[metric], seconds=90)]
        comparison = render.compare_entry(slow, render.parse_entry(found))
        said = re.sub(r"<[^>]+>", " ", render.entry_head("fio/d/a", slow, comparison))
        self.assertTrue(
            " ".join(said.split()).endswith("3 runs, 1m 00s total 30 s, base 1m 30s")
        )
        # One run is its own time, and a test's runs are no samples.
        self.assertTrue(head(render.parse_entry(found)).endswith(" pass  1m 30s "))
        found["invocations"] = [invocation(seconds=90), invocation(seconds=90)]
        test = render.parse_entry(found)
        self.assertTrue(head(test).endswith(" pass  1m 30s "))
        self.assertNotIn("latest of", render.invocation_html(test))

    def test_what_a_benchmark_took(self) -> None:
        found = entry(command="fio a.fio")
        metric = {"name": "iops", "value": 1, "unit": "1/s", "better": "higher"}
        found["invocations"] = [
            invocation(metrics=[metric], resources=RESOURCES),
            invocation(metrics=[metric], started="2026-11-10T10:00:00Z"),
        ]
        # Of every run that recorded any, whichever is the latest.
        for started in (STARTED, "2026-11-10T11:00:00Z"):
            found["invocations"][0]["started"] = started
            took = render.parse_entry(found)
            self.assertNotIn("CPU time", render.invocation_html(took))
            self.assertIn(
                ">Resource usage: CPU time 2015.005 s, memory peak 2.0 GiB, written"
                " 5.0 GiB, median of 1 run</summary>",
                render.resources_html(took, None),
            )

    def test_a_machine_that_is_none(self) -> None:
        cases: tuple[tuple[str, object], ...] = (
            ("virtual", "yes"),
            ("virtual", 1),
            ("device", list[str]()),
            ("device", {"size": 1}),
            ("device", DEVICE | {"size": "1G"}),
            ("device", DEVICE | {"firmware": 11}),
            ("device", DEVICE | {"queue": list[str]()}),
            ("device", DEVICE | {"queue": {"nr_requests": 2}}),
            ("device", DEVICE | {"nvme": {"mdts": 7.5}}),
            ("device", DEVICE | {"nvme": {"mdts": True}}),
        )
        for field, value in cases:
            with self.subTest(field=field, value=value):
                found = entry(machine=MACHINE | {field: value})
                self.assertRaises(render.RecordError, render.parse_entry, found)

    def test_a_metric_that_is_none(self) -> None:
        good = {"name": "iops", "value": 1, "unit": "", "better": "higher"}
        for field, value in (
            ("value", True),
            ("value", "1"),
            ("value", float("nan")),
            ("value", 10**400),
            ("better", "more"),
            ("unit", None),
        ):
            with self.subTest(field=field, value=value):
                found = entry(metrics=[{**good, field: value}])
                self.assertRaises(render.RecordError, render.parse_entry, found)


BLKTESTS = {"name": "blktests", "version": "", "build": "79c32fb31b7b"}
SPARSE = {"name": "sparse", "version": "0.6.4", "build": "/nix/store/x-sparse-0.6.4"}


class Ran(TypedDict):
    """What an entry ran: its tools, its command and its environment."""

    tools: list[dict[str, str]]
    command: str
    env: dict[str, str]


# A record of each of two tools, by its key, and what its entries ran.
TIMED: dict[str, Ran] = {
    "blktests/nodev_tr_rdma/nvme/060": {
        "tools": [BLKTESTS],
        "command": "check nvme/060",
        "env": {},
    },
    "sparse/drivers/nvme/host/multipath.o": {
        "tools": [SPARSE],
        "command": "make C=2 drivers/nvme/host/multipath.o",
        "env": KBUILD,
    },
}
GUEST = {**MACHINE, "cpus": 2, "memory": 3 * 2**30}


def took(
    status: str, *seconds: int, day: int = 1, **extra: object
) -> dict[str, object]:
    """An entry run for each of seconds in turn, on day of November 2026.

    extra sets its fields, or each invocation's.
    """
    invoked = {k: v for k, v in extra.items() if k in INVOKED}
    fields = {k: v for k, v in extra.items() if k not in INVOKED}
    found = entry(status, "e\n" if status == "fail" else "", **fields)
    found["invocations"] = [
        invocation(started=f"2026-11-{day:02}T{hour:02}:00:00Z", seconds=n, **invoked)
        for hour, n in enumerate(seconds)
    ]
    return found


# The contrast WCAG's level AA asks of text, and where sRGB's curve turns.
WCAG_AA = 4.5
SRGB_KNEE = 0.03928


def contrast(one: str, other: str) -> float:
    """WCAG's contrast ratio of two colours written #rrggbb or #rgb."""
    shades: list[float] = []
    for given in (one, other):
        colour = re.sub(r"^#(\w)(\w)(\w)$", r"#\1\1\2\2\3\3", given)
        channels = (int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5))
        r, g, b = (
            c / 12.92 if c <= SRGB_KNEE else ((c + 0.055) / 1.055) ** 2.4
            for c in channels
        )
        shades.append(0.2126 * r + 0.7152 * g + 0.0722 * b)
    dark, light = sorted(shades)
    return (light + 0.05) / (dark + 0.05)


def counted(*runs: Sequence[Mapping[str, object]], **extra: object) -> render.Record:
    """A benchmark's entry with an invocation per run, each its histograms."""
    found = entry(command="fio a.fio")
    found["invocations"] = [
        invocation(
            started=f"2026-11-10T09:12:{second:02}Z",
            **({"histograms": list(held)} if held else {}),
            **extra,
        )
        for second, held in enumerate(runs)
    ]
    return render.parse_entry(found)


def histogram(name: str, unit: str, *buckets: tuple[int, ...]) -> dict[str, object]:
    """A histogram of buckets, each its start, its end if any, and its count."""
    return {
        "name": name,
        "unit": unit,
        "buckets": [
            {"from": start, **dict.fromkeys(["to"] * len(ends), *ends), "count": count}
            for start, *ends, count in buckets
        ],
    }


class Histograms(unittest.TestCase):
    def rows(self, html: str) -> list[list[str]]:
        """Each row of a histogram's table: its bucket, count, share and bar."""
        found = re.findall(
            r"<tr><td[^>]*>(.*?)</td><td class=\"num\">(.*?)</td>"
            r"<td class=\"num\">(.*?)</td><td class=\"bar\">.*?<progress[^>]*?"
            r" value=\"(.*?)\"",
            html,
        )
        return [list(row) for row in found]

    def test_an_entry_without_histograms_has_none(self) -> None:
        self.assertEqual(render.histograms_html(parsed()), "")
        self.assertEqual(render.histograms_html(counted([], [])), "")

    def test_one_run(self) -> None:
        sizes = histogram("read_size", "B", (4096, 3), (65536, 131072, 1))
        html = render.histograms_html(counted([sizes]))
        self.assertTrue(
            html.startswith(
                '<details class="histograms"><summary class="text-muted-sm">'
                "Histograms: 1, of 1 run</summary>"
            )
        )
        self.assertIn(
            '<details><summary class="text-muted-sm"><span class="mono">'
            "read_size (B)</span> 4 in 2 buckets</summary>",
            html,
        )
        expected = [
            ["4 KiB", "3", "75.0%", "100"],
            ["[64 KiB, 128 KiB)", "1", "25.0%", "33.3"],
        ]
        self.assertEqual(self.rows(html), expected)
        self.assertIn('<td title="[65536, 131072) B">', html)

    def test_the_counts_of_the_runs_are_added(self) -> None:
        first = histogram("latency", "ns", (1024, 2048, 5), (2048, 4096, 1))
        # Another run counted by other bounds: those buckets stay its own.
        second = histogram("latency", "ns", (0, 1024, 2), (1024, 2048, 5), (1024, 1))
        other = histogram("align", "", (512, 1))
        html = render.histograms_html(counted([first], [second, other], []))
        self.assertIn("Histograms: 2, of 2 runs</summary>", html)
        latency, align = html.split("<details>")[1:]
        expected = [
            ["[0 ns, 1.02 \u00b5s)", "2", "14.3%", "20"],
            ["1.02 \u00b5s", "1", "7.1%", "10"],
            ["[1.02 \u00b5s, 2.05 \u00b5s)", "10", "71.4%", "100"],
            ["[2.05 \u00b5s, 4.1 \u00b5s)", "1", "7.1%", "10"],
        ]
        self.assertEqual(self.rows(latency), expected)
        self.assertIn("latency (ns)</span> 14 in 4 buckets", latency)
        # A plain number has no unit, and its cell no title.
        self.assertIn('<span class="mono">align</span> 1 in 1 bucket', align)
        self.assertIn("<tr><td>512</td>", align)

    def test_a_share_too_small_to_round(self) -> None:
        sizes = histogram("size", "B", (4096, 70479594), (65536, 131072, 12))
        _, few = self.rows(render.histograms_html(counted([sizes])))
        self.assertEqual(few[1:], ["12", "&lt;0.1%", "0"])

    def test_runs_on_another_machine_are_left_out(self) -> None:
        sizes = histogram("size", "B", (4096, 1))
        found = entry(command="fio a.fio")
        found["invocations"] = [
            invocation(histograms=[sizes], machine={**MACHINE, "cpus": 2}),
            invocation(histograms=[sizes], started="2026-11-11T00:00:00Z"),
        ]
        html = render.histograms_html(render.parse_entry(found))
        self.assertIn("Histograms: 1, of 1 run</summary>", html)
        self.assertIn("than the latest run are left out: 1.</p>", html)
        self.assertEqual(self.rows(html), [["4 KiB", "1", "100.0%", "100"]])

    def test_a_name_is_escaped(self) -> None:
        html = render.histograms_html(counted([histogram("<b>", "<i>", (1, 1))]))
        self.assertIn("&lt;b&gt; (&lt;i&gt;)", html)
        self.assertNotIn("<b>", html)

    def test_bounds(self) -> None:
        for value, unit, text in (
            (0, "B", "0 B"),
            (512, "B", "512 B"),
            (1536, "B", "1536 B"),
            (2**20, "B", "1 MiB"),
            (3 * 2**30, "B", "3 GiB"),
            (999, "ns", "999 ns"),
            (999999, "ns", "1000 \u00b5s"),
            (2**30, "ns", "1.07 s"),
            (7, "pages", "7"),
        ):
            with self.subTest(value=value, unit=unit):
                self.assertEqual(render.bound_text(value, unit), text)

    def test_a_histogram_that_cannot_be_read(self) -> None:
        good = histogram("size", "B", (4096, 1))
        broken: tuple[tuple[object, str], ...] = (
            ("size", "a histogram is not a JSON object"),
            ({**good, "name": 1}, "name is not a string"),
            ({**good, "buckets": []}, "buckets is empty"),
            ({**good, "buckets": [{"from": 1}]}, "no count"),
            (
                {**good, "buckets": [{"from": 1.5, "count": 1}]},
                "from is not an integer",
            ),
            ({**good, "buckets": [{"from": 1, "to": "2", "count": 1}]}, "to is not"),
        )
        for held, why in broken:
            with self.subTest(why=why), self.assertRaisesRegex(render.RecordError, why):
                render.parse_entry(entry(histograms=[held]))

    def test_on_a_page(self) -> None:
        sizes = histogram("size", "B", (4096, 1))
        found = render.parse_record(record(histograms=[sizes], metrics=[IOPS]))
        page = render.Page(tree({"fio/a": found}), None, None, {})
        html = render.tree_page(page, "")
        self.assertIn('</table></div><p class="note text-muted-sm">Samples:', html)
        self.assertIn('<details class="histograms" id="r-fio-a-histograms">', html)


IOPS = {"name": "iops", "value": 1, "unit": "1/s", "better": "higher"}


class KernelLog(unittest.TestCase):
    """A series' run that regressed shows its kernel log, and what is new in it."""

    KEY = "blktests/nodev_tr_rdma/nvme/060"
    LOG = "[   12.000000] WARNING: CPU: 1 PID: 4 at block/blk-mq.c:10\n"
    DIGEST = f"sha256:{hashlib.sha256(LOG.encode()).hexdigest()}"

    def page(self, base_kinds: list[str] | None, *, kept: bool = True) -> render.Page:
        """A series' page whose base's run kept base_kinds, or none for None."""
        fields = TIMED[self.KEY]
        kinds = ["WARNING: CPU: # PID: # at block/blk-mq.c:#", "seen"]
        mine = ran(took("pass", 10, fingerprint=kinds, kmsg=self.DIGEST, **fields))
        theirs = ran(
            took("pass", 10, **fields)
            if base_kinds is None
            else took("pass", 10, fingerprint=base_kinds, **fields)
        )
        logs = {self.DIGEST: self.LOG} if kept else {}
        series, base = (
            dataclasses.replace(
                tree({self.KEY: render.representative(runs)}, commit),
                runs={self.KEY: runs},
                kmsg=logs if commit == "c" else {},
            )
            for runs, commit in ((mine, "c"), (theirs, "base"))
        )
        return render.Page(series, None, base, {})

    def test_shown_with_the_kinds_the_base_lacks(self) -> None:
        shown = render.kmsg_html(self.page(["seen"]), self.KEY)
        new = re.findall(r"<li>(.*?)</li>", shown)
        self.assertEqual(
            new, [render.mono("WARNING: CPU: # PID: # at block/blk-mq.c:#")]
        )
        self.assertIn(f"<pre>{render.escape(self.LOG)}</pre>", shown)
        self.assertIn("Kernel log, run started 2026-11-01T00:00:00Z", shown)
        # A base that read no kernel log says no kind is new.
        shown = render.kmsg_html(self.page(None), self.KEY)
        self.assertEqual(re.findall(r"<li>(.*?)</li>", shown), [])

    def test_none_without_a_kept_log(self) -> None:
        self.assertEqual(
            render.kmsg_html(self.page(["seen"], kept=False), self.KEY), ""
        )

    def test_read_from_the_commit(self) -> None:
        with tempfile.TemporaryDirectory() as top:
            directory = Path(top)
            name = self.DIGEST.removeprefix("sha256:")
            (directory / "kmsg").mkdir()
            (directory / "kmsg" / f"{name}.log").write_text(self.LOG)
            runs = ran(took("fail", 10, kmsg=self.DIGEST, **TIMED[self.KEY]))
            self.assertEqual(
                render.kmsg_of(directory, {self.KEY: runs}), {self.DIGEST: self.LOG}
            )
            (directory / "kmsg" / f"{name}.log").unlink()
            self.assertEqual(render.kmsg_of(directory, {self.KEY: runs}), {})


class RunTime(unittest.TestCase):
    """A series' run time beside its base's, whatever tool ran."""

    def compare(
        self,
        key: str,
        mine: tuple[render.Record, ...],
        theirs: tuple[render.Record, ...],
    ) -> render.Comparison:
        series, base = (
            dataclasses.replace(
                tree({key: render.representative(runs)}, commit), runs={key: runs}
            )
            for runs, commit in ((mine, "c"), (theirs, "base"))
        )
        return render.compare(series, base)[key]

    def shown(
        self,
        key: str,
        mine: tuple[render.Record, ...],
        theirs: tuple[render.Record, ...],
    ) -> tuple[str, list[tuple[str, str]]]:
        """The time a series' head gives, and its badges."""
        now = render.representative(mine)
        head = render.entry_head(key, now, self.compare(key, mine, theirs))
        time = re.findall(r'<span class="(?!badge)[^"]*"[^>]*>([^<]*)</span>', head)
        return time[-1], re.findall(r'<span class="badge (\w+)">([^<]*)</span>', head)

    def rows(
        self,
        key: str,
        mine: tuple[render.Record, ...],
        theirs: tuple[render.Record, ...],
    ) -> list[list[str]]:
        """The cells of each row of a series' table of numbers."""
        now, comparison = render.representative(mine), self.compare(key, mine, theirs)
        table = render.metrics_html(now, comparison, series=True)
        body = table.partition("<tbody>")[2]
        return [
            re.findall(r"<td[^>]*>(.*?)</td>", row) for row in body.split("</tr>")[:-1]
        ]

    def test_beside_the_base(self) -> None:
        for key, fields in TIMED.items():
            with self.subTest(key=key):
                mine = ran(took("pass", 141, **fields))
                theirs = ran(took("pass", 81, **fields))
                self.assertEqual(
                    self.shown(key, mine, theirs),
                    ("2m 21s, base 1m 21s", [("none", "pass")]),
                )
                self.assertEqual(
                    self.shown(key, mine, mine), ("2m 21s", [("none", "pass")])
                )
                self.assertEqual(self.rows(key, mine, mine), [])
                # A base's page sets nothing against it.
                now = render.representative(mine)
                self.assertTrue(
                    render.entry_head(key, now, None).endswith("2m 21s</span>")
                )

    def test_medians(self) -> None:
        for key, fields in TIMED.items():
            with self.subTest(key=key):
                mine = ran(took("pass", 20, 22, 30, **fields))
                self.assertEqual(render.representative(mine).seconds, 30)
                theirs = ran(took("pass", 10, 12, 11, **fields))
                self.assertEqual(self.shown(key, mine, theirs)[0], "22 s, base 11 s")
                even = ran(took("pass", 40, 43, **fields))
                theirs = ran(took("pass", 30, **fields))
                self.assertEqual(self.shown(key, even, theirs)[0], "41.5 s, base 30 s")

    def test_ranges_with_enough_runs(self) -> None:
        for key, fields in TIMED.items():
            with self.subTest(key=key):
                slow = ran(took("pass", 20, 22, 21, **fields))
                fast = ran(took("pass", 10, 12, 11, **fields))
                self.assertEqual(
                    self.shown(key, slow, fast),
                    ("21 s, base 11 s", [("none", "pass"), ("warn", "slower")]),
                )
                self.assertEqual(
                    self.shown(key, fast, slow),
                    ("11 s, base 21 s", [("none", "pass"), ("pass", "faster")]),
                )
                # Ranges 1 s apart count: SECONDS_APART is for fewer runs.
                one, other = (ran(took("pass", n, n, n, **fields)) for n in (11, 10))
                self.assertEqual(
                    self.shown(key, one, other),
                    ("11 s, base 10 s", [("none", "pass"), ("warn", "slower")]),
                )
                self.assertEqual(len(self.rows(key, one, other)), 1)
                # Ranges that overlap give nothing, however far the medians.
                overlap = ran(took("pass", 10, 80, 81, **fields))
                self.assertEqual(
                    self.shown(key, overlap, fast), ("1m 21s", [("none", "pass")])
                )
                self.assertEqual(self.rows(key, overlap, fast), [])

    def test_medians_with_fewer_runs(self) -> None:
        self.assertEqual(
            (SECONDS_APART, PERCENT_APART, SECONDS_ALONE),
            (5, 20, 60),
        )
        for key, fields in TIMED.items():
            for now, then, apart in (
                # 5 s, and 20% of 25.
                (30, 25, True),
                (29, 25, False),
                # 6 s is 20% of 30, and 5 s is not.
                (36, 30, True),
                (35, 30, False),
                (24, 30, True),
                (25, 30, False),
                # Against a base of 0 s, 5 s alone decides.
                (5, 0, True),
                (4, 0, False),
                (1, 369, True),
                (141, 81, True),
                # 60 s whatever the percent, 59 s only at 20%.
                (1291, 1231, True),
                (1290, 1231, False),
                (1171, 1231, True),
                (1172, 1231, False),
                (1051, 1231, True),
                (259, 200, True),
            ):
                with self.subTest(key=key, now=now, then=then):
                    mine = ran(took("pass", now, **fields))
                    theirs = ran(took("pass", then, **fields))
                    said = (
                        f"{render.lasting(now)}, base {render.lasting(then)}"
                        if apart
                        else render.lasting(now)
                    )
                    shown = self.shown(key, mine, theirs)
                    self.assertEqual(shown, (said, [("none", "pass")]))
                    self.assertEqual(self.rows(key, mine, theirs), [])
            with self.subTest(key=key, runs="three against one"):
                mine = ran(took("pass", 20, 21, 22, **fields))
                theirs = ran(took("pass", 10, **fields))
                shown = self.shown(key, mine, theirs)
                self.assertEqual(shown, ("21 s, base 10 s", [("none", "pass")]))
                self.assertEqual(self.rows(key, mine, theirs), [])

    def test_coloured(self) -> None:
        on = "AMD Ryzen 9, 32 CPUs, 128 GiB"
        for key, fields in TIMED.items():
            for now, then, shown in (
                (
                    (141,),
                    (81,),
                    (
                        f'<span class="slower" title="slower than the base, 141 s,'
                        f' on {on}">2m 21s, base 1m 21s</span>'
                    ),
                ),
                (
                    (1,),
                    (369,),
                    (
                        f'<span class="faster" title="faster than the base, on {on}">'
                        "1 s, base 6m 09s</span>"
                    ),
                ),
                (
                    (141,),
                    (141,),
                    f'<span class="muted" title="141 s, on {on}">2m 21s</span>',
                ),
                (
                    (20, 22, 21),
                    (10, 12, 11),
                    (
                        '<span class="badge warn">slower</span>'
                        f'<span class="slower" title="slower than the base, on {on}">'
                        "21 s, base 11 s</span>"
                    ),
                ),
            ):
                with self.subTest(key=key, now=now, then=then):
                    mine = ran(took("pass", *now, **fields))
                    theirs = ran(took("pass", *then, **fields))
                    comparison = self.compare(key, mine, theirs)
                    head = render.entry_head(
                        key, render.representative(mine), comparison
                    )
                    self.assertTrue(head.endswith(shown), head)

    def test_colours_read(self) -> None:
        for kind in ("slower", "faster"):
            found = re.search(rf"\.{kind} {{ color: var\((--[\w-]+)\); }}", render.CSS)
            self.assertIsNotNone(found, kind)
            token = cast("re.Match[str]", found)[1]
            for theme in (render.LIGHT, render.DARK):
                tokens = dict(re.findall(r"(--[\w-]+): (#[0-9a-f]{3,6});", theme))
                with self.subTest(kind=kind, token=token):
                    ratio = contrast(tokens[token], tokens["--card-bg"])
                    self.assertGreaterEqual(ratio, WCAG_AA)

    def test_row(self) -> None:
        slower = '<span class="badge warn">slower</span>'
        faster = '<span class="badge pass">faster</span>'
        name = "run time (s)"
        for key, fields in TIMED.items():
            with self.subTest(key=key):
                slow = ran(took("pass", 20, 22, 21, **fields))
                fast = ran(took("pass", 10, 12, 11, **fields))
                self.assertEqual(
                    self.rows(key, slow, fast),
                    [[name, "11 (10..12, 3)", "21 (20..22, 3)", "+90.9%", slower]],
                )
                self.assertEqual(
                    self.rows(key, fast, slow),
                    [[name, "21 (20..22, 3)", "11 (10..12, 3)", "-47.6%", faster]],
                )
                small = (
                    ran(took("pass", 1, 1, 1, **fields)),
                    ran(took("pass", 369, 368, 370, **fields)),
                )
                self.assertEqual(
                    self.rows(key, *small),
                    [[name, "369 (368..370, 3)", "1 (1..1, 3)", "-99.7%", faster]],
                )
                # A base that took 0 s has no percent, and has the difference.
                mine = ran(took("pass", 6, 6, 7, **fields))
                theirs = ran(took("pass", 0, 0, 0, **fields))
                self.assertEqual(
                    self.rows(key, mine, theirs),
                    [[name, "0 (0..0, 3)", "6 (6..7, 3)", "+6", slower]],
                )
                comparison = self.compare(key, slow, fast)
                now = render.representative(slow)
                self.assertTrue(
                    render.metrics_html(now, comparison, series=True).endswith(
                        '<p class="note text-muted-sm">Base and Series: median'
                        " of the runs (lowest..highest, number of runs).</p>"
                    )
                )

    def test_after_the_metrics(self) -> None:
        iops = [{"name": "iops", "value": 1, "unit": "", "better": "higher"}]
        series, base = (
            render.parse_entry(took("pass", n, n, n, command="fio a.fio", metrics=iops))
            for n in (5, 3)
        )
        comparison = render.compare_entry(series, base)
        table = render.metrics_html(series, comparison, series=True)
        names = re.findall(r"<tr><td>([^<]*)</td>", table)
        self.assertEqual(names, ["iops", "run time (s)"])

    def test_unstable_sets_passes_against_passes(self) -> None:
        for key, fields in TIMED.items():
            with self.subTest(key=key):
                # The series' latest run failed after 3 s.
                mine = ran(took("pass", 10, **fields), took("fail", 3, day=2, **fields))
                theirs = ran(
                    took("pass", 20, 22, **fields), took("fail", 4, day=2, **fields)
                )
                found = self.compare(key, mine, theirs)
                self.assertEqual(
                    (found.change, found.took), (Change.UNSTABLE, ((10,), (20, 22)))
                )
                self.assertEqual(self.shown(key, mine, theirs)[0], "10 s, base 21 s")
                # A series with no pass has nothing to set against the base's.
                fails = ran(took("fail", 3, 4, **fields))
                self.assertEqual(self.compare(key, fails, theirs).took, ((), ()))

    def test_like_machines(self) -> None:
        for key, fields in TIMED.items():
            with self.subTest(key=key):
                # Each side ran once more, first, on another machine type.
                elsewhere = invocation(started="2026-10-31T00:00:00Z", seconds=40)
                mine, theirs = (
                    took("pass", n, n + 1, n + 2, machine=GUEST, **fields)
                    for n in (10, 20)
                )
                for side in (mine, theirs):
                    runs = cast("list[object]", side["invocations"])
                    side["invocations"] = [elsewhere, *runs]
                self.assertEqual(
                    self.compare(key, ran(mine), ran(theirs)).took,
                    ((10, 11, 12), (20, 21, 22)),
                )
                apart = ran(took("pass", 20, 21, 22, **fields))
                self.assertEqual(self.compare(key, ran(mine), apart).took, ((), ()))

    def test_not_set_against(self) -> None:
        a, b, job = ("sha256:" + c * 64 for c in "abc")
        for key, fields in TIMED.items():
            cases = {
                "skips on the base": (
                    took("fail", 6, **fields),
                    took("skip", 0, **fields),
                ),
                "fixed": (took("pass", 10, **fields), took("fail", 3, **fields)),
                "skips": (took("skip", 0, **fields), took("pass", 10, **fields)),
                "ran differently": (
                    took("pass", 10, **fields),
                    took("pass", 20, job=job, **fields),
                ),
                "reconfigured": (
                    took("pass", 10, config=a, **fields),
                    took("pass", 20, config=b, **fields),
                ),
            }
            for name, (mine, theirs) in cases.items():
                with self.subTest(key=key, differs=name):
                    series, base = ran(mine), ran(theirs)
                    self.assertEqual(self.compare(key, series, base).took, ((), ()))
                    seconds = render.representative(series).seconds
                    shown = render.lasting(seconds)
                    self.assertEqual(self.shown(key, series, base)[0], shown)
                    self.assertEqual(self.rows(key, series, base), [])
            with self.subTest(key=key, differs="an earlier pass of the base"):
                series = ran(took("pass", 10, **fields))
                base = ran(took("pass", 20, **fields), took("skip", 0, day=2, **fields))
                found = self.compare(key, series, base)
                self.assertEqual(
                    (found.change, found.took), (Change.PASSES_BASE_SKIPS, ((), ()))
                )

    def test_no_base_record(self) -> None:
        for key, fields in TIMED.items():
            with self.subTest(key=key):
                runs = ran(took("pass", 10, **fields))
                series = dataclasses.replace(
                    tree({key: render.representative(runs)}), runs={key: runs}
                )
                unread = render.Unreadable("base.json", "status is not pass")
                for base, change in (
                    (tree({}, "base"), Change.NO_BASE),
                    (tree({key: unread}, "base"), Change.UNREADABLE_BASE),
                ):
                    found = render.compare(series, base)[key]
                    self.assertEqual((found.change, found.took), (change, ((), ())))

    def test_not_the_build(self) -> None:
        mine = ran(took("pass", 225, 3, 2, 3, 3))
        theirs = ran(took("pass", 200))
        self.assertEqual(self.compare(render.BUILD, mine, theirs).took, ((), ()))
        self.assertEqual(self.shown(render.BUILD, mine, theirs)[0], "3 s")
        # Another record of make keeps its times.
        self.assertEqual(
            self.compare("make/htmldocs", mine, theirs).took,
            ((225, 3, 2, 3, 3), (200,)),
        )

    def test_no_finding(self) -> None:
        key = "blktests/nodev_tr_rdma/nvme/060"
        slow = ran(took("pass", 20, 22, 21, **TIMED[key]))
        fast = ran(took("pass", 10, 12, 11, **TIMED[key]))
        comparison = self.compare(key, slow, fast)
        self.assertIn("slower", render.pace(comparison))
        page = render.Page(
            tree({key: render.representative(slow)}), SERIES, None, {key: comparison}
        )
        untimed = dataclasses.replace(comparison, took=((), ()))
        plain = dataclasses.replace(page, comparisons={key: untimed})
        for shown in (render.suite_findings, render.build_summary):
            self.assertEqual(shown(page), shown(plain))
        self.assertFalse(render.prominent(page, key))
        reports = [
            reported(
                {key: render.representative(slow)}, {key: render.representative(base)}
            )
            for base in (fast, slow)
        ]
        self.assertEqual(reports[0], reports[1])


class Format(unittest.TestCase):
    """render reads the tree validate accepts."""

    # A build with no ARCH set, under the one its .config names, of a tree
    # with uncommitted changes: a commit that came from no message.
    HOST = "tinyconfig/x86/gcc"
    DIRTY = "v1.2-dirty"
    # The series' pages: its project and its commit, with no day.
    COMMIT = "linux/" + test_validate.COMMIT.rpartition("/")[2]

    def setUp(self) -> None:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        self.records = root / "records"
        self.output = root / "public"
        tiny = test_validate.TINY
        clang, config = test_validate.CLANG, test_validate.CONFIG
        base = {"commit": test_validate.BASE}
        make = test_validate.entry("make -s", clang, config=config)
        sparse = test_validate.entry("make -s C=2 init/main.o", clang, config=config)
        settings = "# Linux/x86 1.2.0\n"
        digest = hashlib.sha256(settings.encode()).hexdigest()
        took = test_validate.entry(
            "make", config=f"sha256:{digest}", output="a.c:3: note: x\n"
        )
        took["invocations"][0]["resources"] = RESOURCES
        own = test_validate.series(test_validate.BASE, "")
        files = {
            **test_validate.good(),
            "linux/v1.2/v1.2/make/all.json": test_validate.record(
                base, test_validate.built(tiny, make)
            ),
            "linux/v1.2/v1.2/sparse/init/main.o.json": test_validate.record(
                {**base, "file": "init/main.o"}, test_validate.built(tiny, sparse)
            ),
            f"linux/v1.2/v1.2/config/{test_validate.HEX}.config": (
                test_validate.SETTINGS
            ),
            f"linux/v1.2/{self.DIRTY}/series.json": {**own, "base_name": self.DIRTY},
            f"linux/v1.2/{self.DIRTY}/make/all.json": test_validate.record(
                base, test_validate.built(self.HOST, took)
            ),
            f"linux/v1.2/{self.DIRTY}/config/{digest}.config": settings,
        }
        for path, data in files.items():
            put(self.records / path, data)
        self.assertEqual(list(validate.check(self.records)), [])
        render.make_site(self.records, self.output)

    def page(self, *parts: str) -> str:
        return uncovered(self.output.joinpath(*parts).read_text(encoding="utf-8"))

    def test_validated_tree(self) -> None:
        output = self.output
        html = "".join(
            page.read_text(encoding="utf-8") for page in sorted(output.rglob("*.html"))
        )
        self.assertNotIn("unreadable", html)
        commit_dir = output / self.COMMIT
        tiny = test_validate.TINY
        build = self.page(self.COMMIT, tiny, "index.html")
        index = self.page("index.html")
        self.assertIn(
            f'<span class="suite">make {CHECK}</span> <span class="suite">sparse'
            ' <span class="muted" title="1 finding new">+1</span></span>',
            index,
        )
        self.assertIn("ARCH=x86_64 LLVM=1 make -s C=2 init/main.o", build)
        self.assertIn('<details id="r-sparse-init-main.o"><summary>', build)
        self.assertIn("<dt>Machine</dt><dd>Example, 4 CPUs, 8 GiB</dd>", build)
        sep = '<span class="sep">\N{MIDDLE DOT}</span>'
        self.assertIn(
            '<div class="meta-row" id="r-make-all-meta-run">'
            '<dt>Run<a class="field-link" href="#r-make-all-meta-run"'
            ' title="Link to Run" aria-label="Link to Run"></a></dt>'
            '<dd><span class="mono">run-1</span>'
            f'{sep}lab <span class="mono">lab-a</span>',
            build,
        )
        for page in (
            commit_dir / "index.html",
            commit_dir / test_validate.GUEST / "index.html",
            output / "linux" / test_validate.UNAPPLIED / "index.html",
            output / "linux" / "v1.2" / "index.html",
            output / "stats.html",
        ):
            with self.subTest(page=page):
                self.assertTrue(page.is_file())
        unapplied_page = self.page("linux", test_validate.UNAPPLIED, "index.html")
        self.assertIn("b4 could not apply the series", unapplied_page)
        self.assertFalse((output / "linux" / test_validate.APPLIED).exists())

    def test_records_under_the_commit(self) -> None:
        under = self.page(self.COMMIT, render.NO_BUILD_DIR, "index.html")
        for anchor in (
            "r-checkpatch.pl",
            "r-make-htmldocs-filesystems",
            "r-kernel-doc-init-main.c",
        ):
            with self.subTest(anchor=anchor):
                self.assertIn(f'<details id="{anchor}"', under)
        self.assertIn('<span class="badge none">series check</span>', under)
        self.assertNotIn("<dt>Configuration</dt>", under)
        overview = self.page(self.COMMIT, "index.html")
        self.assertIn(
            f'/{render.NO_BUILD_DIR}/index.html" class="mono row-link">', overview
        )
        self.assertIn(">no build</a>", overview)
        build = self.page(self.COMMIT, test_validate.TINY, "index.html")
        self.assertNotIn("checkpatch.pl", build)

    def test_resources_on_a_page(self) -> None:
        build = self.page("linux", self.DIRTY, self.HOST, "index.html")
        sep = '<span class="sep">\N{MIDDLE DOT}</span>'
        self.assertIn("<h2>make</h2><div><details", build)
        self.assertIn(
            '<p class="step mono" id="r-make-all-command">'
            '<span class="prompt">$</span> make'
            '<a class="entry-link" href="#r-make-all-command"'
            ' title="Link to Command" aria-label="Link to Command"></a></p>'
            '<dl class="meta"><dt>Tools</dt><dd>tool 1.0'
            ' <span class="muted">(v1.0)</span></dd></dl>'
            '<dl class="meta"><div class="meta-row" id="r-make-all-meta-run">'
            '<dt>Run<a class="field-link" href="#r-make-all-meta-run"'
            ' title="Link to Run" aria-label="Link to Run"></a></dt>'
            '<dd><span class="mono">run-1</span>'
            f'{sep}lab <span class="mono">lab-a</span>{sep}'
            f"started 2026-01-02T03:04:05Z{sep}3 s{sep}exit 0</dd></div>"
            '<div class="meta-row" id="r-make-all-meta-machine">'
            '<dt>Machine<a class="field-link" href="#r-make-all-meta-machine"'
            ' title="Link to Machine" aria-label="Link to Machine"></a></dt>'
            f"<dd>Example{sep}4 CPUs{sep}8 GiB</dd></div></dl>"
            '<details class="resources" id="r-make-all-resources">'
            '<summary class="text-muted-sm">Resource'
            " usage: CPU time 2015.005 s, memory peak 2.0 GiB, written 5.0 GiB"
            '<a class="entry-link" href="#r-make-all-resources"'
            ' title="Link to Resource usage"'
            ' aria-label="Link to Resource usage"></a></summary>',
            build,
        )
        other = self.page("linux", "v1.2", test_validate.TINY, "index.html")
        self.assertIn(
            f"{sep}3 s{sep}exit 0</dd></div>"
            '<div class="meta-row" id="r-make-all-meta-machine">'
            '<dt>Machine<a class="field-link" href="#r-make-all-meta-machine"'
            ' title="Link to Machine" aria-label="Link to Machine"></a></dt>'
            f"<dd>Example{sep}4 CPUs{sep}8 GiB</dd></div></dl>",
            other,
        )
        self.assertNotIn("CPU time", other)

    def test_x86_arch_directory(self) -> None:
        trees = render.load(self.records, {})
        self.assertIn(
            ("linux", self.DIRTY, *self.HOST.split("/")), [t.parts for t in trees]
        )
        build = self.page("linux", self.DIRTY, self.HOST, "index.html")
        self.assertIn(
            '<dt>Configuration</dt><dd><span class="mono nowrap">tinyconfig</span><br>'
            '<a href="./config.txt">.config</a></dd>'
            '<dt>Arch</dt><dd><span class="mono">x86</span></dd>'
            '<dt>Compiler</dt><dd><span class="mono">gcc</span></dd>',
            build,
        )
        self.assertIn(
            f"<title>{self.DIRTY} (tinyconfig for x86 with gcc)</title>", build
        )
        self.assertIn(
            f'class="mono">{self.DIRTY}</a> <span class="mono">tinyconfig for x86 with'
            " gcc</span>: records",
            build,
        )
        self.assertIn(
            '<p class="step mono" id="r-make-all-command">'
            '<span class="prompt">$</span> make'
            '<a class="entry-link" href="#r-make-all-command"'
            ' title="Link to Command" aria-label="Link to Command"></a></p>',
            build,
        )
        self.assertIn('<a href="./config.txt">.config</a>', build)
        config = self.output.joinpath("linux", self.DIRTY, self.HOST, "config.txt")
        self.assertEqual(config.read_text(), "# Linux/x86 1.2.0\n")

    def test_dirty_tree(self) -> None:
        bases = self.page("bases.html")
        for name in ("v1.2", self.DIRTY):
            with self.subTest(name=name):
                href = f"./linux/{name}/index.html"
                self.assertIn(
                    f'<a href="{href}" class="mono row-link">{name}</a>', bases
                )
        build = self.page("linux", self.DIRTY, self.HOST, "index.html")
        self.assertIn(f'<h1 class="mono">{self.DIRTY}</h1>', build)
        self.assertIn(
            f'class="mono" title="linux-kdevops">{test_validate.BASE[:12]}</a>'
            ' <span class="muted">with uncommitted changes</span></dd>',
            build,
        )
        # A line of the tree is cited at the commit the changes lie on.
        self.assertIn(f"/blob/{test_validate.BASE}/a.c#L3", build)
        clean = self.page("linux", "v1.2", test_validate.TINY, "index.html")
        self.assertNotIn("with uncommitted changes", clean)

    def test_commit_that_is_its_own_base(self) -> None:
        series = render.parse_series(
            json.loads(
                (
                    released(self.records, "linux", self.DIRTY) / "series.json"
                ).read_text()
            )
        )
        self.assertEqual((series.base, series.commits), (series.commit, ()))
        pages = render.pages_of(render.load(self.records, {}))
        own = [page for page in pages if page.tree.commit == self.DIRTY]
        self.assertEqual([(page.series, page.base) for page in own], [(None, None)])
        self.assertNotIn(self.DIRTY, self.page("index.html"))
        overview = self.page("linux", self.DIRTY, "index.html")
        self.assertIn("Records of this commit, one row per build", overview)
        self.assertFalse((self.output / "linux" / self.DIRTY / render.REPORT).exists())
        self.assertTrue((self.output / self.COMMIT / render.REPORT).is_file())


# When three series were posted, a day apart.
DATES = tuple(f"{day} Mar 2026 10:00:00 +0000" for day in (2, 3, 4))


# What the index's findings line counts of a series that makes sparse fail.
INTRODUCES = "2 records, 1 finding, 1 introduced"


class Listing(unittest.TestCase):
    """--list prints a project's series as its index has them, and writes no site."""

    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.records = self.dir / "records"
        base_build(self.records)
        built = add_series(self.records, "built", letter("[PATCH 0/1] built", DATES[2]))
        for directory, status in (
            (released(self.records, "linux", "v1"), "pass"),
            (built, "fail"),
        ):
            put_built(directory, "sparse/x.json", record(status))
        add_series(self.records, "local", None)
        unapplied(self.records, "fetched@x", "b4/mbox", record(env={}))
        hostile = "[PATCH v2 0/3] a\x1b[31m\tred\u202e\x07 one\nSTATE"
        post(self.records, "fetched@x", letter(hostile, DATES[1]))
        unapplied(self.records, "refused@x", "b4/shazam", record("fail"))
        post(self.records, "refused@x", letter("[PATCH] refused", DATES[0]))
        unapplied(self.records, "bare@x", "b4/mbox", record("fail"))
        put(released(self.records, "qemu", "v2") / "configure.json", record())

    def run_list(self, *options: str, status: int = 0) -> tuple[str, str]:
        """Run render with --list, and return what it printed and what it said."""
        argv = [sys.executable, render.__file__, "--records", str(self.records)]
        done = subprocess.run(  # noqa: S603
            [*argv, *options], capture_output=True, check=False, text=True
        )
        self.assertEqual(done.returncode, status, done.stderr)
        return done.stdout, done.stderr

    def test_a_line_for_each_series_newest_first(self) -> None:
        printed, _ = self.run_list("--list")
        self.assertEqual(
            printed.splitlines(),
            [
                "STATE\tDATE\tPATCHES\tMESSAGE-ID\tSUBJECT",
                f"{INTRODUCES}\t2026-03-04\t1\tbuilt@x\t[PATCH 0/1] built",
                "fetched\t2026-03-03\t3\tfetched@x\t[PATCH v2 0/3] a[31mred oneSTATE",
                "cannot apply\t2026-03-02\t1\trefused@x\t[PATCH] refused",
                "cannot apply\t-\t-\tbare@x\tbare@x",
                "2 records, 1 finding\t-\t1\t-\tlocal",
            ],
        )
        # What the listing says of a series is what its row of the search does.
        render.make_site(self.records, self.dir / "public")
        search = (self.dir / "public" / "search.html").read_text(encoding="utf-8")
        self.assertIn('<b class="fail" title="1 introduced">1</b>', search)
        series = search.partition('<section id="bases">')[0]
        self.assertEqual(series.count("<tr data-search"), 5)
        self.assertFalse((self.dir / "site").exists())

    def test_columns_on_a_terminal(self) -> None:
        rows = [
            ("fetched", "2026-03-03", "3", "m@x", "[PATCH 0/3] a topic"),
            ("12 records, 1 introduced", "-", "1", "-", "t"),
        ]
        self.assertEqual(
            render.list_text(rows, aligned=True).splitlines(),
            [
                f"{'STATE':24}  {'DATE':10}  PATCHES  MESSAGE-ID  SUBJECT",
                f"{'fetched':24}  2026-03-03  3        m@x         [PATCH 0/3] a topic",
                f"12 records, 1 introduced  {'-':10}  1        -           t",
            ],
        )
        site = render.project_sites(render.load_site(self.records))[0]
        for line in render.list_text(render.listing(site), aligned=True).splitlines():
            self.assertTrue(line.isprintable(), line)

    def test_another_project(self) -> None:
        put(dated(self.records, "qemu", "v2-1-gq") / "configure.json", record())
        series = series_json(commit("q"), base_name="v2")
        put(dated(self.records, "qemu", "v2-1-gq") / "series.json", series)
        printed, _ = self.run_list("--list", "--project", "qemu")
        self.assertEqual(printed.splitlines()[1:], ["1 record, 0 findings\t-\t1\t-\tq"])
        _, said = self.run_list("--list", "--project", "none", status=1)
        self.assertEqual(said, "render: --project none has no record\n")

    def test_a_site_or_a_list(self) -> None:
        for options in ((), ("--list", "--output", str(self.dir / "site"))):
            _, said = self.run_list(*options, status=2)
            self.assertIn("give --output, for a site, or --list, and not both", said)
        self.assertFalse((self.dir / "site").exists())


class JobFile(unittest.TestCase):
    def test_a_run_that_names_its_job_file_links_it(self) -> None:
        url = "https://github.com/o/r/blob/abc/tasks/fio/files/jobs/a.fio"
        found = entry(command="fio a.fio")
        found["invocations"] = [invocation(job_url=url)]
        shown = render.command_html(render.parse_entry(found))
        self.assertIn(f'Job file <a href="{url}">a.fio</a>', shown)
        self.assertNotIn("Job file", render.command_html(render.parse_entry(entry())))


class Labels(unittest.TestCase):
    """The labels a page gives what a developer has a term for, each by that term."""

    def test_terms(self) -> None:
        found = entry(command="fio a.fio")
        found["invocations"] = [
            invocation(
                started=f"2026-11-10T09:12:0{number}Z",
                machine=DISK,
                metrics=[
                    {"name": "iops", "value": number, "unit": "", "better": "higher"}
                ],
                resources={"cpu": {"seconds": number}},
                line="/usr/bin/fio --output-format=json a.fio",
            )
            for number in range(2)
        ]
        series = render.parse_entry(found)
        device = dict(DEVICE, queue=DEVICE["queue"] | {"logical_block_size": "512"})
        found["invocations"] = [invocation(machine=DISK | {"device": device})]
        comparison = render.compare_entry(series, render.parse_entry(found))
        sep = '<span class="sep">\N{MIDDLE DOT}</span>'
        for shown, labels in (
            (
                render.command_html(series),
                ['<summary class="text-muted-sm">Full command line</summary>'],
            ),
            (render.tools_html(series), ["<dt>Tools</dt><dd>clang "]),
            (
                render.invocation_html(series),
                [
                    (
                        f'{sep}lab <span class="mono">lab-a</span>{sep}'
                        f"latest of 2 runs{sep}started "
                    )
                ],
            ),
            (
                render.resources_html(series, comparison),
                [
                    ">Resource usage: CPU time 0.500 s, median of 2 runs</summary>",
                    "<th>Resource</th>",
                ],
            ),
            (
                render.device_html(series, comparison),
                [
                    ">Queue attributes in sysfs, base and series (3)</summary>",
                    ">NVMe Identify fields (2)</summary>",
                ],
            ),
            (
                render.queue_html(comparison),
                [">Queue attributes that differ from the base: "],
            ),
            (
                render.metrics_html(series, comparison, series=True),
                [
                    ">Base and Series: median of the runs (",
                    " Change: difference of the series median from the base median,",
                    " interval of the shift between the base runs and the series runs,",
                ],
            ),
            (render.entry_head("fio/a", series, None), [">2 runs, 2 s total<"]),
        ):
            for label in labels:
                with self.subTest(label=label):
                    self.assertIn(label, shown)
        self.assertEqual(render.Change.NOTHING_NEW.value, "fails on base and series")
        self.assertEqual(render.Own.SERIES_ONLY.value, "series check")
        self.assertEqual(render.Own.NEW_IN_SERIES.value, "new file")


class JobAndHead(unittest.TestCase):
    """Stored job files, model metadata and compact multi-monitor heads."""

    def test_job_model_and_job_file(self) -> None:
        job_text = (
            "model: Qwen/Qwen3-4B-Instruct-2507\n"
            "max-model-len: 131072\n"
            "enable-prefix-caching: true\n"
        )
        self.assertEqual(
            render.job_model(job_text), ("Qwen/Qwen3-4B-Instruct-2507", "131072")
        )
        self.assertEqual(
            render.job_model("[global]\nioengine=io_uring\n"), (None, None)
        )
        rec = render.parse_entry(entry(command="kvcache-bench --preset swebench"))
        self.assertIn(
            '<summary class="text-muted-sm">Job file</summary><pre>',
            render.command_html(rec, job_text),
        )
        inv = render.invocation_html(rec, job_text)
        self.assertIn("<dt>Model</dt><dd>", inv)
        self.assertIn("Qwen/Qwen3-4B-Instruct-2507", inv)
        self.assertIn("max-model-len 131072", inv)

    def test_apart_html_collapses_three_or_more_tools(self) -> None:
        rec = render.parse_entry(entry(command="fio a.fio", shape="sha256:" + "a" * 64))
        many = [
            ("iouring_monitor", "87edd318df73"),
            ("mmap_readamp", "87edd318df73"),
            ("nvme_tp_monitor", "87edd318df73"),
            ("syscall_monitor", "87edd318df73"),
        ]
        head = render.apart_html(
            rec, (), many, model="Qwen/Qwen3-4B-Instruct-2507", show_shape=False
        )
        self.assertIn("Qwen/Qwen3-4B-Instruct-2507", head)
        self.assertNotIn("shape", head)
        self.assertIn('<span class="muted">tools</span> +4</span>', head)
        self.assertIn("iouring_monitor 87edd318df73", head)

    def test_tools_unlike_uses_nix_store_version(self) -> None:
        v1 = {
            "name": "vllm",
            "version": "",
            "build": "/nix/store/70k74xbvgdqyi4nm1xvmf23k0p1vj99m-vllm-0.34.0",
        }
        v2 = {
            "name": "vllm",
            "version": "",
            "build": "/nix/store/xfsk340qrw7bqzzxf218mcdilhi26m6z-vllm-0.34.0",
        }
        v3 = {
            "name": "vllm",
            "version": "",
            "build": "/nix/store/11111111111111111111111111111111-vllm-0.35.0",
        }
        r1, r2, r3 = (
            render.parse_entry(entry(command="kvcache-bench", tools=[tool]))
            for tool in (v1, v2, v3)
        )
        self.assertEqual(
            render.tools_unlike([r1, r2]),
            [[("vllm", "0.34.0 (70k74x)")], [("vllm", "0.34.0 (xfsk34)")]],
        )
        self.assertEqual(
            render.tools_unlike([r1, r3]),
            [[("vllm", "0.34.0")], [("vllm", "0.35.0")]],
        )

    def test_suite_and_monitor_metrics_are_separated(self) -> None:
        rec = on(
            {
                "iops": 1000,
                "vmstat_pgfault": 42,
                "nvme_read_lat_p99": 200,
                "syscall_read_lat_p50": 50,
            }
        )
        html = render.metrics_html(rec, None, series=False)
        suite_part, sep, monitor_part = html.partition(
            '<details class="sub" data-monitors>'
        )
        self.assertTrue(sep)
        self.assertIn("iops (1/s)", suite_part)
        self.assertNotIn("vmstat_pgfault", suite_part)
        self.assertIn("Monitor metrics (3)", monitor_part)
        self.assertIn('data-pick="vmstat"', monitor_part)
        self.assertIn('data-pick="nvme_tp_monitor"', monitor_part)
        self.assertIn('data-pick="syscall_monitor"', monitor_part)
        self.assertIn('<tr data-monitor="vmstat" data-mon-i="0">', monitor_part)

    def test_histograms_group_by_monitor(self) -> None:
        hists = [
            {
                "name": "nvme_read_latency",
                "unit": "ns",
                "buckets": [{"from": 0, "to": 1024, "count": 5}],
            },
            {
                "name": "pgcache_folio_size",
                "unit": "B",
                "buckets": [{"from": 4096, "count": 3}],
            },
            {
                "name": "syscall_read_latency",
                "unit": "ns",
                "buckets": [{"from": 0, "to": 512, "count": 2}],
            },
            {
                "name": "syscall_write_latency",
                "unit": "ns",
                "buckets": [{"from": 0, "to": 512, "count": 1}],
            },
        ]
        found = entry(command="fio a.fio")
        found["invocations"] = [invocation(histograms=hists)]
        html = render.histograms_html(render.parse_entry(found))
        self.assertIn("Histograms: 4, of 1 run", html)
        self.assertIn('data-pick="nvme_tp_monitor"', html)
        self.assertIn('data-pick="mmap_readamp"', html)
        self.assertIn('data-pick="syscall_monitor"', html)
        self.assertIn('<details data-monitor="nvme_tp_monitor" data-mon-i="0">', html)

    def test_metric_and_histogram_anchors(self) -> None:
        found = entry(command="fio a.fio")
        found["invocations"] = [
            invocation(
                metrics=[
                    {"name": "iops", "value": 100, "unit": "1/s", "better": "higher"},
                    {
                        "name": "syscall_open_o_direct",
                        "value": 960,
                        "unit": "count",
                        "better": "lower",
                    },
                ],
                histograms=[
                    {
                        "name": "syscall_madvise_size",
                        "unit": "B",
                        "buckets": [{"from": 4096, "count": 30}],
                    }
                ],
            )
        ]
        parsed = render.parse_entry(found)
        m_html = render.metrics_html(parsed, None, series=False, anchor="r-job-1")
        self.assertIn('id="r-job-1-m-iops"', m_html)
        self.assertIn('href="#r-job-1-m-iops"', m_html)
        self.assertIn('id="r-job-1-m-syscall_open_o_direct"', m_html)
        h_html = render.histograms_html(parsed, anchor="r-job-1")
        self.assertIn('id="r-job-1-h-syscall_madvise_size"', h_html)
        self.assertIn('href="#r-job-1-h-syscall_madvise_size"', h_html)

    def test_syscall_calls_histogram(self) -> None:
        found = entry(command="fio a.fio")
        found["invocations"] = [
            invocation(
                metrics=[
                    {
                        "name": "syscall_write_calls",
                        "value": 950,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "syscall_read_calls",
                        "value": 50,
                        "unit": "count",
                        "better": "lower",
                    },
                ]
            )
        ]
        html = render.histograms_html(render.parse_entry(found), anchor="r-job-1")
        self.assertIn('id="r-job-1-h-syscall_calls"', html)
        self.assertIn("syscall_calls (count)", html)
        self.assertIn("1000 in 2 syscalls", html)
        self.assertLess(html.index("write"), html.index("read"))
        self.assertNotIn("[a, b)", html)

    def test_syscall_calls_edge_cases_and_anchor_dedup(self) -> None:
        found = entry(command="fio a.fio")
        found["invocations"] = [
            invocation(
                metrics=[
                    {"name": "foo/bar", "value": 1, "unit": "count", "better": "lower"},
                    {"name": "foo bar", "value": 2, "unit": "count", "better": "lower"},
                    {
                        "name": "syscall_calls",
                        "value": 99,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "syscall__calls",
                        "value": 99,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "syscall_tiny_calls",
                        "value": 0.4,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "syscall_b_calls",
                        "value": 10,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "syscall_a_calls",
                        "value": 10,
                        "unit": "count",
                        "better": "lower",
                    },
                ],
                histograms=[
                    {
                        "name": "nvme_read_latency",
                        "unit": "ns",
                        "buckets": [{"from": 0, "to": 1024, "count": 5}],
                    }
                ],
            )
        ]
        parsed = render.parse_entry(found)
        m_html = render.metrics_html(parsed, None, series=False, anchor="r-job-1")
        self.assertIn('id="r-job-1-m-foo-bar"', m_html)
        self.assertIn('id="r-job-1-m-foo-bar-2"', m_html)
        no_anchor = render.metrics_html(parsed, None, series=False)
        self.assertNotIn("field-link", no_anchor)
        h_html = render.histograms_html(parsed, anchor="r-job-1")
        self.assertIn('data-pick="syscall_monitor"', h_html)
        self.assertIn('data-pick="nvme_tp_monitor"', h_html)
        self.assertIn("20 in 2 syscalls", h_html)
        self.assertNotIn("tiny", h_html)
        self.assertLess(h_html.index(">a<"), h_html.index(">b<"))

    def test_resource_disambiguation_and_monitor_scopes(self) -> None:
        client_res = {"cpu": {"seconds": 11.177}, "memory": {"peak": 1024}}
        server_res = {"cpu": {"seconds": 361.998}, "memory": {"peak": 2048}}
        found = entry(command="kvcache-bench")
        found["invocations"] = [
            invocation(
                resources=client_res,
                server=server_res,
                metrics=[
                    {
                        "name": "syscall_read_calls",
                        "value": 50,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "nvme_read_ios",
                        "value": 10,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "vmstat_pgfault",
                        "value": 5,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "procstat_busy",
                        "value": 12.5,
                        "unit": "s",
                        "better": "lower",
                    },
                    {
                        "name": "blockstat_write_ios",
                        "value": 42,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "blockstat_active_write_bw",
                        "value": 837954615.92,
                        "unit": "B/s",
                        "better": "higher",
                    },
                    {
                        "name": "perf_ipc",
                        "value": 1.25,
                        "unit": "",
                        "better": "higher",
                    },
                    {
                        "name": "server_gpu_memory",
                        "value": 64,
                        "unit": "GiB",
                        "better": "lower",
                    },
                ],
                histograms=[
                    {
                        "name": "nvme_read_latency",
                        "unit": "ns",
                        "buckets": [{"from": 0, "to": 1024, "count": 5}],
                    }
                ],
            )
        ]
        parsed = render.parse_entry(found)
        client_html = render.resources_html(parsed, None)
        server_html = render.resources_html(parsed, None, "server")
        self.assertIn(">Client's resource usage:", client_html)
        self.assertIn("Cgroup accounting for the benchmark command.", client_html)
        self.assertIn(">Server's resource usage:", server_html)
        self.assertIn("server_gpu_memory", server_html)

        m_html = render.metrics_html(parsed, None, series=False, anchor="r-kv-1")
        self.assertIn('<span class="mon-scope">cgroup (server)</span>', m_html)
        self.assertIn('<span class="mon-scope">device</span>', m_html)
        self.assertIn('<span class="mon-scope">system</span>', m_html)
        self.assertIn('<span class="mon-scope">gpu</span>', m_html)
        self.assertIn("Syscalls of the server cgroup.", m_html)
        self.assertIn('data-pick="procstat"', m_html)
        self.assertIn('data-pick="blockstat"', m_html)
        self.assertIn("799.1 MiB/s", m_html)
        self.assertIn('href="https://docs.kernel.org/block/stat.html"', m_html)
        self.assertIn('data-pick="perf_stat"', m_html)
        self.assertIn(
            'href="https://man7.org/linux/man-pages/man1/perf-stat.1.html"', m_html
        )
        self.assertIn("Hardware PMU counters of the server cgroup.", m_html)

        h_html = render.histograms_html(parsed, anchor="r-kv-1")
        self.assertIn("Syscalls of the server cgroup.", h_html)
        self.assertIn('<span class="mon-scope">device</span>', h_html)

        # Without a server, cgroup tooltips refer to the benchmark cgroup.
        no_srv = entry(command="fio a.fio")
        no_srv["invocations"] = [
            invocation(
                resources=client_res,
                metrics=[
                    {
                        "name": "syscall_read_calls",
                        "value": 50,
                        "unit": "count",
                        "better": "lower",
                    }
                ],
            )
        ]
        parsed_no_srv = render.parse_entry(no_srv)
        self.assertIn(">Resource usage:", render.resources_html(parsed_no_srv, None))
        self.assertIn(
            "Syscalls of the benchmark cgroup.",
            render.metrics_html(parsed_no_srv, None, series=False),
        )

    def test_section_and_pairs_table_anchors(self) -> None:
        found = entry(command="kvcache-bench")
        found["invocations"] = [
            invocation(
                resources={"cpu": {"seconds": 1.0}},
                server={"cpu": {"seconds": 2.0}},
                machine={
                    "arch": "aarch64",
                    "cpu": "Grace",
                    "cpus": 20,
                    "memory": 128 * 1024**3,
                    "cmdline": "root=/dev/nvme0n1",
                    "mm": {"transparent_hugepage": "madvise"},
                    "device": {
                        "model": "NVMe",
                        "size": 1024**3,
                        "queue": {"nr_requests": "128"},
                        "nvme": {"mdts": 7},
                        "smart": {"temperature": 320},
                    },
                },
            )
        ]
        parsed = render.parse_entry(found)
        inv = render.invocation_html(parsed, anchor="r-kv-1")
        self.assertIn('id="r-kv-1-cmdline"', inv)
        self.assertIn('id="r-kv-1-mm"', inv)
        self.assertIn('id="r-kv-1-mm-transparent_hugepage"', inv)
        res = render.resources_html(parsed, None, anchor="r-kv-1")
        self.assertIn('id="r-kv-1-resources"', res)
        self.assertIn('id="r-kv-1-resources-CPU-time"', res)
        srv = render.resources_html(parsed, None, "server", anchor="r-kv-1")
        self.assertIn('id="r-kv-1-server"', srv)
        dev = render.device_html(parsed, None, anchor="r-kv-1")
        self.assertIn('id="r-kv-1-queue"', dev)
        self.assertIn('id="r-kv-1-queue-nr_requests"', dev)
        self.assertIn('id="r-kv-1-nvme"', dev)
        self.assertIn('id="r-kv-1-nvme-mdts"', dev)
        self.assertIn('id="r-kv-1-smart"', dev)
        self.assertIn('id="r-kv-1-smart-temperature"', dev)


class PairedDiffs(unittest.TestCase):
    """Paired before/after histograms and monitor metrics."""

    def test_paired_histogram_bytes_size_delta(self) -> None:
        kib4 = 4096
        kib8 = 8192
        mib4 = 4 * 2**20
        before = histogram(
            "buddyinfo_free_blocks_before",
            "B",
            (kib4, 100),
            (kib8, 50),
            (mib4, 200),
        )
        after = histogram(
            "buddyinfo_free_blocks_after",
            "B",
            (kib4, 1226),
            (kib8, 50),
            (16384, 3),
            (mib4, 8),
        )
        other = histogram("nvme_read_latency", "ns", (0, 1024, 5))
        found = entry(command="fio a.fio")
        found["invocations"] = [invocation(histograms=[before, after, other])]
        html = render.histograms_html(render.parse_entry(found), anchor="r-job-1")
        self.assertIn("Histograms: 2, of 1 run", html)
        self.assertIn('data-pick="buddyinfo"', html)
        self.assertIn('id="r-job-1-h-buddyinfo_free_blocks"', html)
        self.assertIn('href="#r-job-1-h-buddyinfo_free_blocks"', html)
        self.assertIn('data-monitor="buddyinfo"', html)
        self.assertIn(
            '<span class="mono">buddyinfo_free_blocks (B)</span>'
            " 800.8 MiB \N{RIGHTWARDS ARROW} 37.2 MiB (-763.6 MiB)"
            " \N{MIDDLE DOT} 350 \N{RIGHTWARDS ARROW} 1,287 (+937) in 4 buckets",
            html,
        )
        self.assertIn(
            '<th>Bucket</th><th class="num">Before</th>'
            '<th class="num">After</th><th class="num">Delta</th>'
            '<th class="num">After share</th><th class="num"></th>',
            html,
        )
        self.assertIn(
            '<tr><td title="4096 B">4 KiB</td>'
            '<td class="num" title="100 blocks (409600 B)">400.0 KiB</td>'
            '<td class="num" title="1,226 blocks (5021696 B)">4.8 MiB</td>'
            '<td class="num" title="+1,126 blocks (+4612096 B)">+4.4 MiB</td>'
            '<td class="num">12.9%</td>',
            html,
        )
        self.assertIn(
            '<tr><td title="8192 B">8 KiB</td>'
            '<td class="num" title="50 blocks (409600 B)">400.0 KiB</td>'
            '<td class="num" title="50 blocks (409600 B)">400.0 KiB</td>'
            '<td class="num" title="0 blocks (0 B)">0 B</td>'
            '<td class="num">1.0%</td>',
            html,
        )
        self.assertIn(
            '<tr><td title="16384 B">16 KiB</td>'
            '<td class="num" title="0 blocks (0 B)">0 B</td>'
            '<td class="num" title="3 blocks (49152 B)">48.0 KiB</td>'
            '<td class="num" title="+3 blocks (+49152 B)">+48.0 KiB</td>'
            '<td class="num">0.1%</td>',
            html,
        )
        self.assertIn(
            '<tr><td title="4194304 B">4 MiB</td>'
            '<td class="num" title="200 blocks (838860800 B)">800.0 MiB</td>'
            '<td class="num" title="8 blocks (33554432 B)">32.0 MiB</td>'
            '<td class="num" title="-192 blocks (-805306368 B)">-768.0 MiB</td>'
            '<td class="num">86.0%</td>',
            html,
        )
        self.assertIn(
            "<tfoot><tr><th>Total</th>"
            '<td class="num" title="350 blocks (839680000 B)">800.8 MiB</td>'
            '<td class="num" title="1,287 blocks (39034880 B)">37.2 MiB</td>'
            '<td class="num" title="+937 blocks (-800645120 B)">-763.6 MiB</td>'
            '<td class="num">100.0%</td><td></td></tr></tfoot>',
            html,
        )
        self.assertIn("RAM budget:", html)

    def test_paired_histogram_without_size_delta_and_unpaired(self) -> None:
        # Range buckets in B and non-byte units omit the Size delta column.
        range_before = histogram("blk_size_before", "B", (0, 4096, 10))
        range_after = histogram("blk_size_after", "B", (0, 4096, 4))
        # _after before _before still pairs in before -> after order.
        count_after = histogram("pagetype_blocks_after", "blocks", (1, 10))
        count_before = histogram("pagetype_blocks_before", "blocks", (1, 10))
        # Legacy single-snapshot and mismatched-unit histograms stay unpaired.
        legacy = histogram("buddyinfo_free_blocks", "B", (4096, 7))
        mismatch_b = histogram("vmstat_span_before", "B", (4096, 2))
        mismatch_a = histogram("vmstat_span_after", "ns", (4096, 3))
        found = entry(command="fio a.fio")
        found["invocations"] = [
            invocation(
                histograms=[
                    range_before,
                    range_after,
                    count_after,
                    count_before,
                    legacy,
                    mismatch_b,
                    mismatch_a,
                ]
            )
        ]
        html = render.histograms_html(render.parse_entry(found))
        self.assertIn("Histograms: 5, of 1 run", html)
        self.assertNotIn("Size delta", html)
        self.assertIn(
            '<span class="mono">blk_size (B)</span>'
            " 10 \N{RIGHTWARDS ARROW} 4 (-6) in 1 bucket",
            html,
        )
        self.assertIn(
            '<span class="mono">pagetype_blocks (blocks)</span>'
            " 10 \N{RIGHTWARDS ARROW} 10 (0) in 1 bucket",
            html,
        )
        self.assertIn(
            '<span class="mono">buddyinfo_free_blocks (B)</span> 7 in 1 bucket',
            html,
        )
        self.assertIn(
            '<span class="mono">vmstat_span_before (B)</span> 2 in 1 bucket',
            html,
        )
        self.assertIn(
            '<span class="mono">vmstat_span_after (ns)</span> 3 in 1 bucket',
            html,
        )

    def test_paired_monitor_metrics_single_run(self) -> None:
        gib = 2**30
        mib = 2**20
        metrics = [
            {"name": "iops_before", "value": 100, "unit": "1/s", "better": "higher"},
            {"name": "iops_after", "value": 120, "unit": "1/s", "better": "higher"},
            {
                "name": "buddyinfo_free_bytes_before",
                "value": round(8.9 * gib),
                "unit": "B",
                "better": "higher",
            },
            {
                "name": "buddyinfo_free_bytes_after",
                "value": round(7.9 * gib),
                "unit": "B",
                "better": "higher",
            },
            {
                "name": "buddyinfo_free_bytes_delta",
                "value": -gib,
                "unit": "B",
                "better": "higher",
            },
            {
                "name": "buddyinfo_high_order_free_bytes_before",
                "value": round(6.9 * gib),
                "unit": "B",
                "better": "higher",
            },
            {
                "name": "buddyinfo_high_order_free_bytes_after",
                "value": round(6.9 * gib) - 768 * mib,
                "unit": "B",
                "better": "higher",
            },
            {
                "name": "pagetype_blocks_unmovable_before",
                "value": 4012,
                "unit": "count",
                "better": "lower",
            },
            {
                "name": "pagetype_blocks_unmovable_after",
                "value": 4050,
                "unit": "count",
                "better": "lower",
            },
            {
                "name": "pagetype_blocks_unmovable_delta",
                "value": 38,
                "unit": "count",
                "better": "lower",
            },
            {
                "name": "pagetype_blocks_reclaimable_before",
                "value": 100,
                "unit": "count",
                "better": "lower",
            },
            {
                "name": "pagetype_blocks_reclaimable_after",
                "value": 100,
                "unit": "count",
                "better": "lower",
            },
            {
                "name": "buddyinfo_only_before",
                "value": 42,
                "unit": "count",
                "better": "higher",
            },
        ]
        found = entry(command="fio a.fio")
        found["invocations"] = [invocation(metrics=metrics)]
        parsed = render.parse_entry(found)
        html = render.metrics_html(parsed, None, series=False, anchor="r-job-1")
        # Suite metrics with _before/_after are not collapsed.
        self.assertIn('id="r-job-1-m-iops_before"', html)
        self.assertIn('id="r-job-1-m-iops_after"', html)
        # Paired monitor metrics collapse into 1 row each (4 paired + 1 lone = 5).
        self.assertIn("Monitor metrics (5)", html)
        self.assertIn('id="r-job-1-m-buddyinfo_free_bytes"', html)
        self.assertNotIn("buddyinfo_free_bytes_before", html)
        self.assertNotIn("buddyinfo_free_bytes_after", html)
        self.assertNotIn("buddyinfo_free_bytes_delta", html)
        self.assertIn(
            "8.9 GiB \N{RIGHTWARDS ARROW} 7.9 GiB (-1.0 GiB) (1)",
            html,
        )
        self.assertIn(
            "6.9 GiB \N{RIGHTWARDS ARROW} 6.2 GiB (-768.0 MiB) (1)",
            html,
        )
        self.assertIn("4012 \N{RIGHTWARDS ARROW} 4050 (+38) (1)", html)
        self.assertIn("100 \N{RIGHTWARDS ARROW} 100 (0) (1)", html)
        self.assertIn('id="r-job-1-m-buddyinfo_only_before"', html)

    def test_paired_monitor_metrics_multi_run_and_series(self) -> None:
        run1 = [
            {
                "name": "pagetype_blocks_unmovable_before",
                "value": 4000,
                "unit": "count",
                "better": "lower",
            },
            {
                "name": "pagetype_blocks_unmovable_after",
                "value": 4040,
                "unit": "count",
                "better": "lower",
            },
            {
                "name": "pagetype_blocks_unmovable_delta",
                "value": 40,
                "unit": "count",
                "better": "lower",
            },
        ]
        run2 = [
            {
                "name": "pagetype_blocks_unmovable_before",
                "value": 4020,
                "unit": "count",
                "better": "lower",
            },
            {
                "name": "pagetype_blocks_unmovable_after",
                "value": 4060,
                "unit": "count",
                "better": "lower",
            },
            {
                "name": "pagetype_blocks_unmovable_delta",
                "value": 40,
                "unit": "count",
                "better": "lower",
            },
        ]
        found = entry(command="fio a.fio")
        found["invocations"] = [
            invocation(metrics=run1),
            invocation(metrics=run2, started="2026-11-11T00:00:00Z"),
        ]
        parsed = render.parse_entry(found)
        single = render.metrics_html(parsed, None, series=False)
        self.assertIn("Monitor metrics (1)", single)
        self.assertIn("4010 \N{RIGHTWARDS ARROW} 4050 (+40) (2)", single)

        # Series-vs-base comparison (against is not None) keeps rows uncollapsed.
        base_metrics = render.samples(parsed, parsed.host)
        suite_rows, monitor_rows = render.metric_rows(parsed, base_metrics)
        self.assertEqual(suite_rows, [])
        self.assertEqual(
            [name for _, name, _ in monitor_rows],
            [
                "pagetype_blocks_unmovable_before",
                "pagetype_blocks_unmovable_after",
                "pagetype_blocks_unmovable_delta",
            ],
        )

    def test_resource_meta_gpu_link_and_scope_context(self) -> None:
        sep = '<span class="sep">\N{MIDDLE DOT}</span>'
        client_cg = "/user.slice/user-1000.slice/kvcache-bench.service"
        server_cg = "/user.slice/user-1000.slice/vllm@lmcache-fs.service"
        client_res = {
            "cpu": {"seconds": 11.177},
            "memory": {"peak": 1024},
            "unit": "kvcache-bench.service",
            "cgroup": client_cg,
            "processes": ["kvcache-bench"],
        }
        server_res = {
            "cpu": {"seconds": 361.998},
            "memory": {"peak": 2048},
            "unit": "vllm@lmcache-fs.service",
            "cgroup": server_cg,
            "processes": [".vllm-wrapped", "VLLM::EngineCor", "python3.13"],
        }
        machine = MACHINE | {
            "device": {
                "model": "SAMSUNG MZALC4T0HBL1-00B07",
                "size": 2**40,
                "firmware": "FW1",
                "transport": "pcie",
                "queue": {"nr_requests": "128"},
                "nvme": {"mdts": 7},
                "smart": {"temperature": 320},
            },
            "gpu": {"model": "NVIDIA GB10", "count": 1, "driver": "580.126.09"},
        }
        found = entry(command="kvcache-bench")
        found["invocations"] = [
            invocation(
                machine=machine,
                resources=client_res,
                server=server_res,
                metrics=[
                    {
                        "name": "syscall_read_calls",
                        "value": 50,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "nvme_read_ios",
                        "value": 10,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "server_gpu_memory",
                        "value": 64,
                        "unit": "GiB",
                        "better": "lower",
                    },
                ],
                histograms=[
                    {
                        "name": "nvme_read_latency",
                        "unit": "ns",
                        "buckets": [{"from": 0, "to": 1024, "count": 5}],
                    }
                ],
            )
        ]
        parsed = render.parse_entry(found)
        inv_html = render.invocation_html(parsed, anchor="r-kv-1")
        self.assertIn('<div class="meta-row" id="r-kv-1-meta-device">', inv_html)
        self.assertIn('<div class="meta-row" id="r-kv-1-meta-gpu">', inv_html)
        self.assertIn(
            '<div class="meta-row" id="r-kv-1-meta-cgroup-client">'
            '<dt>Cgroup (client)<a class="field-link" href="#r-kv-1-meta-cgroup-client"'
            ' title="Link to Cgroup (client)" aria-label="Link to Cgroup (client)"></a>'
            '</dt><dd><span class="mono">kvcache-bench.service</span>'
            f'{sep}<span class="mono">{client_cg}</span>{sep}kvcache-bench</dd></div>',
            inv_html,
        )
        self.assertIn(
            '<div class="meta-row" id="r-kv-1-meta-cgroup-server">'
            '<dt>Cgroup (server)<a class="field-link" href="#r-kv-1-meta-cgroup-server"'
            ' title="Link to Cgroup (server)" aria-label="Link to Cgroup (server)"></a>'
            '</dt><dd><span class="mono">vllm@lmcache-fs.service</span>'
            f'{sep}<span class="mono">{server_cg}</span>{sep}'
            ".vllm-wrapped, VLLM::EngineCor, python3.13</dd></div>",
            inv_html,
        )
        client_html = render.resources_html(parsed, None, anchor="r-kv-1")
        server_html = render.resources_html(parsed, None, "server", anchor="r-kv-1")
        self.assertIn(">Client's resource usage: CPU time", client_html)
        self.assertIn(
            "Cgroup accounting for the benchmark command"
            ' (<a href="#r-kv-1-meta-cgroup-client">Cgroup (client)</a>).',
            client_html,
        )
        self.assertIn(">Server's resource usage: CPU time", server_html)
        self.assertIn(
            "Server cgroup accounting"
            ' (<a href="#r-kv-1-meta-cgroup-server">Cgroup (server)</a>;'
            " host RAM only; GPU VRAM is in"
            ' <a href="#r-kv-1-m-server_gpu_memory"><code>server_gpu_memory</code>'
            "</a>).",
            server_html,
        )
        # Without anchor, links are omitted.
        self.assertNotIn("<a ", render.resources_html(parsed, None, "server"))

        # Device target link appears inside queue, nvme and smart details blocks.
        dev_html = render.device_html(parsed, None, anchor="r-kv-1")
        dev_note = (
            '<p class="note text-muted-sm">Target: '
            '<a href="#r-kv-1-meta-device">Device</a>.</p>'
        )
        self.assertEqual(dev_html.count(dev_note), 3)
        self.assertNotIn("Target:", render.device_html(parsed, None))

        cg_detail = (
            f"vllm@lmcache-fs.service \N{MIDDLE DOT} {server_cg}"
            " (.vllm-wrapped, VLLM::EngineCor, python3.13)"
        )
        m_html = render.metrics_html(parsed, None, series=False, anchor="r-kv-1")
        self.assertIn(f"Syscalls of the server cgroup. ({cg_detail})", m_html)
        self.assertIn(
            "NVMe commands on the target block device. (SAMSUNG MZALC4T0HBL1-00B07)",
            m_html,
        )
        self.assertIn(
            "GPU device and server VRAM metrics via nvidia-smi. (NVIDIA GB10)",
            m_html,
        )
        self.assertIn(
            '<p class="note text-muted-sm">Scopes: '
            f'<a href="#r-kv-1-meta-cgroup-server">cgroup (server)</a>{sep}'
            f'<a href="#r-kv-1-meta-device">device</a>{sep}'
            '<a href="#r-kv-1-meta-gpu">gpu</a></p>',
            m_html,
        )

        h_html = render.histograms_html(parsed, anchor="r-kv-1")
        self.assertIn(
            '<p class="note text-muted-sm">Scopes: '
            f'<a href="#r-kv-1-meta-cgroup-server">cgroup (server)</a>{sep}'
            '<a href="#r-kv-1-meta-device">device</a></p>',
            h_html,
        )
        self.assertNotIn("#r-kv-1-meta-gpu", h_html)

    def test_resource_meta_solo_and_invalid(self) -> None:
        sep = '<span class="sep">\N{MIDDLE DOT}</span>'
        client_cg = "/user.slice/user-1000.slice/kvcache-bench.service"
        client_res = {
            "cpu": {"seconds": 11.177},
            "memory": {"peak": 1024},
            "unit": "kvcache-bench.service",
            "cgroup": client_cg,
            "processes": ["kvcache-bench"],
        }
        # Standalone resource usage (no server) links to Cgroup and cgroup (client).
        solo = entry(command="fio a.fio")
        solo["invocations"] = [
            invocation(
                resources=client_res,
                metrics=[
                    {
                        "name": "syscall_read_calls",
                        "value": 5,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "vmstat_pgfault",
                        "value": 1,
                        "unit": "count",
                        "better": "lower",
                    },
                ],
            )
        ]
        solo_parsed = render.parse_entry(solo)
        self.assertIn(
            '<dt>Cgroup</dt><dd><span class="mono">kvcache-bench.service</span>'
            f'{sep}<span class="mono">{client_cg}</span>{sep}kvcache-bench</dd>',
            render.invocation_html(solo_parsed),
        )
        self.assertIn(
            '<div class="meta-row" id="r-s-meta-cgroup">',
            render.invocation_html(solo_parsed, anchor="r-s"),
        )
        solo_html = render.resources_html(solo_parsed, None, anchor="r-s")
        self.assertIn(">Resource usage: CPU time", solo_html)
        self.assertIn(
            "Cgroup accounting for the benchmark command"
            ' (<a href="#r-s-meta-cgroup">Cgroup</a>).',
            solo_html,
        )
        self.assertIn(
            '<p class="note text-muted-sm">Scopes: '
            f'<a href="#r-s-meta-cgroup">cgroup (client)</a>{sep}system</p>',
            render.metrics_html(solo_parsed, None, series=False, anchor="r-s"),
        )

        # Older record without unit/cgroup/processes has plain cgroup (client), no link.
        legacy = entry(command="fio a.fio")
        legacy["invocations"] = [
            invocation(
                metrics=[
                    {
                        "name": "syscall_read_calls",
                        "value": 5,
                        "unit": "count",
                        "better": "lower",
                    }
                ]
            )
        ]
        legacy_parsed = render.parse_entry(legacy)
        self.assertIn(
            '<p class="note text-muted-sm">Scopes: cgroup (client)</p>',
            render.metrics_html(legacy_parsed, None, series=False, anchor="r-l"),
        )
        self.assertIn(
            '<p class="note text-muted-sm">Scopes: cgroup (client)</p>',
            render.histograms_html(legacy_parsed, anchor="r-l"),
        )

        bad_cases: tuple[tuple[dict[str, object], str], ...] = (
            ({"unit": ""}, "resources: unit is empty"),
            ({"cgroup": ""}, "resources: cgroup is empty"),
            ({"processes": []}, "processes is empty"),
            ({"processes": [""]}, "a process is not a non-empty string"),
        )
        for bad_res, why in bad_cases:
            with (
                self.subTest(bad_res=bad_res),
                self.assertRaisesRegex(render.RecordError, why),
            ):
                render.parse_entry(entry(resources=bad_res))

    def test_server_gpu_memory_and_smart_temperature_pairs(self) -> None:
        gib = 2**30
        found = entry(command="kvcache-bench")
        found["invocations"] = [
            invocation(
                machine=MACHINE
                | {
                    "device": {
                        "model": "NVMe",
                        "size": 2**40,
                        "smart": {"temperature": 310, "power_on_hours": 200},
                    },
                    "gpu": {"model": "NVIDIA GB10", "count": 1, "driver": "580.126.09"},
                },
                server={"memory": {"peak": 2048}},
                metrics=[
                    {
                        "name": "server_gpu_memory_before",
                        "value": 64 * gib,
                        "unit": "B",
                        "better": "lower",
                    },
                    {
                        "name": "server_gpu_memory_after",
                        "value": 66 * gib,
                        "unit": "B",
                        "better": "lower",
                    },
                    {
                        "name": "server_gpu_memory_delta",
                        "value": 2 * gib,
                        "unit": "B",
                        "better": "lower",
                    },
                    {
                        "name": "smart_temperature_before",
                        "value": 310,
                        "unit": "K",
                        "better": "lower",
                    },
                    {
                        "name": "smart_temperature_after",
                        "value": 325,
                        "unit": "K",
                        "better": "lower",
                    },
                    {
                        "name": "smart_temperature_delta",
                        "value": 15,
                        "unit": "K",
                        "better": "lower",
                    },
                    {
                        "name": "smart_power_on_hours",
                        "value": 7200,
                        "unit": "s",
                        "better": "lower",
                    },
                ],
            )
        ]
        parsed = render.parse_entry(found)
        m_html = render.metrics_html(parsed, None, series=False, anchor="r-kv-1")
        self.assertIn("Monitor metrics (3)", m_html)
        self.assertIn('data-pick="nvidia-smi"', m_html)
        self.assertIn('data-pick="nvme_smart_log"', m_html)
        self.assertIn('id="r-kv-1-m-server_gpu_memory"', m_html)
        self.assertIn("64.0 GiB \N{RIGHTWARDS ARROW} 66.0 GiB (+2.0 GiB) (1)", m_html)
        self.assertIn('id="r-kv-1-m-smart_temperature"', m_html)
        self.assertIn(
            "310 K (37 \N{DEGREE SIGN}C) \N{RIGHTWARDS ARROW}"
            " 325 K (52 \N{DEGREE SIGN}C) (+15 K) (1)",
            m_html,
        )

        srv_html = render.resources_html(parsed, None, "server", anchor="r-kv-1")
        self.assertIn(
            '<a href="#r-kv-1-m-server_gpu_memory"><code>server_gpu_memory</code></a>',
            srv_html,
        )

        dev_html = render.device_html(parsed, None, anchor="r-kv-1")
        self.assertIn("SMART log", dev_html)
        self.assertIn("<th>Field</th><th>Before</th><th>Run</th>", dev_html)
        self.assertIn("325 K (52 \N{DEGREE SIGN}C) (+15 K)", dev_html)
        self.assertIn("+2 h", dev_html)

    def test_device_pcie_table(self) -> None:
        """Render device.pcie table with anchors, downgrade highlight, and compare."""
        found = entry(command="kvcache-bench")
        found["invocations"] = [
            invocation(
                machine=MACHINE
                | {
                    "device": {
                        "model": "NVMe",
                        "size": 2**40,
                        "pcie": {
                            "current_link_speed": "8.0 GT/s PCIe",
                            "max_link_speed": "16.0 GT/s PCIe",
                            "current_link_width": 4,
                            "max_link_width": 4,
                            "link_downgraded": "speed",
                            "mps": 256,
                            "upstream_mps_max": 256,
                        },
                        "nvme": {"mdts": 7},
                    },
                },
            )
        ]
        parsed = render.parse_entry(found)
        dev_html = render.device_html(parsed, None, anchor="r-kv-1")
        self.assertIn("PCIe link and DMA (7)", dev_html)
        self.assertIn("PCIe and NVMe wire ceilings (10)", dev_html)
        self.assertIn("wire_512b_read_ceiling", dev_html)
        self.assertIn("wire_4k_read_ceiling", dev_html)
        self.assertIn("wire_128k_read_ceiling", dev_html)
        self.assertIn("wire_512k_read_ceiling", dev_html)
        self.assertIn("wire_8m_read_ceiling", dev_html)
        self.assertIn("Gen3 x4, MPS 256B", dev_html)
        self.assertIn('id="r-kv-1-pcie-mps"', dev_html)
        self.assertIn('class="unlike"', dev_html)
        host = parsed.host
        self.assertIsNotNone(host)
        if host is not None:
            self.assertIsNotNone(host.device)
            if host.device is not None:
                self.assertIn(("mps", 256), host.device.pcie)
                self.assertIn(("link_downgraded", "speed"), host.device.pcie)

        # Machine NVMe summary decodes PCIe gen and shows device max when downgraded.
        nvme_entry = entry(command="fio a.fio")
        nvme_entry["invocations"] = [
            invocation(
                machine={
                    "arch": "x86_64",
                    "cpu": "Test CPU",
                    "cpus": 4,
                    "memory": 8 * 1024**3,
                    "nvme": [
                        {
                            "model": "SSD-NATIVE",
                            "pcie": {
                                "current_link_speed": "32.0 GT/s PCIe",
                                "max_link_speed": "32.0 GT/s PCIe",
                                "current_link_width": "4",
                                "max_link_width": "4",
                            },
                        },
                        {
                            "model": "SSD-GEN6-IN-GEN5",
                            "pcie": {
                                "current_link_speed": "32.0 GT/s PCIe",
                                "max_link_speed": "64.0 GT/s PCIe",
                                "current_link_width": "4",
                                "max_link_width": "4",
                            },
                        },
                    ],
                }
            )
        ]
        nvme_host = render.parse_entry(nvme_entry).host
        self.assertIsNotNone(nvme_host)
        if nvme_host is not None:
            self.assertEqual(
                nvme_host.nvme_devs,
                (
                    "SSD-NATIVE (PCIe Gen5 x4, 32.0 GT/s)",
                    "SSD-GEN6-IN-GEN5 (PCIe Gen5 x4, 32.0 GT/s; device max Gen6 x4)",
                ),
            )

    def test_report_html_static_markdown(self) -> None:
        """Render report.md headings, lists, tables, code, and safe anchors."""
        md = (
            "<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->\n\n"
            "# Storage summary\n\n"
            "See [run](#r-syscall-replay) with `mdts=9`.\n\n"
            "- Item one\n"
            "  continued\n"
            "- Item two\n\n"
            "| Geometry | Write IOs |\n"
            "| --- | --- |\n"
            "| `mdts=5` | 3,852 |\n"
            "| `mdts=9` | 252 |\n"
        )
        html = render.report_html(md)
        self.assertIn('<section class="report" id="report"><h2>Report</h2>', html)
        self.assertIn("<h3>Storage summary</h3>", html)
        self.assertIn('<a href="#r-syscall-replay">run</a>', html)
        self.assertIn("<code>mdts=9</code>", html)
        self.assertIn("<li>Item one continued</li>", html)
        self.assertIn("<th>Geometry</th><th>Write IOs</th>", html)
        self.assertIn("<td><code>mdts=9</code></td><td>252</td>", html)
        self.assertEqual(render.report_html("<!-- comment only -->"), "")

    def test_report_html_scoped_frontmatter(self) -> None:
        """Parse optional report.md scope frontmatter and filter by page keys."""
        md = (
            "<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->\n"
            "---\n"
            "scope: syscall-replay, kvcache-bench/lmcache-fs\n"
            "---\n\n"
            "# Scoped findings\n\n"
            "Details.\n"
        )
        scopes, body = render.parse_report(md)
        self.assertEqual(scopes, ("syscall-replay", "kvcache-bench/lmcache-fs"))
        self.assertTrue(body.startswith("# Scoped findings"))
        self.assertTrue(render.report_matches(scopes, "syscall-replay"))
        self.assertTrue(render.report_matches(scopes, "syscall-replay/qemu-nvme"))
        self.assertTrue(render.report_matches(scopes, "kvcache-bench/lmcache-fs/run-1"))
        self.assertFalse(render.report_matches(scopes, "syscall-replay2/foo"))
        self.assertFalse(render.report_matches(scopes, "blktests/nvme"))

        matched = render.report_html(md, keys=("syscall-replay/qemu-nvme",))
        self.assertIn(
            'data-report-scope="syscall-replay,kvcache-bench/lmcache-fs" hidden',
            matched,
        )
        self.assertIn("<h3>Scoped findings</h3>", matched)
        self.assertNotIn("scope:", matched)
        self.assertEqual(render.report_html(md, keys=("blktests/nvme",)), "")
        self.assertEqual(render.report_html(md, keys=()), "")

        list_md = (
            "---\n# SPDX-License-Identifier: copyleft-next-0.3.1\n"
            "scope:\n  - syscall-replay\n  -\tfio/nvme\n---\n\n# List\n"
        )
        self.assertEqual(
            render.parse_report(list_md)[0], ("syscall-replay", "fio/nvme")
        )

        # Plain report containing a --- horizontal rule is not treated as frontmatter.
        hr_md = "# Title\n\n---\n\nAfter rule.\n"
        self.assertEqual(render.parse_report(hr_md), ((), hr_md.strip()))

        # Scoped report with a table keeps <div class="scroll"><table>.
        tbl_md = (
            "---\nscope: syscall-replay\n---\n\n"
            "# Sweep\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n"
        )
        tbl_html = render.report_html(tbl_md, keys=("syscall-replay/run",))
        self.assertIn('<div class="scroll"><table>', tbl_html)

    def test_per_run_entry_report(self) -> None:
        """Load sibling <record>.md and render it above Full command line."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            commit = root / "linux" / "v6.17" / "v6.17-test"
            rec_path = commit / "kvcache-bench" / "swebench-burst.json"
            rec_path.parent.mkdir(parents=True)
            rec = entry(command="kvcache-bench --preset swebench-burst")
            rec["invocations"] = [
                invocation(
                    line="/usr/bin/kvcache-bench --preset swebench-burst",
                    metrics=[
                        {
                            "name": "ttft_p50",
                            "value": 1.17,
                            "unit": "s",
                            "better": "lower",
                        }
                    ],
                )
            ]
            rec_path.write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "subject": {"project": "linux", "commit": "a" * 40},
                        "entries": [rec],
                    }
                ),
                encoding="utf-8",
            )
            md_path = rec_path.with_suffix(".md")
            md_path.write_text(
                "<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->\n\n"
                "# Executive summary\n\n- Decode-bound at 97.3%.\n"
                "  - [`ttft_p50` 1.17 s](#m-ttft_p50).\n",
                encoding="utf-8",
            )
            trees = render.load(root, {})
            self.assertEqual(len(trees), 1)
            key = "kvcache-bench/swebench-burst"
            self.assertIn(key, trees[0].reports)
            page = render.Page(trees[0], base=None, series=None, comparisons={})
            html = render.entry_html(
                page,
                key,
                anchor="r-kvcache-bench-swebench-burst",
                base_ids={},
                tools=False,
            )
            self.assertIn(
                '<details class="sub entry-report"'
                ' id="r-kvcache-bench-swebench-burst-report" open>',
                html,
            )
            self.assertIn(
                "<li>Decode-bound at 97.3%.<ul><li>"
                '<a href="#r-kvcache-bench-swebench-burst-m-ttft_p50">'
                "<code>ttft_p50</code> 1.17 s</a>.</li></ul></li>",
                html,
            )
            self.assertLess(
                html.index("entry-report"),
                html.index("Full command line"),
            )

    def test_lasting_human_readable(self) -> None:
        """Scale durations >= 60 s to m/h with raw seconds on hover."""
        self.assertEqual(render.lasting(None), "")
        self.assertEqual(render.lasting(12.345), "12.345 s")
        self.assertEqual(render.lasting(59.9), "59.9 s")
        self.assertEqual(render.lasting(60), "1m 00s")
        self.assertEqual(render.lasting(300), "5m 00s")
        self.assertEqual(render.lasting(7465.17), "2h 04m 25s")
        self.assertEqual(render.lasting_html(12.345), "12.345 s")
        self.assertEqual(
            render.lasting_html(7465.17),
            '<span title="7465.17 s">2h 04m 25s</span>',
        )


class SplitTargets(unittest.TestCase):
    """Preserve distinct target configs inside a single measured entry."""

    def test_splits_distinct_lba_formats_and_queue_tuning(self) -> None:
        """Invocations differing in nvme or queue split; identical ones stay merged."""

        def inv(
            started: str, lbads: int, scheduler: str, val: float
        ) -> dict[str, object]:
            return invocation(
                started=started,
                machine=MACHINE
                | {
                    "device": {
                        "model": "NVMe",
                        "size": 2**40,
                        "nvme": {"lbads": lbads, "mdts": 7},
                        "queue": {
                            "logical_block_size": str(1 << lbads),
                            "scheduler": scheduler,
                        },
                    }
                },
                metrics=[
                    {"name": "ttft_p50", "value": val, "unit": "s", "better": "lower"}
                ],
            )

        found = entry(command="kvcache-bench")
        found["invocations"] = [
            inv("2026-12-14T01:00:00Z", 9, "[none]", 0.8),
            inv("2026-12-14T02:00:00Z", 9, "[none]", 0.9),
            inv("2026-12-14T03:00:00Z", 12, "[none]", 0.6),
            inv("2026-12-14T04:00:00Z", 12, "[mq-deadline]", 0.7),
        ]
        parsed = render.parse_entry(found)
        slices = render.split_targets(parsed)
        self.assertEqual(len(slices), 3)
        self.assertEqual([s.runs for s in slices], [2, 1, 1])
        self.assertEqual(
            [
                (
                    dict(s.host.device.nvme)["lbads"],
                    dict(s.host.device.queue)["scheduler"],
                )
                for s in slices
                if s.host and s.host.device
            ],
            [(9, "[none]"), (12, "[none]"), (12, "[mq-deadline]")],
        )

        single = entry(command="kvcache-bench")
        single["invocations"] = [
            inv("2026-12-14T01:00:00Z", 9, "[none]", 0.8),
            inv("2026-12-14T02:00:00Z", 9, "[none]", 0.9),
        ]
        parsed_single = render.parse_entry(single)
        self.assertEqual(render.split_targets(parsed_single), (parsed_single,))

    def test_order_insensitive_queue_and_no_dropped_invocations(self) -> None:
        """Queue key order does not split; mixed measured/unmeasured stays intact."""
        inv_a = invocation(
            started="2026-12-14T01:00:00Z",
            machine=MACHINE
            | {
                "device": {
                    "model": "NVMe",
                    "size": 2**40,
                    "queue": {"a": "1", "b": "2"},
                }
            },
            metrics=[
                {"name": "ttft_p50", "value": 0.8, "unit": "s", "better": "lower"}
            ],
        )
        inv_b = invocation(
            started="2026-12-14T02:00:00Z",
            machine=MACHINE
            | {
                "device": {
                    "model": "NVMe",
                    "size": 2**40,
                    "queue": {"b": "2", "a": "1"},
                }
            },
            metrics=[
                {"name": "ttft_p50", "value": 0.9, "unit": "s", "better": "lower"}
            ],
        )
        same_q_raw = entry(command="kvcache-bench")
        same_q_raw["invocations"] = [inv_a, inv_b]
        same_q = render.parse_entry(same_q_raw)
        self.assertEqual(render.split_targets(same_q), (same_q,))

        mixed_raw = entry(command="kvcache-bench")
        mixed_raw["invocations"] = [
            invocation(
                started="2026-12-14T01:00:00Z",
                machine=MACHINE | {"cmdline": "iommu.passthrough=0"},
                metrics=[
                    {
                        "name": "ttft_p50",
                        "value": 0.8,
                        "unit": "s",
                        "better": "lower",
                    }
                ],
            ),
            invocation(
                started="2026-12-14T02:00:00Z",
                machine=MACHINE | {"cmdline": "iommu.passthrough=1"},
            ),
        ]
        mixed = render.parse_entry(mixed_raw)
        mixed_slices = render.split_targets(mixed)
        self.assertEqual(len(mixed_slices), 2)
        self.assertEqual(sum(s.runs for s in mixed_slices), 2)

    def test_ran_same_matches_split_base_slice_by_target_and_kind(self) -> None:
        """Cross-commit ran_same() picks matching LBA/queue slice over latest."""

        def rec(started: str, lbads: int, scheduler: str, val: float) -> render.Record:
            raw = entry(command="kvcache-bench")
            raw["invocations"] = [
                invocation(
                    started=started,
                    machine=MACHINE
                    | {
                        "device": {
                            "model": "NVMe",
                            "size": 2**40,
                            "nvme": {"lbads": lbads},
                            "queue": {"scheduler": scheduler},
                        }
                    },
                    metrics=[
                        {
                            "name": "ttft_p50",
                            "value": val,
                            "unit": "s",
                            "better": "lower",
                        }
                    ],
                )
            ]
            return render.parse_entry(raw)

        base_512 = rec("2026-12-14T01:00:00Z", 9, "[none]", 0.8)
        base_4k = rec("2026-12-14T02:00:00Z", 12, "[none]", 0.6)
        base_4k_mq = rec("2026-12-14T03:00:00Z", 12, "[mq-deadline]", 0.7)

        series_512 = rec("2026-12-14T04:00:00Z", 9, "[none]", 0.75)
        self.assertIs(
            render.ran_same(series_512, [base_512, base_4k, base_4k_mq]), base_512
        )

        # A kernel series that changes device.queue still matches its Host.kind base.
        series_512_mq = rec("2026-12-14T05:00:00Z", 9, "[mq-deadline]", 0.72)
        self.assertIs(
            render.ran_same(series_512_mq, [base_512, base_4k, base_4k_mq]), base_512
        )

    def test_compare_payload_html_emits_config_and_metrics(self) -> None:
        """Measured entries emit Pin-A controls and JSON payload; unmeasured do not."""
        cfg_hash = "sha256:" + "a" * 64
        job_hash = "sha256:" + "b" * 64
        raw = entry(command="kvcache-bench", config=cfg_hash, job=job_hash)
        raw["invocations"] = [
            invocation(
                started="2026-12-14T01:00:00Z",
                machine=MACHINE
                | {
                    "cmdline": "iommu.passthrough=0",
                    "numa_nodes": 1,
                    "smt": False,
                    "swap": 0,
                    "gpu": {
                        "model": "NVIDIA GB10",
                        "count": 1,
                        "driver": "580.126.09",
                        "cuda": "13.0",
                    },
                    "device": {
                        "model": "NVMe",
                        "size": 2**40,
                        "nvme": {"lbads": 12, "mdts": 5},
                        "queue": {"logical_block_size": "4096", "scheduler": "[none]"},
                    },
                },
                metrics=[
                    {"name": "ttft_p50", "value": 0.5, "unit": "s", "better": "lower"},
                    {
                        "name": "nvme_write_lat_p50",
                        "value": 1000,
                        "unit": "ns",
                        "better": "lower",
                    },
                ],
            ),
            invocation(
                started="2026-12-14T02:00:00Z",
                machine=MACHINE
                | {
                    "cmdline": "iommu.passthrough=0",
                    "numa_nodes": 1,
                    "smt": False,
                    "swap": 0,
                    "gpu": {
                        "model": "NVIDIA GB10",
                        "count": 1,
                        "driver": "580.126.09",
                        "cuda": "13.0",
                    },
                    "device": {
                        "model": "NVMe",
                        "size": 2**40,
                        "nvme": {"lbads": 12, "mdts": 5},
                        "queue": {"logical_block_size": "4096", "scheduler": "[none]"},
                    },
                },
                metrics=[
                    {"name": "ttft_p50", "value": 0.7, "unit": "s", "better": "lower"}
                ],
            ),
        ]
        parsed = render.parse_entry(raw)
        tree = render.Tree(
            project="linux",
            commit="v7.3",
            series=None,
            build=render.Build(("defconfig",), "x86_64", "gcc"),
            config=None,
            recorded=None,
            records={"kvcache-bench/lmcache-fs/nvme/swebench": parsed},
            runs={"kvcache-bench/lmcache-fs/nvme/swebench": (parsed,)},
        )
        page = render.Page(tree=tree, series=None, base=None, comparisons={})
        html = render.compare_payload_html(
            page,
            "kvcache-bench/lmcache-fs/nvme/swebench",
            parsed,
            "r-kv-1",
            "Qwen/Qwen3-14B</script>",
        )
        self.assertIn('data-compare-id="r-kv-1"', html)
        self.assertIn('aria-pressed="false"', html)
        self.assertIn('"config":"aaaaaaaaaaaa"', html)
        self.assertIn('"job":"bbbbbbbbbbbb"', html)
        self.assertIn(
            '"machine.gpu":"1x NVIDIA GB10, driver 580.126.09, CUDA 13.0"', html
        )
        self.assertIn('"machine.smt":"no"', html)
        self.assertIn('"device.size":"1.0 TiB"', html)
        self.assertIn('"nvme.lbads":"12"', html)
        self.assertIn('"queue.logical_block_size":"4096"', html)
        self.assertIn(
            '"ttft_p50":{"value":0.6,"unit":"s","better":"lower","n":2}', html
        )
        self.assertIn('"monitor":"nvme_tp_monitor"', html)
        self.assertIn('"scopes":{"nvme_tp_monitor":"device"}', html)
        self.assertNotIn("</script></script>", html)
        self.assertIn("\\u003c/script>", html)
        self.assertIn("compare.js", render.RESERVED)

        no_host = dataclasses.replace(parsed, host=None)
        self.assertEqual(
            render.compare_payload_html(
                page, "kvcache-bench/lmcache-fs/nvme/swebench", no_host, "r-kv-2", None
            ),
            "",
        )

        unmeasured = render.parse_entry(entry(command="make"))
        self.assertEqual(
            render.compare_payload_html(page, "make/all", unmeasured, "r-m-1", None),
            "",
        )

    def test_compare_histograms_collapses_before_after_to_delta(self) -> None:
        """Paired before/after histograms emit delta buckets; syscall_calls sorts."""
        raw = entry(command="kvcache-bench")
        raw["invocations"] = [
            invocation(
                started="2026-12-14T01:00:00Z",
                machine=MACHINE,
                metrics=[
                    {
                        "name": "syscall_write_calls",
                        "value": 50,
                        "unit": "count",
                        "better": "lower",
                    },
                    {
                        "name": "syscall_read_calls",
                        "value": 100,
                        "unit": "count",
                        "better": "lower",
                    },
                ],
                histograms=[
                    {
                        "name": "buddyinfo_free_blocks_before",
                        "unit": "B",
                        "buckets": [{"from": 4096, "count": 100}],
                    },
                    {
                        "name": "buddyinfo_free_blocks_after",
                        "unit": "B",
                        "buckets": [{"from": 4096, "count": 85}],
                    },
                    {
                        "name": "nvme_write_size",
                        "unit": "B",
                        "buckets": [{"from": 131072, "count": 42}],
                    },
                ],
            )
        ]
        parsed = render.parse_entry(raw)
        tree = render.Tree(
            project="linux",
            commit="v7.3",
            series=None,
            build=render.Build(("defconfig",), "x86_64", "gcc"),
            config=None,
            recorded=None,
            records={"kvcache-bench/lmcache-fs/nvme/swebench": parsed},
            runs={"kvcache-bench/lmcache-fs/nvme/swebench": (parsed,)},
        )
        page = render.Page(tree=tree, series=None, base=None, comparisons={})
        html = render.compare_payload_html(
            page, "kvcache-bench/lmcache-fs/nvme/swebench", parsed, "r-kv-1", None
        )
        start = html.index('class="compare-data">') + len('class="compare-data">')
        payload = json.loads(html[start : html.index("</script>", start)])
        hists = payload["histograms"]
        self.assertEqual(
            hists["buddyinfo_free_blocks"],
            {
                "unit": "B",
                "monitor": "buddyinfo",
                "kind": "delta",
                "runs": 1,
                "buckets": [["4 KiB", -15, 4096, -1]],
            },
        )
        self.assertEqual(
            hists["nvme_write_size"],
            {
                "unit": "B",
                "monitor": "nvme_tp_monitor",
                "kind": "counts",
                "runs": 1,
                "buckets": [["128 KiB", 42, 131072, -1]],
            },
        )
        self.assertEqual(
            hists["syscall_calls"],
            {
                "unit": "count",
                "monitor": "syscall_monitor",
                "kind": "category",
                "runs": 1,
                "buckets": [["read", 100], ["write", 50]],
            },
        )


class ComparisonStudies(unittest.TestCase):
    """Load, resolve, and render N-way comparison studies."""

    def test_nway_study_rendering_and_backlinks(self) -> None:
        """Render comparisons/<slug>/index.html with deltas, config diff, and chips."""
        inv_a = invocation(
            started="2026-12-15T10:00:00Z",
            machine=MACHINE
            | {
                "device": {
                    "model": "QEMU NVMe Ctrl",
                    "size": 2**36,
                    "nvme": {"lbads": 9, "mdts": 5},
                    "queue": {"logical_block_size": "512", "max_hw_sectors_kb": "128"},
                }
            },
            metrics=[
                {"name": "elapsed_s", "unit": "s", "value": 0.10, "better": "lower"},
                {
                    "name": "nvme_write_ios",
                    "unit": "count",
                    "value": 3852,
                    "better": "lower",
                },
            ],
        )
        inv_b = invocation(
            started="2026-12-15T10:05:00Z",
            machine=MACHINE
            | {
                "device": {
                    "model": "QEMU NVMe Ctrl",
                    "size": 2**36,
                    "nvme": {"lbads": 12, "mdts": 9},
                    "queue": {
                        "logical_block_size": "4096",
                        "max_hw_sectors_kb": "2048",
                    },
                }
            },
            metrics=[
                {"name": "elapsed_s", "unit": "s", "value": 0.08, "better": "lower"},
                {
                    "name": "nvme_write_ios",
                    "unit": "count",
                    "value": 252,
                    "better": "lower",
                },
            ],
        )
        entry_a = render.parse_entry(
            entry(shape="sha256:" + "a" * 64) | {"invocations": [inv_a]}
        )
        entry_b = render.parse_entry(
            entry(shape="sha256:" + "b" * 64) | {"invocations": [inv_b]}
        )
        key = "syscall-replay/qemu-nvme-ctrl/lmcache-slice"
        tree = render.Tree(
            project="linux",
            commit="v7.3",
            series=None,
            build=render.Build(("defconfig",), "x86_64", "gcc"),
            config=None,
            recorded=None,
            records={key: entry_b},
            runs={key: (entry_a, entry_b)},
        )
        page = render.Page(tree=tree, series=None, base=None, comparisons={})
        # Include an unresolved run before baseline=1 to verify baseline does not shift,
        # and a scoped report.md to verify it stays visible on the study page.
        study = render.Study(
            slug="geometry-sweep",
            title="QEMU NVMe geometry sweep",
            summary="Compare mdts=5 vs mdts=9.",
            baseline=1,
            metrics=("nvme_write_ios", "nvme_write_ios"),
            runs=(
                render.StudyRun(
                    label="missing",
                    project="linux",
                    commit="v7.3",
                    build="defconfig/x86_64/gcc",
                    record="syscall-replay/missing",
                ),
                render.StudyRun(
                    label="mdts=5, lbs=512",
                    project="linux",
                    commit="v7.3",
                    build="defconfig/x86_64/gcc",
                    record=key,
                    shape="sha256:" + "a" * 16,
                ),
                render.StudyRun(
                    label="mdts=9, lbs=4096",
                    project="linux",
                    commit="v7.3",
                    build="defconfig/x86_64/gcc",
                    record=key,
                    shape="bbbbbbbbbbbb",
                ),
            ),
            report=(
                "---\nscope: syscall-replay\n---\n\n"
                "# Summary\n\nRaising mdts lowers write IOs.\n"
            ),
        )
        site = render.Site(
            overviews=render.overviews_of([page]),
            unapplied=(),
            footer="footer",
            dated=False,
            studies=(study,),
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            render.write_site(out, site)
            idx_html = (out / "comparisons" / "index.html").read_text("utf-8")
            self.assertIn("QEMU NVMe geometry sweep", idx_html)
            self.assertIn("2 runs", idx_html)

            study_html = (
                out / "comparisons" / "geometry-sweep" / "index.html"
            ).read_text("utf-8")
            self.assertIn("What varies across runs", study_html)
            self.assertIn("queue.logical_block_size", study_html)
            self.assertIn("Key metrics (1)", study_html)
            self.assertIn("-93.5%", study_html)
            self.assertIn("Compare with baseline", study_html)
            self.assertNotIn("../.././", study_html)
            self.assertIn("Raising mdts lowers write IOs.", study_html)
            self.assertNotIn("data-report-scope=", study_html)

            build_html = (
                out / "linux" / "v7.3" / "defconfig" / "x86_64" / "gcc" / "index.html"
            ).read_text("utf-8")
            self.assertIn("comparisons/geometry-sweep/index.html", build_html)
            self.assertIn("QEMU NVMe geometry sweep", build_html)

            root_html = (out / "index.html").read_text("utf-8")
            self.assertIn("comparisons/index.html", root_html)
            self.assertIn(">Studies<", root_html)

    def test_study_histograms(self) -> None:
        key = "syscall-replay/qemu-nvme-ctrl/slice"
        inv_a = invocation(
            started="2026-12-16T00:00:00Z",
            metrics=[
                {"name": "elapsed_s", "unit": "s", "value": 0.1, "better": "lower"}
            ],
            histograms=[
                {
                    "name": "nvme_write_size",
                    "unit": "B",
                    "buckets": [
                        {"from": 262144, "count": 100},
                        {"from": 41943040, "count": 0},
                    ],
                },
                {
                    "name": "lat",
                    "unit": "ns",
                    "buckets": [
                        {"from": -10, "to": 0, "count": 2},
                        {"from": -10, "count": 3},
                    ],
                },
            ],
        )
        inv_b = invocation(
            started="2026-12-16T00:01:00Z",
            metrics=[
                {"name": "elapsed_s", "unit": "s", "value": 0.2, "better": "lower"}
            ],
            histograms=[
                {
                    "name": "nvme_write_size",
                    "unit": "B",
                    "buckets": [{"from": 1 << (12 + i), "count": 1} for i in range(10)],
                },
                {
                    "name": "lat",
                    "unit": "<i>",
                    "buckets": [{"from": 1, "to": 2, "count": 5}],
                },
            ],
        )
        entry_a = render.parse_entry(
            entry(shape="sha256:" + "1" * 64) | {"invocations": [inv_a]}
        )
        entry_b = render.parse_entry(
            entry(shape="sha256:" + "2" * 64) | {"invocations": [inv_b]}
        )
        tree = render.Tree(
            project="linux",
            commit="v7.3",
            series=None,
            build=render.Build(("defconfig",), "x86_64", "gcc"),
            config=None,
            recorded=None,
            records={key: entry_b},
            runs={key: (entry_a, entry_b)},
        )
        page = render.Page(tree=tree, series=None, base=None, comparisons={})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            comp = root / "comparisons"
            comp.mkdir()
            (comp / "hist-study.json").write_text(
                json.dumps(
                    {
                        "title": "Histogram study",
                        "baseline": 0,
                        "histograms": [
                            " nvme_write_size ",
                            "",
                            123,
                            "nvme_write_size",
                            "lat",
                            "missing_hist",
                        ],
                        "runs": [
                            {
                                "label": "run <1>",
                                "project": "linux",
                                "commit": "v7.3",
                                "build": "defconfig/x86_64/gcc",
                                "record": key,
                                "shape": "1" * 12,
                            },
                            {
                                "label": "run 2",
                                "project": "linux",
                                "commit": "v7.3",
                                "build": "defconfig/x86_64/gcc",
                                "record": key,
                                "shape": "2" * 12,
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            studies = render.load_studies(root)
            self.assertEqual(len(studies), 1)
            self.assertEqual(
                studies[0].histograms,
                ("nvme_write_size", "nvme_write_size", "lat", "missing_hist"),
            )
            site = render.Site(
                overviews=render.overviews_of([page]),
                unapplied=(),
                footer="footer",
                dated=False,
                studies=studies,
            )
            out = root / "site"
            render.write_site(out, site)
            study_html = (out / "comparisons" / "hist-study" / "index.html").read_text(
                "utf-8"
            )
            self.assertNotIn(" style=", study_html)
            self.assertIn("<h2>Histograms (3)</h2>", study_html)
            self.assertIn("nvme_write_size (B)", study_html)
            self.assertIn("lat (ns)", study_html)
            self.assertIn("lat (&lt;i&gt;)", study_html)
            self.assertIn("run &lt;1&gt; (baseline)", study_html)
            self.assertIn('<svg class="study-hist-bar"', study_html)
            self.assertIn('data-hist-tier="1"', study_html)
            self.assertIn('<details class="cmp-details">', study_html)
            self.assertIn("<template>", study_html)
            self.assertIn('<div class="study-hist-total muted">—</div>', study_html)
            self.assertLess(
                study_html.index('<td title="-10 ns">-10 ns</td>'),
                study_html.index('<td title="[-10, 0) ns">[-10 ns, 0 ns)</td>'),
            )

    def test_device_product_and_spec_rendering(self) -> None:
        inv = render.parse_invocation(
            {
                "producer": {"name": "kdevops-ng", "version": "1"},
                "origin": "spark",
                "run": "manual",
                "started": "2026-12-17T16:59:10Z",
                "seconds": 10.0,
                "machine": {
                    "arch": "aarch64",
                    "cpu": "Cortex-X925",
                    "cpus": 20,
                    "memory": 130663657472,
                    "virtual": False,
                    "device": {
                        "model": "SAMSUNG MZALC4T0HBL1-00B07",
                        "product": "PM9E1",
                        "size": 4096805658624,
                        "firmware": "NXHB202Q",
                        "transport": "pcie",
                        "spec": {
                            "segment": "oem",
                            "seq_read_b_s": 14500000000,
                            "seq_write_b_s": 12600000000,
                            "rand_read_iops": 2000000,
                            "rand_write_iops": 2640000,
                            "url": "https://semiconductor.samsung.com/ssd/pc-ssd/pm9e1/",
                            "source_url": "https://semiconductor.samsung.com/news-events/tech-blog/samsung-pm9e1-inside-the-leading-ai-optimized-pcie-gen5-ssd/",
                        },
                    },
                    "nvme": [
                        {
                            "name": "nvme0",
                            "model": "SAMSUNG MZALC4T0HBL1-00B07",
                            "product": "PM9E1",
                            "pcie": {
                                "current_link_speed": "32.0 GT/s PCIe",
                                "current_link_width": "4",
                            },
                        }
                    ],
                },
            }
        )
        rows = dict(render.machine_rows(inv.host))
        self.assertIn(
            'SAMSUNG MZALC4T0HBL1-00B07 (<a href="https://semiconductor.samsung.com/ssd/pc-ssd/pm9e1/"'
            ' target="_blank" rel="noopener">PM9E1</a>)',
            rows["Device"],
        )
        self.assertIn(
            "rated 13.50/11.73 GiB/s seq R/W, 2.00M/2.64M rand R/W IOPS",
            rows["Device"],
        )
        self.assertIn(
            "samsung-pm9e1-inside-the-leading-ai-optimized-pcie-gen5-ssd/",
            rows["Device"],
        )
        self.assertIn("Seq write 11.73 GiB/s (12,600 MB/s)", rows["Device"])
        self.assertIn("Rand write 2,640,000 IOPS", rows["Device"])
        self.assertIn("SAMSUNG MZALC4T0HBL1-00B07 (PM9E1) (PCIe Gen5 x4", rows["NVMe"])


if __name__ == "__main__":
    unittest.main()
