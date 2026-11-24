# SPDX-License-Identifier: copyleft-next-0.3.1
"""Test find: the records say whether they hold the run a tree would repeat."""

import contextlib
import hashlib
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

import find
import krecord
import record

type Json = dict[str, Any]

CONFIG = "#\n# Linux/x86 7.3.0 Kernel Configuration\n#\nCONFIG_X86_64=y\n"
SPARSE = {"name": "sparse", "version": "0.6.4", "build": "debian:sparse 0.6.4-4"}
GCC = {"name": "gcc", "version": "14.2.0", "build": "debian:gcc-14 14.2.0-19"}
COMMAND = "make -s C=2 init/main.o"
RECORD = "sparse/init/main.o.json"


def on_path(name: str) -> Json:
    """Return a tool as its name alone tells it: no host has the same builds."""
    return {"name": name, "version": "1.0", "build": f"example:{name} 1.0-1"}


def invocation(started: str, run: str) -> Json:
    machine = {"arch": "x86_64", "cpu": "Example CPU", "cpus": 2, "memory": 2**31}
    producer = {"name": "example-ci", "version": "1.0"}
    return {
        "producer": producer,
        "origin": "lab-a",
        "run": run,
        "started": started,
        "seconds": 3,
        "machine": machine,
    }


class FindTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.tree = self.root / "linux"
        self.records = self.root / "records"
        gitconfig = self.root / "gitconfig"
        gitconfig.write_text("[user]\n\tname = User\n\temail = user@example.org\n")
        environ = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(self.root),
        }
        self.enterContext(mock.patch.dict(os.environ, environ, clear=True))
        self.tree.mkdir()
        (self.tree / "file").write_text("")
        self.git("init", "--quiet")
        self.git("add", "file")
        self.git("commit", "--quiet", "--message", "init: example")
        self.git("tag", "v1.2")
        self.commit = self.git("rev-parse", "HEAD").strip()
        self.config = self.tree / "build" / ".config"
        self.config.parent.mkdir()
        self.config.write_text(CONFIG)
        digest = hashlib.sha256(CONFIG.encode()).hexdigest()
        self.entry: Json = {
            "tools": [SPARSE, GCC],
            "command": COMMAND,
            "env": {"ARCH": "x86_64"},
            "build": {"configuration": ["tinyconfig"], "arch": "x86_64"},
            "config": f"sha256:{digest}",
            "status": "fail",
            "exit": 2,
            "output": "init/main.c:15:2: warning: symbol 'x' was not declared\n",
            "invocations": [
                invocation("2026-11-17T18:00:00Z", "run-1"),
                invocation("2026-11-18T18:00:00Z", "run-2"),
            ],
        }
        self.file = self.records / "linux" / "v1.2" / "v1.2" / RECORD

    def git(self, *command: str) -> str:
        return subprocess.run(  # noqa: S603
            ["git", "-C", str(self.tree), *command],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def filed(self, *entries: Json) -> None:
        subject = {"project": "linux", "commit": self.commit, "file": "init/main.o"}
        record = {"schema": 2, "subject": subject, "entries": list(entries)}
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(record))

    def find(self, *options: str) -> tuple[int, str, str]:
        argv = ["find", f"--records={self.records}", f"--record={RECORD}"]
        argv += ["--config=build/.config", f"--tool=sparse={SPARSE['build']}"]
        argv += [f"--tool=gcc={GCC['build']}", *options]
        with (
            contextlib.chdir(self.tree),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = krecord.main(argv)
        return status, stdout.getvalue(), stderr.getvalue()

    def test_none_filed(self) -> None:
        self.assertEqual(self.find(), (0, "found=no\n", ""))

    def test_the_latest_run_that_is_the_same(self) -> None:
        self.filed(self.entry)
        facts = (
            f"found=yes\nrecord={self.file}\nrun=run-2\n"
            "started=2026-11-18T18:00:00Z\nstatus=fail\nexit=2\n"
        )
        self.assertEqual(self.find(), (0, facts, ""))
        command = f"--command={COMMAND}"
        self.assertEqual(self.find(command, "--env=ARCH=x86_64")[1], facts)

    def test_another_run_is_not_the_same(self) -> None:
        self.filed(self.entry)
        (self.tree / "other").write_text(CONFIG + "CONFIG_SMP=y\n")
        for options in (
            ["--config=other"],
            ["--tool=sparse=debian:sparse 0.6.5-1"],
            # A compiler the entry did not run with.
            ["--tool=clang=debian:clang-19 19.1.7-3"],
            ["--command=make -s C=2 init/version.o"],
            ["--env=ARCH=x86_64", "--env=LLVM=1"],
        ):
            with self.subTest(options=options):
                self.assertEqual(self.find(*options)[1], "found=no\n")
        # A run that did not finish stands for none, nor one that did not run.
        for status in ("error", "skip"):
            with self.subTest(status=status):
                self.filed(self.entry | {"status": status})
                self.assertEqual(self.find()[1], "found=no\n")

    def test_a_tree_with_changes_has_none(self) -> None:
        self.filed(self.entry)
        (self.tree / "file").write_text("changed\n")
        self.assertEqual(self.find()[1], "found=no\n")

    def test_what_cannot_be_searched(self) -> None:
        self.assertEqual(
            self.find("--config=none"), (1, "", "no search: none does not exist\n")
        )
        status, _, stderr = self.find("--tool=nothing-on-path")
        self.assertEqual(
            (status, stderr), (1, "no search: nothing-on-path is not on PATH\n")
        )
        status, _, stderr = self.find("--env=ARCH")
        self.assertEqual((status, stderr), (1, "no search: --env takes NAME=VALUE\n"))
        self.assertEqual(find.builds_of(["sparse=v0.6.4"]), {"sparse": "v0.6.4"})

    def name_tools(self) -> None:
        """Name each tool by its name alone: what is on PATH is the host's."""
        for module in (record, find):
            self.enterContext(mock.patch.object(module, "tool", on_path))

    def as_run(self, *options: str) -> tuple[int, str, str]:
        argv = ["find", f"--records={self.records}", "--command=make C=2 {file}"]
        argv += ["--file=init/main.o", "--output=sparse/{file}.json", *options]
        with (
            contextlib.chdir(self.tree),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = krecord.main(argv)
        return status, stdout.getvalue(), stderr.getvalue()

    def test_a_run_asked_for_as_run_files_it(self) -> None:
        """The tools are those on PATH, and the compiler the .config names."""
        self.name_tools()
        build = ("--config=build/.config", "--configuration=tinyconfig")
        self.assertEqual(self.as_run(*build), (0, "found=no\n", ""))
        tools = [on_path("make"), on_path("gcc")]
        entry: Json = self.entry | {"tools": tools, "env": {}}
        self.filed(entry | {"command": "make C=2 init/main.o"})
        self.assertEqual(self.as_run(*build)[1].partition("\n")[0], "found=yes")
        # An option of the run that the search has no use for changes nothing.
        skip = ("--skip=C=2 specified", "--skip=No rule to make target")
        self.assertEqual(self.as_run(*build, *skip), self.as_run(*build))
        # A variable commands.json lists for make, set, is another run's.
        with mock.patch.dict(os.environ, {"LLVM": "1"}):
            self.assertEqual(self.as_run(*build)[1], "found=no\n")
        # So is another tool, and a record of no build.
        self.assertEqual(self.as_run(*build, "--tool=git")[1], "found=no\n")
        self.assertEqual(self.as_run()[1], "found=no\n")
        with self.assertRaises(SystemExit):
            self.as_run("--env=ARCH=x86_64")

    def test_a_record_of_a_range_lies_under_its_last_commit(self) -> None:
        self.name_tools()
        (self.tree / "file").write_text("changed\n")
        self.git("commit", "--quiet", "--all", "--message", "file: change")
        tip = self.git("rev-parse", "HEAD").strip()
        argv = ["find", f"--records={self.records}", "--range=v1.2.."]
        argv += ["--command=git log {range}", "--output=log.json"]
        name = f"v1.2-1-g{tip[:12]}"
        file = self.records / "linux" / "v1.2" / name / "log.json"
        subject = {"project": "linux", "commit": tip, "range": f"{self.commit}..{tip}"}
        entry = {key: self.entry[key] for key in ("status", "exit", "invocations")}
        entry |= {"tools": [on_path("git")], "env": {}}
        entry |= {"command": f"git log {self.commit}..{tip}"}
        file.parent.mkdir(parents=True)
        file.write_text(
            json.dumps({"schema": 2, "subject": subject, "entries": [entry]})
        )
        with (
            contextlib.chdir(self.tree),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            self.assertEqual(krecord.main(argv), 0)
        self.assertEqual(stdout.getvalue().partition("\n")[0], "found=yes")


if __name__ == "__main__":
    unittest.main()
