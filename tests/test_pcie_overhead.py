# SPDX-License-Identifier: copyleft-next-0.3.1
"""Unit tests for PCIe/NVMe wire overhead calculations and dmidecode parsing."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

from pcie_overhead import (
    LinkConfig,
    flit_read_wire_bytes,
    flit_write_wire_bytes,
    io_overhead_summary,
    link_gen_from_speed,
    read_wire_bytes,
    write_wire_bytes,
)
from record import dmidecode_memory_of, lspci_caps_of, machine_of


class TestPcieOverhead(unittest.TestCase):
    """Verify TLP/FLIT wire-byte formulas, mrrs < mps, and input guards."""

    def test_tlp_read_write_4k_mps256(self) -> None:
        self.assertEqual(read_wire_bytes(4096, 256), 4096 + 16 * 24 + 220)
        self.assertEqual(
            write_wire_bytes(4096, 256, mrrs=4096), 4096 + 16 * 20 + 24 + 220
        )

    def test_mrrs_smaller_than_mps(self) -> None:
        # When mrrs=128 < mps=512, each MRd returns at most 128B (32 CplD TLPs).
        self.assertEqual(
            write_wire_bytes(4096, 512, mrrs=128),
            4096 + 32 * 20 + 32 * 24 + 220,
        )

    def test_flit_mode_gen6(self) -> None:
        # 4096 + 16*16 + 172 = 4524 TLP bytes -> ceil(4524/236) = 20 FLITs = 5120B.
        self.assertEqual(flit_read_wire_bytes(4096, 256), 5120)
        self.assertGreater(flit_write_wire_bytes(4096, 256, mrrs=4096), 4096)

    def test_link_gen_from_speed(self) -> None:
        gen4 = link_gen_from_speed("16.0 GT/s PCIe")
        if gen4 is None:
            self.fail("expected Gen4 LinkGen")
        self.assertEqual(gen4.gen_label, "Gen4")
        self.assertFalse(gen4.flit_mode)

        gen6 = link_gen_from_speed("64.0 GT/s PCIe")
        if gen6 is None:
            self.fail("expected Gen6 LinkGen")
        self.assertEqual(gen6.gen_label, "Gen6")
        self.assertTrue(gen6.flit_mode)

        self.assertIsNone(link_gen_from_speed("Unknown"))

    def test_io_overhead_summary_and_guards(self) -> None:
        res = io_overhead_summary(LinkConfig("16.0 GT/s PCIe", 4, 256), 131072, "read")
        if res is None:
            self.fail("expected IoOverhead result")
        self.assertGreater(res.bw_bound_gbps, 6.5)
        self.assertLess(res.bw_bound_gbps, 8.0)
        self.assertGreater(res.bw_bound_gbps, res.bw_gbps)
        # Sysfs unknown lane sentinel (255) and invalid speeds return None.
        self.assertIsNone(
            io_overhead_summary(LinkConfig("16.0 GT/s PCIe", 255, 256), 4096, "read")
        )
        self.assertIsNone(
            io_overhead_summary(LinkConfig("Unknown", 4, 256), 4096, "read")
        )
        self.assertIsNone(
            io_overhead_summary(LinkConfig("16.0 GT/s PCIe", 4, 0), 4096, "read")
        )


class TestDmidecodeMemoryOf(unittest.TestCase):
    """Verify dmidecode --type memory parsing."""

    def test_populated_ddr5_dimms(self) -> None:
        sample = """\
Handle 0x0010, DMI type 17, 92 bytes
Memory Device
\tData Width: 64 bits
\tSize: 32 GB
\tType: DDR5
\tSpeed: 5600 MT/s
\tConfigured Memory Speed: 5200 MT/s

Handle 0x0011, DMI type 17, 92 bytes
Memory Device
\tData Width: 64 bits
\tSize: No Module Installed
\tType: Unknown

Handle 0x0012, DMI type 17, 92 bytes
Memory Device
\tData Width: 64 bits
\tSize: 32 GB
\tType: DDR5
\tSpeed: 5600 MT/s
\tConfigured Memory Speed: 5200 MT/s
"""
        self.assertEqual(
            dmidecode_memory_of(sample),
            {
                "memory_hardware": {
                    "dimms": 2,
                    "type": "DDR5",
                    "speed_mts": 5200,
                    "data_width_bits": 64,
                }
            },
        )
        self.assertEqual(dmidecode_memory_of(""), {})


class TestLspciCapsOf(unittest.TestCase):
    """Verify lspci -vv PCIe capability parsing and machine_of enrichment."""

    def test_devcap_and_devctl_multiline(self) -> None:
        sample = """\
01:00.0 Non-Volatile memory controller: Samsung Electronics Co Ltd NVMe
\tCapabilities: [70] Express (v2) Endpoint, IntMsgNum 00
\t\tDevCap:\tMaxPayload 512 bytes, PhantFunc 0, Latency L0s unlimited
\t\tDevCtl:\tCorrErr+ NonFatalErr+ FatalErr+ UnsupReq+
\t\t\tMaxPayload 256 bytes, MaxReadReq 512 bytes
\t\tDevSta:\tCorrErr- NonFatalErr- FatalErr- UnsupReq-
"""
        self.assertEqual(
            lspci_caps_of(sample),
            {"mps_max": 512, "mps": 256, "mrrs": 512},
        )
        self.assertEqual(lspci_caps_of(""), {})

    def test_devctl_stops_before_other_headers_and_handles_access_denied(self) -> None:
        sample = """\
01:00.0 Non-Volatile memory controller: Example NVMe
\tCapabilities: [70] Express (v2) Endpoint
\t\tDevCap:\tMaxPayload 512 bytes
\t\tDevCtl:\tCorrErr+
\t\tDevCtl2:\tMaxPayload 128 bytes, MaxReadReq 128 bytes
"""
        self.assertEqual(lspci_caps_of(sample), {"mps_max": 512})
        self.assertEqual(
            lspci_caps_of("\tCapabilities: <access denied>\n"),
            {},
        )

    def test_machine_of_rejects_traversal_bdf_and_preserves_legacy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            facts = Path(tmp)
            (facts / "arch").write_text("x86_64\n", encoding="utf-8")
            (facts / "cpuinfo").write_text(
                "processor\t: 0\nmodel name\t: Test CPU\n", encoding="utf-8"
            )
            (facts / "meminfo").write_text(
                "MemTotal:       16384000 kB\n", encoding="utf-8"
            )
            (facts / "nvme.json").write_text(
                json.dumps(
                    [
                        {
                            "name": "nvme0",
                            "pcie": {"bdf": "../etc/passwd", "mps": 256},
                        }
                    ]
                ),
                encoding="utf-8",
            )
            machine = machine_of(facts)
            self.assertEqual(
                machine["nvme"][0]["pcie"], {"bdf": "../etc/passwd", "mps": 256}
            )

    def test_machine_of_merges_multi_device_lspci_nvme(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            facts = Path(tmp)
            (facts / "arch").write_text("x86_64\n", encoding="utf-8")
            (facts / "cpuinfo").write_text(
                "processor\t: 0\nmodel name\t: Test CPU\n", encoding="utf-8"
            )
            (facts / "meminfo").write_text(
                "MemTotal:       16384000 kB\n", encoding="utf-8"
            )
            (facts / "nvme.json").write_text(
                json.dumps(
                    [
                        {"name": "nvme0", "pcie": {"bdf": "0000:01:00.0"}},
                        {"name": "nvme1", "pcie": {"bdf": "0000:02:00.0"}},
                    ]
                ),
                encoding="utf-8",
            )
            (facts / "lspci-nvme").write_text(
                "0000:01:00.0 Non-Volatile memory controller: Dev 0\n"
                "\t\tDevCap:\tMaxPayload 256 bytes\n"
                "\t\tDevCtl:\tMaxPayload 256 bytes, MaxReadReq 512 bytes\n"
                "0000:02:00.0 Non-Volatile memory controller: Dev 1\n"
                "\t\tDevCap:\tMaxPayload 512 bytes\n"
                "\t\tDevCtl:\tMaxPayload 512 bytes, MaxReadReq 4096 bytes\n",
                encoding="utf-8",
            )
            machine = machine_of(facts)
            self.assertEqual(machine["nvme"][0]["pcie"]["mps"], 256)
            self.assertEqual(machine["nvme"][1]["pcie"]["mps"], 512)
            self.assertEqual(machine["nvme"][1]["pcie"]["mrrs"], 4096)

    def test_machine_of_merges_lspci_caps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            facts = Path(tmp)
            (facts / "arch").write_text("x86_64\n", encoding="utf-8")
            (facts / "cpuinfo").write_text(
                "processor\t: 0\nmodel name\t: Test CPU\n", encoding="utf-8"
            )
            (facts / "meminfo").write_text(
                "MemTotal:       16384000 kB\n", encoding="utf-8"
            )
            (facts / "nvme.json").write_text(
                json.dumps(
                    [
                        {
                            "name": "nvme0",
                            "model": "Test NVMe",
                            "pcie": {
                                "bdf": "0000:01:00.0",
                                "current_link_speed": "16.0 GT/s PCIe",
                            },
                        }
                    ]
                ),
                encoding="utf-8",
            )
            (facts / "lspci-0000:01:00.0").write_text(
                "\t\tDevCap:\tMaxPayload 512 bytes\n"
                "\t\tDevCtl:\tMaxPayload 256 bytes, MaxReadReq 4096 bytes\n"
                "\t\tDevSta:\tCorrErr-\n",
                encoding="utf-8",
            )
            machine = machine_of(facts)
            nvme = machine["nvme"]
            self.assertIsInstance(nvme, list)
            self.assertEqual(
                nvme[0]["pcie"],
                {
                    "bdf": "0000:01:00.0",
                    "current_link_speed": "16.0 GT/s PCIe",
                    "mps_max": 512,
                    "mps": 256,
                    "mrrs": 4096,
                },
            )


if __name__ == "__main__":
    unittest.main()
