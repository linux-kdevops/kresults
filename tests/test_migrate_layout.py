# SPDX-License-Identifier: copyleft-next-0.3.1
"""Test scripts/migrate-layout.py: a tree moves to the layout of format/README.md."""

import functools
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

import render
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
# The commit's builds, in the order their directories sort.
BUILDS = (test_validate.PROFILES, test_validate.GUEST, test_validate.TINY)
COMMIT = test_validate.COMMIT


def write(root: Path, files: test_validate.Files) -> None:
    for path, data in files.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(data if isinstance(data, str) else json.dumps(data))


def under_builds(files: test_validate.Files) -> test_validate.Files:
    """Return a tree as it was kept with a directory for each build of COMMIT.

    A record of a build lay under it, naming it in its subject, with the
    .config the build kept as config, and the objects of that .config as
    objects.json.
    """
    found: test_validate.Files = {}
    records: dict[str, test_validate.Json] = {}
    kept: dict[str, str] = {}
    objects: dict[str, test_validate.Json] = {}
    hashes: dict[str, set[str]] = {}
    for path, data in files.items():
        directory, _, below = path.partition(f"{COMMIT}/")
        if directory or not below:
            found[path] = data
        elif below.startswith("config/") and isinstance(data, str):
            kept[f"sha256:{below[7:].removesuffix('.config')}"] = data
        elif below.startswith("objects/") and isinstance(data, dict):
            objects[data["config"]] = data
        elif isinstance(data, dict) and "build" in data.get("entries", [{}])[0]:
            for entry in data["entries"]:
                built = entry["build"]
                name = "+".join(built["configuration"])
                build = f"{name}/{built['arch']}/{built['compiler']}"
                hashes.setdefault(build, set()).add(entry["config"])
                subject = {**data["subject"], "build": built}
                record = records.setdefault(
                    f"{COMMIT}/{build}/{below}",
                    {**data, "subject": subject, "entries": []},
                )
                ran = {key: value for key, value in entry.items() if key != "build"}
                record["entries"].append(ran)
        else:
            found[path] = data
    found |= records
    for build, configs in hashes.items():
        for config in sorted(configs & kept.keys())[:1]:
            found[f"{COMMIT}/{build}/config"] = kept[config]
            if config in objects:
                named = {"build": test_validate.build(build)}
                data = {k: v for k, v in objects[config].items() if k != "config"}
                found[f"{COMMIT}/{build}/objects.json"] = named | data
    return found


def nested(files: test_validate.Files) -> test_validate.Files:
    """Return a tree with each profile of a configuration a directory of its own."""
    return {path.replace("+", "/"): data for path, data in files.items()}


def flattened(commit: str, *, profiles: str = "+") -> str:
    """Return what the script prints of a commit's builds and the records merged."""
    moved = "".join(
        f"moved: {commit}/{build.replace('+', profiles)} to {commit}\n"
        for build in BUILDS
    )
    return moved + f"merged: {commit}/make/all.json from 2 records\n"


def normal(root: Path) -> dict[str, Any]:
    """Return what each file under root holds, a record's entries in a fixed order."""
    found: dict[str, Any] = {}
    for file in sorted(root.rglob("*")):
        if not file.is_file():
            continue
        data: Any = file.read_text()
        if file.suffix == ".json":
            data = json.loads(data)
            if "entries" in data:
                data["entries"].sort(key=functools.partial(json.dumps, sort_keys=True))
        found[file.relative_to(root).as_posix()] = data
    return found


def nested_tree(root: Path) -> None:
    """Write a tree of records whose builds keep a profile a directory each."""
    write(root, nested(under_builds(test_validate.good())))


def built_tree(root: Path) -> None:
    """Write a tree of records whose builds are a directory each."""
    write(root, under_builds(test_validate.good()))


def old_tree(root: Path) -> None:
    """Write a tree of records as it was kept before days and releases."""
    files = {
        path.replace(test_validate.COMMIT, APPLIED_TIP, 1)
        .replace("linux/2026/01/02/", "linux/series/", 1)
        .replace("linux/2026/01/03/", "linux/series/", 1)
        .replace("linux/v1.2/", "linux/", 1): data
        for path, data in nested(under_builds(test_validate.good())).items()
    }
    files[f"{BRANCH}/series.json"] = test_validate.series(
        test_validate.OTHER, "", test_validate.OTHER
    )
    write(root, files)


def beside_tree(root: Path) -> None:
    """Write a tree of records whose commits lie beside their series."""
    files = {
        path.replace(test_validate.COMMIT, BESIDE, 1): data
        for path, data in nested(under_builds(test_validate.good())).items()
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
        done = printed.replace("would move: ", "moved: ")
        self.assertEqual(moved, done.replace("would merge: ", "merged: "))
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
        self.assertTrue(moved.endswith(flattened(COMMIT, profiles="/")))
        self.assertFalse((self.records / "linux" / "series").exists())

    def test_a_commit_beside_its_series_moves_into_it(self) -> None:
        beside_tree(self.records)
        moved = self.assert_moved()
        lost = f"linux/2026/01/04/{LOST}/{ALONE.rpartition('/')[2]}"
        wanted = (
            f"moved: {BESIDE} to linux/2026/01/02/{APPLIED}/{NAME}\n"
            f"moved: {ALONE} to {lost}\n"
        )
        self.assertEqual(moved, wanted + flattened(COMMIT, profiles="/"))

    def test_a_build_moves_to_its_commit(self) -> None:
        for tree, profiles in ((built_tree, "+"), (nested_tree, "/")):
            with self.subTest(profiles=profiles):
                self.records = Path(self.enterContext(tempfile.TemporaryDirectory()))
                tree(self.records)
                moved = self.assert_moved()
                self.assertEqual(moved, flattened(COMMIT, profiles=profiles))
                # The records are those of a tree written as builds' entries.
                with test_validate.tree(test_validate.good()) as good:
                    self.assertEqual(normal(self.records), normal(good))

    def test_a_build_keeps_its_pages(self) -> None:
        """Each build's page keeps the address its directory gave it."""
        built_tree(self.records)
        self.migrate()
        output = Path(self.enterContext(tempfile.TemporaryDirectory())) / "site"
        render.make_site(self.records, output)
        name = COMMIT.rpartition("/")[2]
        for build in BUILDS:
            with self.subTest(build=build):
                page = output.joinpath("linux", name, build)
                self.assertTrue((page / "index.html").is_file())
        config = output.joinpath("linux", name, test_validate.TINY, "config.txt")
        self.assertEqual(config.read_text(), test_validate.SETTINGS)

    def test_a_build_beside_a_record_of_the_commit(self) -> None:
        """A record of the commit's own at a build's path is merged with it."""
        files = under_builds(test_validate.good())
        mine = test_validate.record(
            {"commit": test_validate.TIP},
            test_validate.entry("make -s", test_validate.GCC),
        )
        files[f"{COMMIT}/make/all.json"] = mine
        write(self.records, files)
        printed, _ = self.migrate("--dry-run")
        self.assertIn(f"would merge: {COMMIT}/make/all.json from 3 records\n", printed)
        self.migrate()
        held = json.loads((self.records / COMMIT / "make" / "all.json").read_text())
        self.assertEqual(held["entries"][0], mine["entries"][0])
        self.assertEqual(len(held["entries"]), 4)

    def test_an_equal_run_of_two_records_is_one_entry(self) -> None:
        files = under_builds(test_validate.good())
        path = f"{COMMIT}/{test_validate.TINY}/make/all.json"
        later = test_validate.invocation() | {"started": "2026-01-03T00:00:00Z"}
        ran = {**test_validate.at(files, path)["entries"][0], "invocations": [later]}
        record = {**test_validate.at(files, path), "entries": [ran]}
        record["subject"] = {"project": "linux", "commit": test_validate.TIP}
        ran = {**ran, "build": test_validate.build(test_validate.TINY)}
        files[f"{COMMIT}/make/all.json"] = {**record, "entries": [ran]}
        write(self.records, files)
        self.migrate()
        held = json.loads((self.records / COMMIT / "make" / "all.json").read_text())
        (entry,) = (e for e in held["entries"] if e["config"] == test_validate.CONFIG)
        started = [one["started"] for one in entry["invocations"]]
        self.assertEqual(started, ["2026-01-02T03:04:05Z", "2026-01-03T00:00:00Z"])
        self.assertEqual(list(validate.check(self.records)), [])

    def test_records_of_two_subjects_are_refused(self) -> None:
        files = under_builds(test_validate.good())
        path = f"{COMMIT}/{test_validate.PROFILES}/make/all.json"
        test_validate.at(files, path)["subject"]["commit"] = test_validate.OTHER
        write(self.records, files)
        before = self.files()
        _, said = self.migrate(status=1)
        tiny = f"{COMMIT}/{test_validate.TINY}/make/all.json"
        self.assertEqual(said, f"refused: {path} and {tiny} name two subjects\n")
        self.assertEqual(self.files(), before)

    def test_a_file_that_is_no_record_moves_as_it_is(self) -> None:
        files = under_builds(test_validate.good())
        tiny = f"{COMMIT}/{test_validate.TINY}"
        files[f"{tiny}/sparse/broken.json"] = "{"
        files[f"{COMMIT}/{test_validate.GUEST}/sparse/broken.json"] = "{"
        write(self.records, files)
        self.migrate()
        broken = self.records / COMMIT / "sparse" / "broken.json"
        self.assertEqual(broken.read_text(), "{")
        files[f"{tiny}/sparse/broken.json"] = "}"
        self.records = Path(self.enterContext(tempfile.TemporaryDirectory()))
        write(self.records, files)
        _, said = self.migrate(status=1)
        problem = "sparse/broken.json is another build's file as well"
        self.assertEqual(said, f"refused: {tiny}/{problem}\n")

    def test_objects_of_no_config_are_refused(self) -> None:
        files = under_builds(test_validate.good())
        build = f"{COMMIT}/{test_validate.TINY}"
        del files[f"{build}/config"]
        for path in [path for path in files if path.startswith(f"{build}/")]:
            if path.endswith(".json") and "objects" not in path:
                for entry in test_validate.at(files, path)["entries"]:
                    del entry["config"]
        write(self.records, files)
        _, said = self.migrate(status=1)
        self.assertEqual(said, f"refused: {build}/objects.json names no .config\n")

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
        for tree, taken, options in (
            (old_tree, f"linux/2026/01/02/{APPLIED}", (day,)),
            (beside_tree, f"linux/2026/01/02/{APPLIED}/{NAME}", ()),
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
