# SPDX-License-Identifier: copyleft-next-0.3.1
"""Test message: what the index stages is named as one series, or one commit."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

import message
import test_validate

type Files = test_validate.Files

MESSAGE_ID = "20261114-bug-nvme-mpath-set-live-srcu-v3-0-d84651de6334@linux.dev"
SERIES = f"linux/2026/11/15/{MESSAGE_ID}"
TIP = f"{SERIES}/v7.4-rc2-472-gc05380122469"
BASE = "linux/v7.4/v7.4-rc2-470-g7e1392a42ea2"
BRANCH = "linux/2026/09/29/v7.3-rc5-135-gc8c68c8ed043"
SUBJECT = "[PATCH v3 0/2] nvme-multipath: requeue work fixes"
# The series' directory under its project, a character past message.WIDTH.
NAMED = f"linux: 2026/11/15/{MESSAGE_ID.partition('@')[0]}"
# The message of TIP and BASE staged together.
WHOLE = (
    "linux: 2026/11/15/20261114-bug-nvme-mpath-set-live-srcu-v3-0-d84651de633\n"
    "\n"
    f"{SUBJECT}\n"
    f"<{MESSAGE_ID}>\n"
    "\n"
    "Applied as v7.4-rc2-472-gc05380122469 on v7.4-rc2-470-g7e1392a42ea2.\n"
    "With the base v7.4-rc2-470-g7e1392a42ea2.\n"
)


def came(base: str, *, commits: bool = True) -> test_validate.Json:
    """Return a commit's series.json on a base, which lists commits or none."""
    sha = test_validate.TIP if commits else test_validate.BASE
    listed = (sha,) if commits else ()
    return test_validate.series(sha, "", *listed) | {"base_name": base}


def records_of(*names: str) -> Files:
    """Return the files of each directory named: a series, or a commit."""
    files: Files = {
        f"{SERIES}/series.json": {"message_id": MESSAGE_ID, "subject": SUBJECT},
        f"{SERIES}/b4/shazam.json": {"entries": []},
        f"{TIP}/series.json": came("v7.4-rc2-470-g7e1392a42ea2"),
        f"{TIP}/checkpatch.pl.json": {"entries": []},
        f"{BASE}/series.json": came(BASE.rpartition("/")[2], commits=False),
        f"{BASE}/b/x86_64/gcc/make/all.json": {"entries": []},
        f"{BRANCH}/series.json": came("v7.3-rc5-132-ge680312dd399"),
        ".github/README.md": "The records.\n",
    }
    return {path: data for path, data in files.items() if path.startswith(names)}


@unittest.skipUnless(shutil.which("git"), "message reads the index with git")
class MessageTest(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.records = root / "records"
        gitconfig = root / "gitconfig"
        gitconfig.write_text(
            "[user]\n\tname = User\n\temail = user@example.org\n"
            "[init]\n\tdefaultBranch = records\n"
        )
        environ = {
            "PATH": os.environ["PATH"],
            "HOME": str(root),
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(root),
        }
        self.enterContext(mock.patch.dict(os.environ, environ, clear=True))
        self.records.mkdir()
        self.git("init", "--quiet")

    def git(self, *command: str, given: str | None = None) -> str:
        done = subprocess.run(  # noqa: S603
            ["git", "-C", str(self.records), *command],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
            input=given,
        )
        return done.stdout

    def stage(self, files: Files) -> None:
        """Write files into the records and stage them."""
        for path, data in files.items():
            file = self.records / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(data if isinstance(data, str) else json.dumps(data))
            self.git("add", "--", path)

    def message(self, status: int = 0, records: Path | None = None) -> str:
        """Return what message printed, or what it said when it failed."""
        given = ["--records", str(records or self.records)]
        with (
            contextlib.redirect_stdout(io.StringIO()) as printed,
            contextlib.redirect_stderr(io.StringIO()) as said,
        ):
            self.assertEqual(message.main(given), status)
        self.assertEqual(said.getvalue() == "", status == 0)
        return printed.getvalue() or said.getvalue()

    def test_a_series_and_its_base(self) -> None:
        self.stage(records_of(SERIES, BASE))
        self.assertEqual(self.message(), WHOLE)

    def test_a_series_with_no_commit(self) -> None:
        self.stage(records_of(f"{SERIES}/b4"))
        wanted = WHOLE.partition("\n\nApplied")[0].replace(f"{SUBJECT}\n", "")
        self.assertEqual(self.message(), f"{wanted}\n")

    def test_a_commit_of_a_series_committed_before(self) -> None:
        self.stage(records_of(SERIES, BASE))
        self.git("commit", "--quiet", "--message", "first")
        self.stage({f"{TIP}/b/x86_64/gcc/make/all.json": {"entries": [{}]}})
        lines = WHOLE.splitlines(keepends=True)
        self.assertEqual(self.message(), "".join(lines[:-1]))

    def test_a_series_applied_twice(self) -> None:
        again = f"{SERIES}/v7.5-rc1-2-g0123456789ab"
        self.stage(records_of(SERIES) | {f"{again}/series.json": came("v7.5-rc1")})
        said = self.message().splitlines()
        self.assertEqual(
            said[-2:],
            [
                "Applied as v7.4-rc2-472-gc05380122469 on v7.4-rc2-470-g7e1392a42ea2.",
                "Applied as v7.5-rc1-2-g0123456789ab on v7.5-rc1.",
            ],
        )

    def test_a_series_beside_another_commit(self) -> None:
        self.stage(records_of(SERIES, BRANCH))
        said = self.message().splitlines()
        self.assertEqual(said[-1], "With v7.3-rc5-135-gc8c68c8ed043.")

    def test_one_commit(self) -> None:
        for directory, wanted in (
            (BASE, "linux: v7.4/v7.4-rc2-470-g7e1392a42ea2\n"),
            (
                BRANCH,
                (
                    "linux: 2026/09/29/v7.3-rc5-135-gc8c68c8ed043\n\n"
                    "Its base is v7.3-rc5-132-ge680312dd399.\n"
                ),
            ),
        ):
            with self.subTest(directory=directory):
                self.git("reset", "--quiet")
                self.stage(records_of(directory))
                self.assertEqual(self.message(), wanted)

    def test_a_long_message_id(self) -> None:
        long = f"{60 * 'x'}@example.org"
        self.stage({f"linux/2026/11/15/{long}/b4/mbox.json": {"entries": []}})
        subject = f"linux: 2026/11/15/{60 * 'x'}"
        cut = subject[: message.WIDTH]
        self.assertEqual(self.message(), f"{cut}\n\n<{long}>\n")
        self.assertEqual(len(cut), message.WIDTH)

    def test_a_subject_one_past_the_width(self) -> None:
        self.assertEqual(len(NAMED), 73)
        self.stage(records_of(f"{SERIES}/b4"))
        said = self.message().partition("\n")[0]
        self.assertEqual(said, NAMED[:72])
        self.assertEqual(len(said), 72)

    def test_a_long_subject_is_wrapped(self) -> None:
        posted = f"[PATCH 0/9] {' '.join(12 * ['nvme-multipath:'])}"
        files = records_of(f"{SERIES}/series.json")
        files[f"{SERIES}/series.json"] = {"subject": posted}
        self.stage(files)
        lines = self.message().splitlines()[2:-1]
        self.assertEqual(" ".join(lines), posted)
        self.assertTrue(all(len(line) <= message.WIDTH for line in lines))

    def test_committed_with_its_sign_off_alone(self) -> None:
        self.stage(records_of(SERIES, BASE))
        self.git("commit", "--quiet", "--signoff", "--file", "-", given=self.message())
        body = self.git("log", "-1", "--format=%B")
        self.assertEqual(body, f"{WHOLE}\nSigned-off-by: User <user@example.org>\n\n")

    def test_refused(self) -> None:
        self.assertEqual(
            self.message(1), f"no message: nothing is staged in {self.records}\n"
        )
        other = "linux/2026/11/16/other@example.org"
        mbox: Files = {f"{other}/b4/mbox.json": {"entries": []}}
        cases: list[tuple[Files, str]] = [
            (
                records_of(SERIES) | mbox,
                f"the paths staged span two series, {SERIES} and {other}",
            ),
            (
                records_of(BASE, BRANCH),
                f"the paths staged span two commits and no series, {BRANCH} and {BASE}",
            ),
            (
                records_of(".github"),
                ".github/README.md lies in no day or release of a project",
            ),
        ]
        for path in ("linux/2026/11/15/x.json", "linux/v7.4/x", "README"):
            stray: Files = {path: "x\n"}
            cases.append((stray, f"{path} lies in no day or release of a project"))
        for files, why in cases:
            with self.subTest(why=why):
                self.git("reset", "--quiet")
                self.stage(files)
                self.assertEqual(self.message(1), f"no message: {why}\n")

    def test_a_tool_of_a_series_is_no_commit(self) -> None:
        self.stage(records_of(f"{SERIES}/b4", f"{SERIES}/series.json", BRANCH))
        said = self.message().splitlines()
        self.assertEqual(said[-1], "With v7.3-rc5-135-gc8c68c8ed043.")

    def test_no_work_tree(self) -> None:
        outside = self.records.parent / "outside"
        outside.mkdir()
        said = self.message(1, outside)
        self.assertEqual(said, f"no message: {outside} is no Git work tree\n")


if __name__ == "__main__":
    unittest.main()
