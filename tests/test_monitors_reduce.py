# SPDX-License-Identifier: copyleft-next-0.3.1
"""Unit tests for Layer 10 device and monitor reduction in format/monitors.py."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

from monitors import (
    blktrace_metrics_of,
    device_from_dir,
    ebpf_monitors_of,
    monitors_in,
    smart_metrics_of,
)


class TestDeviceFromDir(unittest.TestCase):
    """Verify raw device directory assembly matches device.jq semantics."""

    def test_nvme_pcie_and_link_downgrade(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "model").write_text("NVMe Test\n", encoding="utf-8")
            (d / "size").write_text("2048\n", encoding="utf-8")
            (d / "firmware").write_text("1.0\n", encoding="utf-8")
            (d / "transport").write_text("pcie\n", encoding="utf-8")
            (d / "queue").write_text(
                "queue/logical_block_size:512\nqueue/:ignored\n", encoding="utf-8"
            )
            (d / "pcie").write_text(
                "current_link_speed:8.0 GT/s PCIe\n"
                "max_link_speed:16.0 GT/s PCIe\n"
                "current_link_width:4\n"
                "max_link_width:4\n"
                "mps:256\n"
                "mps_max:512\n"
                "mrrs:512\n",
                encoding="utf-8",
            )
            (d / "id-ctrl.json").write_text(
                json.dumps(
                    {
                        "subnqn": "nqn.1994-11.com.samsung:nvme:PM9E1:SN123",
                        "sn": "SN123",
                        "vid": 5197,
                    }
                ),
                encoding="utf-8",
            )
            (d / "id-ns.json").write_text(
                json.dumps(
                    {"flbas": 1, "lbafs": [{"ds": 9, "ms": 0}, {"ds": 12, "ms": 8}]}
                ),
                encoding="utf-8",
            )
            (d / "filesystem").write_text("ext4 rw,relatime\n", encoding="utf-8")
            doc = device_from_dir(d)
            self.assertEqual(doc["model"], "NVMe Test")
            self.assertEqual(doc["product"], "PM9E1")
            self.assertEqual(doc["size"], 2048 * 512)
            self.assertEqual(doc["pcie"]["link_downgraded"], "speed")
            self.assertEqual(doc["pcie"]["mps"], 256)
            self.assertEqual(doc["nvme"]["lbads"], 12)
            self.assertEqual(doc["nvme"]["ms"], 8)
            self.assertNotIn("", doc["queue"])
            self.assertEqual(
                doc["filesystem"], {"type": "ext4", "options": ["rw", "relatime"]}
            )

    def test_missing_size_omitted_without_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "model").write_text("No Size\n", encoding="utf-8")
            doc = device_from_dir(d)
            self.assertEqual(doc["model"], "No Size")
            self.assertNotIn("size", doc)


class TestSmartAndMonitors(unittest.TestCase):
    """Verify SMART diff, eBPF JSONL, blktrace, and monitors_in reductions."""

    def test_smart_metrics_of_and_null_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            b = d / "before.json"
            a = d / "after.json"
            b.write_text(
                json.dumps(
                    {
                        "data_units_read": 10,
                        "data_units_written": 2,
                        "host_read_commands": 100,
                        "host_write_commands": 20,
                        "temperature": 310,
                        "avail_spare": 100,
                        "media_errors": None,
                    }
                ),
                encoding="utf-8",
            )
            a.write_text(
                json.dumps(
                    {
                        "data_units_read": 12,
                        "data_units_written": 3,
                        "host_read_commands": 150,
                        "host_write_commands": 25,
                        "temperature": 315,
                        "avail_spare": 99,
                        "media_errors": 1,
                    }
                ),
                encoding="utf-8",
            )
            by_name = {m["name"]: m["value"] for m in smart_metrics_of(b, a)}
            self.assertEqual(by_name["smart_read_commands"], 50)
            self.assertEqual(by_name["smart_read_bytes"], 2 * 512000)
            self.assertEqual(by_name["smart_temperature_delta"], 5)
            self.assertEqual(by_name["smart_avail_spare_delta"], -1)
            self.assertNotIn("smart_media_errors", by_name)

            # Partial SMART JSON without host_read_commands returns empty safely.
            b.write_text(json.dumps({"data_units_read": 1}), encoding="utf-8")
            self.assertEqual(smart_metrics_of(b, a), [])

    def test_ebpf_all_zero_slots_and_blktrace_rounding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "nvme_tp_monitor").write_text(
                json.dumps(
                    {
                        "event_type": "nvme_summary",
                        "op_class": "read",
                        "lat_count": 10,
                        "lat_sum_ns": 50000,
                        "lat_log2_ns": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 10],
                    }
                )
                + "\n"
                + json.dumps(
                    {
                        "event_type": "nvme_summary",
                        "op_class": "write",
                        "lat_count": 1,
                        "lat_sum_ns": 0,
                        "lat_log2_ns": [0, 0, 0],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            metrics, hists = ebpf_monitors_of(d)
            m_map = {m["name"]: m["value"] for m in metrics}
            self.assertEqual(m_map["nvme_read_lat_mean"], 5000.0)
            self.assertEqual(m_map["nvme_read_lat_p50"], 2048)
            self.assertNotIn("nvme_write_lat_p50", m_map)
            self.assertEqual(hists[0]["name"], "nvme_read_latency")

            avg = d / "blktrace.avg"
            avg.write_text(
                "Q2C   0.000000001   0.000000029   0.000200000   100\n"
                "D2C   0.000000001   inf           0.000200000   100\n",
                encoding="utf-8",
            )
            b_map = {m["name"]: m["value"] for m in blktrace_metrics_of(avg)}
            self.assertEqual(b_map["blk_q2c_mean"], 29)
            self.assertEqual(b_map["blk_q2c_max"], 200000)
            self.assertNotIn("blk_d2c_mean", b_map)

    def test_monitors_in_with_fake_kmon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mon_dir = root / "monitors"
            bindir = root / "bin"
            mon_dir.mkdir()
            bindir.mkdir()
            (mon_dir / "vmstat.before").write_text("", encoding="utf-8")
            (mon_dir / "vmstat.after").write_text("", encoding="utf-8")
            (mon_dir / "buddyinfo.after").write_text("", encoding="utf-8")
            fake_kmon = bindir / "kmon"
            fake_kmon.write_text(
                "#!/bin/sh\n"
                'if [ "$1" = vmstat ] && [ "$2" = diff ]; then\n'
                '  printf "vm_pgfault\\t42\\tcount\\tlower\\n"\n'
                'elif [ "$1" = buddyinfo ] && [ "$2" = hist ]; then\n'
                '  printf "buddy_order\\tB\\t4096\\t\\t10\\n"\n'
                "fi\n",
                encoding="utf-8",
            )
            fake_kmon.chmod(0o755)
            old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{bindir}:{old_path}"
            try:
                metrics, hists = monitors_in(mon_dir, seconds=2.0)
            finally:
                os.environ["PATH"] = old_path
            self.assertEqual(
                metrics,
                [
                    {
                        "name": "vm_pgfault",
                        "value": 42,
                        "unit": "count",
                        "better": "lower",
                    }
                ],
            )
            self.assertEqual(
                hists,
                [
                    {
                        "name": "buddy_order",
                        "unit": "B",
                        "buckets": [{"from": 4096, "count": 10}],
                    }
                ],
            )


if __name__ == "__main__":
    unittest.main()
