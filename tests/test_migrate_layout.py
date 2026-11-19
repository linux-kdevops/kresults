# SPDX-License-Identifier: copyleft-next-0.3.1
"""Test scripts/migrate-layout.py: a tree moves to its days and releases."""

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
TIP = test_validate.TIP
BASE = test_validate.BASE
APPLIED = test_validate.APPLIED
# The series as the tree kept it before, posted on 2026-01-02, and the
# commit it became, its base and a branch that came from no message.
SERIES = f"linux/series/{APPLIED}"
APPLIED_TIP = "linux/v1.2-3-g0123456789ab"
BRANCH = "linux/v1.2-4-gfedcba987654"


def old_tree(root: Path) -> None:
    """Write a tree of records as it was kept before days and releases."""
    files = {
        path.replace("linux/2026/01/02/", "linux/series/", 1)
        .replace("linux/2026/01/03/", "linux/series/", 1)
        .replace("linux/v1.2/", "linux/", 1): data
        for path, data in test_validate.good().items()
    }
    files = {
        path.replace("linux/series/v1.2-3-g", "linux/v1.2-3-g", 1): data
        for path, data in files.items()
    }
    files[f"{BRANCH}/series.json"] = test_validate.series(
        test_validate.OTHER, "", test_validate.OTHER
    )
    for path, data in files.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(data if isinstance(data, str) else json.dumps(data))


class MigrateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.records = Path(self.enterContext(tempfile.TemporaryDirectory()))
        old_tree(self.records)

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

    def test_a_branch_needs_its_day(self) -> None:
        before = self.files()
        _, said = self.migrate(status=1)
        name = BRANCH.rpartition("/")[2]
        wanted = f"refused: {BRANCH} has no day: give --day {name}=YYYY-MM-DD\n"
        self.assertEqual(said, wanted)
        self.assertEqual(self.files(), before)

    def test_a_tree_moves_to_its_days_and_releases(self) -> None:
        day = f"--day={BRANCH.rpartition('/')[2]}=2026-01-04"
        before = self.files()
        printed, _ = self.migrate(day, "--dry-run")
        self.assertEqual(self.files(), before)
        moved, _ = self.migrate(day)
        self.assertEqual(moved, printed.replace("would move: ", "moved: "))
        self.assertIn(f"moved: {APPLIED_TIP} to linux/2026/01/02/v1.2-3-g", moved)
        self.assertIn(f"moved: {SERIES} to linux/2026/01/02/{APPLIED}\n", moved)
        self.assertIn(f"moved: {BRANCH} to linux/2026/01/04/v1.2-4-g", moved)
        self.assertIn("moved: linux/v1.2 to linux/v1.2/v1.2\n", moved)
        self.assertEqual(list(validate.check(self.records)), [])
        self.assertFalse((self.records / "linux" / "series").exists())
        # A tree in the new layout holds nothing to move.
        _, said = self.migrate(status=1)
        self.assertEqual(
            said, f"refused: {self.records} holds nothing in the old places\n"
        )

    def test_a_day_given_that_names_nothing_is_refused(self) -> None:
        day = f"--day={BRANCH.rpartition('/')[2]}=2026-01-04"
        _, said = self.migrate(day, "--day=v1.2=2026-01-01", status=1)
        self.assertEqual(said, "refused: --day names v1.2, which has no day to give\n")
        for given in ("x=2026-02-30", "x=2026/01/01", "=2026-01-01"):
            _, said = self.migrate(f"--day={given}", status=1)
            self.assertEqual(said, f"refused: --day {given} is no NAME=YYYY-MM-DD\n")

    def test_a_move_onto_a_directory_is_refused(self) -> None:
        taken = f"linux/2026/01/02/{APPLIED}"
        (self.records / taken).mkdir(parents=True)
        before = self.files()
        day = f"--day={BRANCH.rpartition('/')[2]}=2026-01-04"
        _, said = self.migrate(day, status=1)
        self.assertEqual(said, f"refused: {taken} is there already\n")
        self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
