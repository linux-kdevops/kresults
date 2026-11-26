# SPDX-License-Identifier: copyleft-next-0.3.1
"""Test pynfs: a run's results become records validate accepts."""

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

import pynfs
import record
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
VERSION = "e315fb8a1b2c"
MACHINE = {
    "arch": "x86_64\n",
    "cpuinfo": "".join(
        f"processor\t: {cpu}\nmodel name\t: Example CPU\nflags\t\t: fpu\n\n"
        for cpu in range(2)
    ),
    "meminfo": "MemTotal:        2048 kB\nMemFree:         1024 kB\n",
    "version": f"{VERSION}\n",
}
STARS = "*" * 50
# What pynfs prints of a test whose dependency did not pass, wrapped.
OMITTED = (
    "OMIT\n           Dependency DELEG3 st_delegation.testReadDeleg3 had status\n"
    "           WARNING.\n"
)
SHAPE = "5c2e9a41d0b7" + "0" * 52
# What testserver.py prints as it ends, after what its tests printed.
STDOUT = (
    "open_file res:  COMPOUND4res(status=NFS4_OK)\n"
    f"{STARS}\n"
    "EID1     st_exchange_id.testSupported                             : PASS\n"
    "EID2     st_exchange_id.testNoImplId                              : FAILURE\n"
    "           EXCHANGE_ID should return NFS4_OK, instead got\n"
    "           NFS4ERR_INVAL\n"
    "XATT1    st_xattr.testGetMissingAttr                              : UNSUPPORTED\n"
    "           Server does not support xattrs\n"
    "DELEG3   st_delegation.testReadDeleg3                             : WARNING\n"
    "           Could not get a read delegation\n"
    "DELEG4   st_delegation.testCloseDeleg                             : OMIT\n"
    "           Dependency DELEG3 st_delegation.testReadDeleg3 had status\n"
    "           WARNING.\n"
    f"{STARS}\n"
    "Command line asked for 5 of 6 tests\n"
    "Of those: 0 Skipped, 1 Failed, 2 Warned, 2 Passed\n"
)
REPORT: Json = {
    "tests": 6,
    "failures": 1,
    "skipped": 1,
    "name": "all",
    "testcase": [
        {"code": "EID1", "name": "testSupported", "classname": "st_exchange_id"}
        | {"time": "0.25"},
        {"code": "EID2", "name": "testNoImplId", "classname": "st_exchange_id"}
        | {"time": "0.5"}
        | {"failure": {"message": "EXCHANGE_ID should return NFS4_OK", "err": "Tb\n"}},
        {"code": "XATT1", "name": "testGetMissingAttr", "classname": "st_xattr"}
        | {"time": "0.01"},
        {"code": "DELEG3", "name": "testReadDeleg3", "classname": "st_delegation"}
        | {"time": "1.0"},
        {"code": "DELEG4", "name": "testCloseDeleg", "classname": "st_delegation"}
        | {"time": "0", "skipped": 1},
        # Asked for, and the output does not name it.
        {"code": "LOST1", "name": "testLost", "classname": "st_lost", "time": "0"},
        # Not asked for.
        {"code": "CB1", "name": "testCb", "classname": "st_callback", "time": "0"}
        | {"skipped": 1},
    ],
}
LINE = (
    "/usr/lib/pynfs/nfs4.1/testserver.py --json=/run/pynfs/4.1.json --maketree"
    " --uid=0 --gid=0 localhost:/export/pynfs all deleg xattr"
)
DONE = (
    f"ExecStart={{ path=/usr/lib/pynfs/nfs4.1/testserver.py ; argv[]={LINE} ;"
    " ignore_errors=no ; start_time=[@1795502301] ; stop_time=[@1795502903] ;"
    " pid=795 ; code=exited ; status=0 }\n"
)


class Pynfs(unittest.TestCase):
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
            status = pynfs.main(argv)
        self.assertEqual((status, stdout.getvalue()), (0, ""))
        return stderr.getvalue()

    def read(self, code: str) -> Json:
        self.assertEqual(list(validate.check(self.records)), [])
        file = self.records / COMMIT / "pynfs" / "nfs4.1" / f"{code}.json"
        return json.loads(file.read_text("utf-8"))

    def run_of_five(self) -> None:
        self.result("4.1.json", json.dumps(REPORT))
        self.result("4.1.stdout", STDOUT)
        self.result("4.1.done", DONE)

    def test_each_test_the_output_names_is_a_record(self) -> None:
        self.run_of_five()
        said = self.file()
        self.assertIn("no record: 1 of 7 tests did not run\n", said)
        self.assertIn("no record: 1 of 7 tests have no outcome in the output\n", said)
        wanted = {
            "EID1": ("pass", None, 0.25),
            "EID2": ("fail", "EXCHANGE_ID should return NFS4_OK\nTb\n", 0.5),
            "XATT1": (
                "skip",
                "UNSUPPORTED\n           Server does not support xattrs\n",
                0.01,
            ),
            "DELEG3": (
                "pass",
                "WARNING\n           Could not get a read delegation\n",
                1.0,
            ),
            "DELEG4": (
                "skip",
                OMITTED,
                0.0,
            ),
        }
        for code, (status, output, seconds) in wanted.items():
            with self.subTest(code=code):
                record = self.read(code)
                self.assertEqual(record["subject"]["test"], code)
                (entry,) = record["entries"]
                self.assertEqual(entry["status"], status)
                self.assertEqual(entry.get("output"), output)
                self.assertEqual(entry["command"], f"testserver.py {code}")
                self.assertEqual(entry["exit"], 0)
                (tool,) = entry["tools"]
                self.assertEqual((tool["name"], tool["build"]), ("pynfs", VERSION))
                (invocation,) = entry["invocations"]
                # The run's start: pynfs dates no test.
                self.assertEqual(invocation["started"], "2026-11-24T06:38:21Z")
                self.assertEqual(invocation["seconds"], seconds)
        for code in ("LOST1", "CB1"):
            file = self.records / COMMIT / "pynfs" / "nfs4.1" / f"{code}.json"
            self.assertFalse(file.exists())

    def test_a_run_filed_again_adds_nothing(self) -> None:
        self.run_of_five()
        self.file()
        said = self.file()
        self.assertIn("no record: 5 of 7 tests are recorded already\n", said)
        (entry,) = self.read("EID1")["entries"]
        self.assertEqual(len(entry["invocations"]), 1)

    def test_a_run_that_did_not_end_leaves_no_record(self) -> None:
        self.result("4.1.json", json.dumps(REPORT))
        self.result("4.1.stdout", STDOUT)
        self.assertEqual(self.file(), "")
        self.assertFalse(self.records.exists())

    def ask(self, *options: str) -> tuple[int, str]:
        """Search the records from the tree: the status, and what it printed."""
        argv = [f"--records={self.records}", "--config=build/.config", *options]
        with (
            contextlib.chdir(self.tree),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            status = pynfs.main(argv)
        return status, stdout.getvalue()

    def qemu(self) -> Path:
        """Return a QEMU of no package, as one built from its tree."""
        fakes = self.root / "bin"
        fakes.mkdir(exist_ok=True)
        said = "QEMU emulator version 10.1.50 (v10.1.0-12-g0123456789ab)"
        scripts = {"qemu-system-x86_64": f"echo '{said}'", "dpkg-query": "exit 1"}
        for name, script in scripts.items():
            (fakes / name).write_text(f"#!/bin/sh\n{script}\n")
            (fakes / name).chmod(0o755)
        release = self.root / "os-release"
        release.write_text("ID=debian\n")
        self.enterContext(mock.patch.object(record, "OS_RELEASE", release))
        path = f"{fakes}{os.pathsep}{os.environ['PATH']}"
        self.enterContext(mock.patch.dict(os.environ, {"PATH": path}))
        return fakes / "qemu-system-x86_64"

    def test_a_whole_run_is_a_record_a_base_is_found_by(self) -> None:
        self.run_of_five()
        qemu = self.qemu()
        search = (f"--shape={SHAPE}", f"--pynfs={VERSION}", f"--qemu={qemu}")
        self.assertEqual(self.ask("--find=nfs4.1", *search), (0, "found=no\n"))
        # Without the machine's shape, no run says what it can stand for.
        self.file(f"--qemu={qemu}")
        run = self.records / COMMIT / "pynfs" / "nfs4.1.json"
        self.assertFalse(run.exists())
        self.file(f"--qemu={qemu}", f"--shape={SHAPE}")
        self.assertEqual(list(validate.check(self.records)), [])
        (entry,) = json.loads(run.read_text())["entries"]
        self.assertEqual(entry["command"], "testserver.py all deleg xattr")
        self.assertEqual(
            (entry["status"], entry["exit"], entry["tests"]), ("pass", 0, 5)
        )
        (invocation,) = entry["invocations"]
        self.assertEqual((invocation["seconds"], invocation["line"]), (602, LINE))
        facts = (
            f"found=yes\nrecord={run}\nrun=run-1\nstarted=2026-11-24T06:38:21Z\n"
            "status=pass\ntests=5\n"
        )
        self.assertEqual(self.ask("--find=nfs4.1", *search), (0, facts))
        other = (f"--shape={'0' * 64}", f"--pynfs={VERSION}", f"--qemu={qemu}")
        self.assertEqual(self.ask("--find=nfs4.1", *other), (0, "found=no\n"))
        self.assertEqual(self.ask("--find=nfs4.0", *search), (0, "found=no\n"))

    def test_a_base_is_found_with_the_tools_its_machine_captured(self) -> None:
        self.run_of_five()
        self.result("machine/tools", "rpcinfo\tdebian:rpcbind 1.2.7-1\t\t\n")
        qemu = self.qemu()
        self.file(f"--qemu={qemu}", f"--shape={SHAPE}")
        run = self.records / COMMIT / "pynfs" / "nfs4.1.json"
        (entry,) = json.loads(run.read_text())["entries"]
        rpcinfo = {"name": "rpcinfo", "version": "", "build": "debian:rpcbind 1.2.7-1"}
        names = [tool["name"] for tool in entry["tools"]]
        self.assertEqual(names, ["pynfs", "rpcinfo", "qemu"])
        self.assertEqual(entry["tools"][1], rpcinfo)
        search = (f"--shape={SHAPE}", f"--qemu={qemu}")
        status, said = self.ask("--find=nfs4.1", f"--pynfs={VERSION}", *search)
        self.assertEqual((status, said.partition("\n")[0]), (0, "found=yes"))
        other = self.ask("--find=nfs4.1", "--pynfs=0123456789ab", *search)
        self.assertEqual(other, (0, "found=no\n"))

    def test_one_test_run_alone_adds_a_run_of_it(self) -> None:
        self.run_of_five()
        self.file(f"--shape={SHAPE}")
        first: list[Json] = REPORT["testcase"][:1]
        report = REPORT | {"testcase": first}
        self.result("4.1-EID1.json", json.dumps(report))
        self.result("4.1-EID1.stdout", "\n".join([*STDOUT.splitlines()[:3], STARS, ""]))
        self.result("4.1-EID1.done", DONE.replace("1795502301", "1795509999"))
        self.file(f"--shape={SHAPE}")
        (entry,) = self.read("EID1")["entries"]
        self.assertEqual(len(entry["invocations"]), 2)
        # One test is no whole run.
        run = self.records / COMMIT / "pynfs" / "nfs4.1.json"
        (whole,) = json.loads(run.read_text())["entries"]
        self.assertEqual(len(whole["invocations"]), 1)

    def test_the_records_say_what_a_series_turned(self) -> None:
        self.run_of_five()
        self.file()
        self.assertEqual(self.ask("--turned=nfs4.1")[0], 1)
        git = ["git", "-C", str(self.tree)]
        message = ["--message", "nfsd: a change"]
        subprocess.run(  # noqa: S603
            [*git, "commit", "--quiet", "--allow-empty", *message], check=True
        )
        describe = ["describe", "--tags", "--match", "v[0-9]*", "--abbrev=12"]
        name = subprocess.run(  # noqa: S603
            [*git, *describe], check=True, capture_output=True, text=True
        ).stdout.strip()
        directory = self.records / "linux" / "2026" / "11" / "24" / name
        directory.mkdir(parents=True)
        series = {"commits": [{"subject": "nfsd: a change"}], "base_name": "v1.2"}
        (directory / "series.json").write_text(json.dumps(series))
        # On the series EID1 fails where the base passed, and EID2 passes.
        mine = STDOUT.replace(": PASS", ": TURN").replace(": FAILURE", ": PASS")
        mine = mine.replace(": TURN", ": FAILURE")
        cases: list[Json] = [dict(case) for case in REPORT["testcase"]]
        cases[0]["failure"] = cases[1].pop("failure")
        self.result("4.1.json", json.dumps(REPORT | {"testcase": cases}))
        self.result("4.1.stdout", mine)
        self.result("4.1.done", DONE.replace("1795502301", "1795509999"))
        self.file()
        turned = "fixed=EID2\nintroduced=EID1\n"
        self.assertEqual(self.ask("--turned=nfs4.1"), (0, turned))
        # A run whose machine captured a tool the base's did not is set
        # against the base all the same, and a line names the tool.
        self.result("machine/tools", "rpcinfo\tdebian:rpcbind 1.2.7-1\t\t\n")
        self.file()
        differ = "tools_differ=rpcinfo (debian:rpcbind 1.2.7-1) in the series only\n"
        self.assertEqual(self.ask("--turned=nfs4.1"), (0, turned + differ))


if __name__ == "__main__":
    unittest.main()
