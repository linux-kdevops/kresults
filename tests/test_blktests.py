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
# What check printed of a group whose third test crashed the guest: the
# line of a test as it starts, then as it ends, and the last alone.
CRASHED = (
    "block/001 => nvme0n1 (stress device hotplugging)\n"
    "block/001 => nvme0n1 (stress device hotplugging) [passed]\n"
    "    runtime  ...  1.682s\n"
    "block/002 => nvme0n1 (remove a device while running blktrace)\n"
    "block/002 => nvme0n1 (remove a device while running blktrace) [passed]\n"
    "    runtime  ...  0.310s\n"
    f"block/003 => nvme0n1 (run various discard sizes){' ' * 10}\n"
    "    runtime  ...  0.282s\n"
)
# The guest's console, as the host's journal holds it.
JOURNAL = "Nov 17 18:{} host qemu-system-x86_64[4242]: "
CONSOLE = [
    "[    0.000000] Linux version 7.3.0 (user@build) #1 SMP",
    "[    0.120000] NMI watchdog: Enabled. Permanently consumes one hw-PMU counter.",
    "[   10.000000] run blktests block/001 at 2026-11-17 18:02:52.123456789",
    "[   11.000000] nvme nvme0: resetting controller",
    "[   12.000000] run blktests block/002 at 2026-11-17 18:02:54.000000001",
    "[   13.000000] run blktests block/003 at 2026-11-17 18:02:55.500000000",
    "[   13.500000] nvme nvme0: I/O tag 3 timeout, aborting",
    "[  134.000000] INFO: task fio:812 blocked for more than 120 seconds.",
    "[  134.000100] Kernel panic - not syncing: hung_task: blocked tasks",
    "[  134.000200] CPU: 0 UID: 0 PID: 44 Comm: khungtaskd",
    "[    0.000000] Linux version 7.3.0 (user@build) #1 SMP",
    "[    0.130000] watchdog: Delayed init of the lockup detector failed: -19",
]
# The digest of what makes a machine, as its producer computes it.
SHAPE = "5" * 64
QEMU = "QEMU emulator version 11.0.93 (v11.1.0-rc2-19-gc62733676086)"
INVOCATION = {
    "producer": {"name": "example-ci", "version": "1.0"},
    "origin": "lab-a",
    "run": "run-1",
    "started": "2026-11-17T18:02:52Z",
    "seconds": 1.682,
    "machine": {"arch": "x86_64", "cpu": "Example CPU", "cpus": 2, "memory": 2097152},
}
# What check ran as in a group's unit, and what the unit writes of itself
# as it ends: the manager's account of each of its commands.
LINE = "/usr/lib/blktests/check --config=/var/lib/blktests/config block"


def done(status: int, started: int = 1794938572) -> str:
    """Return what a unit that ran check once, for 4 s, wrote as GROUP.done."""
    return (
        f"ExecStart={{ path=/usr/lib/blktests/check ; argv[]={LINE} ;"
        f" ignore_errors=no ; start_time=[@{started}] ;"
        f" stop_time=[@{started + 4}] ; pid=7 ; code=exited ; status={status} }}\n"
        "ExecStart={ path=sh ; argv[]=sh -c systemctl show ; ignore_errors=no ;"
        " start_time=[@1] ; stop_time=[n/a] ; pid=8 ; code=(null) ; status=0/0 }\n"
    )


# One of a test that check gave no runtime: it did not run, or did not end.
UNTIMED: Json = {key: value for key, value in INVOCATION.items() if key != "seconds"}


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

    def test_a_fail_for_a_leak_has_what_kmemleak_found(self) -> None:
        self.result("loop/nodev/loop/004", FAILED.replace("\toutput", "\tkmemleak"))
        leak = "unreferenced object 0xffff888104a3c000 (size 64):\n"
        self.result("loop/nodev/loop/004.kmemleak", leak)
        self.file()
        (entry,) = self.read("blktests/nodev/loop/004.json")["entries"]
        self.assertEqual((entry["status"], entry["exit"]), ("fail", 1))
        self.assertEqual(entry["output"], leak)

    def test_a_fail_with_nothing_of_the_tool_has_no_output(self) -> None:
        self.result("loop/nodev/loop/005", FAILED.replace("\toutput", "\tkmemleak"))
        self.file()
        (entry,) = self.read("blktests/nodev/loop/005.json")["entries"]
        self.assertEqual((entry["status"], entry["exit"]), ("fail", 1))
        self.assertNotIn("output", entry)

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
            self.assertNotIn("seconds", entry["invocations"][0])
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
            when = {"started": "2026-11-17T18:02:52Z"}
            self.assertEqual(entry["invocations"], [UNTIMED | when])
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

    def test_a_result_with_a_garbled_runtime_leaves_no_record(self) -> None:
        self.result("nvme/nodev/nvme/001", PASSED)
        # As a run of nvme/060 wrote it.
        self.result("nvme/nodev/nvme/002", PASSED.replace("1.682s", "19.:00s"))
        said = self.file().splitlines()
        why = "1 of 2 results gave a runtime that is no number of seconds"
        self.assertIn(f"no record: {why}", said)
        tests = self.records / COMMIT / "blktests" / "nodev" / "nvme"
        self.assertEqual([test.name for test in tests.iterdir()], ["001.json"])

    def crashed(self, lines: list[str] = CONSOLE) -> Path:
        """Write the results of CRASHED, and a console of lines in a journal."""
        self.result("block/nvme0n1/block/001", PASSED)
        self.result("block/nvme0n1/block/002", PASSED.replace("52", "54"))
        self.result("block.stdout", CRASHED)
        console = self.root / "console"
        journal = (JOURNAL.format(f"{at:02}:00") for at in range(len(lines)))
        console.write_text(
            "".join(f"{at}{line}\r\n" for at, line in zip(journal, lines, strict=True))
        )
        return console

    def crash_filed(self, console: Path, *crashed: str) -> str:
        """File with a console, and return what it printed to standard error.

        To standard output it prints a fact of each test that crashed.
        """
        stdout, stderr = self.filed(f"--console={console}")
        self.assertEqual(stdout, "".join(f"{fact}\n" for fact in crashed))
        return stderr

    def test_a_test_the_machine_crashed_in_is_a_fail(self) -> None:
        console = self.crashed()
        said = self.crash_filed(console, "crashed=block/003")
        self.assertIn(
            f"record: {self.records / COMMIT}/blktests/nvme0n1/block/003.json", said
        )
        (entry,) = self.read("blktests/nvme0n1/block/003.json")["entries"]
        expected: Json = {"command": "check block/003", "status": "fail", "exit": 1}
        expected["env"] = {"TEST_DEVS": "/dev/nvme0n1"}
        self.assertEqual({name: entry[name] for name in expected}, expected)
        self.assertEqual(
            entry["output"], "".join(f"{line}\n" for line in CONSOLE[5:10])
        )
        when: Json = {"started": "2026-11-17T18:02:55Z"}
        when["crash"] = "INFO: task fio:812 blocked for more than 120 seconds."
        when["fingerprint"] = [
            "INFO: task fio:# blocked for more than # seconds.",
            "Kernel panic - not syncing: hung_task: blocked tasks",
        ]
        self.assertEqual(entry["invocations"], [UNTIMED | when])
        # The tests that ended before it are as their results say.
        for test in ("001", "002"):
            (entry,) = self.read(f"blktests/nvme0n1/block/{test}.json")["entries"]
            self.assertEqual(entry["status"], "pass")
        said = self.crash_filed(console, "crashed=block/003")
        self.assertEqual(said, "no record: 3 of 3 results are recorded already\n")
        # A console kept longer holds more of the crash, and it is the run filed.
        lines = [*CONSOLE[:10], "[  134.000300] Call Trace:", *CONSOLE[10:]]
        said = self.crash_filed(self.crashed(lines), "crashed=block/003")
        self.assertEqual(said, "no record: 3 of 3 results are recorded already\n")
        self.assertEqual(
            len(self.read("blktests/nvme0n1/block/003.json")["entries"]), 1
        )
        # Without the console the crash is not filed again, nor is it lost.
        said = self.file()
        self.assertEqual(said, "no record: 2 of 2 results are recorded already\n")
        self.read("blktests/nvme0n1/block/003.json")

    def test_a_crash_keeps_the_lines_around_its_first_sign(self) -> None:
        printed = [f"[   13.{at:06}] nvme nvme0: line {at}" for at in range(300)]
        lines = [*CONSOLE[:6], *printed, *CONSOLE[7:9], *printed]
        self.crash_filed(self.crashed(lines), "crashed=block/003")
        (entry,) = self.read("blktests/nvme0n1/block/003.json")["entries"]
        kept = [CONSOLE[5], *printed[-20:], *CONSOLE[7:9], *printed[:198]]
        self.assertEqual(entry["output"], "".join(f"{line}\n" for line in kept))

    def test_a_test_stopped_without_a_crash_leaves_no_record(self) -> None:
        # Stopped with Ctrl+C, the guest rebooted, and its boot printed a
        # watchdog's line.
        lines = [*CONSOLE[:7], *CONSOLE[10:]]
        self.file(f"--console={self.crashed(lines)}")
        self.assertFalse(
            (self.records / COMMIT / "blktests/nvme0n1/block/003.json").exists()
        )

    def test_a_crash_after_a_test_ended_is_no_test(self) -> None:
        console = self.crashed()
        # The guest crashed once check wrote the result, before it printed
        # the test's end.
        self.result("block/nvme0n1/block/003", PASSED.replace("52", "55"))
        said = self.file(f"--console={console}")
        why = "1 of 3 results ran on a device, and nothing kept its name"
        self.assertIn(f"no record: {why}", said.splitlines())
        tests = self.records / COMMIT / "blktests" / "nvme0n1" / "block"
        self.assertEqual(
            sorted(test.name for test in tests.iterdir()), ["001.json", "002.json"]
        )

    def test_a_crash_of_a_test_check_did_not_start_leaves_no_record(self) -> None:
        console = self.crashed()
        self.result("block.stdout", CRASHED.rpartition("block/003")[0])
        said = self.crash_filed(console, "crashed_unfiled=block/003")
        why = "1 of 3 results crashed the machine, and nothing kept where they ran"
        self.assertIn(f"no record: {why}", said.splitlines())
        self.assertFalse(
            (self.records / COMMIT / "blktests/nvme0n1/block/003.json").exists()
        )

    def test_a_skip_of_the_crashed_test_in_the_same_second(self) -> None:
        console = self.crashed()
        # check skipped the test on another device as it started it: a skip
        # takes its date as a run does, and writes no marker.
        self.result("block/nvme0n2/block/003", NOT_RUN.replace("19:03:01", "18:02:55"))
        self.result(
            "block.stdout",
            CRASHED.replace(
                "block/003 => nvme0n1",
                "block/003 => nvme0n2 (run various discard sizes) [not run]\n"
                "    the device does not discard\n"
                "block/003 => nvme0n1",
                1,
            ),
        )
        self.crash_filed(console, "crashed=block/003")
        (entry,) = self.read("blktests/nvme0n1/block/003.json")["entries"]
        self.assertEqual(entry["status"], "fail")
        (entry,) = self.read("blktests/nvme0n2/block/003.json")["entries"]
        self.assertEqual(entry["status"], "skip")

    def test_a_crash_filed_before_a_resume_is_not_lost(self) -> None:
        console = self.crashed()
        self.crash_filed(console, "crashed=block/003")
        # The resumed run printed its own tests, and none of them is block/003.
        self.result("block.stdout", CRASHED.partition("block/003")[0])
        said = self.crash_filed(console, "crashed=block/003")
        self.assertEqual(said, "no record: 2 of 2 results are recorded already\n")

    def test_a_hang_the_test_outlived_is_no_crash(self) -> None:
        # The kernel reported a task blocked in block/003, and without
        # hung_task_panic=1 the test went on and passed.
        console = self.crashed([*CONSOLE[:8], *CONSOLE[10:]])
        self.result("block/nvme0n1/block/003", PASSED.replace("52", "55"))
        self.result(
            "block.stdout", CRASHED + "block/003 => nvme0n1 (run various) [passed]\n"
        )
        said = self.crash_filed(console)
        self.assertNotIn("crashed", said)
        (entry,) = self.read("blktests/nvme0n1/block/003.json")["entries"]
        self.assertEqual(entry["status"], "pass")

    def test_a_crash_in_the_first_test_of_a_test_without_device(self) -> None:
        self.result("loop.stdout", "loop/001 (scan loop device partitions)\n")
        console = self.root / "console"
        console.write_text(
            "run blktests loop/001 at 2026-11-17 18:02:52.000000001\n"
            "BUG: kernel NULL pointer dereference, address: 0000000000000000\n"
        )
        self.crash_filed(console, "crashed=loop/001")
        (entry,) = self.read("blktests/nodev/loop/001.json")["entries"]
        self.assertEqual((entry["env"], entry["status"]), ({}, "fail"))
        self.assertNotIn("seconds", entry["invocations"][0])
        missing = self.root / "none"
        said = self.file(f"--console={missing}")
        self.assertEqual(said, f"no record: {missing} does not exist\n")

    def qemu(self) -> Path:
        """Return a QEMU of no package, as one built from its tree."""
        fakes = self.root / "bin"
        fakes.mkdir(exist_ok=True)
        scripts = {"qemu-system-x86_64": f"echo '{QEMU}'", "dpkg-query": "exit 1"}
        for name, script in scripts.items():
            (fakes / name).write_text(f"#!/bin/sh\n{script}\n")
            (fakes / name).chmod(0o755)
        release = self.root / "os-release"
        release.write_text("ID=debian\n")
        self.enterContext(mock.patch.object(record, "OS_RELEASE", release))
        path = f"{fakes}{os.pathsep}{os.environ['PATH']}"
        self.enterContext(mock.patch.dict(os.environ, {"PATH": path}))
        return fakes / "qemu-system-x86_64"

    def test_the_qemu_of_the_machine_is_the_second_tool(self) -> None:
        fakes = self.qemu().parent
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

    def test_the_tools_the_machine_captured_follow_blktests(self) -> None:
        fio: Json = {"name": "fio", "version": "3.39", "build": "debian:fio 3.39-1"}
        # The line of blktests there says what machine/version does.
        captured = f"blktests\t{VERSION}\t\t\nfio\t{fio['build']}\t\tfio-3.39\n"
        self.result("machine/tools", captured)
        qemu = self.qemu()
        self.result("loop/nodev/loop/001", PASSED)
        self.file(f"--qemu={qemu}")
        (entry,) = self.read("blktests/nodev/loop/001.json")["entries"]
        names = [tool["name"] for tool in entry["tools"]]
        self.assertEqual(names, ["blktests", "fio", "qemu"])
        self.assertEqual(entry["tools"][1], fio)
        self.assertIn("are recorded already", self.file(f"--qemu={qemu}"))
        self.result("machine/tools", "fio\n")
        why = f"{self.results / 'machine/tools'}:1 is not four fields between tabs"
        self.assertEqual(self.file(), f"no record: {why}\n")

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
        self.assertEqual(entry["invocations"][0]["seconds"], 0.282)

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

    def group(self) -> None:
        """Write the results of a group that passed one test and failed one."""
        self.result("block/nvme0n1/block/001", PASSED)
        self.result("block/nvme0n1/block/002", FAILED.replace("52", "58"))
        self.result(
            "block.stdout",
            "block/001 => nvme0n1 (stress device hotplugging) [passed]\n"
            "block/002 => nvme0n1 (remove a device while tracing) [failed]\n",
        )

    def find(self, *options: str) -> tuple[int, str, str]:
        """Search for the run of the group block on that QEMU and machine."""
        argv = ["--find=block", f"--shape={SHAPE}", "--config=build/.config"]
        argv += [f"--blktests={VERSION}", f"--qemu={self.qemu()}", *options]
        argv.insert(0, f"--records={self.records}")
        with (
            contextlib.chdir(self.tree),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = blktests.main(argv)
        return status, stdout.getvalue(), stderr.getvalue()

    def test_a_group_that_ended_is_a_run_of_its_own(self) -> None:
        self.group()
        # check has not exited: the group's run is no record.
        self.file(f"--shape={SHAPE}")
        self.assertFalse((self.records / COMMIT / "blktests" / "block.json").exists())
        # A unit that says nothing of how check ran leaves none either.
        self.result("block.done", "")
        self.file(f"--shape={SHAPE}")
        self.assertFalse((self.records / COMMIT / "blktests" / "block.json").exists())
        self.result("block.done", done(1))
        said = self.file(f"--shape={SHAPE}")
        self.assertEqual(
            said,
            f"record: {self.records / COMMIT}/blktests/block.json\n"
            "no record: 2 of 2 results are recorded already\n",
        )
        record = self.read("blktests/block.json")
        self.assertEqual(record["subject"]["test"], "block")
        (entry,) = record["entries"]
        expected: Json = {"command": "check block", "shape": f"sha256:{SHAPE}"}
        # The verdict is check's own exit status, and no list of ours.
        expected |= {"status": "fail", "exit": 1, "tests": 2, "env": {}}
        self.assertEqual({name: entry[name] for name in expected}, expected)
        self.assertNotIn("output", entry)
        when = {"started": "2026-11-17T18:02:52Z", "seconds": 4, "line": LINE}
        self.assertEqual(entry["invocations"], [UNTIMED | when])
        said = self.file(f"--shape={SHAPE}")
        self.assertEqual(said, "no record: 2 of 2 results are recorded already\n")
        # Without a shape, nothing says the run can stand for another.
        self.result("loop/nodev/loop/001", PASSED)
        self.result("loop.done", done(0))
        self.file()
        self.assertFalse((self.records / COMMIT / "blktests" / "loop.json").exists())
        said = self.file("--shape=abc")
        self.assertEqual(said, "no record: --shape abc is no SHA-256 in hexadecimal\n")

    def took(self, path: str, microseconds: int, peak: int) -> None:
        """Write the files check keeps of the scope a test ran in."""
        self.result(f"{path}.cgroup/cpu.stat", f"usage_usec {microseconds}\n")
        self.result(f"{path}.cgroup/memory.peak", f"{peak}\n")

    def test_a_test_keeps_what_its_scope_took(self) -> None:
        self.result("loop/nodev/loop/001", PASSED)
        self.took("loop/nodev/loop/001", 2500000, 4096)
        self.file()
        (entry,) = self.read("blktests/nodev/loop/001.json")["entries"]
        took = {"cpu": {"seconds": 2.5}, "memory": {"peak": 4096}}
        self.assertEqual(entry["invocations"][0]["resources"], took)

    def test_a_group_resumed_after_a_crash_is_one_run(self) -> None:
        console = self.crashed()
        stdout, _ = self.filed(f"--console={console}", f"--shape={SHAPE}")
        self.assertEqual(stdout, "crashed=block/003\n")
        # The guest ran the rest of the group, and its output holds that alone.
        # The producer changed between the two parts, and named the run anew.
        self.result("block/nvme0n1/block/004", PASSED.replace("52", "59"))
        self.result("block.stdout", "block/004 => nvme0n1 (run fio) [passed]\n")
        self.result("block.done", done(1))
        argv = ["--producer=example-ci", "--producer-version=2.0", "--run=run-2"]
        argv += ["--config=build/.config", "--configuration=block-layer"]
        self.assertEqual(self.run_on(f"--shape={SHAPE}", *argv)[:2], (0, ""))
        (entry,) = self.read("blktests/block.json")["entries"]
        verdict: Json = {"status": "fail", "exit": 1, "tests": 4}
        self.assertEqual({name: entry[name] for name in verdict}, verdict)
        # A run on another machine is no part of it.
        self.result("machine/meminfo", "MemTotal:        4096 kB\n")
        self.result(
            "block/nvme0n1/block/004", PASSED.replace("52", "59").replace("17", "18")
        )
        self.result("block/nvme0n1/block/001", PASSED.replace("17", "18"))
        self.result("block/nvme0n1/block/002", PASSED.replace("17", "18"))
        self.result(
            "block.stdout",
            "".join(
                f"block/{test} => nvme0n1 (a test) [passed]\n"
                for test in ("001", "002", "004")
            ),
        )
        self.result("block.done", done(0, 1795024972))
        self.file(f"--shape={SHAPE}")
        entries = self.read("blktests/block.json")["entries"]
        self.assertEqual(
            [(one["status"], one["tests"]) for one in entries],
            [("fail", 4), ("pass", 3)],
        )

    def test_find_a_run_of_a_group(self) -> None:
        self.assertEqual(self.find(), (0, "found=no\n", ""))
        self.group()
        self.result("block.done", done(1))
        self.file(f"--shape={SHAPE}", f"--qemu={self.qemu()}")
        status, stdout, stderr = self.find()
        group = self.records / COMMIT / "blktests" / "block.json"
        facts = (
            f"found=yes\nrecord={group}\nrun=run-1\nstarted=2026-11-17T18:02:52Z\n"
            "status=fail\ntests=2\n"
        )
        self.assertEqual((status, stdout, stderr), (0, facts, ""))
        # Another shape, another blktests or another .config is another run.
        for option in (
            f"--shape={'0' * 64}",
            "--blktests=v2026.10.01",
            "--config=other",
        ):
            with self.subTest(option=option):
                (self.tree / "other").write_text(CONFIG + "CONFIG_NVME_CORE=y\n")
                self.assertEqual(self.find(option)[1], "found=no\n")
        # A tree with changes is never the tree that ran.
        (self.tree / "change").write_text("")
        subprocess.run(  # noqa: S603
            ["git", "-C", str(self.tree), "add", "change"],  # noqa: S607
            check=True,
        )
        self.assertEqual(self.find()[1], "found=no\n")
        status, _, stderr = self.find("--config=none")
        self.assertEqual((status, stderr), (1, "no search: none does not exist\n"))

    def test_find_a_run_with_the_tools_its_machine_captured(self) -> None:
        self.result("machine/tools", "fio\tdebian:fio 3.39-1\t\tfio-3.39\n")
        self.group()
        self.result("block.done", done(1))
        self.file(f"--shape={SHAPE}", f"--qemu={self.qemu()}")
        (entry,) = self.read("blktests/block.json")["entries"]
        names = [tool["name"] for tool in entry["tools"]]
        self.assertEqual((names, entry["tests"]), (["blktests", "fio", "qemu"], 2))
        # The search is asked before the machine runs, and names two of them.
        self.assertIn("found=yes\nrecord=", self.find()[1])
        self.assertEqual(self.find("--blktests=v2026.10.01")[1], "found=no\n")

    def logged(self, tests: dict[str, tuple[str, str, list[str]]]) -> Path:
        """Write results of nodev loop tests, and a console with their logs.

        Each test has its result, the time it started and its kernel lines.
        """
        lines: list[str] = []
        for at, (test, (text, date, printed)) in enumerate(tests.items()):
            self.result(f"loop/nodev/{test}", text.replace("2026-11-17 18:02:52", date))
            lines.append(f"[ {at}.000000] run blktests {test} at {date}.000000001")
            lines += [f"[ {at}.500000] {line}" for line in printed]
        console = self.root / "console"
        console.write_text("".join(f"{line}\n" for line in lines))
        return console

    def test_a_run_keeps_the_kinds_of_warning_its_kernel_log_holds(self) -> None:
        console = self.logged(
            {
                "loop/001": (
                    PASSED,
                    "2026-11-17 18:02:52",
                    [
                        "loop0: detected capacity change from 0 to 2048",
                        "blk_update_request: I/O error, dev loop0, sector 2048",
                        "WARNING: CPU: 1 PID: 812 at block/blk-core.c:42 f+0x1a/0x40",
                    ],
                )
            }
        )
        self.file(f"--console={console}")
        (entry,) = self.read("blktests/nodev/loop/001.json")["entries"]
        kinds = [
            "WARNING: CPU: # PID: # at block/blk-core.c:# f+#/#",
            "blk_update_request: I/O error, dev loop#, sector #",
        ]
        self.assertEqual(entry["invocations"][0]["fingerprint"], kinds)
        self.assertNotIn("kmsg", entry["invocations"][0])
        self.assertFalse((self.records / COMMIT / "kmsg").exists())

    def series(self) -> Path:
        """Commit on the tree, and file it as a series on v1.2: its directory."""
        git = ["git", "-C", str(self.tree)]
        message = ["--message", "block: a change"]
        subprocess.run(  # noqa: S603
            [*git, "commit", "--quiet", "--allow-empty", *message], check=True
        )
        describe = ["describe", "--tags", "--match", "v[0-9]*", "--abbrev=12"]
        name = subprocess.run(  # noqa: S603
            [*git, *describe], check=True, capture_output=True, text=True
        ).stdout.strip()
        directory = self.records / "linux" / "2026" / "11" / "17" / name
        directory.mkdir(parents=True)
        series = {"commits": [{"subject": "block: a change"}], "base_name": "v1.2"}
        (directory / "series.json").write_text(json.dumps(series))
        for result in self.results.iterdir():
            if result.is_file():
                result.unlink()
            elif result.name != "machine":
                shutil.rmtree(result)
        return directory

    def test_a_run_of_a_series_that_regressed_keeps_its_kernel_log(self) -> None:
        warning = "WARNING: CPU: 0 PID: 7 at block/blk-mq.c:10 g+0x2/0x9"
        base = {
            "loop/001": (PASSED, "2026-11-17 18:02:52", ["loop0: set up"]),
            "loop/002": (PASSED, "2026-11-17 18:03:52", ["loop0: set up"]),
            "loop/003": (PASSED, "2026-11-17 18:04:52", ["loop0: set up"]),
            "loop/004": (PASSED, "2026-11-17 18:05:52", ["loop0: set up"]),
        }
        self.file(f"--console={self.logged(base)}")
        directory = self.series()
        mine = {
            # It fails where the base passed.
            "loop/001": (FAILED, "2026-11-17 19:02:52", ["loop0: set up"]),
            # It passes as the base did, and its log warns alike.
            "loop/002": (PASSED, "2026-11-17 19:03:52", ["loop0: set up"]),
            # Its log warns of a kind the base's did not.
            "loop/003": (PASSED, "2026-11-17 19:04:52", [warning]),
            # It took 100 s, where the base took 2 s.
            "loop/004": (
                PASSED.replace("1.682s", "100.000s"),
                "2026-11-17 19:05:52",
                ["loop0: set up"],
            ),
        }
        stdout, said = self.filed(f"--console={self.logged(mine)}")
        # Only the fail turned: a slower run and a new warning are no turn.
        self.assertEqual(stdout, "introduced=loop/001 nodev\n")
        logs = sorted((directory / "kmsg").iterdir())
        self.assertEqual(len(logs), 3)
        self.assertEqual(said.count("kmsg: "), 3)
        for test, kept in (("001", True), ("002", False), ("003", True), ("004", True)):
            with self.subTest(test=test):
                record = json.loads(
                    (directory / f"blktests/nodev/loop/{test}.json").read_text()
                )
                (invocation,) = record["entries"][0]["invocations"]
                self.assertEqual("kmsg" in invocation, kept)
                if kept:
                    name = invocation["kmsg"].removeprefix("sha256:")
                    text = (directory / "kmsg" / f"{name}.log").read_text()
                    self.assertTrue(
                        text.startswith(
                            f"[ {int(test) - 1}.000000] run blktests loop/{test}"
                        )
                    )
        # The base keeps none, as nothing is set against it.
        self.assertFalse((self.records / COMMIT / "kmsg").exists())

    def test_a_run_that_timed_out_keeps_its_kernel_log(self) -> None:
        timed_out = (
            PASSED.replace("1.682s", "600s")
            .replace("exit_status\t0", "exit_status\t124")
            .replace("status\tpass", "status\tfail\nreason\ttimeout")
        )
        hung = ["INFO: task fio:7 blocked for more than 120 seconds."]
        # The base's too, with nothing to set it against.
        logged = self.logged({"loop/001": (timed_out, "2026-11-17 18:02:52", hung)})
        self.file(f"--console={logged}")
        (log,) = (self.records / COMMIT / "kmsg").iterdir()
        self.assertIn("blocked for more than", log.read_text())
        record = json.loads(
            (self.records / COMMIT / "blktests/nodev/loop/001.json").read_text()
        )
        (invocation,) = record["entries"][0]["invocations"]
        self.assertEqual(invocation["kmsg"], f"sha256:{log.stem}")

    def test_a_log_is_of_one_run_alone(self) -> None:
        date = "2026-11-17 18:02:52"
        self.result("nvme/nodev_tr_loop/nvme/002", PASSED)
        self.result("nvme/nodev_tr_tcp/nvme/002", PASSED)
        self.result(
            "nvme/nodev_tr_rdma/nvme/003", NOT_RUN.replace("19:03:01", "18:02:52")
        )
        self.result("nvme/nodev_tr_loop/nvme/003", PASSED)
        self.result(
            "nvme.stdout",
            "nvme/002 (tr=loop) (a test) [passed]\n"
            "nvme/002 (tr=tcp) (a test) [passed]\n"
            "nvme/003 (tr=rdma) (a test) [not run]\n"
            "    no rdma\n"
            "nvme/003 (tr=loop) (a test) [passed]\n",
        )
        console = self.root / "console"
        console.write_text(
            f"[ 1.0] run blktests nvme/002 at {date}.1\n"
            "[ 1.5] nvme nvme0: I/O error\n"
            f"[ 2.0] run blktests nvme/003 at {date}.9\n"
            "[ 2.5] nvme nvme1: I/O error\n"
            # A line of a program, which the kernel did not stamp.
            "systemd[1]: Failed to start x.service: error 5\n"
        )
        self.file(f"--console={console}")
        tests = {
            # Two runs that started together share the marker.
            "nodev_tr_loop/nvme/002": None,
            "nodev_tr_tcp/nvme/002": None,
            # A skip that started with a run has no marker of its own.
            "nodev_tr_rdma/nvme/003": None,
            "nodev_tr_loop/nvme/003": ["nvme nvme#: I/O error"],
        }
        for test, kinds in tests.items():
            with self.subTest(test=test):
                (entry,) = self.read(f"blktests/{test}.json")["entries"]
                self.assertEqual(entry["invocations"][0].get("fingerprint"), kinds)

    def test_a_regression_is_judged_against_the_base_run_like_it(self) -> None:
        base = {
            "loop/001": (PASSED, "2026-11-17 18:02:52", ["loop0: set up"]),
            "loop/002": (PASSED, "2026-11-17 18:03:52", ["loop0: set up"]),
            "loop/005": (NOT_RUN, "2026-11-17 18:04:52", list[str]()),
        }
        self.result("loop.stdout", "loop/005 (a test) [not run]\n    no loop\n")
        self.file(f"--console={self.logged(base)}")
        tests = self.records / COMMIT / "blktests" / "nodev" / "loop"
        # The base also failed loop/001 under another .config, and ran
        # loop/002 with another blktests alone: the run is set against it
        # all the same, and a line names the tool.
        record = json.loads((tests / "001.json").read_text())
        other = record["entries"][0] | {"config": f"sha256:{'0' * 64}"}
        record["entries"].append(other | {"status": "fail", "exit": 1, "output": "x\n"})
        (tests / "001.json").write_text(json.dumps(record))
        record = json.loads((tests / "002.json").read_text())
        record["entries"][0]["tools"][0]["build"] = "v2026.01.01"
        (tests / "002.json").write_text(json.dumps(record))
        directory = self.series()
        mine = {
            "loop/001": (FAILED, "2026-11-17 19:02:52", ["loop0: set up"]),
            "loop/002": (FAILED, "2026-11-17 19:03:52", ["loop0: set up"]),
            # A fail where the base skipped is no pass gone bad.
            "loop/005": (FAILED, "2026-11-17 19:04:52", ["loop0: set up"]),
        }
        stdout, _ = self.filed(f"--console={self.logged(mine)}")
        differ = f"tools_differ=blktests (v2026.01.01 -> {VERSION})\n"
        turned = "introduced=loop/001 nodev\nintroduced=loop/002 nodev\n"
        self.assertEqual(stdout, turned + differ)
        self.assertEqual(self.turned("loop"), (0, turned + differ))
        for test, kept in (("001", True), ("002", True), ("005", False)):
            with self.subTest(test=test):
                record = json.loads(
                    (directory / f"blktests/nodev/loop/{test}.json").read_text()
                )
                (invocation,) = record["entries"][0]["invocations"]
                self.assertEqual("kmsg" in invocation, kept)

    def test_a_run_of_a_series_names_each_test_it_turned(self) -> None:
        stdout = (
            "loop/003 (a test) [not run]\n    no loop\n"
            "nvme/002 (tr=loop) (a test) [passed]\n"
            "nvme/002 (tr=tcp) (a test) [passed]\n"
        )
        base = {
            "loop/nodev/loop/001": FAILED,
            "loop/nodev/loop/002": PASSED,
            "loop/nodev/loop/003": PASSED,
            "nvme/nodev_tr_loop/nvme/002": PASSED,
            "nvme/nodev_tr_tcp/nvme/002": PASSED,
        }
        for path, text in base.items():
            self.result(path, text)
        self.result("block.stdout", stdout)
        self.file()
        self.series()
        mine = {
            "loop/nodev/loop/001": PASSED,
            "loop/nodev/loop/002": FAILED,
            # A skip turns nothing, nor does a test the base did not run.
            "loop/nodev/loop/003": NOT_RUN,
            "loop/nodev/loop/004": FAILED,
            # A test that failed on two devices is named with each.
            "nvme/nodev_tr_loop/nvme/002": FAILED,
            "nvme/nodev_tr_tcp/nvme/002": FAILED,
        }
        for path, text in mine.items():
            self.result(path, text.replace("2026-11-17 18", "2026-11-17 20"))
        self.result("block.stdout", stdout)
        said, _ = self.filed()
        facts = [
            "fixed=loop/001 nodev",
            "introduced=loop/002 nodev",
            "introduced=nvme/002 nodev_tr_loop",
            "introduced=nvme/002 nodev_tr_tcp",
        ]
        self.assertEqual(said, "".join(f"{fact}\n" for fact in facts))
        # Filed again, the runs are recorded already, and turn nothing.
        self.assertEqual(self.filed()[0], "")
        # The records still say what turned, a group at a time.
        self.assertEqual(self.turned("loop"), (0, "".join(f"{f}\n" for f in facts[:2])))
        self.assertEqual(self.turned("nvme"), (0, "".join(f"{f}\n" for f in facts[2:])))
        self.assertEqual(self.turned("block"), (0, ""))
        # Under another .config, no entry is the series'.
        (self.tree / "other").write_text(CONFIG + "CONFIG_NVME_CORE=y\n")
        self.assertEqual(self.turned("loop", "other"), (0, ""))

    def turned(self, group: str, config: str = "build/.config") -> tuple[int, str]:
        """Ask the records which tests of a group the tree's HEAD turned."""
        argv = [f"--records={self.records}", f"--turned={group}", f"--config={config}"]
        with (
            contextlib.chdir(self.tree),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            status = blktests.main(argv)
        return status, stdout.getvalue()

    def test_a_base_turned_nothing(self) -> None:
        self.result("loop/nodev/loop/001", PASSED)
        self.result("loop.stdout", "loop/001 (a test) [passed]\n")
        self.file()
        self.assertEqual(self.turned("loop"), (1, ""))

    def test_results_without_the_version_of_blktests_leave_no_record(self) -> None:
        self.result("loop/nodev/loop/001", PASSED)
        version = self.results / "machine" / "version"
        version.unlink()
        why = f"{version} does not exist: the run copies it"
        self.assertEqual(self.file(), f"no record: {why}\n")
        self.assertFalse(self.records.exists())


if __name__ == "__main__":
    unittest.main()
