# SPDX-License-Identifier: copyleft-next-0.3.1
"""Unit tests for krecord capture (machine, device, tools)."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

import capture
import krecord


def _make_script(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


class TestCaptureMachine(unittest.TestCase):
    """Verify krecord capture machine against synthetic /proc, /sys, /etc fixtures."""

    def test_machine_capture_and_arch_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            sysfs = root / "sys"
            etc = root / "etc"
            for d in (proc, sysfs, etc):
                d.mkdir()
            (proc / "cpuinfo").write_text(
                "processor\t: 0\nmodel name\t: Test CPU\n", encoding="utf-8"
            )
            (proc / "meminfo").write_text("MemTotal: 16384 kB\n", encoding="utf-8")
            (etc / "os-release").write_text("ID='nixos'\n", encoding="utf-8")
            gov = sysfs / "devices/system/cpu/cpu0/cpufreq/scaling_governor"
            gov.parent.mkdir(parents=True)
            gov.write_text("performance\n", encoding="utf-8")
            thp = root / "sys/kernel/mm/transparent_hugepage"
            thp.mkdir(parents=True)
            (thp / "enabled").write_text("always [madvise] never\n", encoding="utf-8")

            pci_sub = sysfs / "bus/pci"
            pci_sub.mkdir(parents=True)
            pci_dev = sysfs / "devices/pci0000:00/0000:01:00.0"
            pci_dev.mkdir(parents=True)
            (pci_dev / "subsystem").symlink_to(pci_sub)
            (pci_dev / "current_link_speed").write_text(
                "16.0 GT/s PCIe\n", encoding="utf-8"
            )
            nvme0 = sysfs / "class/nvme/nvme0"
            nvme0.mkdir(parents=True)
            (nvme0 / "model").write_text("Test NVMe\n", encoding="utf-8")
            (nvme0 / "device").symlink_to(pci_dev)

            out = root / "out"
            with mock.patch.dict(
                os.environ,
                {
                    "MACHINE_PROC_DIR": str(proc),
                    "MACHINE_SYS_DIR": str(sysfs),
                    "MACHINE_ETC_DIR": str(etc),
                    "MACHINE_DEV_DIR": str(root / "dev"),
                    "MEMORY_ROOT": str(root),
                },
            ):
                self.assertEqual(capture.capture_machine(out), 0)

            self.assertEqual(
                (out / "arch").read_text("utf-8").strip(), os.uname().machine
            )
            self.assertEqual((out / "governor").read_text("utf-8"), "performance\n")
            self.assertIn(
                "thp.enabled=always [madvise] never\n",
                (out / "memory").read_text("utf-8"),
            )
            nvme = json.loads((out / "nvme.json").read_text("utf-8"))
            self.assertEqual(nvme[0]["pcie"]["bdf"], "0000:01:00.0")
            self.assertEqual((out / "devices").read_text("utf-8"), "")
            self.assertFalse((out / "kernel").exists())

    def test_machine_devices_kernel_suite_and_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            sysfs = root / "sys"
            etc = root / "etc"
            dev = root / "dev"
            for d in (proc, sysfs, etc, dev / "disk/by-id", dev / "mapper"):
                d.mkdir(parents=True)

            # Include a valid symlink, a broken symlink, and a hidden dotfile.
            (dev / "disk/by-id/nvme-test_1").symlink_to("/nonexistent-target")
            (dev / "disk/by-id/.hidden").write_text("", encoding="utf-8")
            (dev / "mapper/control").write_text("", encoding="utf-8")

            cfg_bytes = b"CONFIG_XFS_FS=y\nCONFIG_BLK_DEV_NVME=y\n"
            expected_hash = hashlib.sha256(cfg_bytes).hexdigest()[:12]
            (proc / "config.gz").write_bytes(gzip.compress(cfg_bytes))

            suite = root / "suite"
            suite.mkdir()
            (suite / "version").write_text("v2026.12.25\n", encoding="utf-8")
            (suite / "url").write_text(
                "https://github.com/linux-kdevops/fstests\n", encoding="utf-8"
            )

            bindir = root / "install/bin"
            bindir.mkdir(parents=True)
            (root / "install/version").write_text("1.0\n", encoding="utf-8")
            _make_script(bindir / "mytool", "echo 'mytool 1.0'")
            tools_list = root / "tools.list"
            tools_list.write_text("mytool\n", encoding="utf-8")

            out = root / "out"
            with mock.patch.dict(
                os.environ,
                {
                    "MACHINE_PROC_DIR": str(proc),
                    "MACHINE_SYS_DIR": str(sysfs),
                    "MACHINE_ETC_DIR": str(etc),
                    "MACHINE_DEV_DIR": str(dev),
                    "MACHINE_KERNEL_RELEASE": "6.19.0-test",
                    "MEMORY_ROOT": str(root),
                    "PATH": f"{bindir}:{os.environ.get('PATH', '')}",
                },
            ):
                rc = krecord.main(
                    [
                        "capture",
                        "machine",
                        "--output",
                        str(out),
                        "--suite",
                        str(suite),
                        "--tools-list",
                        str(tools_list),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(
                (out / "devices").read_text("utf-8"),
                "/dev/disk/by-id/nvme-test_1\n/dev/mapper/control\n",
            )
            self.assertEqual(
                (out / "kernel").read_text("utf-8"),
                f"6.19.0-test-{expected_hash}\n",
            )
            self.assertEqual((out / "version").read_text("utf-8"), "v2026.12.25\n")
            self.assertEqual(
                (out / "url").read_text("utf-8"),
                "https://github.com/linux-kdevops/fstests\n",
            )
            self.assertEqual(
                (out / "tools").read_text("utf-8"), "mytool\t1.0\t\tmytool 1.0\n"
            )

    def test_machine_missing_suite_file_fails_and_corrupt_config_skips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            sysfs = root / "sys"
            etc = root / "etc"
            dev = root / "dev"
            suite = root / "suite"
            for d in (proc, sysfs, etc, dev, suite):
                d.mkdir()
            (proc / "config.gz").write_bytes(b"not-valid-gzip")
            (suite / "version").write_text("1.0\n", encoding="utf-8")
            # Intentionally omit suite/url.
            out = root / "out"
            with mock.patch.dict(
                os.environ,
                {
                    "MACHINE_PROC_DIR": str(proc),
                    "MACHINE_SYS_DIR": str(sysfs),
                    "MACHINE_ETC_DIR": str(etc),
                    "MACHINE_DEV_DIR": str(dev),
                    "MEMORY_ROOT": str(root),
                },
            ):
                self.assertEqual(capture.capture_machine(out, suite=suite), 1)
            self.assertFalse((out / "kernel").exists())


class TestCaptureDevice(unittest.TestCase):
    """Verify krecord capture device against synthetic /sys/class/block."""

    def test_device_capture_by_block_name_and_multipath_transport(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdir = root / "block/nvme0n1"
            (bdir / "queue").mkdir(parents=True)
            (bdir / "device/nvme0").mkdir(parents=True)
            (bdir / "size").write_text("2048\n", encoding="utf-8")
            (bdir / "queue/logical_block_size").write_text("512\n", encoding="utf-8")
            (bdir / "device/model").write_text("QEMU NVMe Ctrl\n", encoding="utf-8")
            (bdir / "device/firmware_rev").write_text("1.0\n", encoding="utf-8")
            (bdir / "device/nvme0/transport").write_text("pcie\n", encoding="utf-8")

            bindir = root / "bin"
            bindir.mkdir()
            _make_script(
                bindir / "nvme",
                'printf \'{"subcmd":"%s","dev":"%s"}\\n\' "$1" "$3"',
            )

            out = root / "dev-out"
            with mock.patch.dict(
                os.environ,
                {
                    "SYS_BLOCK_DIR": str(root / "block"),
                    "PATH": f"{bindir}:{os.environ.get('PATH', '')}",
                },
            ):
                self.assertEqual(capture.capture_device(out, "nvme0n1"), 0)

            self.assertEqual((out / "name").read_text("utf-8"), "nvme0n1\n")
            self.assertFalse((out / "controller").exists())
            self.assertEqual((out / "size").read_text("utf-8"), "2048\n")
            self.assertEqual((out / "transport").read_text("utf-8"), "pcie\n")
            self.assertEqual(
                (out / "queue").read_text("utf-8"), "queue/logical_block_size:512\n"
            )
            self.assertEqual((out / "model").read_text("utf-8"), "QEMU NVMe Ctrl\n")
            self.assertEqual(
                json.loads((out / "id-ctrl.json").read_text("utf-8"))["subcmd"],
                "id-ctrl",
            )
            self.assertEqual(
                json.loads((out / "id-ns.json").read_text("utf-8"))["subcmd"],
                "id-ns",
            )

    def test_rejects_traversal_and_resolves_partition_and_mount(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sys_block = root / "sys/class/block"
            sys_block.mkdir(parents=True)
            parent_dev = root / "sys/devices/nvme0n1"
            part_dev = parent_dev / "nvme0n1p1"
            part_dev.mkdir(parents=True)
            (part_dev / "partition").write_text("1\n", encoding="utf-8")
            (sys_block / "nvme0n1").symlink_to(parent_dev)
            (sys_block / "nvme0n1p1").symlink_to(part_dev)

            # Traversal must not short-circuit via (sys_block / target).
            with mock.patch("shutil.which", return_value=None):
                self.assertIsNone(capture._resolve_block_name("../..", sys_block))
                self.assertIsNone(capture._resolve_block_name("..", sys_block))
            # Partition resolves to parent whole-disk name.
            self.assertEqual(
                capture._resolve_block_name("nvme0n1p1", sys_block), "nvme0n1"
            )

            # Absolute directory path must NOT short-circuit via (sys_block / target)
            # and must strip btrfs [subvol] suffix from findmnt SOURCE.
            mnt = root / "mnt"
            mnt.mkdir()
            bindir = root / "bin"
            bindir.mkdir()
            _make_script(
                bindir / "findmnt",
                'echo "/dev/nvme0n1p1[/@data]"',
            )

            def fake_is_block(self_path: Path) -> bool:
                return self_path.name == "nvme0n1p1"

            with (
                mock.patch.dict(
                    os.environ, {"PATH": f"{bindir}:{os.environ.get('PATH', '')}"}
                ),
                mock.patch.object(Path, "is_block_device", fake_is_block),
            ):
                self.assertEqual(
                    capture._resolve_block_name(str(mnt / "uncreated.dat"), sys_block),
                    "nvme0n1",
                )

    def test_ng_chardev_maps_to_nvme_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sys_block = Path(tmp) / "block"
            sys_block.mkdir()

            def fake_is_char(self_path: Path) -> bool:
                return self_path.name == "ng0n1"

            def fake_is_block(self_path: Path) -> bool:
                return self_path == Path("/dev/nvme0n1")

            with (
                mock.patch.object(Path, "is_char_device", fake_is_char),
                mock.patch.object(Path, "is_block_device", fake_is_block),
            ):
                self.assertEqual(
                    capture._resolve_block_name("/dev/ng0n1", sys_block), "nvme0n1"
                )

    def test_controller_multipath_and_broken_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sys_block = root / "block"
            ctrl_target = root / "sys/devices/nvme0"
            ctrl_target.mkdir(parents=True)
            (sys_block / "nvme0n1/multipath/nvme0c0n1").mkdir(parents=True)
            (sys_block / "nvme0c0n1").mkdir(parents=True)
            (sys_block / "nvme0c0n1/device").symlink_to(ctrl_target)

            out = root / "out"
            with mock.patch.dict(os.environ, {"SYS_BLOCK_DIR": str(sys_block)}):
                self.assertEqual(capture.capture_device(out, "nvme0n1"), 0)
            self.assertEqual((out / "controller").read_text("utf-8"), "nvme0\n")

            (sys_block / "nvme1n1").mkdir(parents=True)
            (sys_block / "nvme1n1/device").symlink_to(root / "nonexistent")
            out2 = root / "out2"
            with mock.patch.dict(os.environ, {"SYS_BLOCK_DIR": str(sys_block)}):
                self.assertEqual(capture.capture_device(out2, "nvme1n1"), 0)
            self.assertFalse((out2 / "controller").exists())


class TestCaptureTools(unittest.TestCase):
    """Verify krecord capture tools provenance and version capture."""

    def test_stdout_stderr_optional_none_and_question_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bindir = root / "install/bin"
            bindir.mkdir(parents=True)
            (root / "install/version").write_text("v1.2.3\nextra\n", encoding="utf-8")
            (root / "install/url").write_text("https://example.com\n", encoding="utf-8")
            _make_script(bindir / "mytool", "echo 'warn' >&2\necho '1.2.3-real'")
            _make_script(bindir / "stderrtool", "echo 'stderr-ver' >&2")
            _make_script(bindir / "failingtool", "exit 1")
            _make_script(bindir / "nonetool", "exit 99")

            lst = root / "tools.list"
            lst.write_text(
                "# comment\n"
                "mytool\n"
                "stderrtool ?\n"
                "failingtool ?\n"
                "nonetool none\n"
                "-missing-optional\n",
                encoding="utf-8",
            )
            out = root / "tools"

            with mock.patch.dict(
                os.environ, {"PATH": f"{bindir}:{os.environ.get('PATH', '')}"}
            ):
                self.assertEqual(capture.capture_tools(out, lst), 0)

            self.assertEqual(
                out.read_text("utf-8"),
                "mytool\tv1.2.3\thttps://example.com\t1.2.3-real\n"
                "stderrtool\tv1.2.3\thttps://example.com\tstderr-ver\n"
                "failingtool\tv1.2.3\thttps://example.com\t\n"
                "nonetool\tv1.2.3\thttps://example.com\t\n",
            )

    def test_missing_required_tool_returns_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lst = root / "tools.list"
            lst.write_text("definitely-not-a-real-binary-xyz\n", encoding="utf-8")
            self.assertEqual(capture.capture_tools(root / "out", lst), 1)

    def test_dpkg_owner_and_cli_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bindir = root / "usr/bin"
            bindir.mkdir(parents=True)
            _make_script(bindir / "pkgtool", "echo 'pkgtool 2.0'")
            _make_script(
                bindir / "dpkg-query",
                'if [ "$1" = "--search" ]; then echo "pkgtool: /usr/bin/pkgtool"; '
                'else echo "pkgtool 2.0-1"; fi',
            )
            os_rel = root / "os-release"
            os_rel.write_text("ID='debian'\n", encoding="utf-8")
            lst = root / "tools.list"
            lst.write_text("pkgtool\n", encoding="utf-8")
            out = root / "tools"

            with mock.patch.dict(
                os.environ,
                {
                    "PATH": f"{bindir}:{os.environ.get('PATH', '')}",
                    "OS_RELEASE_FILE": str(os_rel),
                },
            ):
                self.assertEqual(
                    krecord.main(
                        ["capture", "tools", "--output", str(out), "--list", str(lst)]
                    ),
                    0,
                )

            self.assertEqual(
                out.read_text("utf-8"), "pkgtool\tdebian:pkgtool 2.0-1\t\tpkgtool 2.0\n"
            )


if __name__ == "__main__":
    unittest.main()
