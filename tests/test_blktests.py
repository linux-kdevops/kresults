# SPDX-License-Identifier: copyleft-next-0.3.1
"""Test blktests: a run's results become records validate accepts."""

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

import blktests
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
VERSION = "v2026.10.01-3-g0123456789ab"
# The facts of the machine under test, as the run copies them.
MACHINE = {
    "arch": "x86_64\n",
    "cpuinfo": "".join(
        f"processor\t: {cpu}\nmodel name\t: Example CPU\nflags\t\t: fpu\n\n"
        for cpu in range(2)
    ),
    "meminfo": "MemTotal:        2048 kB\nMemFree:         1024 kB\n",
    "version": f"{VERSION}\n",
}
PASSED = (
    "runtime\t1.682s\ndescription\tscan loop device partitions\n"
    "exit_status\t0\ndate\t2026-11-17 18:02:52\nstatus\tpass\n"
)
FAILED = PASSED.replace("status\tpass", "status\tfail\nreason\toutput")
NOT_RUN = "description\tpartscan\ndate\t2026-11-17 19:03:01\nstatus\tnot run\n"
# What check prints, not on a terminal, of tests that did not run.
STDOUT = (
    "loop/004 (partscan)\n"
    "loop/004 (partscan (twice))                [not run]\n"
    "    systemd version is older than 259\n"
    "    and no udev runs\n"
    "loop/005 (partscan) [passed]\n"
    "    runtime    ...  0.130s\n"
    "block/004 => nvme0n1 (discard) [not run]\n"
    "    the device does not discard\n"
    "block/*** => nvme0n1 [not run]\n"
    "    the group needs a module\n"
)
# What check printed of three NVMe tests it did not run, and their results:
# one with a reason that names the kernel's device, and one that ran
# before it gave up, which prints its run time above its reason.
SKIPPED = (
    "nvme/002 (tr=rdma) (create many subsystems and test discovery) [not run]\n"
    "    nvme_trtype=rdma is not supported in this test\n"
    "nvme/035 => nvme-QEMU_NVMe_Ctrl_nvme0_2 (tr=loop) (run mkfs and data"
    " verification fio job on an NVMeOF passthru controller) [not run]\n"
    "    /dev/nvme0n2 required at least 1024m\n"
    "    /dev/nvme0n2 has metadata\n"
    "nvme/071 (tr=fc) (test nvme-fc marginal path handling) [not run]\n"
    "    runtime    ...  0.046s\n"
    "    fcloop does not support set_marginal_rport\n"
)
# What check printed on a QEMU guest whose devices it was given by their
# links, by the group asked for: on an NVMe namespace, without a condition
# and with one, on a device-mapper device, on an array, on a device it made
# itself for want of one, and on none.
LINKED = {
    "block": "block/003 => nvme-QEMU_NVMe_Ctrl_nvme0_1 (run various discard"
    " sizes) [passed]\n"
    "    runtime  ...  0.282s\n",
    "nvme": "nvme/035 => nvme-QEMU_NVMe_Ctrl_nvme0_1 (tr=loop) (run mkfs and"
    " data verification fio job on an NVMeOF passthru controller) [failed]\n"
    "    runtime  ...  12.017s\n"
    "    --- tests/nvme/035.out\n"
    "nvme/002 (tr=rdma) (create many subsystems and test discovery) [not run]\n"
    "    nvme_trtype=rdma is not supported in this test\n",
    "zbd": f"zbd/001 => blktests-zoned (sysfs and ioctl){' ' * 20} [passed]\n",
    "meta": "meta/020 => nvme-QEMU_NVMe_Ctrl_nvme1_1 nvme-QEMU_NVMe_Ctrl_nvme1_2"
    " (do nothing in test_device_array()) [passed]\n",
    "scsi": f"scsi/009 => sdb (test scsi atomic writes){' ' * 20} [passed]\n",
}
ARRAY = "nvme-QEMU_NVMe_Ctrl_nvme1_1_nvme-QEMU_NVMe_Ctrl_nvme1_2"
# The links of that guest, as find /dev/disk/by-id /dev/mapper prints them.
LINKS = (
    "/dev/disk/by-id/nvme-QEMU_NVMe_Ctrl_nvme0\n"
    "/dev/disk/by-id/nvme-QEMU_NVMe_Ctrl_nvme0_1\n"
    "/dev/disk/by-id/nvme-QEMU_NVMe_Ctrl_nvme0_1-part1\n"
    "/dev/disk/by-id/nvme-QEMU_NVMe_Ctrl_nvme1_1\n"
    "/dev/disk/by-id/nvme-QEMU_NVMe_Ctrl_nvme1_2\n"
    "/dev/disk/by-id/dm-name-blktests-zoned\n"
    "/dev/mapper/control\n"
    "/dev/mapper/blktests-zoned\n"
)
NVME = "nvme-QEMU_NVMe_Ctrl_nvme0_2_tr_loop"
SKIPS = ("nodev_tr_rdma/nvme/002", f"{NVME}/nvme/035", "nodev_tr_fc/nvme/071")
# Each of those skips as a list of expected skips has it.
LISTED = (
    "nodev_tr_fc nvme/071 fcloop does not support set_marginal_rport\n"
    "nodev_tr_rdma nvme/002 nvme_trtype=rdma is not supported in this test\n"
    f"{NVME} nvme/035 /dev/nvme0n2 required at least 1024m\n"
    f"{NVME} nvme/035 /dev/nvme0n2 has metadata\n"
)
QEMU = "QEMU emulator version 11.0.93 (v11.1.0-rc2-19-gc62733676086)"
INVOCATION = {
    "producer": {"name": "example-ci", "version": "1.0"},
    "origin": "lab-a",
    "run": "run-1",
    "started": "2026-11-17T18:02:52Z",
    "seconds": 2,
    "machine": {"arch": "x86_64", "cpu": "Example CPU", "cpus": 2, "memory": 2097152},
}


@unittest.skipUnless(shutil.which("git"), "blktests reads the tree with git")
class BlktestsTest(unittest.TestCase):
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
        self.config = self.tree / "build" / ".config"
        self.config.parent.mkdir(parents=True)
        self.config.write_text(CONFIG)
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

    def run_on(self, *options: str) -> tuple[int, str, str]:
        """Run blktests on the results: its exit status, then what it printed.

        That is to standard output, then to standard error.
        """
        argv = [f"--results={self.results}", f"--records={self.records}", *options]
        with (
            contextlib.chdir(self.tree),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = blktests.main(argv)
        return status, stdout.getvalue(), stderr.getvalue()

    def filed(self, *options: str) -> tuple[str, str]:
        """File the results, and return what it printed to each stream."""
        argv = ["--producer=example-ci", "--producer-version=1.0", "--run=run-1"]
        argv += ["--config=build/.config", "--configuration=block-layer"]
        status, stdout, stderr = self.run_on(*options, *argv)
        self.assertEqual(status, 0)
        return stdout, stderr

    def file(self, *options: str) -> str:
        """File the results, and return what it printed to standard error."""
        stdout, stderr = self.filed(*options)
        self.assertEqual(stdout, "")
        return stderr

    def read(self, path: str) -> Json:
        self.assertEqual(list(validate.check(self.records)), [])
        return json.loads((self.records / COMMIT / path).read_text("utf-8"))

    def test_a_pass(self) -> None:
        self.result("loop/nodev/loop/001", PASSED)
        self.result("loop/nodev/loop/001.full", "a verbose log\n")
        # What a test left behind is no result.
        self.result("loop/tmpdir.loop.001.qIt/img", "")
        said = self.file()
        digest = hashlib.sha256(CONFIG.encode()).hexdigest()
        kept = f"{COMMIT}/config/{digest}.config"
        written = (
            ("config", kept),
            ("record", f"{COMMIT}/blktests/nodev/loop/001.json"),
        )
        written += (("record", f"{COMMIT}/series.json"),)
        expected = "".join(f"{kind}: {self.records / path}\n" for kind, path in written)
        self.assertEqual(said, expected)
        record = self.read("blktests/nodev/loop/001.json")
        self.assertEqual(set(record["subject"]), {"project", "commit", "test"})
        self.assertEqual(record["subject"]["test"], "loop/001")
        self.assertEqual(len(record["subject"]["commit"]), 40)
        build = {"configuration": ["block-layer"], "arch": "x86_64", "compiler": "gcc"}
        entry: Json = {
            "tools": [{"name": "blktests", "version": "", "build": VERSION}],
            "command": "check loop/001",
            "env": {},
            "build": build,
            "config": f"sha256:{digest}",
            "status": "pass",
            "exit": 0,
            "invocations": [INVOCATION],
        }
        self.assertEqual(record["entries"], [entry])
        self.assertEqual((self.records / kept).read_text(), CONFIG)

    def test_a_fail_with_its_output_and_kernel_log(self) -> None:
        self.result("loop/nodev/loop/002", FAILED)
        self.result("loop/nodev/loop/002.out.bad", f"cannot read {self.home}/img\n")
        self.result("loop/nodev/loop/002.dmesg", "[  12.5] WARNING: at block/x.c\n")
        self.result("loop/nodev/loop/002.full", "a verbose log\n")
        self.file()
        (entry,) = self.read("blktests/nodev/loop/002.json")["entries"]
        self.assertEqual((entry["status"], entry["exit"]), ("fail", 1))
        output = "cannot read ~/img\n[  12.5] WARNING: at block/x.c\n"
        self.assertEqual(entry["output"], output)

    def test_a_fail_that_left_no_file(self) -> None:
        failed = FAILED.replace("exit_status\t0", "exit_status\t3")
        self.result("loop/nodev/loop/003", failed.replace("\toutput", "\texit"))
        self.file()
        (entry,) = self.read("blktests/nodev/loop/003.json")["entries"]
        self.assertEqual((entry["status"], entry["exit"]), ("fail", 3))
        self.assertEqual(entry["output"], "exited with status 3\n")

    def test_a_test_that_did_not_run_leaves_no_record(self) -> None:
        self.result("loop/nodev/loop/001", PASSED)
        self.result("loop/nodev/loop/004", NOT_RUN)
        said = self.file().splitlines()
        self.result("loop.stdout", STDOUT.replace("loop/004", "loop/006"))
        why = "1 of 2 results did not run, and nothing kept their reason"
        self.assertEqual(said[2], f"no record: {why}")
        self.read("blktests/nodev/loop/001.json")
        tests = self.records / COMMIT / "blktests" / "nodev" / "loop"
        self.assertEqual([test.name for test in tests.iterdir()], ["001.json"])

    def test_a_test_that_did_not_run_is_a_skip_with_its_reason(self) -> None:
        self.result("loop/nodev/loop/004", NOT_RUN)
        self.result("block/nvme0n1/block/004", NOT_RUN)
        self.result("block/nvme0n1/block/005", NOT_RUN)
        self.result("block.stdout", STDOUT.replace("discard\n", "discard at all\n"))
        self.result("loop.stdout", STDOUT)
        said = self.file().splitlines()
        why = "1 of 4 results did not run, and nothing kept their reason"
        self.assertEqual(said[4], f"no record: {why}")
        reasons = {
            "nodev/loop/004": "systemd version is older than 259\nand no udev runs\n",
            "nvme0n1/block/004": "the device does not discard\n",
        }
        for test, reason in reasons.items():
            (entry,) = self.read(f"blktests/{test}.json")["entries"]
            verdict: Json = {"status": "skip", "exit": 0, "output": reason}
            self.assertEqual({name: entry[name] for name in verdict}, verdict)
            self.assertEqual(entry["invocations"][0]["seconds"], 0)
        tests = self.records / COMMIT / "blktests" / "nvme0n1" / "block"
        self.assertEqual([test.name for test in tests.iterdir()], ["004.json"])

    def test_a_test_under_a_condition_lies_under_its_directory(self) -> None:
        self.result("nvme/nodev_tr_loop_bd_device/nvme/012", NOT_RUN)
        self.result("nvme/nodev_tr_loop_bd_file/nvme/012", NOT_RUN)
        self.result("nvme/nvme0n1_tr_loop/nvme/035", NOT_RUN)
        self.result("nvme/nvme0n1_tr_loop/nvme/034", PASSED)
        self.result(
            "nvme.stdout",
            "nvme/012 (tr=loop bd=device) (run mkfs (xfs)) [not run]\n"
            "    no xfs\n"
            "nvme/012 (tr=loop bd=file) (run mkfs (xfs))   [not run]\n"
            "    no xfs on a file\n"
            "nvme/035 => nvme0n1 (tr=loop) (run mkfs) [not run]\n"
            "    no passthru\n"
            "nvme/034 => nvme0n1 (tr=loop) (run fio on a passthru) [passed]\n"
            "    runtime  ...  1.682s\n",
        )
        said = self.file().splitlines()
        self.assertEqual(len(said), 6)
        devices: Json = {"TEST_DEVS": "/dev/nvme0n1"}
        skips: dict[str, tuple[str, Json]] = {
            "nodev_tr_loop_bd_device/nvme/012": ("no xfs\n", {}),
            "nodev_tr_loop_bd_file/nvme/012": ("no xfs on a file\n", {}),
            "nvme0n1_tr_loop/nvme/035": ("no passthru\n", devices),
        }
        for test, (reason, env) in skips.items():
            record = self.read(f"blktests/{test}.json")
            self.assertEqual(record["subject"]["test"], test.partition("/")[2])
            (entry,) = record["entries"]
            self.assertEqual((entry["status"], entry["output"]), ("skip", reason))
            self.assertEqual(entry["command"], f"check {record['subject']['test']}")
            self.assertEqual(entry["env"], env)
        (entry,) = self.read("blktests/nvme0n1_tr_loop/nvme/034.json")["entries"]
        self.assertEqual(entry["env"], devices)

    def test_a_group_that_did_not_run_is_a_skip_of_the_group(self) -> None:
        self.result("loop/nodev/loop/001", PASSED)
        self.result(
            "block.stdout", STDOUT + f"nbd/***{' ' * 54} [not run]\n    no nbd\n"
        )
        os.utime(self.results / "block.stdout", (0, 1794938572))
        self.file()
        groups = {
            "nvme0n1/block": "the group needs a module\n",
            "nodev/nbd": "no nbd\n",
        }
        for path, reason in groups.items():
            device, _, group = path.partition("/")
            record = self.read(f"blktests/{path}.json")
            self.assertEqual(record["subject"]["test"], group)
            (entry,) = record["entries"]
            verdict: Json = {"command": f"check {group}", "status": "skip", "exit": 0}
            verdict["env"] = (
                {} if device == "nodev" else {"TEST_DEVS": f"/dev/{device}"}
            )
            verdict["output"] = reason
            self.assertEqual({name: entry[name] for name in verdict}, verdict)
            when = {"started": "2026-11-17T18:02:52Z", "seconds": 0}
            self.assertEqual(entry["invocations"], [INVOCATION | when])
        said = self.file()
        self.assertEqual(said, "no record: 3 of 3 results are recorded already\n")

    def test_a_result_cut_off_leaves_no_record(self) -> None:
        self.result("loop/nodev/loop/001", PASSED)
        # check was stopped writing these: one before its status, one in it.
        self.result("loop/nodev/loop/002", PASSED.partition("status")[0])
        self.result("loop/nodev/loop/003", PASSED.removesuffix("\n"))
        said = self.file().splitlines()
        why = "2 of 3 results were cut off before they ended"
        self.assertIn(f"no record: {why}", said)
        tests = self.records / COMMIT / "blktests" / "nodev" / "loop"
        self.assertEqual([test.name for test in tests.iterdir()], ["001.json"])

    def test_the_qemu_of_the_machine_is_the_second_tool(self) -> None:
        fakes = self.root / "bin"
        fakes.mkdir()
        # The QEMU is of no package, as one built from its tree.
        scripts = {"qemu-system-x86_64": f"echo '{QEMU}'", "dpkg-query": "exit 1"}
        for name, script in scripts.items():
            (fakes / name).write_text(f"#!/bin/sh\n{script}\n")
            (fakes / name).chmod(0o755)
        release = self.root / "os-release"
        release.write_text("ID=debian\n")
        self.enterContext(mock.patch.object(record, "OS_RELEASE", release))
        path = f"{fakes}{os.pathsep}{os.environ['PATH']}"
        self.enterContext(mock.patch.dict(os.environ, {"PATH": path}))
        self.result("loop/nodev/loop/001", PASSED)
        self.file(f"--qemu={fakes / 'qemu-system-x86_64'}")
        (entry,) = self.read("blktests/nodev/loop/001.json")["entries"]
        qemu: Json = {"name": "qemu", "version": "11.0.93"}
        qemu["build"] = "v11.1.0-rc2-19-gc62733676086"
        blktests_: Json = {"name": "blktests", "version": "", "build": VERSION}
        self.assertEqual(entry["tools"], [blktests_, qemu])
        missing = self.root / "no-qemu"
        said = self.file(f"--qemu={missing}")
        self.assertEqual(said, f"no record: {missing} is no program\n")

    def test_the_source_of_blktests_is_its_url(self) -> None:
        source = "https://example.org/blktests/commit/0123456789ab"
        blktests_: Json = {"name": "blktests", "version": "", "build": VERSION}
        self.result("loop/nodev/loop/001", PASSED)
        # An empty file names no source.
        self.result("machine/url", "\n")
        self.file()
        (entry,) = self.read("blktests/nodev/loop/001.json")["entries"]
        self.assertEqual(entry["tools"], [blktests_])
        # Tools that differ are another entry.
        self.result("machine/url", f"{source}\n")
        self.file()
        entries = self.read("blktests/nodev/loop/001.json")["entries"]
        tools = [entry["tools"] for entry in entries]
        self.assertEqual(tools, [[blktests_], [blktests_ | {"url": source}]])

    def test_a_test_on_a_device_asked_for_alone(self) -> None:
        self.result("block/003/nvme0n1/block/003", PASSED.replace("1.682s", "0.282s"))
        # Without check's line, nothing says which device the test ran on.
        why = "1 of 1 results ran on a device, and nothing kept its name"
        self.assertEqual(self.file(), f"no record: {why}\n")
        self.assertFalse(self.records.exists())
        self.result(
            "block-003.stdout",
            "block/003 => nvme0n1 (run various discard sizes) [passed]\n"
            "    runtime  ...  0.282s\n",
        )
        self.file()
        record = self.read("blktests/nvme0n1/block/003.json")
        self.assertEqual(record["subject"]["test"], "block/003")
        (entry,) = record["entries"]
        self.assertEqual(entry["command"], "check block/003")
        self.assertEqual(entry["env"], {"TEST_DEVS": "/dev/nvme0n1"})
        self.assertEqual(entry["invocations"][0]["seconds"], 0)

    def linked(self) -> None:
        """Write the results of LINKED, each where check put it."""
        results = {
            "block/nvme-QEMU_NVMe_Ctrl_nvme0_1/block/003": PASSED,
            "nvme/nvme-QEMU_NVMe_Ctrl_nvme0_1_tr_loop/nvme/035": FAILED,
            "nvme/nodev_tr_rdma/nvme/002": NOT_RUN,
            "zbd/blktests-zoned/zbd/001": PASSED,
            f"meta/{ARRAY}/meta/020": PASSED,
            "scsi/sdb/scsi/009": PASSED,
        }
        for path, text in results.items():
            self.result(path, text)
        for group, printed in LINKED.items():
            self.result(f"{group}.stdout", printed)

    def test_a_device_is_the_link_the_machine_lists_by_its_name(self) -> None:
        self.linked()
        self.result("machine/devices", LINKS)
        # check's output lost the line of this one.
        self.result("block/nvme-QEMU_NVMe_Ctrl_nvme0_2/block/004", PASSED)
        said = self.file().splitlines()
        why = "1 of 7 results ran on a device, and nothing kept its name"
        self.assertIn(f"no record: {why}", said)
        nvme = "/dev/disk/by-id/nvme-QEMU_NVMe_Ctrl_nvme0_1"
        devices = {
            "nvme-QEMU_NVMe_Ctrl_nvme0_1/block/003": nvme,
            "nvme-QEMU_NVMe_Ctrl_nvme0_1_tr_loop/nvme/035": nvme,
            "blktests-zoned/zbd/001": "/dev/mapper/blktests-zoned",
            f"{ARRAY}/meta/020": "/dev/disk/by-id/nvme-QEMU_NVMe_Ctrl_nvme1_1",
            "sdb/scsi/009": "/dev/sdb",
        }
        for test, device in devices.items():
            with self.subTest(test=test):
                (entry,) = self.read(f"blktests/{test}.json")["entries"]
                self.assertEqual(entry["env"], {"TEST_DEVS": device})
        (entry,) = self.read("blktests/nodev_tr_rdma/nvme/002.json")["entries"]
        reason = "nvme_trtype=rdma is not supported in this test\n"
        self.assertEqual((entry["env"], entry["output"]), ({}, reason))
        tests = self.records / COMMIT / "blktests"
        self.assertFalse((tests / "nvme-QEMU_NVMe_Ctrl_nvme0_2").exists())
        self.result("machine/devices", "/dev/mapper/control\ndev/sdb\n")
        why = f"{self.results / 'machine' / 'devices'}:2 is no absolute path: dev/sdb"
        self.assertEqual(self.file(), f"no record: {why}\n")

    def test_a_machine_that_lists_no_links_names_a_device_under_dev(self) -> None:
        self.result("block/nvme0n1/block/003", PASSED)
        self.result("nvme/nvme0n1_tr_loop/nvme/035", FAILED)
        self.result("zbd/nullb1/zbd/001", PASSED)
        self.result("nvme/nodev_tr_rdma/nvme/002", NOT_RUN)
        linked = "".join(LINKED.values()).replace(
            "nvme-QEMU_NVMe_Ctrl_nvme0_1", "nvme0n1"
        )
        self.result("run.stdout", linked.replace("blktests-zoned", "nullb1"))
        self.file()
        devices = {
            "nvme0n1/block/003": {"TEST_DEVS": "/dev/nvme0n1"},
            "nvme0n1_tr_loop/nvme/035": {"TEST_DEVS": "/dev/nvme0n1"},
            "nullb1/zbd/001": {"TEST_DEVS": "/dev/nullb1"},
            "nodev_tr_rdma/nvme/002": {},
        }
        for test, env in devices.items():
            with self.subTest(test=test):
                (entry,) = self.read(f"blktests/{test}.json")["entries"]
                self.assertEqual(entry["env"], env)

    def test_a_test_run_alone_and_in_its_group_is_two_runs(self) -> None:
        self.result("loop/nodev/loop/001", PASSED)
        self.result("loop/001/nodev/loop/001", PASSED.replace("18:02:52", "18:09:00"))
        self.file()
        (entry,) = self.read("blktests/nodev/loop/001.json")["entries"]
        started = [invocation["started"] for invocation in entry["invocations"]]
        self.assertEqual(started, ["2026-11-17T18:09:00Z", "2026-11-17T18:02:52Z"])

    def test_the_same_results_twice_add_nothing(self) -> None:
        self.result("loop/nodev/loop/001", PASSED)
        self.result("loop/nodev/loop/002", FAILED)
        self.file()
        before = self.read("blktests/nodev/loop/002.json")
        said = self.file()
        self.assertEqual(said, "no record: 2 of 2 results are recorded already\n")
        self.assertEqual(self.read("blktests/nodev/loop/002.json"), before)
        (entry,) = self.read("blktests/nodev/loop/001.json")["entries"]
        self.assertEqual(entry["invocations"], [INVOCATION])

    def skipped(self) -> None:
        """Write the results of SKIPPED, and of a test that passed."""
        for test in SKIPS:
            self.result(f"nvme/{test}", NOT_RUN)
        self.result("nvme/nodev_tr_loop/nvme/003", PASSED)
        self.result("nvme.stdout", SKIPPED)

    def test_list_skips(self) -> None:
        self.skipped()
        # A test whose reason nothing kept is no skip.
        self.result("loop/nodev/loop/012", NOT_RUN)
        status, stdout, stderr = self.run_on("--list-skips")
        self.assertEqual((status, stdout, stderr), (0, LISTED, ""))
        self.assertFalse(self.records.exists())
        with (
            self.assertRaises(SystemExit) as raised,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            blktests.main([f"--results={self.results}", "--list-skips", "--expected=x"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("not allowed with argument --list-skips", stderr.getvalue())
        missing = self.root / "none"
        self.results = missing
        status, _, stderr = self.run_on("--list-skips")
        self.assertEqual((status, stderr), (1, f"no list: {missing} is no directory\n"))

    def test_expected_skips(self) -> None:
        self.skipped()
        # The reason is the reader's: another boot named the device otherwise.
        expected = self.root / "expected"
        expected.write_text(
            "# blktests on the QEMU guest, which has no RDMA device.\n"
            "nodev_tr_rdma nvme/002 nvme_trtype=rdma is not supported in this test\n"
            "\n"
            f"{NVME} nvme/035 /dev/nvme0n1 has metadata\n"
        )
        self.file()
        for test in SKIPS:
            (entry,) = self.read(f"blktests/{test}.json")["entries"]
            self.assertNotIn("expected", entry)
        stdout, _ = self.filed(f"--expected={expected}")
        unexpected = "nodev_tr_fc nvme/071 fcloop does not support set_marginal_rport\n"
        self.assertEqual(stdout, unexpected)
        # A skip judged by a list is another entry than one judged by none.
        for test, known in zip(SKIPS, (True, True, False), strict=True):
            with self.subTest(test=test):
                _, entry = self.read(f"blktests/{test}.json")["entries"]
                self.assertEqual((entry["status"], entry["expected"]), ("skip", known))
        (entry,) = self.read("blktests/nodev_tr_loop/nvme/003.json")["entries"]
        self.assertNotIn("expected", entry)
        # Results filed before still print the skips the list does not expect.
        stdout, stderr = self.filed(f"--expected={expected}")
        self.assertEqual(stdout, unexpected)
        self.assertEqual(stderr, "no record: 4 of 4 results are recorded already\n")

    def test_a_list_names_a_skip_with_its_reason(self) -> None:
        self.skipped()
        expected = self.root / "expected"
        reason = "nvme_trtype=rdma is not supported in this test"
        for line in ("nodev_tr_rdma nvme/002", f"nodev_tr_rdma nvme/002.json {reason}"):
            with self.subTest(line=line):
                expected.write_text(f"\n{line}\n")
                why = f"{expected}:2 is not DEVICE TEST REASON: {line}"
                said = self.file(f"--expected={expected}")
                self.assertEqual(said, f"no record: {why}\n")
                self.assertFalse(self.records.exists())
        missing = self.root / "none"
        said = self.file(f"--expected={missing}")
        self.assertEqual(said, f"no record: {missing} does not exist\n")

    def test_results_without_the_version_of_blktests_leave_no_record(self) -> None:
        self.result("loop/nodev/loop/001", PASSED)
        version = self.results / "machine" / "version"
        version.unlink()
        why = f"{version} does not exist: the run copies it"
        self.assertEqual(self.file(), f"no record: {why}\n")
        self.assertFalse(self.records.exists())


if __name__ == "__main__":
    unittest.main()
