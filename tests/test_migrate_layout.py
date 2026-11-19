# SPDX-License-Identifier: copyleft-next-0.3.1
"""Test scripts/migrate-layout.py: a tree moves to the layout of format/README.md."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

import test_validate
import validate

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "migrate-layout.py"
APPLIED = test_validate.APPLIED
# The series as the first tree kept it, posted on 2026-01-02, and the
# commit it became, its base and a branch that came from no message.
SERIES = f"linux/series/{APPLIED}"
APPLIED_TIP = "linux/v1.2-3-g0123456789ab"
BRANCH = "linux/v1.2-4-gfedcba987654"
# The commit as a later tree kept it, beside its series, and one whose
# series has no directory.
NAME = "v1.2-3-g0123456789ab"
BESIDE = f"linux/2026/01/02/{NAME}"
LOST = "lost@example.org"
ALONE = "linux/2026/01/04/v1.2-5-g0123456789ab"
# The commit's builds of profiles, each with the ARCH and compiler it has.
BUILDS = (test_validate.PROFILES, test_validate.GUEST)


def write(root: Path, files: test_validate.Files) -> None:
    for path, data in files.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(data if isinstance(data, str) else json.dumps(data))


def nested(files: test_validate.Files) -> test_validate.Files:
    """Return a tree with each profile of a configuration a directory of its own."""
    return {path.replace("+", "/"): data for path, data in files.items()}


def joins(commit: str) -> str:
    """Return what the script prints of joining the profiles of a commit's builds."""
    return "".join(
        f"moved: {commit}/{build.replace('+', '/')} to {commit}/{build}\n"
        for build in BUILDS
    )


def nested_tree(root: Path) -> None:
    """Write a tree of records whose builds keep a profile a directory each."""
    write(root, nested(test_validate.good()))


def old_tree(root: Path) -> None:
    """Write a tree of records as it was kept before days and releases."""
    files = {
        path.replace(test_validate.COMMIT, APPLIED_TIP, 1)
        .replace("linux/2026/01/02/", "linux/series/", 1)
        .replace("linux/2026/01/03/", "linux/series/", 1)
        .replace("linux/v1.2/", "linux/", 1): data
        for path, data in nested(test_validate.good()).items()
    }
    files[f"{BRANCH}/series.json"] = test_validate.series(
        test_validate.OTHER, "", test_validate.OTHER
    )
    write(root, files)


def beside_tree(root: Path) -> None:
    """Write a tree of records whose commits lie beside their series."""
    files = {
        path.replace(test_validate.COMMIT, BESIDE, 1): data
        for path, data in nested(test_validate.good()).items()
    }
    tip = test_validate.series(test_validate.TIP, LOST, test_validate.TIP)
    files[f"{ALONE}/series.json"] = tip
    write(root, files)


class MigrateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.records = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def migrate(self, *options: str, status: int = 0) -> tuple[str, str]:
        """Run the script on the tree, and return what it printed and said."""
        command = [sys.executable, str(SCRIPT), f"--records={self.records}"]
        done = subprocess.run(  # noqa: S603
            [*command, *options], capture_output=True, check=False, text=True
        )
        self.assertEqual(done.returncode, status, done.stderr)
        return done.stdout, done.stderr

    def files(self) -> list[str]:
        found = self.records.rglob("*")
        return sorted(p.relative_to(self.records).as_posix() for p in found)

    def assert_moved(self, *options: str) -> str:
        """Assert that the tree moves as a dry run says, and return the moves."""
        before = self.files()
        printed, _ = self.migrate(*options, "--dry-run")
        self.assertEqual(self.files(), before)
        moved, _ = self.migrate(*options)
        self.assertEqual(moved, printed.replace("would move: ", "moved: "))
        self.assertEqual(list(validate.check(self.records)), [])
        # A tree in the new layout holds nothing to move.
        _, said = self.migrate(status=1)
        self.assertEqual(
            said, f"refused: {self.records} holds nothing in the old places\n"
        )
        return moved

    def test_a_branch_needs_its_day(self) -> None:
        old_tree(self.records)
        before = self.files()
        _, said = self.migrate(status=1)
        name = BRANCH.rpartition("/")[2]
        wanted = f"refused: {BRANCH} has no day: give --day {name}=YYYY-MM-DD\n"
        self.assertEqual(said, wanted)
        self.assertEqual(self.files(), before)

    def test_a_tree_moves_to_its_days_releases_and_series(self) -> None:
        old_tree(self.records)
        moved = self.assert_moved(f"--day={BRANCH.rpartition('/')[2]}=2026-01-04")
        series = f"linux/2026/01/02/{APPLIED}"
        self.assertIn(f"moved: {SERIES} to {series}\n", moved)
        self.assertIn(f"moved: {APPLIED_TIP} to {series}/v1.2-3-g", moved)
        self.assertIn(f"moved: {BRANCH} to linux/2026/01/04/v1.2-4-g", moved)
        self.assertIn("moved: linux/v1.2 to linux/v1.2/v1.2\n", moved)
        self.assertTrue(moved.endswith(joins(test_validate.COMMIT)))
        self.assertFalse((self.records / "linux" / "series").exists())

    def test_a_commit_beside_its_series_moves_into_it(self) -> None:
        beside_tree(self.records)
        moved = self.assert_moved()
        lost = f"linux/2026/01/04/{LOST}/{ALONE.rpartition('/')[2]}"
        wanted = (
            f"moved: {BESIDE} to linux/2026/01/02/{APPLIED}/{NAME}\n"
            f"moved: {ALONE} to {lost}\n"
        )
        self.assertEqual(moved, wanted + joins(test_validate.COMMIT))

    def test_a_build_joins_its_profiles(self) -> None:
        nested_tree(self.records)
        self.assertEqual(self.assert_moved(), joins(test_validate.COMMIT))
        # A profile's directory that held only a build goes with it.
        commit = self.records / test_validate.COMMIT
        self.assertEqual(
            sorted(path.name for path in commit.iterdir()),
            [
                "block-layer+nvm-express-driver",
                "checkpatch.pl.json",
                "fstests+xfs-filesystem",
                "kernel-doc",
                "make",
                "series.json",
                "tinyconfig",
            ],
        )

    def test_a_day_given_that_names_nothing_is_refused(self) -> None:
        old_tree(self.records)
        day = f"--day={BRANCH.rpartition('/')[2]}=2026-01-04"
        _, said = self.migrate(day, "--day=v1.2=2026-01-01", status=1)
        self.assertEqual(said, "refused: --day names v1.2, which has no day to give\n")
        for given in ("x=2026-02-30", "x=2026/01/01", "=2026-01-01"):
            _, said = self.migrate(f"--day={given}", status=1)
            self.assertEqual(said, f"refused: --day {given} is no NAME=YYYY-MM-DD\n")

    def test_a_move_onto_a_directory_is_refused(self) -> None:
        day = f"--day={BRANCH.rpartition('/')[2]}=2026-01-04"
        joined = f"{test_validate.COMMIT}/{test_validate.PROFILES}"
        for tree, taken, options in (
            (old_tree, f"linux/2026/01/02/{APPLIED}", (day,)),
            (beside_tree, f"linux/2026/01/02/{APPLIED}/{NAME}", ()),
            (nested_tree, joined, ()),
        ):
            with self.subTest(taken=taken):
                self.records = Path(self.enterContext(tempfile.TemporaryDirectory()))
                tree(self.records)
                (self.records / taken).mkdir(parents=True)
                before = self.files()
                _, said = self.migrate(*options, status=1)
                self.assertEqual(said, f"refused: {taken} is there already\n")
                self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
