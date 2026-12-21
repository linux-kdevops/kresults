# SPDX-License-Identifier: copyleft-next-0.3.1
"""Test validate: a tree in the format passes, and each break of it is named."""

import contextlib
import dataclasses
import hashlib
import io
import json
import sys
import tempfile
import unittest
from collections.abc import Generator
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft7Validator

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

import render
import validate

type Json = dict[str, Any]
# A tree of records: each file's path, with its JSON or its text.
type Files = dict[str, Json | str]

TIP = "0123456789ab" + 28 * "c"
OTHER = "fedcba987654" + 28 * "d"
BASE = 40 * "b"
# The day the series was posted, and the commit it became, which lies in
# the series' directory.
DAY = "linux/2026/01/02"
APPLIED = "20260102-topic-v1-0-0123456789ab@example.org"
COMMIT = f"{DAY}/{APPLIED}/v1.2-3-g0123456789ab"
SERIES = f"{COMMIT}/series.json"
# The base's directory is a tag, which tells nothing of its commit, under
# its release.
BASE_SERIES = "linux/v1.2/v1.2/series.json"
CHECKPATCH = f"{COMMIT}/checkpatch.pl.json"
HTMLDOCS = f"{COMMIT}/make/htmldocs/filesystems.json"
KERNEL_DOC = f"{COMMIT}/kernel-doc/init/main.c.json"
# The builds of the commit, as a page's address names them.
TINY = "tinyconfig/x86_64/clang"
PROFILES = "block-layer+nvm-express-driver/x86_64/gcc"
GUEST = "fstests+xfs-filesystem/x86_64/clang"
MAKE = f"{COMMIT}/make/all.json"
SPARSE = f"{COMMIT}/sparse/init/main.o.json"
TEST = f"{COMMIT}/fstests/xfs_4k/generic/001.json"
UNAPPLIED = "20260103030405.1234-1-dev@example.org"
SHAZAM = f"linux/2026/01/03/{UNAPPLIED}/b4/shazam.json"
POSTED = f"{DAY}/{APPLIED}/series.json"
# The .config of TINY, which GUEST was configured to as well, and that of
# PROFILES, each kept by its hash. A tree written before kept the latest
# .config of each build alone, and none holds OTHER_CONFIG.
SETTINGS = "CONFIG_EXAMPLE=y\n"
PROFILE_SETTINGS = "CONFIG_EXAMPLE=m\n"
HEX = hashlib.sha256(SETTINGS.encode()).hexdigest()
PROFILE_HEX = hashlib.sha256(PROFILE_SETTINGS.encode()).hexdigest()
CONFIG = f"sha256:{HEX}"
PROFILE_CONFIG = f"sha256:{PROFILE_HEX}"
OTHER_CONFIG = "sha256:" + 64 * "2"
KEPT = f"{COMMIT}/config/{HEX}.config"
OBJECTS = f"{COMMIT}/objects/{HEX}.json"
CLANG = {"ARCH": "x86_64", "LLVM": "1"}
GCC = {"ARCH": "x86_64"}
SAME_RUN = [(SPARSE, "entry 2 is the run of entry 1; add to its invocations")]
UNKNOWN = "is of no known command; add its line to commands.json"
NO_PROJECT = "is of no known project; add its commands to commands.json"
OTHER_BUILD = "entry 1 sets an LLVM its build does not name"


def invocation() -> Json:
    return {
        "producer": {"name": "example-ci", "version": "1.0"},
        "origin": "lab-a",
        "run": "run-1",
        "started": "2026-01-02T03:04:05Z",
        "seconds": 3,
        "machine": {"arch": "x86_64", "cpu": "Example", "cpus": 4, "memory": 2**33},
    }


def entry(
    command: str, env: dict[str, str] | None = None, /, **outcome: object
) -> Json:
    """Return the entry of a run that passed, unless outcome says otherwise."""
    return {
        "tools": [{"name": "tool", "version": "1.0", "build": "v1.0"}],
        "command": command,
        "env": env or {},
        "status": "pass",
        "exit": 0,
        **outcome,
        "invocations": [invocation()],
    }


def record(subject: Json, *entries: Json) -> Json:
    subject = {"project": "linux", **subject}
    return {"schema": 1, "subject": subject, "entries": list(entries)}


def build(path: str) -> Json:
    """Return the build a page's address names, as an entry names it."""
    configuration, arch, compiler = path.split("/")
    profiles = configuration.split("+")
    return {"configuration": profiles, "arch": arch, "compiler": compiler}


def built(path: str, entry: Json) -> Json:
    """Return an entry run in the build a page's address names."""
    return {**entry, "build": build(path)}


def series(commit: str, message_id: str, *commits: str) -> Json:
    """Return the series.json of a commit that came as commits, or of a base."""
    author = "A Developer <dev@example.org>"
    return {
        "schema": 1,
        "commit": commit,
        "message_id": message_id,
        "ref": "",
        "trees": [],
        "base": BASE,
        "base_name": "v1.2",
        "base_trees": [],
        "commits": [
            {"commit": sha, "subject": "init: example", "author": author, "link": ""}
            for sha in commits
        ],
        "sources": ["init/main.c"] if commits else [],
        "docs": [],
        "added": [],
        "lists": ["linux-kernel@vger.kernel.org"] if message_id else [],
    }


# The cover letter of a series that came from no message.
COVER: Json = {
    "subject": "A topic",
    "author": "A Developer <dev@example.org>",
    "date": "2026-09-29T10:19:18Z",
    "change_id": "20260101-topic-0123456789ab",
    "revision": 1,
    "text": "What the series is for.",
}


def posted(message_id: str, day: str, **shazam: object) -> Files:
    """Return the files of a series, whose b4 shazam passed unless shazam says.

    It was posted on day, YYYY/MM/DD, which its directory lies under.
    """
    subject = {"message_id": message_id}
    fetch = f"b4 mbox --single-message {message_id}"
    directory = f"linux/{day}/{message_id}"
    return {
        f"{directory}/series.json": {
            "schema": 1,
            "message_id": message_id,
            **COVER,
            "date": f"{day.replace('/', '-')}T03:04:05Z",
            "subject": "[PATCH 0/1] A topic",
            "patches": 1,
        },
        f"{directory}/b4/mbox.json": record(subject, entry(fetch)),
        f"{directory}/b4/shazam.json": record(
            subject, entry(f"b4 shazam {message_id}", **shazam)
        ),
    }


def good() -> Files:
    """Return a tree in the format, with a file in each place one can lie."""
    warning = "init/main.c:15:2: warning: symbol 'x' was not declared\n"
    objects = {"objects": ["init/main.o"], "unbuilt": []}
    make = [
        built(TINY, entry("make -s", CLANG, config=config))
        for config in (CONFIG, OTHER_CONFIG)
    ]
    make.append(built(PROFILES, entry("make -s", GCC, config=PROFILE_CONFIG)))
    sparse = entry("make -s C=2 init/main.o", CLANG, config=CONFIG, output=warning)
    check = entry("./check -s xfs_4k generic/001", {"FSTYP": "xfs"}, config=CONFIG)
    return {
        BASE_SERIES: series(BASE, ""),
        SERIES: series(TIP, APPLIED, TIP),
        CHECKPATCH: record(
            {"commit": TIP, "range": f"{BASE}..{TIP}"},
            entry(f"scripts/checkpatch.pl --git {BASE}..{TIP}"),
        ),
        HTMLDOCS: record(
            {"commit": TIP}, entry("make -s SPHINXDIRS=filesystems htmldocs")
        ),
        KERNEL_DOC: record(
            {"commit": TIP, "file": "init/main.c"},
            entry("scripts/kernel-doc -none init/main.c"),
        ),
        KEPT: SETTINGS,
        f"{COMMIT}/config/{PROFILE_HEX}.config": PROFILE_SETTINGS,
        OBJECTS: {"schema": 1, "commit": TIP, "config": CONFIG, **objects},
        MAKE: record({"commit": TIP}, *make),
        SPARSE: record({"commit": TIP, "file": "init/main.o"}, built(TINY, sparse)),
        TEST: record({"commit": TIP, "test": "generic/001"}, built(GUEST, check)),
        **posted(APPLIED, "2026/01/02"),
        **posted(
            UNAPPLIED,
            "2026/01/03",
            status="fail",
            exit=1,
            output="error: patch failed\n",
        ),
    }


@contextlib.contextmanager
def tree(files: Files) -> Generator[Path]:
    """Write files under a directory that lasts as long as the context."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for path, data in files.items():
            file = root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(data if isinstance(data, str) else json.dumps(data))
        yield root


def problems(files: Files) -> list[tuple[str, str]]:
    with tree(files) as root:
        return list(validate.check(root))


def at(files: Files, path: str) -> Json:
    return cast("Json", files[path])


def first_entry(files: Files, path: str) -> Json:
    return at(files, path)["entries"][0]


def moved(path: str, to: str) -> Files:
    """Return the good tree with the file at path moved to another."""
    files = good()
    files[to] = files.pop(path)
    return files


def copied(path: str, to: str) -> Files:
    """Return the good tree with the file at path at another as well."""
    files = good()
    files[to] = files[path]
    return files


def refiled(directory: str, commit: str) -> tuple[Files, str]:
    """Return the good tree with a record moved to a directory, and its path.

    The directory holds the series.json of a commit that came from no message.
    """
    path = f"{directory}/checkpatch.pl.json"
    files = moved(CHECKPATCH, path)
    files[f"{directory}/series.json"] = series(commit, "", commit)
    return files, path


def outputs(first: str, second: str) -> list[tuple[str, str]]:
    """Return the problems of two entries that differ in their output alone."""
    files = good()
    data = at(files, SPARSE)
    run = data["entries"][0]
    data["entries"] = [{**run, "output": output} for output in (first, second)]
    return problems(files)


class Validate(unittest.TestCase):
    def assert_problem(self, files: Files, path: str, problem: str) -> None:
        """Assert that one file breaks the format, and in one way."""
        found = problems(files)
        self.assertEqual([where for where, _ in found], [path], found)
        self.assertIn(problem, found[0][1])

    def test_good(self) -> None:
        self.assertEqual(problems(good()), [])

    def test_schemas(self) -> None:
        for kind, schema in validate.SCHEMAS.items():
            with self.subTest(kind=kind):
                Draft7Validator.check_schema(schema.schema)

    # An entry of a tool that reads no build.

    def test_commit_record_names_build(self) -> None:
        files = good()
        first_entry(files, CHECKPATCH).update(build=build(TINY), config=CONFIG)
        problem = "entry 1 names a build, and commands.json has its command read none"
        self.assert_problem(files, CHECKPATCH, problem)

    def test_range_ends_at_another_commit(self) -> None:
        files = good()
        at(files, CHECKPATCH)["subject"]["range"] = f"{TIP}..{BASE}"
        self.assert_problem(files, CHECKPATCH, "does not end at its commit")

    def test_commit_record_has_config(self) -> None:
        files = good()
        first_entry(files, HTMLDOCS)["config"] = CONFIG
        self.assert_problem(files, HTMLDOCS, "'build' is a dependency of 'config'")

    def test_series_record_names_build(self) -> None:
        files = good()
        first_entry(files, SHAZAM).update(build=build(TINY), config=CONFIG)
        self.assert_problem(files, SHAZAM, "entry 1 names a build")

    # An entry of a command that ran in a build.

    def test_build_record_names_no_build(self) -> None:
        files = good()
        for key in ("build", "config"):
            del first_entry(files, SPARSE)[key]
        problem = "entry 1 names no build, and commands.json has its command read one"
        self.assert_problem(files, SPARSE, problem)

    def test_build_record_has_no_config(self) -> None:
        files = good()
        del first_entry(files, TEST)["config"]
        self.assert_problem(files, TEST, "'config' is a dependency of 'build'")

    def test_builds_share_a_record(self) -> None:
        """One record holds each build's runs, each build its own entries."""
        files = good()
        builds = [entry["build"] for entry in at(files, MAKE)["entries"]]
        self.assertEqual(builds, [build(TINY), build(TINY), build(PROFILES)])
        self.assertEqual(problems(files), [])

    def test_config_not_kept(self) -> None:
        """An entry's .config may be missing, as a tree written before kept one."""
        files = good()
        del files[f"{COMMIT}/config/{PROFILE_HEX}.config"]
        self.assertEqual(problems(files), [])

    def test_configuration_order(self) -> None:
        files = good()
        profiles = "nvm-express-driver+block-layer/x86_64/gcc"
        at(files, MAKE)["entries"][2]["build"] = build(profiles)
        self.assert_problem(files, MAKE, "entry 3 names its configuration out of order")

    def test_configuration_too_long(self) -> None:
        # A page's address makes a directory of it.
        files = good()
        profiles = [f"{n:02}" + 14 * "x" for n in range(16)]
        at(files, MAKE)["entries"][2]["build"]["configuration"] = profiles
        problem = "entry 3 names a configuration of more than 255 bytes joined by +"
        self.assert_problem(files, MAKE, problem)
        del profiles[-1]
        self.assertEqual(problems(files), [])

    def test_arch(self) -> None:
        # uname calls riscv64 the machine that kbuild builds as riscv.
        files = good()
        at(files, MAKE)["entries"][2]["build"]["arch"] = "riscv64"
        named = "entry 3 names riscv64, which is no ARCH of kbuild's"
        self.assert_problem(files, MAKE, named)

    def test_arch_alias(self) -> None:
        files = good()
        sparc = entry("make -s", {"ARCH": "sparc64"}, config=CONFIG)
        at(files, MAKE)["entries"].append(built("tinyconfig/sparc64/gcc", sparc))
        self.assertEqual(problems(files), [])

    def test_configuration_of_any_name(self) -> None:
        # No directory holds a build: a configuration may take a tool's name.
        for profiles in ("make", "x86", "gcc", "clang+x86_64"):
            with self.subTest(profiles=profiles):
                files = good()
                ran = built(
                    f"{profiles}/x86_64/gcc", entry("make -s", GCC, config=CONFIG)
                )
                at(files, MAKE)["entries"].append(ran)
                self.assertEqual(problems(files), [])

    def test_env_arch(self) -> None:
        # The .config names the machine, so the ARCH an entry sets, of make
        # or of any other tool, names no build.
        files = good()
        first_entry(files, SPARSE)["env"] = {"ARCH": "arm64", "LLVM": "1"}
        first_entry(files, TEST)["env"] = {"ARCH": "arm64", "FSTYP": "xfs"}
        self.assertEqual(problems(files), [])

    def test_env_llvm(self) -> None:
        files = good()
        at(files, MAKE)["entries"][2]["env"] = CLANG
        self.assert_problem(files, MAKE, "entry 3 sets an LLVM its build does not name")

    def test_env_without_llvm_names_no_compiler(self) -> None:
        files = good()
        first_entry(files, SPARSE)["env"] = GCC
        self.assertEqual(problems(files), [])

    def test_env_without_arch(self) -> None:
        # A run that sets no ARCH builds as its .config says: a tinyconfig
        # of an x86_64 host is i386.
        for env in ({}, {"ARCH": ""}):
            with self.subTest(env=env):
                files = good()
                native = built(
                    "tinyconfig/i386/gcc", entry("make -s", env, config=CONFIG)
                )
                at(files, MAKE)["entries"].append(native)
                self.assertEqual(problems(files), [])

    def test_env_llvm_suffix(self) -> None:
        files = good()
        first_entry(files, SPARSE)["env"] = {"ARCH": "x86_64", "LLVM": "-21"}
        self.assertEqual(problems(files), [])

    def test_record_name(self) -> None:
        for path, key, target in (
            (SPARSE, "file", "init/calibrate.o"),
            (SPARSE, "file", "it/main.o"),
            (KERNEL_DOC, "file", "init/main.h"),
            (TEST, "test", "generic/002"),
        ):
            with self.subTest(target=target):
                files = good()
                at(files, path)["subject"][key] = target
                self.assert_problem(files, path, f"is not named for {target}")

    # A commit's config/ and objects/.

    def test_config_named_for_another_hash(self) -> None:
        files = good()
        files[KEPT] = "CONFIG_EXAMPLE=n\n"
        problem = "is not named for the SHA-256 of what it holds"
        self.assert_problem(files, KEPT, problem)

    def test_a_group_run_alone_has_shape_and_tests(self) -> None:
        group = f"{COMMIT}/blktests/block.json"
        fields = {"config": CONFIG, "shape": f"sha256:{HEX}", "tests": 51}
        files = good()
        files[group] = record(
            {"commit": TIP, "test": "block"},
            built(TINY, entry("check block", **fields)),
        )
        self.assertEqual(problems(files), [])
        # A test's record is no group's.
        del files[group]
        test = f"{COMMIT}/blktests/nvme0n1/block/003.json"
        files[test] = record(
            {"commit": TIP, "test": "block/003"},
            built(TINY, entry("check block/003", **fields)),
        )
        self.assert_problem(
            files, test, "entry 1 has shape, tests, of a suite's whole run alone"
        )

    def test_a_benchmark_names_its_shape_and_its_device(self) -> None:
        sampled = f"{COMMIT}/fio/qemu-nvme-ctrl/atomic-merge.json"
        ran = built(TINY, entry("fio atomic-merge.fio", config=CONFIG))
        ran["shape"] = f"sha256:{HEX}"
        device: Json = {
            "model": "QEMU NVMe Ctrl",
            "firmware": "11.1.3",
            "transport": "pcie",
            "size": 2**30,
            "queue": {"logical_block_size": "4096", "scheduler": "[none]"},
            "nvme": {"nsfeat": 118, "sn_format": "ascii"},
        }
        ran["invocations"][0]["machine"] |= {"virtual": True, "device": device}
        files = good()
        files[sampled] = record({"commit": TIP}, ran)
        self.assertEqual(problems(files), [])
        # A benchmark's run is no group's.
        first_entry(files, sampled)["tests"] = 1
        self.assert_problem(
            files, sampled, "entry 1 has tests, of a suite's whole run alone"
        )
        del first_entry(files, sampled)["tests"]
        # A record without them is one still.
        del first_entry(files, sampled)["shape"]
        first_entry(files, sampled)["invocations"] = [invocation()]
        self.assertEqual(problems(files), [])
        # One directory names the device.
        files[f"{COMMIT}/fio/dev/disk/by-id/x/atomic-merge.json"] = files.pop(sampled)
        self.assertEqual([problem for _, problem in problems(files)], [UNKNOWN])

    def test_a_device(self) -> None:
        device: Json = {"model": "QEMU NVMe Ctrl", "size": 2**30}
        for held, problem in (
            (device, None),
            (device | {"serial": "1234"}, "Additional properties are not allowed"),
            (device | {"wwid": "eui.1"}, "Additional properties are not allowed"),
            ({"model": "QEMU NVMe Ctrl"}, "'size' is a required property"),
            ({"size": 1}, "'model' is a required property"),
            (device | {"model": ""}, "should be non-empty"),
            (device | {"size": 0}, "less than the minimum"),
            (device | {"firmware": 11}, "is not of type 'string'"),
            (device | {"queue": {"nr_requests": 2}}, "is not of type 'string'"),
            (device | {"queue": {"Scheduler": "none"}}, "does not match"),
            (device | {"nvme": {"mdts": 7.5}}, "is not of type 'integer', 'string'"),
            (device | {"nvme": {"MDTS": 7}}, "does not match"),
            (device | {"smart": {"percent_used": 3, "data_units_read": 2**70}}, None),
            (device | {"smart": {"percent_used": "3"}}, "is not of type 'integer'"),
            (device | {"smart": {"percent_used": 2.5}}, "is not of type 'integer'"),
            (device | {"smart": {"Percent-Used": 3}}, "does not match"),
            (device | {"filesystem": {"type": "xfs", "options": ["rw"]}}, None),
            (device | {"filesystem": {"type": "xfs", "options": list[str]()}}, None),
            (device | {"filesystem": {"type": "xfs"}}, "'options' is a required"),
            (device | {"filesystem": {"options": ["rw"]}}, "'type' is a required"),
            (
                device | {"filesystem": {"type": "xfs", "options": "rw,noatime"}},
                "is not of type 'array'",
            ),
            (
                device | {"filesystem": {"type": "xfs", "options": ["rw", ""]}},
                "should be non-empty",
            ),
            (
                device
                | {
                    "filesystem": {
                        "type": "xfs",
                        "options": list[str](),
                        "uuid": "0a1b",
                    }
                },
                "Additional properties are not allowed",
            ),
        ):
            with self.subTest(held=held):
                files = good()
                first_entry(files, TEST)["invocations"][0]["machine"]["device"] = held
                if problem is None:
                    self.assertEqual(problems(files), [])
                else:
                    self.assert_problem(files, TEST, problem)
        files = good()
        first_entry(files, TEST)["invocations"][0]["machine"]["virtual"] = "yes"
        self.assert_problem(files, TEST, "is not of type 'boolean'")

    def test_the_distribution_and_the_command_line_of_a_machine(self) -> None:
        for held, problem in (
            ({"os": {"id": "debian", "version": "13"}}, None),
            ({"os": {"id": "nixos"}}, None),
            ({"os": {"version": "13"}}, "'id' is a required property"),
            ({"os": {"id": "debian", "version": 13}}, "is not of type 'string'"),
            ({"os": {"id": "debian", "name": "Debian"}}, "Additional properties"),
            ({"cmdline": "root=/dev/nvme0n1p2 rw mitigations=off"}, None),
            ({"cmdline": "rw kernel.hostname=a"}, None),
            ({"cmdline": ""}, "should be non-empty"),
            ({"cmdline": "BOOT_IMAGE=/vmlinuz rw"}, "should not be valid"),
            ({"cmdline": 'rw "BOOT_IMAGE=/a b"'}, "should not be valid"),
            ({"cmdline": "rw root=PARTUUID=0a1b"}, "should not be valid"),
            ({"cmdline": "root=LABEL=root"}, "should not be valid"),
            ({"cmdline": "root=/dev/disk/by-id/nvme-S4EW"}, "should not be valid"),
            ({"cmdline": "rw systemd.hostname=fio-1"}, "should not be valid"),
            ({"cmdline": "hostname=fio-1"}, "should not be valid"),
        ):
            with self.subTest(held=held):
                files = good()
                first_entry(files, TEST)["invocations"][0]["machine"] |= held
                if problem is None:
                    self.assertEqual(problems(files), [])
                else:
                    self.assert_problem(files, TEST, problem)

    def test_the_memory_configuration_of_a_machine(self) -> None:
        cases: tuple[tuple[Json, str | None], ...] = (
            ({"page_size": 4096, "swap": 1024**3}, None),
            ({"page_size": 0}, "less than the minimum"),
            ({"swap": 0}, "less than the minimum"),
            (
                {
                    "mm": {
                        "thp": {
                            "enabled": "always",
                            "defrag": "madvise",
                            "use_zero_page": True,
                            "hpage_pmd_size": 2097152,
                            "sizes": {
                                "8kB": {"shmem_enabled": "never"},
                                "2048kB": {"enabled": "inherit"},
                            },
                        },
                        "hugetlb": {
                            "2048kB": {
                                "nr_hugepages": 0,
                                "nr_overcommit_hugepages": 0,
                            }
                        },
                        "lru_gen": {"enabled": "0x0007", "min_ttl_ms": 0},
                        "zswap": {"enabled": False, "compressor": "lzo"},
                        "ksm": {"run": 0, "merge_across_nodes": True},
                        "numa": {
                            "balancing": 0,
                            "demotion_enabled": False,
                            "distances": [[10, 20], [20, 10]],
                        },
                        "swap": {"vma_ra_enabled": True, "page_cluster": 3},
                        "vm": {"swappiness": 60, "max_map_count": 1048576},
                    }
                },
                None,
            ),
            ({"mm": {"unknown": {}}}, "Additional properties"),
            (
                {"mm": {"thp": {"sizes": {"bad": {"enabled": "never"}}}}},
                "does not match any of the regexes",
            ),
            (
                {"mm": {"hugetlb": {"2048kB": {"nr_hugepages": -1}}}},
                "less than the minimum",
            ),
            ({"mm": {"numa": {"distances": [[10, 20]]}}}, "too short"),
        )
        for held, problem in cases:
            with self.subTest(held=held):
                files = good()
                first_entry(files, TEST)["invocations"][0]["machine"] |= held
                if problem is None:
                    self.assertEqual(problems(files), [])
                else:
                    self.assert_problem(files, TEST, problem)

    def test_a_run_names_the_kernel_log_its_commit_keeps(self) -> None:
        log = "[    1.000000] WARNING: at block/blk-core.c:1\n"
        digest = hashlib.sha256(log.encode()).hexdigest()
        path = f"{COMMIT}/blktests/nvme0n1/block/003.json"
        ran = built(TINY, entry("check block/003", config=CONFIG))
        ran["invocations"][0] |= {
            "fingerprint": ["WARNING: at #"],
            "kmsg": f"sha256:{digest}",
        }
        files = good()
        files[path] = record({"commit": TIP, "test": "block/003"}, ran)
        missing = f"entry 1 names kmsg/{digest}.log, which is missing"
        self.assert_problem(files, path, missing)
        files[f"{COMMIT}/kmsg/{digest}.log"] = log
        self.assertEqual(problems(files), [])

    def test_kernel_log_named_for_its_hash(self) -> None:
        log = "[    1.000000] WARNING: at block/blk-core.c:1\n"
        files = good()
        files[f"{COMMIT}/kmsg/{hashlib.sha256(log.encode()).hexdigest()}.log"] = log
        self.assertEqual(problems(files), [])
        path = f"{COMMIT}/kmsg/{HEX}.log"
        files[path] = log
        problem = "is not named for the SHA-256 of what it holds"
        self.assert_problem(files, path, problem)
        del files[path]
        path = f"{COMMIT}/kmsg/{HEX}.txt"
        files[path] = log
        self.assert_problem(files, path, "is not a file the format names")

    def test_job_file_named_for_its_hash(self) -> None:
        job = "[merge]\nrw=write\n"
        files = good()
        files[f"{COMMIT}/job/{hashlib.sha256(job.encode()).hexdigest()}.job"] = job
        self.assertEqual(problems(files), [])
        path = f"{COMMIT}/job/{HEX}.job"
        files[path] = job
        problem = "is not named for the SHA-256 of what it holds"
        self.assert_problem(files, path, problem)

    def test_objects_commit(self) -> None:
        files = good()
        at(files, OBJECTS)["commit"] = BASE
        self.assert_problem(files, OBJECTS, f"which does not name {BASE}")

    def test_objects_named_for_another_config(self) -> None:
        files = good()
        at(files, OBJECTS)["config"] = PROFILE_CONFIG
        problem = f"is not named for its config, objects/{PROFILE_HEX}.json"
        self.assert_problem(files, OBJECTS, problem)

    def test_objects_names_a_build(self) -> None:
        files = good()
        at(files, OBJECTS)["build"] = build(TINY)
        self.assert_problem(files, OBJECTS, "'build' was unexpected")
        del at(files, OBJECTS)["config"]
        self.assertIn((OBJECTS, "'config' is a required property"), problems(files))

    def test_kept_holds_no_record(self) -> None:
        for path in (
            f"{COMMIT}/config/make.json",
            f"{COMMIT}/config/{HEX}.txt",
            f"{COMMIT}/config/{HEX[:12]}.config",
            f"{COMMIT}/config/x/{HEX}.config",
            f"{COMMIT}/objects/{HEX}.config",
            f"{COMMIT}/objects/x/{HEX}.json",
        ):
            with self.subTest(path=path):
                files = good()
                files[path] = SETTINGS
                self.assert_problem(files, path, "is not a file the format names")

    # Two entries of one run.

    def test_same_run_twice(self) -> None:
        self.assertEqual(outputs("a.c:1: x\n", "a.c:1: x\n"), SAME_RUN)

    def test_same_run_by_another_lab(self) -> None:
        files = good()
        entries = at(files, SPARSE)["entries"]
        entries.append({**entries[0], "invocations": [invocation()]})
        entries[1]["invocations"][0]["origin"] = "lab-b"
        self.assertEqual(problems(files), SAME_RUN)

    def test_same_run_with_other_metrics(self) -> None:
        files = good()
        entries = at(files, SPARSE)["entries"]
        entries.append({**entries[0], "invocations": [invocation()]})
        metric = {"name": "iops", "value": 12000.5, "unit": "1/s", "better": "higher"}
        entries[1]["invocations"][0]["metrics"] = [metric]
        self.assertEqual(problems(files), SAME_RUN)

    def test_same_run_in_other_order(self) -> None:
        found = outputs("a.c:1: x\nb.c:2: y\n", "b.c:2: y\na.c:1: x\n")
        self.assertEqual(found, SAME_RUN)

    def test_same_run_at_other_time(self) -> None:
        for first, second in (
            ("[ 6405.509403] BUG: x\n", "[   12.000001] BUG: x\n"),
            ("pc at 0xffffffff81000000\n", "pc at 0xffffffff82345678\n"),
            ("--- a/x.out\t2026-01-02 03:04:05\n", "--- a/x.out\t2026-02-03\n"),
            ("+++ b/x y.out\t2026-01-02 03:04:05\n", "+++ b/x y.out\t2026-02-03\n"),
        ):
            with self.subTest(first=first):
                self.assertEqual(outputs(first, second), SAME_RUN)

    def test_other_output_is_another_run(self) -> None:
        for first, second in (
            ("a.c:1: x\nb.c:2: y\n", "a.c:1: x\nb.c:2: z\n"),
            ("a.c:1: x\n", "a.c:1: x\na.c:1: x\n"),
            ("mask 0x1f\n", "mask 0x2f\n"),
            ("--- a/x.out\t2026-01-02\n", "--- a/y.out\t2026-01-02\n"),
            ("a.c:1: --- x\ty\n", "a.c:1: --- x\tz\n"),
            ("BUG: [ 6405.509403] x\n", "BUG: [   12.000001] x\n"),
        ):
            with self.subTest(first=first):
                self.assertEqual(outputs(first, second), [])

    def test_other_field_is_another_run(self) -> None:
        changes: Json = {
            "tools": [{"name": "tool", "version": "1.0", "build": "v1.1"}],
            "command": "make -s C=2 CF=-Wsparse-error init/main.o",
            "env": {**CLANG, "KCFLAGS": "-O3"},
            "build": build(GUEST),
            "config": OTHER_CONFIG,
            "job": CONFIG,
            "status": "error",
            "exit": 2,
        }
        for field, value in changes.items():
            with self.subTest(field=field):
                files = good()
                entries = at(files, SPARSE)["entries"]
                # A pass has one exit status, so the run is of sparse failing.
                entries[0]["status"] = "fail"
                entries.append({**entries[0], field: value})
                self.assertEqual(problems(files), [])

    def test_url_of_a_tool(self) -> None:
        files = good()
        (tool,) = at(files, CHECKPATCH)["entries"][0]["tools"]
        tool["url"] = "https://example.org/tool/commit/0123456789ab"
        self.assertEqual(problems(files), [])
        for url in ("", "javascript:alert(1)"):
            with self.subTest(url=url):
                tool["url"] = url
                self.assert_problem(files, CHECKPATCH, "does not match")

    # Where a record lies.

    def test_project(self) -> None:
        files = good()
        at(files, CHECKPATCH)["subject"]["project"] = "other"
        self.assert_problem(files, CHECKPATCH, "lies under linux/, not other/")

    def test_series_under_commit(self) -> None:
        files = moved(SHAZAM, CHECKPATCH)
        self.assert_problem(files, CHECKPATCH, "its subject is a series")

    def test_commit_under_series(self) -> None:
        files = moved(CHECKPATCH, SHAZAM)
        self.assert_problem(files, SHAZAM, "its subject is a commit")

    def test_other_message_id(self) -> None:
        files = good()
        at(files, SHAZAM)["subject"]["message_id"] = APPLIED
        self.assert_problem(files, SHAZAM, f"lies under {UNAPPLIED}/, not {APPLIED}/")

    def test_series_under_a_release(self) -> None:
        """A series under a release, and not under a day, is a commit there."""
        path = f"linux/v1.2/{UNAPPLIED}/b4/shazam.json"
        found = dict(problems(moved(SHAZAM, path)))
        self.assertIn("its subject is a series", found[path])

    def test_posted_under_another_message_id(self) -> None:
        files = good()
        at(files, POSTED)["message_id"] = UNAPPLIED
        self.assert_problem(files, POSTED, f"lies under {APPLIED}/, not {UNAPPLIED}/")

    def test_posted_fields(self) -> None:
        for field, value, problem in (
            ("patches", 0, "patches: 0 is less than the minimum of 1"),
            ("subject", "", "subject: '' should be non-empty"),
            ("date", "Mon, 2 Jan 2026", "date: 'Mon, 2 Jan 2026' does not match"),
            ("commit", TIP, "'commit' was unexpected"),
        ):
            with self.subTest(field=field):
                files = good()
                at(files, POSTED)[field] = value
                self.assert_problem(files, POSTED, problem)

    def test_described_directory(self) -> None:
        files, path = refiled(f"{DAY}/v1.2-3-gfedcba987654", OTHER)
        self.assert_problem(files, path, f"does not name {TIP}")

    def test_abbreviated_directory(self) -> None:
        files, _ = refiled(f"{DAY}/0123456789ab", TIP)
        self.assertEqual(problems(files), [])
        files, path = refiled(f"{DAY}/fedcba987654", OTHER)
        self.assert_problem(files, path, f"does not name {TIP}")

    def test_tag_directory(self) -> None:
        files, _ = refiled(f"{DAY}/v1.3", TIP)
        self.assertEqual(problems(files), [])

    # Days and releases.

    def test_commits_listed_under_a_release(self) -> None:
        path = "linux/v1.2/v1.2-4-gfedcba987654/series.json"
        files = good()
        files[path] = series(OTHER, "", OTHER)
        self.assert_problem(files, path, "lists commits, and lies under a release")

    def test_base_under_a_day(self) -> None:
        path = f"{DAY}/v1.3/series.json"
        files = good()
        files[path] = series(BASE, "")
        self.assert_problem(files, path, "lists no commits, and lies under a day")

    def test_base_under_another_release(self) -> None:
        for home, name, release in (
            ("v1.3", "v1.4", "v1.4"),
            ("v1.3", "v1.3.1-2-gbbbbbbbbbbbb", "v1.3.1"),
            ("v1.3", "bbbbbbbbbbbb", "untagged"),
            ("untagged", "v1.3-rc1", "v1.3"),
        ):
            with self.subTest(home=home, name=name):
                files = good()
                files[f"linux/{home}/{name}/series.json"] = series(BASE, "")
                problem = f"lies under {home}/, and its name's release is {release}"
                self.assert_problem(files, f"linux/{home}/{name}", problem)

    def test_base_under_its_release(self) -> None:
        files = good()
        for path in (
            "v1.2/v1.2-rc2-470-g7e1392a42ea2",
            "v1.2/v1.2-12-g7e1392a42ea2-dirty",
            "v1.2.3/v1.2.3-5-g7e1392a42ea2",
            "v11.1.0/v11.1.0-rc2-13-g7e1392a42ea2",
            "untagged/7e1392a42ea2",
            "untagged/7e1392a42ea2-dirty",
        ):
            whole = "7e1392a42ea2" + 28 * "e"
            files[f"linux/{path}/series.json"] = series(whole, "") | {"base": whole}
        self.assertEqual(problems(files), [])

    def test_no_day(self) -> None:
        for day in ("2026/02/30", "2026/13/01", "2026/1/02", "2026/01/00"):
            with self.subTest(day=day):
                files = good()
                files[f"linux/{day}/{TIP}/series.json"] = series(TIP, "", TIP)
                problem = "is no day of the calendar, YYYY/MM/DD"
                self.assert_problem(files, f"linux/{day}", problem)

    def test_stray_directory_of_a_project(self) -> None:
        for top in ("series", "v1.2-rc1", "v1.2-3-g0123456789ab", "2026-01-02"):
            with self.subTest(top=top):
                files = good()
                files[f"linux/{top}/{TIP}/series.json"] = series(TIP, "", TIP)
                wanted = (f"linux/{top}", "is no year, release or untagged")
                self.assertEqual(problems(files)[0], wanted)

    def test_posted_on_another_day(self) -> None:
        files = good()
        at(files, POSTED)["date"] = "2026-01-01T23:59:59Z"
        problem = "was posted on 2026/01/01/, and lies under 2026/01/02/"
        self.assert_problem(files, POSTED, problem)

    def test_series_in_two_places(self) -> None:
        """A series lies in one place, the one its commits lie in."""
        files = good()
        later = f"linux/2026/01/04/{APPLIED}"
        for path in [path for path in files if path.startswith(f"{DAY}/{APPLIED}/")]:
            if not path.startswith(f"{COMMIT}/"):
                files[path.replace(f"{DAY}/{APPLIED}", later)] = files.pop(path)
        at(files, f"{later}/series.json")["date"] = "2026-01-04T00:00:00Z"
        self.assert_problem(files, later, f"which {DAY}/{APPLIED}/ holds as well")

    def test_series_with_no_files_of_its_own(self) -> None:
        mine = f"{DAY}/{APPLIED}/"
        files = {
            path: data
            for path, data in good().items()
            if not path.startswith(mine) or path.startswith(f"{COMMIT}/")
        }
        self.assertEqual(problems(files), [])

    def test_series_applied_twice(self) -> None:
        """A series applied again on a newer base became another commit."""
        files = good()
        again = f"{DAY}/{APPLIED}/v1.3-1-gfedcba987654/series.json"
        files[again] = series(OTHER, APPLIED, OTHER) | {"base_name": "v1.3"}
        self.assertEqual(problems(files), [])

    def test_commit_outside_its_series(self) -> None:
        name = COMMIT.rpartition("/")[2]
        files = {
            path.replace(COMMIT, f"{DAY}/{name}"): data for path, data in good().items()
        }
        problem = f"names {APPLIED}, and lies outside its directory"
        self.assert_problem(files, f"{DAY}/{name}/series.json", problem)

    def test_commit_in_another_series(self) -> None:
        for message_id, named in ((UNAPPLIED, UNAPPLIED), ("", "no Message-ID")):
            with self.subTest(message_id=message_id):
                files = good()
                at(files, SERIES)["message_id"] = message_id
                problem = f"lies in {APPLIED}/, and names {named}"
                self.assert_problem(files, SERIES, problem)

    def test_series_json_of_a_tool_of_a_series(self) -> None:
        """A directory in a series that holds series.json is a commit's."""
        files = good()
        tool = f"{DAY}/{APPLIED}/b4"
        files[f"{tool}/series.json"] = series(TIP, APPLIED, TIP)
        found = problems(files)
        self.assertEqual(found[0], (tool, validate.TOOL_SERIES))

    def test_commit_in_two_places(self) -> None:
        copy = f"linux/2026/01/05/{COMMIT.rpartition('/')[2]}"
        found = dict(problems(copied(SERIES, f"{copy}/series.json")))
        self.assertIn(f"which {COMMIT}/ holds as well", found[copy])
        outside = f"names {APPLIED}, and lies outside its directory"
        self.assertEqual(found[f"{copy}/series.json"], outside)

    def test_file_above_a_commit(self) -> None:
        stray = (
            "README",
            "linux/README",
            "linux/series.json",
            "linux/v1.2/x.json",
            "linux/2026/01/02/x.json",
        )
        for path in stray:
            with self.subTest(path=path):
                files = good()
                files[path] = "{}"
                self.assert_problem(files, path, "lies under no commit or series")

    def test_file_in_another_place(self) -> None:
        for file, path in (
            (SERIES, f"{COMMIT}/make/series.json"),
            (SERIES, POSTED),
            (POSTED, SERIES),
            (OBJECTS, f"{COMMIT}/objects.json"),
            (OBJECTS, f"{COMMIT}/{TINY}/objects.json"),
            (OBJECTS, f"{DAY}/{APPLIED}/objects/{HEX}.json"),
        ):
            with self.subTest(path=path):
                found = problems(copied(file, path))
                self.assertEqual({where for where, _ in found}, {path})

    # A commit's series.json.

    def test_series_directory(self) -> None:
        path = SERIES.replace("g0123456789ab", "gfedcba987654")
        self.assert_problem(copied(SERIES, path), path, f"does not name {TIP}")

    def test_commit_without_series(self) -> None:
        tip = f"{DAY}/v1.2-4-g0123456789ab"
        files, _ = refiled(tip, TIP)
        del files[f"{tip}/series.json"]
        missing = "is missing; each commit that has a record"
        self.assert_problem(files, f"{tip}/series.json", missing)

    def test_build_without_series(self) -> None:
        files: Files = {MAKE.replace(COMMIT, "linux/v1.2/v1.2"): good()[MAKE]}
        missing = "is missing; each commit that has a record"
        self.assert_problem(files, BASE_SERIES, missing)

    def test_commit_in_a_series_without_series(self) -> None:
        """Without series.json, a directory in a series is a tool's."""
        files = good()
        del files[SERIES]
        found = dict(problems(files))
        problem = "its subject is a commit; a commit's directory there holds"
        self.assertIn(problem, found[CHECKPATCH])

    def test_commit_without_records(self) -> None:
        files = {
            path.replace(COMMIT, "linux/v1.2/v1.2"): data
            for path, data in good().items()
            if path in (KEPT, OBJECTS)
        }
        self.assertEqual(problems(files), [])

    def test_commit_from_no_message(self) -> None:
        """A branch's tip lies directly under its day."""
        tip = f"{DAY}/v1.2-4-g0123456789ab"
        files, _ = refiled(tip, TIP)
        self.assertEqual(problems(files), [])
        at(files, f"{tip}/series.json")["cover"] = dict(COVER)
        self.assertEqual(problems(files), [])

    def test_cover_malformed(self) -> None:
        for field, value, problem in (
            ("date", "2026-09-29T12:19:18+02:00", "does not match"),
            ("revision", 0, "less than the minimum"),
            ("revision", "1", "is not of type 'integer'"),
            ("subject", "", "non-empty"),
            ("text", None, "is not of type 'string'"),
            ("thread", "", "Additional properties"),
        ):
            with self.subTest(field=field, value=value):
                files = good()
                at(files, SERIES)["cover"] = COVER | {field: value}
                self.assert_problem(files, SERIES, problem)
        files = good()
        at(files, SERIES)["cover"] = dict(COVER)
        self.assertEqual(problems(files), [])
        del at(files, SERIES)["cover"]["change_id"]
        self.assert_problem(files, SERIES, "'change_id' is a required property")

    def test_series_last_commit(self) -> None:
        files = good()
        commits = at(files, SERIES)["commits"]
        commits.append({**commits[0], "commit": BASE})
        self.assert_problem(files, SERIES, "neither its last one nor")

    def test_series_of_a_base(self) -> None:
        files = good()
        at(files, BASE_SERIES)["commit"] = TIP
        self.assert_problem(files, BASE_SERIES, "neither its last one nor")

    def test_a_cover_with_prefixes(self) -> None:
        cover = {"subject": "A topic", "author": "A <a@example.org>"}
        cover |= {"date": "2026-01-02T03:04:05Z", "change_id": "", "revision": 1}
        files = good()
        at(files, SERIES)["cover"] = cover | {"text": "", "prefixes": ["RFC"]}
        self.assertEqual(problems(files), [])
        # PATCH and the revision are no prefix of a cover's, and nor is none.
        for prefixes in (["[RFC]"], ["RFC", "RFC"], ["RFC net"], list[str]()):
            with self.subTest(prefixes=prefixes):
                at(files, SERIES)["cover"]["prefixes"] = prefixes
                self.assert_problem(files, SERIES, "cover/prefixes")

    def test_series_without_lists(self) -> None:
        files = good()
        del at(files, SERIES)["lists"]
        self.assert_problem(files, SERIES, "'lists' is a required property")

    def test_series_list_not_lowercase(self) -> None:
        files = good()
        at(files, SERIES)["lists"] = ["Linux-Kernel@vger.kernel.org"]
        self.assert_problem(files, SERIES, "lists/0: 'Linux-Kernel@vger.kernel.org'")

    # A record's command (commands.json).

    def test_commands(self) -> None:
        listed: Json = json.loads((validate.HERE / "commands.json").read_text("utf-8"))
        self.assertEqual(set(listed), {"schema", "projects"})
        self.assertTrue(listed["projects"])
        for project, of in listed["projects"].items():
            self.assertEqual(set(of), {"env", "commands"})
            self.assertTrue(of["commands"])
            for names in of["env"].values():
                self.assertTrue(all(isinstance(name, str) for name in names))
            for command in of["commands"]:
                with self.subTest(project=project, command=command):
                    self.check_command(command)

    def check_command(self, command: Json) -> None:
        self.assertEqual(set(command) - {"argv"}, {"command", "record", "reads"})
        self.assertIsInstance(command.get("argv", ""), str)
        self.assertIsInstance(command["command"], str)
        self.assertIn(command["reads"], ("build", "commit", "series"))
        self.assertIsInstance(command["record"], str)
        self.assertRegex(command["record"], r"\A[^/]+(/[^/]+)*\.json\Z")
        # Under a series, series.json is its own, and a directory that holds
        # one a commit's.
        if command["reads"] == "series":
            self.assertNotRegex(command["record"], r"\A([^/]+/)?series\.json\Z")
        # Under a commit, config/ and objects/ hold the files of its builds.
        else:
            self.assertNotRegex(command["record"], r"\A(config|objects)/")

    def test_unknown_command(self) -> None:
        for path, to in (
            (CHECKPATCH, f"{COMMIT}/checkpatch.json"),
            (HTMLDOCS, f"{COMMIT}/make/allconfig/filesystems.json"),
            (MAKE, f"{COMMIT}/make/modules.json"),
            (SPARSE, f"{COMMIT}/lint/init/main.o.json"),
            # No directory holds a build.
            (MAKE, f"{COMMIT}/{TINY}/make/all.json"),
            (SHAZAM, SHAZAM.replace("shazam", "am")),
        ):
            with self.subTest(to=to):
                self.assertEqual(problems(moved(path, to)), [(to, UNKNOWN)])

    def test_project_without_builds(self) -> None:
        files = good()
        commit = {"project": "qemu", "commit": TIP}
        configure = entry("configure --target-list=x86_64-softmmu", {"CC": "clang"})
        tip = f"qemu/2026/01/02/{TIP}"
        files[f"{tip}/series.json"] = series(TIP, "", TIP)
        files[f"{tip}/configure.json"] = record(commit, configure)
        # An ARCH names no build where there is none.
        files[f"{tip}/make/all.json"] = record(commit, entry("make", GCC))
        self.assertEqual(problems(files), [])
        # Each project has its own commands.
        path = f"{tip}/sparse/init/main.o.json"
        files[path] = record(commit, entry("make -s C=2 init/main.o"))
        self.assertEqual(problems(files), [(path, UNKNOWN)])

    def test_unknown_project(self) -> None:
        files = good()
        path = f"xen/2026/01/02/{TIP}/make/all.json"
        files[f"xen/2026/01/02/{TIP}/series.json"] = series(TIP, "", TIP)
        files[path] = record({"project": "xen", "commit": TIP}, entry("make"))
        self.assertEqual(problems(files), [(path, NO_PROJECT)])

    def test_command_named_in_part(self) -> None:
        path = f"{COMMIT}/make/tinyconfig.json"
        files = good()
        configure = built(TINY, entry("make -s tinyconfig", CLANG, config=CONFIG))
        files[path] = record({"commit": TIP}, configure)
        self.assertEqual(problems(files), [])

    def test_command_of_another_level(self) -> None:
        checkpatch = f"scripts/checkpatch.pl --git {BASE}..{TIP}"
        sent = record({"message_id": APPLIED}, entry(checkpatch))
        shazam = record({"commit": TIP}, entry(f"b4 shazam {APPLIED}"))
        cases: tuple[tuple[str, Json, str, str], ...] = (
            (
                f"{DAY}/{APPLIED}/checkpatch.pl.json",
                sent,
                "a series",
                "the commit",
            ),
            (f"{COMMIT}/b4/shazam.json", shazam, "the commit", "a series"),
        )
        for path, data, here, there in cases:
            with self.subTest(path=path):
                files = good()
                files[path] = data
                problem = f"lies under {here}, and commands.json has it under {there}"
                self.assert_problem(files, path, problem)

    # An entry's verdict.

    def test_pass_with_exit(self) -> None:
        files = good()
        first_entry(files, CHECKPATCH)["exit"] = 2
        problem = "entry 1 is a pass, and its exit status is 2"
        self.assert_problem(files, CHECKPATCH, problem)

    def test_fail_with_exit_0(self) -> None:
        files = good()
        first_entry(files, CHECKPATCH).update(status="fail", output="WARNING: x\n")
        self.assertEqual(problems(files), [])

    def test_skip_without_output(self) -> None:
        files = good()
        first_entry(files, TEST)["status"] = "skip"
        self.assert_problem(files, TEST, "entry 1 is a skip, and has no output")

    def test_skip_with_its_reason(self) -> None:
        files = good()
        first_entry(files, TEST).update(status="skip", output="no scratch device\n")
        self.assertEqual(problems(files), [])

    def test_skip_expected_or_not(self) -> None:
        reason = "nvme_trtype=rdma is not supported in this test\n"
        for expected in (True, False):
            with self.subTest(expected=expected):
                files = good()
                skip: Json = {"status": "skip", "output": reason, "expected": expected}
                first_entry(files, TEST).update(skip)
                self.assertEqual(problems(files), [])

    def test_expected_of_no_skip(self) -> None:
        for status in ("pass", "fail", "error"):
            with self.subTest(status=status):
                files = good()
                first_entry(files, TEST).update(status=status, expected=True)
                first_entry(files, TEST)["exit"] = 0 if status == "pass" else 1
                problem = f"entry 1 is a {status}, and only a skip is expected or not"
                self.assert_problem(files, TEST, problem)

    def test_expected_is_a_boolean(self) -> None:
        files = good()
        skip: Json = {"status": "skip", "output": "/dev/nvme0n2 has metadata\n"}
        first_entry(files, TEST).update(skip, expected="yes")
        self.assert_problem(files, TEST, "'yes' is not of type 'boolean'")

    # What a record may hold.

    def test_home(self) -> None:
        leaks: Json = {
            "command": "make -s -C /home/dev/linux C=2 init/main.o",
            "output": "/Users/dev/linux/init/main.c:15:2: warning: x\n",
            "env": {**CLANG, "KCFLAGS": "-I/home/dev/include"},
        }
        for field, leak in leaks.items():
            with self.subTest(field=field):
                files = good()
                first_entry(files, SPARSE)[field] = leak
                self.assert_problem(files, SPARSE, "entry 1 names a home directory")

    def test_home_where_a_path_starts(self) -> None:
        for output in (
            "cannot open \N{LEFT SINGLE QUOTATION MARK}/home/dev/main.s\n",
            "make KCFLAGS=-I/home/dev/include\n",
            "-/home/dev/linux/init/main.c\n",
            "see file:///Users/dev/linux/README\n",
        ):
            with self.subTest(output=output):
                files = good()
                first_entry(files, SPARSE)["output"] = output
                self.assert_problem(files, SPARSE, "entry 1 names a home directory")

    def test_home_inside_a_path(self) -> None:
        files = good()
        first_entry(files, SPARSE)["output"] = "~/linux/fs/home/dev.c:1: warning: x\n"
        self.assertEqual(problems(files), [])

    def test_unknown_version(self) -> None:
        files = good()
        for version in (0, 2):
            with self.subTest(version=version):
                at(files, SPARSE)["schema"] = version
                self.assert_problem(files, SPARSE, f"schema {version} is not a version")

    def test_no_version(self) -> None:
        files = good()
        del at(files, SERIES)["schema"]
        self.assert_problem(files, SERIES, "has no integer schema")

    def test_not_json(self) -> None:
        files = good()
        files[SPARSE] = "{"
        self.assert_problem(files, SPARSE, "is not JSON")

    def test_not_an_object(self) -> None:
        files = good()
        files[SPARSE] = "[]"
        self.assert_problem(files, SPARSE, "is not a JSON object")

    def test_host_name(self) -> None:
        files = good()
        first_entry(files, TEST)["invocations"][0]["machine"]["hostname"] = "host-1"
        self.assert_problem(files, TEST, "'hostname' was unexpected")

    def test_invocation_field(self) -> None:
        files = good()
        del first_entry(files, TEST)["invocations"][0]["run"]
        self.assert_problem(files, TEST, "'run' is a required property")

    def test_metrics(self) -> None:
        files = good()
        count = {"name": "write_merges", "value": 3, "unit": "", "better": "higher"}
        first_entry(files, TEST)["invocations"][0]["metrics"] = [count]
        self.assertEqual(problems(files), [])
        for field, value, problem in (
            ("name", "", "should be non-empty"),
            ("value", "3", "is not of type 'number'"),
            ("unit", None, "is not of type 'string'"),
            ("better", "more", "is not one of ['higher', 'lower']"),
            ("spread", 0.1, "'spread' was unexpected"),
        ):
            with self.subTest(field=field):
                first_entry(files, TEST)["invocations"][0]["metrics"] = [
                    {**count, field: value}
                ]
                self.assert_problem(files, TEST, problem)
        del count["better"]
        first_entry(files, TEST)["invocations"][0]["metrics"] = [count]
        self.assert_problem(files, TEST, "'better' is a required property")

    def test_histograms(self) -> None:
        files = good()
        exact, ranged = {"from": 4096, "count": 7}, {
            "from": 8192,
            "to": 16384,
            "count": 1,
        }
        sizes: Json = {"name": "read_size", "unit": "B", "buckets": [exact, ranged]}
        run = first_entry(files, TEST)["invocations"][0]
        run["histograms"] = [sizes, {**sizes, "name": "latency", "unit": "ns"}]
        self.assertEqual(problems(files), [])
        broken: tuple[tuple[list[Json], str], ...] = (
            ([], "should be non-empty"),
            ([{**sizes, "name": ""}], "should be non-empty"),
            ([{**sizes, "unit": None}], "is not of type 'string'"),
            ([{**sizes, "better": "lower"}], "'better' was unexpected"),
            ([{**sizes, "buckets": []}], "should be non-empty"),
            ([{**sizes, "buckets": [{"from": 1}]}], "'count' is a required property"),
            ([{**sizes, "buckets": [{**exact, "count": 0}]}], "less than the minimum"),
            ([{**sizes, "buckets": [{**exact, "from": 0.5}]}], "not of type 'integer'"),
            (
                [{**sizes, "buckets": [{**ranged, "to": 8192}]}],
                "from 8192 ends at 8192",
            ),
            (
                [{**sizes, "buckets": [ranged, exact]}],
                "a bucket from 4096 follows the bucket from 8192",
            ),
            (
                [{**sizes, "buckets": [exact, exact]}],
                "a bucket from 4096 follows the bucket from 4096",
            ),
            (
                [{**sizes, "buckets": [ranged, {"from": 16383, "count": 1}]}],
                "a bucket from 16383 starts before 16384",
            ),
            ([sizes, sizes], "has the histogram read_size twice in one invocation"),
        )
        for held, problem in broken:
            with self.subTest(problem=problem):
                run["histograms"] = held
                self.assert_problem(files, TEST, problem)
        run["histograms"] = [
            {**sizes, "buckets": [ranged, {"from": 16384, "count": 1}]}
        ]
        self.assertEqual(problems(files), [])

    def test_same_run_with_other_histograms(self) -> None:
        files = good()
        entries = at(files, SPARSE)["entries"]
        entries.append({**entries[0], "invocations": [invocation()]})
        counted = {"name": "size", "unit": "B", "buckets": [{"from": 1, "count": 2}]}
        entries[1]["invocations"][0]["histograms"] = [counted]
        self.assertEqual(problems(files), SAME_RUN)

    def test_job(self) -> None:
        files = good()
        first_entry(files, TEST)["job"] = CONFIG
        self.assertEqual(problems(files), [])
        first_entry(files, TEST)["job"] = "atomic-merge.fio"
        self.assert_problem(files, TEST, "does not match")

    def test_subject_field(self) -> None:
        files = good()
        at(files, SPARSE)["subject"]["build"] = build(TINY)
        self.assert_problem(files, SPARSE, "'build' was unexpected")

    def test_build_field(self) -> None:
        files = good()
        del first_entry(files, SPARSE)["build"]["compiler"]
        problem = "entries/0/build: 'compiler' is a required"
        self.assert_problem(files, SPARSE, problem)

    def test_line_break_after_commit(self) -> None:
        files = good()
        at(files, CHECKPATCH)["subject"]["commit"] = TIP + "\n"
        self.assert_problem(files, CHECKPATCH, "subject/commit: ")

    # What a tree may hold.

    def test_stray_file(self) -> None:
        for path in (
            f"{COMMIT}/cover.mbx",
            "linux/v1.2/v1.2/config",
            f"{COMMIT}/{TINY}/config",
            f"{COMMIT}/make/config",
            f"{COMMIT}/.config",
            f"{COMMIT}/b4/mbox.mbx",
            f"{DAY}/{APPLIED}/b4/mbox.mbx",
            f"{DAY}/{APPLIED}/config",
            f"{DAY}/{APPLIED}/config/{HEX}.config",
        ):
            with self.subTest(path=path):
                files = good()
                files[path] = "CONFIG_EXAMPLE=y\n"
                self.assert_problem(files, path, "is not a file the format names")

    def test_symbolic_link(self) -> None:
        with tree(good()) as root:
            (root / COMMIT / "sparse.json").symlink_to(root / SPARSE)
            (root / "linux/v1.3").symlink_to(root / COMMIT, target_is_directory=True)
            found = list(validate.check(root))
        links = [f"{COMMIT}/sparse.json", "linux/v1.3"]
        self.assertEqual(found, [(link, "is a symbolic link") for link in links])

    def test_hidden_directory(self) -> None:
        files = good()
        files[".git/HEAD"] = "ref: refs/heads/records\n"
        files[f"{COMMIT}/.cache/stray.json"] = "{"
        self.assertEqual(problems(files), [])

    def test_linked_worktree(self) -> None:
        files = good()
        files[".git"] = "gitdir: ../.git/worktrees/records\n"
        self.assertEqual(problems(files), [])

    # The command.

    def run_main(self, files: Files) -> tuple[int, str]:
        printed = io.StringIO()
        with tree(files) as root, contextlib.redirect_stdout(printed):
            status = validate.main(["--records", str(root)])
        return status, printed.getvalue()

    def test_main(self) -> None:
        self.assertEqual(self.run_main(good()), (0, ""))

    def test_main_prints_problems(self) -> None:
        path = f"{COMMIT}/cover.mbx"
        files = good()
        files[path] = "From: A Developer <dev@example.org>\n\n"
        printed = f"{path}: is not a file the format names\n"
        self.assertEqual(self.run_main(files), (1, printed))

    def test_main_without_records(self) -> None:
        printed = io.StringIO()
        with (
            tree({}) as root,
            contextlib.redirect_stderr(printed),
            self.assertRaises(SystemExit) as raised,
        ):
            validate.main(["--records", str(root / "none")])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("is not a directory", printed.getvalue())

    def test_resources_unit_and_processes(self) -> None:
        files = good()
        inv = cast("dict[str, object]", files[MAKE])
        entries = cast("list[dict[str, object]]", inv["entries"])
        run = cast("list[dict[str, object]]", entries[0]["invocations"])[0]
        run["resources"] = {
            "cpu": {"seconds": 1.0},
            "unit": "kdevops-bench.service",
            "cgroup": "/user.slice/user-1000.slice/kdevops-bench.service",
            "processes": ["fio", "python3"],
        }
        run["server"] = {
            "memory": {"peak": 8192},
            "unit": "vllm@lmcache-fs.service",
            "cgroup": "/user.slice/user-1000.slice/vllm@lmcache-fs.service",
            "processes": [".vllm-wrapped", "VLLM::EngineCor", "python3.13"],
        }
        self.assertEqual(problems(files), [])

        bad_cases: tuple[dict[str, object], ...] = (
            {"unit": ""},
            {"cgroup": ""},
            {"processes": []},
            {"processes": ["fio", "fio"]},
            {"processes": [""]},
        )
        for bad_res in bad_cases:
            with self.subTest(bad_res=bad_res):
                broken = good()
                b_entries = cast(
                    "list[dict[str, object]]",
                    cast("dict[str, object]", broken[MAKE])["entries"],
                )
                b_run = cast("list[dict[str, object]]", b_entries[0]["invocations"])[0]
                b_run["resources"] = bad_res
                self.assertTrue(problems(broken))

    def test_report_frontmatter_scope(self) -> None:
        report_path = "linux/v1.2/v1.2/report.md"
        good_cases = (
            "<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->\n\n# Plain\n",
            "# Plain with rule\n\n---\n\nBody.\n",
            (
                "<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->\n"
                "---\nscope: syscall-replay\n---\n\n# Scoped\n"
            ),
            (
                "---\n# SPDX-License-Identifier: copyleft-next-0.3.1\n"
                "scope:\n  - syscall-replay\n"
                "  -\tkvcache-bench/lmcache-fs\n---\n\n# List\n"
            ),
        )
        for text in good_cases:
            with self.subTest(text=text):
                files = good()
                files[report_path] = text
                self.assertEqual(problems(files), [])

        bad_cases = (
            ("---\nscope: syscall-replay\n# Unclosed\n", "unclosed frontmatter"),
            ("---\n---\n\n# Empty header\n", "empty report scope"),
            ("---\nunknown: foo\n---\n\n# Bad key\n", "unknown frontmatter"),
            ("---\nscope:\n---\n\n# Empty\n", "empty report scope"),
            (
                "---\nscope: a,\n---\n\n# Trailing comma\n",
                "empty entry in report scope",
            ),
            ("---\nscope: a\n  - b\n---\n\n# Mixed\n", "unknown frontmatter"),
            ("---\nscope: a\nscope: b\n---\n\n# Dup\n", "duplicate scope"),
            ("---\nscope:\n  -\n---\n\n# Bare dash\n", "invalid report scope"),
            ("---\nscope: /leading\n---\n\n# Leading slash\n", "invalid report scope"),
            ("---\nscope: trailing/\n---\n\n# Trailing\n", "invalid report scope"),
            ("---\nscope: a//b\n---\n\n# Double slash\n", "invalid report scope"),
            ("---\nscope: bad scope\n---\n\n# Space\n", "invalid report scope"),
        )
        for text, expected in bad_cases:
            with self.subTest(expected=expected):
                files = good()
                files[report_path] = text
                self.assert_problem(files, report_path, expected)

    def test_per_run_report(self) -> None:
        sibling_md = MAKE.removesuffix(".json") + ".md"
        files = good()
        files[sibling_md] = "# Run summary\n\n- Decode-bound.\n"
        self.assertEqual(problems(files), [])

        leaked = good()
        leaked[sibling_md] = "See /home/alice/log\n"
        self.assert_problem(leaked, sibling_md, "home directory")

        orphan = good()
        orphan_md = "linux/v1.2/v1.2/make/orphan.md"
        orphan[orphan_md] = "# Orphan\n"
        self.assert_problem(orphan, orphan_md, "not a file the format names")

    def test_comparison_studies(self) -> None:
        run0: Json = {
            "label": "mdts=5",
            "project": "linux",
            "commit": "v1.2",
            "build": "tinyconfig/x86_64/clang",
            "record": "fstests/xfs_4k/generic/001",
        }
        run1: Json = {
            "label": "mdts=9",
            "project": "linux",
            "commit": "v1.2",
            "build": "tinyconfig/x86_64/clang",
            "record": "fstests/xfs_4k/generic/001",
            "shape": "deadbeef",
        }
        study: Json = {
            "title": "Geometry sweep",
            "summary": "Compare mdts values.",
            "baseline": 0,
            "metrics": ["nvme_write_ios"],
            "histograms": ["nvme_write_size", "nvme_write_alignment"],
            "runs": [run0, run1],
        }
        files = good()
        files["comparisons/geometry-sweep.json"] = study
        files["comparisons/geometry-sweep.md"] = "# Notes\n\nDetails.\n"
        self.assertEqual(problems(files), [])

        orphan = good()
        orphan["comparisons/orphan.md"] = "# Orphan\n"
        self.assert_problem(
            orphan, "comparisons/orphan.md", "has no matching comparisons/orphan.json"
        )

        too_few = good()
        too_few["comparisons/one.json"] = study | {"runs": [run0]}
        self.assert_problem(
            too_few, "comparisons/one.json", "must list at least two runs"
        )

        bad_base = good()
        bad_base["comparisons/base.json"] = study | {"baseline": 5}
        self.assert_problem(bad_base, "comparisons/base.json", "baseline: must be")

        bad_slug = good()
        bad_slug["comparisons/index.json"] = study
        self.assert_problem(
            bad_slug, "comparisons/index.json", "has invalid study name"
        )

        bool_base = good()
        bool_base["comparisons/bool.json"] = study | {"baseline": True}
        self.assert_problem(bool_base, "comparisons/bool.json", "baseline: must be")

        empty_build = good()
        empty_build["comparisons/build.json"] = study | {
            "runs": [run0 | {"build": "//"}, run1]
        }
        self.assert_problem(
            empty_build,
            "comparisons/build.json",
            "must be <config>/<arch>/<compiler>",
        )

        dup_label = good()
        dup_label["comparisons/dup.json"] = study | {
            "runs": [run0, run1 | {"label": "mdts=5"}]
        }
        self.assert_problem(dup_label, "comparisons/dup.json", "duplicates 'mdts=5'")

        bad_hist = good()
        bad_hist["comparisons/hist.json"] = study | {
            "histograms": ["nvme_write_size", ""]
        }
        self.assert_problem(
            bad_hist,
            "comparisons/hist.json",
            "histograms: must be a list of non-empty strings",
        )

        unknown_key = good()
        unknown_key["comparisons/extra.json"] = study | {"extra": 1}
        self.assert_problem(
            unknown_key, "comparisons/extra.json", "has unknown key 'extra'"
        )

        nested = good()
        nested["comparisons/sub/a.json"] = study
        self.assert_problem(
            nested, "comparisons/sub/a.json", "is not a file the format names"
        )

        stray = good()
        stray["comparisons/notes.txt"] = "stray\n"
        self.assert_problem(
            stray, "comparisons/notes.txt", "is not a file the format names"
        )

        home_leak = good()
        home_leak["comparisons/home.json"] = study | {"summary": "from /home/alice/x"}
        self.assert_problem(
            home_leak,
            "comparisons/home.json",
            "names a home directory; write it as ~",
        )

    def test_comparison_study_render_validate_parity(self) -> None:
        """Every study field render reads must be validated, and vice versa."""
        render_study_keys = {f.name for f in dataclasses.fields(render.Study)} - {
            "slug",
            "report",
        }
        render_run_keys = {f.name for f in dataclasses.fields(render.StudyRun)}
        self.assertEqual(validate.STUDY_KEYS, render_study_keys)
        self.assertEqual(validate.STUDY_RUN_KEYS, render_run_keys)
        self.assertEqual(validate.COMPARISONS, render.COMPARISONS)
        self.assertEqual(validate.STUDY_SLUG.pattern, render.STUDY_SLUG.pattern)

        files = good()
        files["comparisons/parity-check.json"] = {
            "title": "Parity check",
            "summary": "Round-trip check.",
            "baseline": 0,
            "metrics": ["nvme_write_ios"],
            "histograms": ["nvme_write_size"],
            "runs": [
                {
                    "label": "base",
                    "project": "linux",
                    "commit": "v1.2",
                    "build": "tinyconfig/x86_64/clang",
                    "record": "fstests/xfs_4k/generic/001",
                },
                {
                    "label": "head",
                    "project": "linux",
                    "commit": "v1.2",
                    "build": "tinyconfig/x86_64/clang",
                    "record": "fstests/xfs_4k/generic/001",
                    "shape": "deadbeef",
                },
            ],
        }
        files["comparisons/parity-check.md"] = "# Parity\n\nNotes.\n"
        with tree(files) as root:
            self.assertEqual(list(validate.check(root)), [])
            studies = render.load_studies(root)
            self.assertEqual(len(studies), 1)
            loaded = studies[0]
            self.assertEqual(loaded.slug, "parity-check")
            self.assertEqual(loaded.metrics, ("nvme_write_ios",))
            self.assertEqual(loaded.histograms, ("nvme_write_size",))
            self.assertIn("Notes.", loaded.report)

    def test_device_product_and_spec_valid(self) -> None:
        files = good()
        rec = cast("Json", files[TEST])
        machine = rec["entries"][0]["invocations"][0]["machine"]
        machine["nvme"] = [
            {
                "name": "nvme0",
                "model": "SAMSUNG MZALC4T0HBL1-00B07",
                "product": "PM9E1",
            }
        ]
        machine["device"] = {
            "model": "SAMSUNG MZALC4T0HBL1-00B07",
            "product": "PM9E1",
            "size": 4096805658624,
            "spec": {
                "segment": "datacenter",
                "seq_read_b_s": 14500000000,
                "seq_write_b_s": 12600000000,
                "seq_io_size": 131072,
                "seq_qd": 32,
                "rand_read_iops": 2000000,
                "rand_write_iops": 2640000,
                "rand_io_size": 4096,
                "rand_read_qd": 512,
                "rand_write_qd": 128,
                "lba_size": 4096,
                "steady_state": True,
                "dwpd": 3,
                "url": "https://semiconductor.samsung.com/ssd/pc-ssd/pm9e1/",
                "source_url": "https://semiconductor.samsung.com/news-events/tech-blog/samsung-pm9e1-inside-the-leading-ai-optimized-pcie-gen5-ssd/",
            },
        }
        with tree(files) as root:
            self.assertEqual(list(validate.check(root)), [])


if __name__ == "__main__":
    unittest.main()
