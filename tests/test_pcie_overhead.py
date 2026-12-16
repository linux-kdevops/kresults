# SPDX-License-Identifier: copyleft-next-0.3.1
"""Unit tests for PCIe/NVMe wire overhead calculations and dmidecode parsing."""

from __future__ import annotations

import sys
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
from record import dmidecode_memory_of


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


if __name__ == "__main__":
    unittest.main()
