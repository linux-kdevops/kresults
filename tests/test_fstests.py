# SPDX-License-Identifier: copyleft-next-0.3.1
"""Test fstests: a run's results become records validate accepts."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

import fstests
import validate

type Json = dict[str, Any]

CONFIG = (
    "#\n"
    "# Linux/x86 7.3.0 Kernel Configuration\n"
    "#\n"
    "CONFIG_CC_IS_GCC=y\n"
    "CONFIG_X86_64=y\n"
)
COMMIT = "linux/v1.2/v1.2"
VERSION = "v2026.11.01-3-gd0a4c0440000"
MACHINE = {
    "arch": "x86_64\n",
    "cpuinfo": "".join(
        f"processor\t: {cpu}\nmodel name\t: Example CPU\nflags\t\t: fpu\n\n"
        for cpu in range(2)
    ),
    "meminfo": "MemTotal:        2048 kB\nMemFree:         1024 kB\n",
    "version": f"{VERSION}\n",
}
SHAPE = "5c2e9a41d0b7" + "0" * 52
# What check writes with -R xunit: a passed test, a failed one with the
# difference from its expected output, and a skipped one with its reason.
REPORT = """<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="xfstests" failures="1" skipped="1" tests="3" time="9"
 hostname="guest" start_timestamp="2026-11-24T08:18:08+00:00">
\t<properties>
\t\t<property name="SECTION" value="nfs_v42"/>
\t</properties>
\t<testcase classname="xfstests.nfs_v42" name="generic/001" time="2">
\t</testcase>
\t<testcase classname="xfstests.nfs_v42" name="generic/002" time="5">
\t\t<failure message="- output mismatch (see 002.out.bad)" type="TestFail" />
\t\t<system-out>
<![CDATA[
a verbose log
]]>
\t\t</system-out>
\t\t<system-err>
<![CDATA[
--- tests/generic/002.out
+++ results/generic/002.out.bad
-Silence is golden
+a word
]]>
\t\t</system-err>
\t</testcase>
\t<testcase classname="xfstests.nfs_v42" name="generic/003" time="0">
\t\t<skipped message="atime related mount options have no effect on nfs" />
\t</testcase>
</testsuite>
"""
LINE = "/usr/lib/xfstests/check -R xunit -g auto"
DONE = (
    f"ExecStart={{ path=/usr/lib/xfstests/check ; argv[]={LINE} ;"
    " ignore_errors=no ; start_time=[@1795502301] ; stop_time=[@1795502310] ;"
    " pid=795 ; code=exited ; status=1 }\n"
)


class Fstests(unittest.TestCase):
    """Each test files a results directory made as a run leaves one."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / "user"
        self.tree = self.home / "linux"
        self.records = self.root / "records"
        self.results = self.root / "results" / "7.3.0"
        gitconfig = self.root / "gitconfig"
        environ = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(self.root),
        }
        self.enterContext(mock.patch.dict(os.environ, environ, clear=True))
        identity = "[user]\n\tname = User\n\temail = user@example.org\n"
        gitconfig.write_text(f"{identity}[kresults]\n\torigin = lab-a\n")
        config = self.tree / "build" / ".config"
        config.parent.mkdir(parents=True)
        config.write_text(CONFIG)
        for command in (
            ("init", "--quiet"),
            ("commit", "--quiet", "--allow-empty", "--message", "init: example"),
            ("tag", "v1.2"),
        ):
            subprocess.run(  # noqa: S603
                ["git", "-C", str(self.tree), *command],  # noqa: S607
                check=True,
                capture_output=True,
            )
        for name, text in MACHINE.items():
            self.result(f"machine/{name}", text)

    def result(self, path: str, text: str) -> None:
        """Write a file of the results directory."""
        file = self.results / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def file(self, *options: str) -> str:
        """File the results, and return what it printed to standard error."""
        argv = [f"--results={self.results}", f"--records={self.records}", *options]
        argv += ["--producer=example-ci", "--producer-version=1.0", "--run=run-1"]
        argv += ["--config=build/.config", "--configuration=nfsd"]
        with (
            contextlib.chdir(self.tree),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = fstests.main(argv)
        self.assertEqual((status, stdout.getvalue()), (0, ""))
        return stderr.getvalue()

    def read(self, path: str) -> Json:
        self.assertEqual(list(validate.check(self.records)), [])
        file = self.records / COMMIT / "fstests" / f"{path}.json"
        return json.loads(file.read_text("utf-8"))

    def test_each_test_of_a_report_is_a_record(self) -> None:
        self.result("auto/nfs_v42/result.xml", REPORT)
        self.result("auto.done", DONE)
        self.file()
        diff = (
            "- output mismatch (see 002.out.bad)\n--- tests/generic/002.out\n"
            "+++ results/generic/002.out.bad\n-Silence is golden\n+a word\n"
        )
        wanted = {
            "generic/001": ("pass", None, 2.0),
            "generic/002": ("fail", diff, 5.0),
            "generic/003": (
                "skip",
                "atime related mount options have no effect on nfs\n",
                0.0,
            ),
        }
        for test, (status, output, seconds) in wanted.items():
            with self.subTest(test=test):
                record = self.read(f"nfs_v42/{test}")
                self.assertEqual(record["subject"]["test"], test)
                (entry,) = record["entries"]
                self.assertEqual(entry["status"], status)
                self.assertEqual(entry.get("output"), output)
                self.assertEqual(entry["command"], f"check -s nfs_v42 {test}")
                self.assertEqual(entry["exit"], int(status == "fail"))
                (invocation,) = entry["invocations"]
                self.assertEqual(invocation["started"], "2026-11-24T06:38:21Z")
                self.assertEqual(invocation["seconds"], seconds)
        # Without the machine's shape, no run says what it can stand for.
        self.assertFalse((self.records / COMMIT / "fstests/nfs_v42.json").exists())
        said = self.file(f"--shape={SHAPE}")
        self.assertIn("no record: 3 of 3 tests are recorded already\n", said)
        (entry,) = self.read("nfs_v42")["entries"]
        self.assertEqual(entry["command"], "check -s nfs_v42 -g auto")
        self.assertEqual(
            (entry["status"], entry["exit"], entry["tests"]), ("fail", 1, 3)
        )
        (invocation,) = entry["invocations"]
        self.assertEqual((invocation["seconds"], invocation["line"]), (9, LINE))

    def test_a_run_of_requirements_or_one_cut_short_leaves_no_record(self) -> None:
        self.result("auto.requirements/nfs_v42/result.xml", REPORT)
        self.result("auto.requirements.done", DONE)
        self.result("quick/nfs_v42/result.xml", REPORT)
        self.assertEqual(self.file(), "")
        self.assertFalse(self.records.exists())

    def test_the_tools_the_machine_captured_follow_fstests(self) -> None:
        self.result("auto/nfs_v42/result.xml", REPORT)
        self.result("auto.done", DONE)
        captured = "mkfs.xfs\tdebian:xfsprogs 6.13.0-2\t\tmkfs.xfs version 6.13.0\n"
        self.result("machine/tools", captured)
        self.file(f"--shape={SHAPE}")
        mkfs = {"name": "mkfs.xfs", "version": "6.13.0"}
        mkfs["build"] = "debian:xfsprogs 6.13.0-2"
        for path in ("nfs_v42/generic/001", "nfs_v42"):
            with self.subTest(path=path):
                (entry,) = self.read(path)["entries"]
                fstests_ = {"name": "fstests", "version": "", "build": VERSION}
                self.assertEqual(entry["tools"], [fstests_, mkfs])

    def test_one_test_run_alone_is_no_whole_run(self) -> None:
        self.result("generic-001/nfs_v42/result.xml", REPORT)
        self.result("generic-001.done", DONE.replace(" -g auto", " generic/001"))
        self.file(f"--shape={SHAPE}")
        self.read("nfs_v42/generic/001")
        self.assertFalse((self.records / COMMIT / "fstests/nfs_v42.json").exists())


if __name__ == "__main__":
    unittest.main()
