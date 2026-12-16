# SPDX-License-Identifier: copyleft-next-0.3.1
"""Tests for the derived SQLite index, krecord query CLI, and krecords-mcp."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "format"))

import index as idx
import mcp_server
import query as q


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _sample_invocation(
    run_id: str,
    started: str,
    elapsed: float,
) -> dict[str, object]:
    return {
        "run": run_id,
        "started": started,
        "seconds": elapsed,
        "line": "tasks/replay/syscall --buffer-pages thp",
        "resources": {
            "cpu": {"user_seconds": 0.02, "system_seconds": 0.04},
            "memory": {"peak": 67166208},
        },
        "machine": {
            "arch": "x86_64",
            "cpu": "AMD Ryzen 7 PRO 8700GE",
            "device": {
                "model": "QEMU NVMe Ctrl",
                "queue": {"max_hw_sectors_kb": "262144"},
            },
        },
        "metrics": [
            {"name": "replay_elapsed", "value": elapsed, "unit": "s"},
            {"name": "smart_write_commands", "value": 12, "unit": "1"},
        ],
    }


def _sample_record(  # noqa: PLR0913
    commit: str,
    status: str,
    elapsed: float,
    output: str,
    *,
    with_build: bool = True,
    extra_inv: bool = False,
) -> dict[str, object]:
    invs = [_sample_invocation("run-1", "2026-12-16T16:00:00Z", elapsed)]
    if extra_inv:
        invs.append(_sample_invocation("run-2", "2026-12-16T16:05:00Z", elapsed))
    entry: dict[str, object] = {
        "tools": [{"name": "syscall_replayer", "build": "cfe0d90"}],
        "command": "tasks/replay/syscall --buffer-pages thp",
        "env": {},
        "shape": "sha256:b731ea9d6302" + "0" * 52,
        "status": status,
        "exit": 0 if status == "pass" else 1,
        "output": output,
        "invocations": invs,
    }
    if with_build:
        entry["build"] = {
            "configuration": ["block-layer", "fio"],
            "arch": "x86_64",
            "compiler": "gcc",
        }
        entry["config"] = "sha256:" + "a" * 64
    return {
        "schema": 1,
        "subject": {"project": "linux", "commit": commit},
        "entries": [entry],
    }


class QueryAndMcpTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.base_sha = "1" * 40
        self.head_sha = "2" * 40

        _write_json(
            self.root / "linux/v7.4/v7.4-base/series.json",
            {
                "schema": 1,
                "project": "linux",
                "commit": self.base_sha,
                "base": self.base_sha,
            },
        )
        _write_json(
            self.root / "linux/v7.4/v7.4-base/syscall-replay/nvme/slice.json",
            _sample_record(
                self.base_sha, "pass", 0.060, "ok replay complete", extra_inv=True
            ),
        )
        _write_json(
            self.root / "linux/v7.4/v7.4-head/series.json",
            {
                "schema": 1,
                "project": "linux",
                "commit": self.head_sha,
                "base": self.base_sha,
                "cover": {
                    "subject": "nvme: test series",
                    "text": "cover mentioning x86-64 and libelf.h error",
                },
            },
        )
        _write_json(
            self.root / "linux/v7.4/v7.4-head/syscall-replay/nvme/slice.json",
            _sample_record(
                self.head_sha, "fail", 0.120, "fatal error: libelf.h missing on x86-64"
            ),
        )
        _write_json(
            self.root / "linux/v7.4/v7.4-head/checkpatch/all.json",
            _sample_record(self.head_sha, "pass", 0.010, "clean", with_build=False),
        )
        _write_json(
            self.root / "comparisons/sweep.json",
            {
                "title": "Sweep",
                "summary": "Base vs head",
                "baseline": 0,
                "runs": [
                    {
                        "label": "base",
                        "project": "linux",
                        "commit": "v7.4-base",
                        "build": "block-layer+fio/x86_64/gcc",
                        "record": "syscall-replay/nvme/slice",
                        "anchor": "r-syscall-replay-nvme-slice",
                    },
                    {
                        "label": "head",
                        "project": "linux",
                        "commit": "v7.4-head",
                        "build": "block-layer+fio/x86_64/gcc",
                        "record": "syscall-replay/nvme/slice",
                        "anchor": "r-syscall-replay-nvme-slice",
                    },
                ],
            },
        )
        (self.root / "comparisons/sweep.md").write_text("# Sweep\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_incremental_sync_real_schema_and_non_inflated_counts(self) -> None:
        s1 = idx.sync(self.root)
        self.assertEqual(s1.indexed, 6)
        self.assertEqual(s1.removed, 0)
        self.assertTrue(idx.index_path(self.root).is_file())

        s2 = idx.sync(self.root)
        self.assertEqual(s2.indexed, 0)
        self.assertEqual(s2.unchanged, 6)

        # Verify real-schema extraction: device, max_hw_sectors_kb, resources.
        runs = q.find_runs(self.root, device="QEMU NVMe", commit="v7.4-base")
        self.assertEqual(runs["count"], 1)
        self.assertEqual(runs["runs"][0]["device_max_hw_sectors_kb"], 262144)

        detail = q.get_run(self.root, entry_id=int(runs["runs"][0]["entry_id"]))
        self.assertEqual(detail["invocations"][0]["duration_s"], 0.060)
        self.assertEqual(detail["invocations"][0]["cpu_user_s"], 0.02)
        self.assertEqual(detail["invocations"][0]["mem_peak_bytes"], 67166208)

        # Multi-invocation entry on v7.4-base must count as 1 entry, not 2.
        commits = q.list_commits(self.root, project="linux")
        by_name = {c["commit_name"]: c for c in commits["commits"]}
        self.assertEqual(by_name["v7.4-base"]["entries"], 1)
        self.assertEqual(by_name["v7.4-base"]["pass_count"], 1)

        # No-build entry uses /-/index.html URL.
        cp = q.find_runs(self.root, suite="checkpatch")
        self.assertEqual(cp["count"], 1)
        self.assertIn("/v7.4-head/-/index.html#r-checkpatch-all", cp["runs"][0]["url"])

    def test_compare_regressions_and_fts_special_chars(self) -> None:
        cmp_res = q.compare_runs(self.root, comparison="sweep")
        self.assertEqual(cmp_res["title"], "Sweep")
        self.assertEqual(len(cmp_res["runs"]), 2)
        self.assertEqual(cmp_res["runs"][0]["commit_name"], "v7.4-base")
        self.assertEqual(cmp_res["runs"][1]["commit_name"], "v7.4-head")

        reg = q.find_regressions(self.root, commit="v7.4-head", threshold_pct=5.0)
        self.assertEqual(reg["matched_entries"], 1)
        self.assertEqual(len(reg["status_regressions"]), 1)
        self.assertEqual(reg["metric_shifts"][0]["metric"], "replay_elapsed")
        self.assertEqual(reg["metric_shifts"][0]["pct_change"], 100.0)

        # Special characters and hyphenated tokens must not crash FTS5.
        for term in ("libelf.h", "x86-64", "fatal error: libelf.h"):
            hits = q.search_output(self.root, query=term, project="linux")
            self.assertGreaterEqual(hits["count"], 1, msg=term)
        with self.assertRaises(q.QueryError):
            q.search_output(self.root, query="   ")

    def test_readonly_sql_blocks_writes_and_dangerous_funcs(self) -> None:
        res = q.run_sql(self.root, "SELECT count(*) AS n FROM entries")
        self.assertEqual(res["rows"], [[3]])
        for bad in (
            "DELETE FROM entries",
            "PRAGMA journal_mode = DELETE",
            "SELECT zeroblob(1000000000)",
        ):
            with self.assertRaises(q.QueryError):
                q.run_sql(self.root, bad)

    def test_mcp_server_invokes_tools(self) -> None:
        server = mcp_server.build_server(self.root)
        self.assertEqual(server.name, "krecords-mcp")
        res = asyncio.run(server.call_tool("records_info", {}))
        self.assertIsNotNone(res)
        app = mcp_server.build_http_app(server, site=self.root)
        self.assertGreaterEqual(len(app.routes), 2)


if __name__ == "__main__":
    unittest.main()
