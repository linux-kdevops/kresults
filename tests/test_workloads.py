# SPDX-License-Identifier: copyleft-next-0.3.1
"""Tests for format/workloads.py and krecord sample/suite unit ingestion."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "format"))

import sample
import workloads
from record import NoRecordError


class UnpackUnitTests(unittest.TestCase):
    def test_unpacks_cgroup_exec_start_and_timings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp)
            (unit / "stderr").write_text(
                "$ echo hello\n"
                "$$ nested\n"
                "warning line\n"
                "tool: EXIT_STATUS=0\n"
                "unit: machine.kernel:6.19.0-test\n"
                "unit: ExecMainStartTimestamp=Wed 2026-12-30 09:34:25 UTC\n"
                "unit: ExecMainStartTimestampMonotonic=1000000\n"
                "unit: ExecMainExitTimestampMonotonic=13500000\n"
                "unit: ExecStart={ path=/usr/bin/fio ; "
                "argv[]=fio --filename /dev/disk/by-id/foo }\n"
                "unit: cpu.stat:usage_usec 42000\n"
                "unit: memory.peak:1048576\n",
                encoding="utf-8",
            )
            run = workloads.unpack_unit(unit, filename="/dev/nvme0n1")
            self.assertEqual(run.kernel, "6.19.0-test")
            self.assertEqual(run.exit_status, 0)
            self.assertEqual(run.started, "2026-12-30T09:34:25Z")
            self.assertAlmostEqual(run.seconds, 12.5)
            self.assertIn("--filename /dev/nvme0n1", run.exec_start)
            self.assertEqual(run.stderr, "warning line\n")
            self.assertEqual(run.cgroup["cpu.stat"], "usage_usec 42000\n")
            self.assertEqual(run.cgroup["memory.peak"], "1048576\n")
            self.assertEqual(run.cgroup["io.stat"], "")


class WorkloadParsersTests(unittest.TestCase):
    def test_parse_fio_strips_prefix_and_emits_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp)
            doc = {
                "timestamp_ms": 1700000060000,
                "jobs": [
                    {
                        "error": 0,
                        "job_start": 1700000000000,
                        "read": {
                            "total_ios": 100,
                            "iops": 1234.5,
                            "bw_bytes": 5000000,
                            "clat_ns": {
                                "mean": 4500.0,
                                "percentile": {"99.000000": 9000},
                            },
                        },
                        "write": {"total_ios": 0},
                    }
                ],
            }
            (unit / "stdout").write_text(
                "fio: some warning before json\n" + json.dumps(doc, indent=2),
                encoding="utf-8",
            )
            data = workloads.parse_workload("fio", unit, job=Path("read-4k.fio"))
            self.assertEqual(data.command, "fio read-4k.fio")
            self.assertEqual(data.started, "2023-11-14T22:13:20Z")
            self.assertEqual(data.seconds, 60.0)
            by_name = {m["name"]: m for m in data.metrics}
            self.assertEqual(by_name["iops"]["value"], 1234.5)
            self.assertEqual(by_name["bw"]["value"], 5000000)
            self.assertEqual(by_name["clat_mean"]["value"], 4500.0)
            self.assertEqual(by_name["clat_p99"]["value"], 9000)

    def test_parse_fio_error_job_has_no_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp)
            doc = {
                "timestamp_ms": 1700000010000,
                "jobs": [{"error": 5, "job_start": 1700000000000}],
            }
            (unit / "stdout").write_text(json.dumps(doc, indent=2), encoding="utf-8")
            data = workloads.parse_workload("fio", unit)
            self.assertEqual(data.metrics, [])

    def test_parse_fio_io_uring_metrics_and_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp)
            (unit / "stdout").write_text(
                "IOPS=1.00M, BW=4.00GiB/s, IOS/call=32/32\n"
                "IOPS=2.00M, BW=8.00GiB/s, IOS/call=32/30\n"
                "IOPS=3.00M, BW=12.00GiB/s, IOS/call=32/31\n"
                "IOPS=4.00M, BW=16.00GiB/s, IOS/call=32/32\n"
                "IOPS=5.00M, BW=20.00GiB/s, IOS/call=32/32\n"
                "Maximum IOPS=5.50M\n"
                "percentiles (usec):\n"
                " | 50.00th=[ 10], 99.00th=[ 50], 99.90th=[ 100]\n"
                " | 50.00th=[ 12], 99.00th=[ 40], 99.99th=[ 200]\n",
                encoding="utf-8",
            )
            (unit / "stderr").write_text(
                "$ fio-io-uring -d 128 -b 4096 -- /dev/nvme0n1\n",
                encoding="utf-8",
            )
            data = workloads.parse_workload("fio-io-uring", unit, label="fallback")
            self.assertEqual(data.command, "fio-io-uring -d 128 -b 4096")
            by_name = {m["name"]: m for m in data.metrics}
            self.assertEqual(by_name["iops_max"]["value"], 5500000.0)
            self.assertEqual(by_name["iops_mean"]["value"], 3000000.0)
            self.assertEqual(by_name["iops_min"]["value"], 1000000.0)
            self.assertEqual(by_name["iops_p10"]["value"], 1400000.0)
            self.assertEqual(by_name["iops_p50"]["value"], 3000000.0)
            self.assertEqual(by_name["lat_p50"]["value"], 12000.0)
            self.assertEqual(by_name["lat_p50"]["unit"], "ns")
            self.assertEqual(by_name["lat_p99"]["value"], 50000.0)
            self.assertEqual(by_name["lat_p99_99"]["value"], 200000.0)

    def test_parse_replay_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp)
            (unit / "summary.json").write_text(
                json.dumps(
                    {
                        "records": 100,
                        "ok": 99,
                        "failed": 1,
                        "mismatch": 0,
                        "bytes_read": 409600,
                        "elapsed_ns": 2500000000,
                    }
                ),
                encoding="utf-8",
            )
            data = workloads.parse_workload("replay", unit, label="trace1")
            self.assertEqual(data.command, "syscall_replayer trace1")
            self.assertAlmostEqual(data.seconds or 0.0, 2.5)
            by_name = {m["name"]: m for m in data.metrics}
            self.assertEqual(by_name["replay_ok"]["value"], 99)
            self.assertAlmostEqual(by_name["replay_elapsed"]["value"], 2.5)

    def test_parse_kvcache_full(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp)
            (unit / "summary.json").write_text(
                json.dumps(
                    {
                        "ttft_p50": 0.1,
                        "ttft_p95": 0.2,
                        "ttft_p99": 0.3,
                        "latency_p50": 1.0,
                        "latency_p95": 2.0,
                        "turns_completed": 10,
                        "sessions_failed": 0,
                        "completion_tokens": 500,
                        "wall_seconds": 10.0,
                        "cache_metrics_delta": {
                            "vllm:prefix_cache_queries_total": 100,
                            "vllm:prefix_cache_hits_total": 80,
                            "vllm:request_queue_time_seconds_count": 2,
                            "vllm:request_queue_time_seconds_sum": 0.4,
                        },
                        "cache_server_metrics_delta": {
                            "lmcache_mp_lookup_requested_total": 50,
                            "lmcache_mp_lookup_hit_total": 25,
                            "lmcache_mp_l1_evicted_total": 3,
                        },
                    }
                ),
                encoding="utf-8",
            )
            (unit / "dmon").write_text(
                "# gpu   pwr gtemp  sm  pclk pviol tviol\n"
                "    0   100    50  80  1500     0     0\n"
                "    0   150    55  90  1400     5     1\n",
                encoding="utf-8",
            )
            (unit / "server").mkdir()
            (unit / "server/cgroup.procs").write_text("1234\n5678\n", encoding="utf-8")
            (unit / "compute-apps.before").write_text("1234, 100\n", encoding="utf-8")
            (unit / "compute-apps").write_text(
                "1234, 150\n9999, 500\n", encoding="utf-8"
            )
            (unit / "stat.before").write_text(
                "10 0 100 0 20 0 200 0\n", encoding="utf-8"
            )
            (unit / "stat.after").write_text(
                "15 0 110 0 22 0 204 0\n", encoding="utf-8"
            )
            (unit / "job.yaml").write_text("preset: test\n", encoding="utf-8")

            data = workloads.parse_workload("kvcache", unit, label="swebench")
            self.assertEqual(data.command, "kvcache-bench --preset swebench")
            self.assertEqual(data.seconds, 10.0)
            self.assertEqual(data.job_override, unit / "job.yaml")
            by_name = {m["name"]: m for m in data.metrics}
            self.assertAlmostEqual(by_name["completion_tokens_rate"]["value"], 50.0)
            self.assertAlmostEqual(by_name["prefix_cache_hit_ratio"]["value"], 0.8)
            self.assertAlmostEqual(by_name["lmcache_hit_ratio"]["value"], 0.5)
            self.assertEqual(by_name["gpu_energy"]["value"], 250.0)
            self.assertAlmostEqual(by_name["completion_tokens_per_joule"]["value"], 2.0)
            self.assertEqual(by_name["server_gpu_memory_delta"]["value"], 50 * 1048576)
            self.assertEqual(by_name["device_read_bytes"]["value"], 10 * 512)


class SuiteMachineTests(unittest.TestCase):
    def test_resolve_suite_machine_filed_no_on_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "build/.config"
            cfg.parent.mkdir(parents=True)
            cfg.write_text("CONFIG_TEST=y\n", encoding="utf-8")
            rel = root / "build/include/config/kernel.release"
            rel.parent.mkdir(parents=True)
            rel.write_text("6.19.0\n", encoding="utf-8")
            buf = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state")}),
                redirect_stdout(buf),
            ):
                res = workloads.resolve_suite_machine(
                    "blktests", "vm1", cfg, "*.stdout"
                )
            self.assertIsNone(res)
            self.assertEqual(buf.getvalue(), "filed=no\n")

    def test_resolve_suite_machine_ready_and_crashed_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "build/.config"
            cfg.parent.mkdir(parents=True)
            cfg_bytes = b"CONFIG_TEST=y\n"
            cfg.write_bytes(cfg_bytes)
            rel = root / "build/include/config/kernel.release"
            rel.parent.mkdir(parents=True)
            rel.write_text("6.19.0\n", encoding="utf-8")
            digest = hashlib.sha256(cfg_bytes).hexdigest()[:12]
            results = root / "state/qemu-system/vm1/blktests/6.19.0/results"
            (results / "machine").mkdir(parents=True)
            (results / "machine/kernel").write_text(
                f"6.19.0-{digest}\n", encoding="utf-8"
            )
            (results / "nvme.stdout").write_text("ok\n", encoding="utf-8")
            with (
                mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state")}),
                mock.patch.object(
                    workloads, "resolve_qemu_exe", return_value=Path("/usr/bin/qemu")
                ),
            ):
                res = workloads.resolve_suite_machine(
                    "blktests", "vm1", cfg, "*.stdout"
                )
            if res is None:
                self.fail("expected resolved suite machine tuple")
            self.assertEqual(res[0], results)
            self.assertEqual(res[1], Path("/usr/bin/qemu"))

            # Test crashed file merge
            with mock.patch.object(workloads, "_systemd_escape", return_value="nvme"):
                workloads.update_crashed_file(
                    results, "nvme", ["crashed=nvme/002\n", "crashed=nvme/001\n"]
                )
                workloads.update_crashed_file(
                    results, "nvme", ["crashed=nvme/002\n", "crashed=nvme/003\n"]
                )
            self.assertEqual(
                (results / "nvme.crashed").read_text(encoding="utf-8"),
                "nvme/001\nnvme/002\nnvme/003\n",
            )

    def test_resolve_suite_machine_rejects_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / ".config"
            cfg.write_text("CONFIG_X=y\n", encoding="utf-8")
            with self.assertRaises(NoRecordError):
                workloads.resolve_suite_machine(
                    "blktests", "../escape", cfg, "*.stdout"
                )


class EdgeCaseAndIntegrationTests(unittest.TestCase):
    def test_unpack_unit_ignores_malformed_exit_and_escapes_filename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp)
            (unit / "stderr").write_text(
                "tool: EXIT_STATUS=--1\n"
                "unit: ExecStart=fio --filename /dev/old\n"
                "unit: ExecMainStartTimestampMonotonic=5000\n"
                "unit: ExecMainExitTimestampMonotonic=1000\n",
                encoding="utf-8",
            )
            run = workloads.unpack_unit(unit, filename=r"/dev/\1test")
            self.assertIsNone(run.exit_status)
            self.assertEqual(run.seconds, 0.0)
            self.assertIn(r"--filename /dev/\1test", run.exec_start)

    def test_fio_io_uring_bytes_per_sec_and_label_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp)
            (unit / "stdout").write_text(
                "IOPS=500, BW=512B/s, IOS/call=1/1\n"
                "percentiles (nsec):\n"
                " | 50.00th=[ 800]\n",
                encoding="utf-8",
            )
            data = workloads.parse_workload("fio-io-uring", unit, label="lbl")
            self.assertEqual(data.command, "fio-io-uring lbl")
            by_name = {m["name"]: m for m in data.metrics}
            self.assertEqual(by_name["bw_max"]["value"], 512.0)
            self.assertNotIn("iops_p10", by_name)
            self.assertEqual(by_name["lat_p50"]["value"], 800.0)

    def test_kvcache_zero_wall_truncated_stat_and_dmon_na(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp)
            (unit / "summary.json").write_text(
                json.dumps(
                    {
                        "ttft_p50": 0.1,
                        "ttft_p95": 0.2,
                        "ttft_p99": 0.3,
                        "latency_p50": 1.0,
                        "latency_p95": 2.0,
                        "turns_completed": 1,
                        "sessions_failed": 0,
                        "completion_tokens": 100,
                        "wall_seconds": 0.0,
                    }
                ),
                encoding="utf-8",
            )
            (unit / "dmon").write_text(
                "# gpu   pwr gtemp  sm\n"
                "    0   N/A    50  -\n"
                "    0   100    50  ERR\n",
                encoding="utf-8",
            )
            (unit / "stat.before").write_text("10 0 100\n", encoding="utf-8")
            (unit / "stat.after").write_text("15 0 110\n", encoding="utf-8")
            data = workloads.parse_workload("kvcache", unit, label="zero")
            by_name = {m["name"]: m for m in data.metrics}
            self.assertNotIn("completion_tokens_rate", by_name)
            self.assertNotIn("device_read_ios", by_name)
            self.assertNotIn("gpu_temperature_delta", by_name)
            self.assertEqual(by_name["gpu_power_mean"]["value"], 100.0)

    def test_malformed_json_raises_no_record_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp)
            (unit / "stdout").write_text("{\nbroken", encoding="utf-8")
            with self.assertRaises(NoRecordError):
                workloads.parse_workload("fio", unit)
            (unit / "summary.json").write_text("{bad", encoding="utf-8")
            with self.assertRaises(NoRecordError):
                workloads.parse_workload("replay", unit)
            with self.assertRaises(NoRecordError):
                workloads.parse_workload("kvcache", unit)

    def test_with_env_restores_environment(self) -> None:
        key = "KRESULTS_TEST_UNIT_ENV"
        os.environ.pop(key, None)
        with sample.with_env({key: "val"}):
            self.assertEqual(os.environ.get(key), "val")
        self.assertIsNone(os.environ.get(key))

    def test_sample_unit_kernel_mismatch_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "build/.config"
            cfg.parent.mkdir(parents=True)
            cfg.write_text("CONFIG_X=y\n", encoding="utf-8")
            rel = root / "build/include/config/kernel.release"
            rel.parent.mkdir(parents=True)
            rel.write_text("6.19.0-expected\n", encoding="utf-8")
            unit = root / "unit"
            unit.mkdir()
            (unit / "stderr").write_text(
                "tool: EXIT_STATUS=0\n"
                "unit: machine.kernel:6.18.0-wrong\n"
                "unit: ExecMainStartTimestamp=Wed 2026-12-30 09:34:25 UTC\n",
                encoding="utf-8",
            )
            rc = sample.main(
                [
                    "--unit",
                    str(unit),
                    "--workload",
                    "fio-io-uring",
                    "--machine-name",
                    ".host",
                    "--output",
                    "fio-io-uring/{device}/x.json",
                    "--config",
                    str(cfg),
                    "--configuration",
                    "defconfig",
                    "--producer",
                    "kdevops-ng",
                    "--producer-version",
                    "1",
                    "--records",
                    str(root / "records"),
                ]
            )
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
