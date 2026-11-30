# SPDX-License-Identifier: copyleft-next-0.3.1
"""Test changed and commit: the directories a filing changed, each a commit."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

import changed
import commit

BASE = "linux/v1.2/v1.2-1-gabcdef012345"
SERIES = "linux/2026/11/15/20261115-fix-v1-0-0123456789ab@example.org"
APPLIED = f"{SERIES}/v1.2-3-g0123456789ab"
SUBJECT = "[PATCH v2 0/2] block: fix a thing that " + "was long " * 8 + "broken"


class CommitTest(unittest.TestCase):
    """Each test files into a tree of records and reads what the two print."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.records = self.root / "records"
        gitconfig = self.root / "gitconfig"
        gitconfig.write_text(
            "[user]\n\tname = User\n\temail = user@example.org\n"
            "[init]\n\tdefaultBranch = main\n"
        )
        environ = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.enterContext(mock.patch.dict(os.environ, environ, clear=True))
        self.records.mkdir()
        self.git("init", "--quiet")
        self.file("README", "records\n")
        self.git("add", "README")
        self.git("commit", "--quiet", "--message", "records: start")

    def git(self, *command: str) -> str:
        done = subprocess.run(  # noqa: S603
            ["git", "-C", str(self.records), *command],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()

    def file(self, path: str, text: str = "{}\n") -> None:
        """Write a file of the tree of records."""
        file = self.records / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def series(self) -> None:
        """Write a series that was fetched, applied and built."""
        self.file(f"{SERIES}/series.json", json.dumps({"subject": SUBJECT}))
        self.file(f"{SERIES}/b4/cover.mbx", "From: a\n")
        self.file(f"{APPLIED}/series.json", json.dumps({"base_name": "v1.2-1-gabc"}))
        self.file(f"{APPLIED}/make/all.json")

    def run_on(self, module: ModuleType, *options: str) -> tuple[int, str, str]:
        """Run a subcommand on the records: its status, then what it printed."""
        with (
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status: int = module.main([f"--records={self.records}", *options])
        return status, stdout.getvalue(), stderr.getvalue()

    def changed(self, since: int = 0) -> list[str]:
        """Return the lines changed prints."""
        status, stdout, _ = self.run_on(changed, f"--since={since}")
        self.assertEqual(status, 0)
        return stdout.splitlines()

    def test_a_base_comes_before_a_series(self) -> None:
        self.series()
        self.file(f"{BASE}/make/all.json")
        wanted = [f"changed={BASE}", f"changed={SERIES}"]
        self.assertEqual(self.changed(), [*wanted, "changes=2"])

    def test_a_series_only_fetched_is_left_out(self) -> None:
        self.file(f"{SERIES}/series.json", json.dumps({"subject": SUBJECT}))
        self.file(f"{SERIES}/b4/cover.mbx", "From: a\n")
        self.assertEqual(self.changed(), ["changes=0"])

    def test_a_file_older_than_since_or_not_finished_is_no_change(self) -> None:
        self.file(f"{BASE}/make/all.json")
        os.utime(self.records / BASE / "make" / "all.json", (100, 100))
        self.file(f"{APPLIED}/make/.all.json.abcdefgh.tmp")
        self.assertEqual(self.changed(since=200), ["changes=0"])
        # A time as a record writes it is the same as its seconds.
        status, stdout, _ = self.run_on(changed, "--since=1970-01-01T00:03:20Z")
        self.assertEqual((status, stdout), (0, "changes=0\n"))
        self.assertEqual(self.changed(since=100), [f"changed={BASE}", "changes=1"])

    def test_a_tree_that_is_no_repository(self) -> None:
        status, stdout, stderr = self.run_on(changed, "--since=0", "--records=/dev")
        self.assertEqual((status, stdout), (1, ""))
        self.assertEqual(stderr, "no list: /dev is no Git repository\n")

    def test_a_base_is_committed_under_its_name(self) -> None:
        self.file(f"{BASE}/make/all.json")
        self.file(f"{BASE}/make/.all.json.abcdefgh.tmp")
        self.file("linux/v1.2/other/make/all.json")
        status, stdout, _ = self.run_on(commit, f"--path={BASE}", "--ran=the build")
        head = self.git("rev-parse", "HEAD")
        self.assertEqual((status, stdout), (0, f"committed={head}\n"))
        body = self.git("log", "-1", "--format=%B")
        wanted = "linux: v1.2-1-gabcdef012345: make all\n\nRan the build.\n\n"
        self.assertEqual(body, wanted + "Signed-off-by: User <user@example.org>")
        files = self.git("show", "--format=", "--name-only").splitlines()
        self.assertEqual(files, [f"{BASE}/make/all.json"])
        status, stdout, _ = self.run_on(commit, f"--path={BASE}", "--ran=the build")
        self.assertEqual((status, stdout), (0, "committed=no\n"))

    def test_a_commit_of_jobs_names_them_and_of_a_build_does_not(self) -> None:
        self.file(f"{BASE}/fio/drive/atomic-write.json")
        self.file(f"{BASE}/fio/drive/atomic-verify.json")
        self.run_on(commit, f"--path={BASE}", "--ran=fio")
        title = self.git("log", "-1", "--format=%s")
        self.assertEqual(
            title, "linux: v1.2-1-gabcdef012345: fio atomic-verify, atomic-write"
        )
        self.file(f"{BASE}/make/all.json")
        self.file(f"{BASE}/series.json")
        self.run_on(commit, f"--path={BASE}", "--ran=the build")
        self.assertEqual(
            self.git("log", "-1", "--format=%s"), "linux: v1.2-1-gabcdef012345"
        )

    def test_a_commit_git_refuses_says_why(self) -> None:
        self.file(f"{BASE}/make/all.json")
        hook = self.records / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho refused >&2\nexit 1\n")
        hook.chmod(0o755)
        status, stdout, stderr = self.run_on(commit, f"--path={BASE}", "--ran=it")
        self.assertEqual((status, stdout), (1, ""))
        self.assertEqual(stderr, "no commit: git commit: refused\n")

    def test_a_series_is_committed_under_its_subject(self) -> None:
        self.series()
        status, _, _ = self.run_on(commit, f"--path={SERIES}", "--ran=blktests nvme")
        self.assertEqual(status, 0)
        title, _, body = self.git("log", "-1", "--format=%B").partition("\n\n")
        cut = "linux: block: fix a thing that " + "was long " * 4 + "was"
        self.assertEqual(title, cut)
        wanted = [SUBJECT, f"<{SERIES.rpartition('/')[2]}>"]
        wanted += ["Applied as v1.2-3-g0123456789ab on v1.2-1-gabc."]
        wanted += ["Ran blktests nvme."]
        self.assertEqual(body.split("\n\n")[:4], wanted)

    def test_a_commit_moved_into_its_series_leaves_no_copy(self) -> None:
        filed = f"linux/v1.2/{APPLIED.rpartition('/')[2]}"
        other = "linux/v1.2/v1.2-9-gfedcba987654/make/all.json"
        self.file(f"{filed}/fio/drive/atomic-write.json")
        self.file(other)
        self.git("add", "linux")
        self.git("commit", "--quiet", "--message", "linux: filed")
        self.series()
        (self.records / filed / "fio").rename(self.records / APPLIED / "fio")
        (self.records / filed).rmdir()
        (self.records / other).unlink()
        status, _, _ = self.run_on(commit, f"--path={SERIES}", "--ran=fio")
        self.assertEqual(status, 0)
        files = self.git("ls-files", "linux").splitlines()
        self.assertNotIn(f"{filed}/fio/drive/atomic-write.json", files)
        self.assertIn(f"{APPLIED}/fio/drive/atomic-write.json", files)
        # A directory gone that holds no commit of the series is not its to commit.
        self.assertIn(other, files)

    def test_a_commit_moved_under_its_day_leaves_no_copy(self) -> None:
        dated = "linux/2026/11/24/v1.2-3-g0123456789ab"
        self.file("linux/v1.2/v1.2-3-g0123456789ab/make/all.json")
        self.git("add", "linux")
        self.git("commit", "--quiet", "--message", "linux: filed")
        (self.records / dated).parent.mkdir(parents=True)
        (self.records / "linux/v1.2/v1.2-3-g0123456789ab").rename(self.records / dated)
        status, _, _ = self.run_on(commit, f"--path={dated}", "--ran=fio")
        self.assertEqual(status, 0)
        renamed = self.git("show", "--format=", "--name-status", "-M").split()
        self.assertEqual(renamed[0], "R100")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_a_path_that_names_no_directory(self) -> None:
        status, stdout, stderr = self.run_on(commit, "--path=.git", "--ran=x")
        self.assertEqual((status, stdout), (1, ""))
        self.assertEqual(stderr, "no commit: --path .git names no record directory\n")


if __name__ == "__main__":
    unittest.main()
