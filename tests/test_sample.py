# SPDX-License-Identifier: copyleft-next-0.3.1
"""Test sample: a run made on a machine under test becomes a record."""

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

import record
import sample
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
RECORD = "fio/qemu-nvme-ctrl/atomic-merge.json"
VERSION = "fio-3.41-12-g0123456789ab"
JOB = "[merge]\nrw=write\nbs=4k\n"
# The facts of the machine under test, as the run copies them.
MACHINE = {
    "arch": "x86_64\n",
    "cpuinfo": "".join(
        f"processor\t: {cpu}\nmodel name\t: Example CPU\n\n" for cpu in range(2)
    ),
    "meminfo": "MemTotal:        2048 kB\n",
}
# The device under test, as the producer read it on the machine.
DEVICE: Json = {
    "model": "QEMU NVMe Ctrl",
    "firmware": "11.1.3",
    "transport": "pcie",
    "size": 1073741824,
    "queue": {
        "logical_block_size": "4096",
        "atomic_write_max_bytes": "65536",
        "scheduler": "[none] mq-deadline",
    },
    "nvme": {"nsfeat": 118, "nawun": 15, "awupf": 15, "mdts": 7},
    "smart": {"critical_warning": 0, "percent_used": 3, "data_units_read": 2**70},
    "filesystem": {"type": "ext4", "options": ["rw", "noatime", "stripe=32"]},
}
SHAPE = 64 * "5"
# The tools of the machine under test, as the run captured them.
STORE = "/nix/store/n5xgh5lpg2s0hs2d23jgsna4qf1w7szn-fio-3.42"
CAPTURED = (
    f"fio\t{STORE}\t\tfio-3.42\n"
    "nvme\tdebian:nvme-cli 2.13-2\t\tnvme version 2.13 (git 2.13)\n"
)
TOOLS: list[Json] = [
    {"name": "fio", "version": "3.42", "build": STORE},
    {"name": "nvme", "version": "2.13", "build": "debian:nvme-cli 2.13-2"},
]
METRICS = "iops\t12000.5\t1/s\thigher\nwrite_merges\t3\t\thigher\n"
INVOCATION: Json = {
    "producer": {"name": "example-ci", "version": "1.0"},
    "origin": "lab-a",
    "run": "run-1",
    "started": "2026-11-18T12:00:00Z",
    "seconds": 60,
    "metrics": [
        {"name": "iops", "value": 12000.5, "unit": "1/s", "better": "higher"},
        {"name": "write_merges", "value": 3, "unit": "", "better": "higher"},
    ],
    "machine": {
        "arch": "x86_64",
        "cpu": "Example CPU",
        "cpus": 2,
        "memory": 2097152,
        "virtual": False,
    },
}


@unittest.skipUnless(shutil.which("git"), "sample reads the tree with git")
class SampleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / "user"
        self.tree = self.home / "linux"
        self.records = self.root / "records"
        self.facts = self.root / "machine"
        gitconfig = self.root / "gitconfig"
        environ = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(self.root),
            "TEST_DEVS": "/dev/nvme0n1",
        }
        self.enterContext(mock.patch.dict(os.environ, environ, clear=True))
        identity = "[user]\n\tname = User\n\temail = user@example.org\n"
        gitconfig.write_text(f"{identity}[kresults]\n\torigin = lab-a\n")
        files = {"linux/build/.config": CONFIG, "linux/atomic-merge.fio": JOB}
        files |= {f"../machine/{name}": text for name, text in MACHINE.items()}
        files |= {"../machine/version": f"{VERSION}\n", "metrics": METRICS}
        for path, text in files.items():
            file = self.home / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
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

    def file(
        self,
        *options: str,
        started: str = INVOCATION["started"],
        install: bool = True,
    ) -> str:
        """File a run of fio, and return what sample printed."""
        argv = [f"--records={self.records}", "--command=fio atomic-merge.fio"]
        argv += [f"--output={RECORD}", "--exit=0", f"--started={started}"]
        argv += ["--seconds=60", f"--machine={self.facts}"]
        argv += [f"--install={self.facts}"] if install else []
        argv += ["--producer=example-ci", "--producer-version=1.0", "--run=run-1"]
        argv += ["--config=build/.config", "--configuration=block-layer", *options]
        with (
            contextlib.chdir(self.tree),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = sample.main(argv)
        said = stderr.getvalue()
        # A run that could not be filed fails, and one filed already does not.
        refused = said.startswith("no record:") and "already" not in said
        self.assertEqual(status, int(refused), said)
        return said

    def read(self) -> Json:
        self.assertEqual(list(validate.check(self.records)), [])
        return json.loads((self.records / COMMIT / RECORD).read_text("utf-8"))

    def test_the_line_the_machine_ran(self) -> None:
        shown = self.home / "unit"
        shown.write_text(
            "ExecStart={ path=sh ; argv[]=sh -c fio --output-format=json a.fio ;"
            " ignore_errors=no ; start_time=[n/a] ; pid=0 ; status=0/0 }\n"
        )
        self.file(f"--line={shown}")
        (entry,) = self.read()["entries"]
        line = "sh -c fio --output-format=json a.fio"
        self.assertEqual(entry["invocations"][0]["line"], line)

    def test_no_line_where_the_machine_kept_none(self) -> None:
        self.file(f"--line={self.home / 'none'}")
        (entry,) = self.read()["entries"]
        self.assertNotIn("line", entry["invocations"][0])

    def metrics(self, text: str) -> str:
        """Return why a metrics file leaves no record, less the file's name."""
        (self.home / "metrics").write_text(text)
        said = self.file(f"--metrics={self.home / 'metrics'}")
        self.assertFalse(self.records.exists())
        return said.removeprefix(f"no record: {self.home / 'metrics'}:")

    def test_a_run_with_its_numbers(self) -> None:
        options = (f"--metrics={self.home / 'metrics'}", "--job=atomic-merge.fio")
        said = self.file(*options, "--env=TEST_DEVS")
        digest = hashlib.sha256(CONFIG.encode()).hexdigest()
        written = (
            ("config", f"{COMMIT}/config/{digest}.config"),
            ("job", f"{COMMIT}/job/{hashlib.sha256(JOB.encode()).hexdigest()}.job"),
            ("record", f"{COMMIT}/{RECORD}"),
            ("record", f"{COMMIT}/series.json"),
        )
        expected = "".join(f"{kind}: {self.records / path}\n" for kind, path in written)
        self.assertEqual(said, expected)
        (entry,) = self.read()["entries"]
        build = {"configuration": ["block-layer"], "arch": "x86_64", "compiler": "gcc"}
        expected_entry: Json = {
            "tools": [{"name": "fio", "version": "", "build": VERSION}],
            "command": "fio atomic-merge.fio",
            "env": {"TEST_DEVS": "/dev/nvme0n1"},
            "build": build,
            "config": f"sha256:{digest}",
            "job": "sha256:" + hashlib.sha256(JOB.encode()).hexdigest(),
            "status": "pass",
            "exit": 0,
            "invocations": [INVOCATION],
        }
        self.assertEqual(entry, expected_entry)

    def test_a_run_keeps_the_address_of_its_job_file(self) -> None:
        url = "https://github.com/o/r/blob/abc/atomic-merge.fio"
        options = (f"--metrics={self.home / 'metrics'}", "--job=atomic-merge.fio")
        self.file(*options, f"--job-url={url}")
        self.file(*options, started="2026-11-18T12:05:00Z")
        (entry,) = self.read()["entries"]
        urls = [run.get("job_url") for run in entry["invocations"]]
        self.assertEqual(urls, [url, None])

    def test_each_run_is_one_more_sample(self) -> None:
        options = (f"--metrics={self.home / 'metrics'}", "--job=atomic-merge.fio")
        self.file(*options)
        (self.home / "metrics").write_text("iops\t11000\t1/s\thigher\n")
        self.file(*options, started="2026-11-18T12:05:00Z")
        (entry,) = self.read()["entries"]
        values = [run["metrics"][0]["value"] for run in entry["invocations"]]
        self.assertEqual(values, [12000.5, 11000])
        # The same sample filed again adds nothing.
        said = self.file(*options, started="2026-11-18T12:05:00Z")
        held = f"{self.records / COMMIT / RECORD} holds the run already"
        self.assertEqual(said, f"no record: {held}\n")
        self.assertEqual(len(self.read()["entries"][0]["invocations"]), 2)

    def test_a_machine_of_another_shape_is_another_entry(self) -> None:
        self.file(f"--shape={SHAPE}")
        self.file(f"--shape={SHAPE}", started="2026-11-18T12:05:00Z")
        self.file(f"--shape={64 * '6'}", started="2026-11-18T12:10:00Z")
        # Real hardware has none.
        self.file(started="2026-11-18T12:15:00Z")
        entries = self.read()["entries"]
        shapes = [entry.get("shape") for entry in entries]
        self.assertEqual(shapes, [f"sha256:{SHAPE}", f"sha256:{64 * '6'}", None])
        self.assertEqual([len(entry["invocations"]) for entry in entries], [2, 1, 1])
        said = self.file("--shape=5555", started="2026-11-18T12:20:00Z")
        why = "--shape 5555 is no SHA-256 in hexadecimal"
        self.assertEqual(said, f"no record: {why}\n")

    def test_a_machine_on_qemu_is_virtual(self) -> None:
        # A QEMU of no package, as one built from its tree.
        fakes = self.root / "bin"
        fakes.mkdir()
        printed = "QEMU emulator version 11.0.93 (v11.1.0-rc2-19-gc62733676086)"
        scripts = {"qemu-system-x86_64": f"echo '{printed}'", "dpkg-query": "exit 1"}
        for name, script in scripts.items():
            (fakes / name).write_text(f"#!/bin/sh\n{script}\n")
            (fakes / name).chmod(0o755)
        release = self.root / "os-release"
        release.write_text("ID=debian\n")
        self.enterContext(mock.patch.object(record, "OS_RELEASE", release))
        path = f"{fakes}{os.pathsep}{os.environ['PATH']}"
        self.enterContext(mock.patch.dict(os.environ, {"PATH": path}))
        self.file(f"--qemu={fakes / 'qemu-system-x86_64'}")
        (entry,) = self.read()["entries"]
        self.assertEqual([tool["name"] for tool in entry["tools"]], ["fio", "qemu"])
        self.assertTrue(entry["invocations"][0]["machine"]["virtual"])

    def test_a_machine_whose_cpuinfo_names_no_model_is_named_by_lscpu(self) -> None:
        # As arm64 prints them, with a model name for each kind of core.
        cpuinfo = "".join(
            f"processor\t: {cpu}\nCPU part\t: 0xd85\n\n" for cpu in range(2)
        )
        (self.facts / "cpuinfo").write_text(cpuinfo)
        said = self.file()
        self.assertIn("names no cpu of the machine under test", said)
        models = ("Cortex-X925", "Cortex-X925", "Cortex-A725")
        lscpu = "".join(f"Model name:    {model}\n" for model in models)
        (self.facts / "lscpu").write_text(f"Architecture:  aarch64\n{lscpu}")
        self.file()
        (entry,) = self.read()["entries"]
        machine = entry["invocations"][0]["machine"]
        self.assertEqual(machine["cpu"], "Cortex-X925, Cortex-A725")

    def test_what_nvidia_smi_says_of_the_gpus(self) -> None:
        (self.facts / "nvidia-smi").write_text(
            "<nvidia_smi_log>\n\t<driver_version>580.126.09</driver_version>\n"
            "\t<cuda_version>13.0</cuda_version>\n\t<attached_gpus>2</attached_gpus>\n"
            '\t<gpu id="0">\n\t\t<product_name>NVIDIA GB10</product_name>\n\t</gpu>\n'
            '\t<gpu id="1">\n\t\t<product_name>NVIDIA GB10</product_name>\n\t</gpu>\n'
            "</nvidia_smi_log>\n"
        )
        self.file()
        (entry,) = self.read()["entries"]
        (run,) = entry["invocations"]
        self.assertEqual(
            run["machine"]["gpu"],
            {
                "model": "NVIDIA GB10",
                "count": 2,
                "driver": "580.126.09",
                "cuda": "13.0",
            },
        )
        (self.facts / "nvidia-smi").write_text("NVIDIA-SMI has failed\n")
        self.file(started="2026-11-18T12:05:00Z")
        (entry,) = self.read()["entries"]
        self.assertNotIn("gpu", entry["invocations"][1]["machine"])

    def test_what_lscpu_and_cpufreq_say_of_the_cpus(self) -> None:
        self.file()
        (self.facts / "lscpu").write_text(
            "Thread(s) per core:   1\nThread(s) per core:   2\n"
            "L1d cache:            256 KiB (8 instances)\n"
            "L3 cache:             1.5 MiB (1 instance)\n"
            "NUMA node(s):         2\nNUMA node0 CPU(s):    0-7\n"
        )
        (self.facts / "governor").write_text("schedutil\nperformance\n")
        self.file(started="2026-11-18T12:05:00Z")
        (entry,) = self.read()["entries"]
        bare, said = (run["machine"] for run in entry["invocations"])
        self.assertEqual(bare.keys(), {"arch", "cpu", "cpus", "memory", "virtual"})
        self.assertEqual(
            said["caches"],
            {
                "L1d": {"size": 2**18, "instances": 8},
                "L3": {"size": 3 * 2**19, "instances": 1},
            },
        )
        self.assertEqual(said["numa_nodes"], 2)
        self.assertTrue(said["smt"])
        self.assertEqual(said["governor"], "performance, schedutil")

    def test_the_distribution_and_the_kernel_command_line(self) -> None:
        (self.facts / "os-release").write_text(
            'PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nNAME="Debian GNU/Linux"\n'
            '# The release.\nVERSION_ID="13"\nID=debian\nBROKEN=\'\n'
        )
        (self.facts / "cmdline").write_text(
            "BOOT_IMAGE=/vmlinuz-6.18 root=UUID=fed80d23-4c68  ro mitigations=off"
            " resume=PARTUUID=0a1b rootflags=subvol=@ hugepages=16 quiet\n"
        )
        self.file()
        (self.facts / "os-release").write_text("ID=nixos\nVERSION_ID=\n")
        (self.facts / "cmdline").write_text("BOOT_IMAGE=/vmlinuz root=LABEL=root\n")
        self.file(started="2026-11-18T12:05:00Z")
        (self.facts / "os-release").write_text("NAME=Linux\n")
        self.file(started="2026-11-18T12:10:00Z")
        (entry,) = self.read()["entries"]
        debian, nixos, unnamed = (run["machine"] for run in entry["invocations"])
        self.assertEqual(debian["os"], {"id": "debian", "version": "13"})
        self.assertEqual(
            debian["cmdline"],
            "ro mitigations=off rootflags=subvol=@ hugepages=16 quiet",
        )
        self.assertEqual(nixos["os"], {"id": "nixos"})
        # A command line with no word left is none, as an os-release with no ID.
        self.assertNotIn("cmdline", nixos)
        self.assertNotIn("os", unnamed)

    def test_the_words_a_command_line_leaves_out(self) -> None:
        for line, kept in (
            ("root=/dev/nvme0n1p2 rw", "root=/dev/nvme0n1p2 rw"),
            ("root=/dev/disk/by-id/nvme-S4EWNX0M rw", "rw"),
            ("root=PARTLABEL=root resume=LABEL=swap rw", "rw"),
            ("rd.luks.name=UUID=0a1b=root rw", "rw"),
            ("console=ttyS0 systemd.hostname=fio-1 hostname=fio-1", "console=ttyS0"),
            ('"BOOT_IMAGE=/a b" rw', "rw"),
            ('dyndbg="file nvme* +p"   rw\n', 'dyndbg="file nvme* +p" rw'),
            ("init=/nix/store/abc-system/init", "init=/nix/store/abc-system/init"),
        ):
            with self.subTest(line=line):
                self.assertEqual(record.cmdline_of(line), {"cmdline": kept})
        self.assertEqual(record.cmdline_of("\n"), {})

    def test_the_memory_configuration_of_a_machine(self) -> None:
        (self.facts / "meminfo").write_text(
            "MemTotal:        8388608 kB\nSwapTotal:       4194304 kB\n"
        )
        (self.facts / "memory").write_text(
            "page_size=4096\n"
            "thp.enabled=[always] madvise never\n"
            "thp.defrag=always defer defer+madvise [madvise] never\n"
            "thp.shmem_enabled=always within_size advise [never] deny force\n"
            "thp.use_zero_page=1\n"
            "thp.shrink_underused=1\n"
            "thp.hpage_pmd_size=2097152\n"
            "thp.khugepaged.defrag=1\n"
            "thp.khugepaged.pages_to_scan=4096\n"
            "thp.khugepaged.scan_sleep_millisecs=10000\n"
            "thp.khugepaged.alloc_sleep_millisecs=60000\n"
            "thp.khugepaged.max_ptes_none=511\n"
            "thp.khugepaged.max_ptes_swap=64\n"
            "thp.khugepaged.max_ptes_shared=256\n"
            "thp.size.8kB.shmem_enabled=always inherit within_size advise [never]\n"
            "thp.size.64kB.enabled=always [madvise] inherit never\n"
            "thp.size.64kB.shmem_enabled=always inherit within_size [advise] never\n"
            "thp.size.2048kB.enabled=always [inherit] madvise never\n"
            "hugetlb.2048kB.nr_hugepages=0\n"
            "hugetlb.2048kB.nr_overcommit_hugepages=0\n"
            "hugetlb.1048576kB.nr_hugepages=4\n"
            "hugetlb.1048576kB.nr_overcommit_hugepages=0\n"
            "lru_gen.enabled=0x0007\n"
            "lru_gen.min_ttl_ms=0\n"
            "zswap.enabled=N\n"
            "zswap.compressor=lzo\n"
            "zswap.max_pool_percent=20\n"
            "zswap.shrinker_enabled=N\n"
            "ksm.run=0\n"
            "ksm.merge_across_nodes=1\n"
            "numa.balancing=0\n"
            "numa.demotion_enabled=false\n"
            "numa.distance.0=10 20\n"
            "numa.distance.1=20 10\n"
            "swap.vma_ra_enabled=true\n"
            "swap.page_cluster=3\n"
            "vm.swappiness=60\n"
            "vm.vfs_cache_pressure=100\n"
            "vm.min_free_kbytes=67584\n"
            "vm.watermark_scale_factor=10\n"
            "vm.dirty_ratio=20\n"
            "vm.dirty_background_ratio=10\n"
            "vm.dirty_bytes=0\n"
            "vm.dirty_background_bytes=0\n"
            "vm.dirty_expire_centisecs=3000\n"
            "vm.dirty_writeback_centisecs=500\n"
            "vm.overcommit_memory=0\n"
            "vm.overcommit_ratio=50\n"
            "vm.max_map_count=1048576\n"
            "vm.zone_reclaim_mode=0\n"
        )
        self.file()
        (entry,) = self.read()["entries"]
        said = entry["invocations"][0]["machine"]
        self.assertEqual(said["page_size"], 4096)
        self.assertEqual(said["swap"], 4194304 * 1024)
        self.assertEqual(said["mm"]["thp"]["enabled"], "always")
        self.assertEqual(said["mm"]["thp"]["defrag"], "madvise")
        self.assertEqual(said["mm"]["thp"]["shmem_enabled"], "never")
        self.assertTrue(said["mm"]["thp"]["use_zero_page"])
        self.assertTrue(said["mm"]["thp"]["shrink_underused"])
        self.assertEqual(said["mm"]["thp"]["hpage_pmd_size"], 2097152)
        self.assertEqual(
            said["mm"]["thp"]["sizes"],
            {
                "8kB": {"shmem_enabled": "never"},
                "64kB": {"enabled": "madvise", "shmem_enabled": "advise"},
                "2048kB": {"enabled": "inherit"},
            },
        )
        self.assertEqual(
            said["mm"]["hugetlb"],
            {
                "2048kB": {"nr_hugepages": 0, "nr_overcommit_hugepages": 0},
                "1048576kB": {"nr_hugepages": 4, "nr_overcommit_hugepages": 0},
            },
        )
        self.assertEqual(said["mm"]["lru_gen"], {"enabled": "0x0007", "min_ttl_ms": 0})
        self.assertEqual(
            said["mm"]["zswap"],
            {
                "enabled": False,
                "compressor": "lzo",
                "max_pool_percent": 20,
                "shrinker_enabled": False,
            },
        )
        self.assertEqual(said["mm"]["ksm"], {"run": 0, "merge_across_nodes": True})
        self.assertEqual(
            said["mm"]["numa"],
            {
                "balancing": 0,
                "demotion_enabled": False,
                "distances": [[10, 20], [20, 10]],
            },
        )
        self.assertEqual(
            said["mm"]["swap"], {"vma_ra_enabled": True, "page_cluster": 3}
        )
        self.assertEqual(said["mm"]["vm"]["swappiness"], 60)
        self.assertEqual(said["mm"]["vm"]["max_map_count"], 1048576)
        # Single-node distance matrix is omitted.
        single = record.memory_config_of("numa.distance.0=10\n")
        self.assertEqual(single, {})

    def tools(self) -> list[Json]:
        (entry,) = self.read()["entries"]
        return entry["tools"]

    def test_the_tools_the_machine_captured(self) -> None:
        (self.facts / "tools").write_text(CAPTURED)
        self.file(install=False)
        self.assertEqual(self.tools(), TOOLS)
        # The directory of an install names no tool beside them.
        said = self.file()
        held = f"{self.records / COMMIT / RECORD} holds the run already"
        self.assertEqual(said, f"no record: {held}\n")

    def test_the_first_tool_captured_is_the_one_of_the_command(self) -> None:
        captured = self.facts / "tools"
        lines = CAPTURED.splitlines(keepends=True)
        for text, why in (
            ("".join(reversed(lines)), "names nvme first, and fio ran"),
            ("", "names no tool"),
        ):
            with self.subTest(text=text):
                captured.write_text(text)
                self.assertEqual(self.file(), f"no record: {captured} {why}\n")
        self.assertFalse(self.records.exists())

    def test_no_tool_without_the_capture_and_the_install(self) -> None:
        with self.assertRaises(SystemExit) as raised:
            self.file(install=False)
        self.assertEqual(raised.exception.code, 2)
        self.assertFalse(self.records.exists())

    def test_what_the_run_took(self) -> None:
        copied = self.home / "cgroup"
        copied.mkdir()
        files = {
            "cpu.stat": "usage_usec 2500000\nuser_usec 500000\nsystem_usec 2000000\n",
            "io.pressure": "some avg10=0.00 total=1500000\nfull avg10=0.00 total=9\n",
            "memory.peak": "4096\n",
            "io.stat": "259:0 rbytes=512 wbytes=8192 rios=1 wios=2\n",
            "pids.peak": "9\n",
        }
        for name, text in files.items():
            (copied / name).write_text(text)
        options = (f"--metrics={self.home / 'metrics'}", f"--resources={copied}")
        self.file(*options)
        io_ = {"stalled_seconds": 1.5, "read_bytes": 512, "write_bytes": 8192}
        took = {
            "cpu": {"seconds": 2.5, "user_seconds": 0.5, "system_seconds": 2.0},
            "memory": {"peak": 4096},
            "io": io_ | {"read_operations": 1, "write_operations": 2},
            "tasks": {"peak": 9},
        }
        (entry,) = self.read()["entries"]
        self.assertEqual(entry["invocations"][0]["resources"], took)
        self.assertNotIn("server", entry["invocations"][0])
        # What a run took makes it no other entry, and a directory with none
        # of the files, or that is not there, gives none.
        (copied / "cpu.stat").write_text("usage_usec 9000000\n")
        self.file(*options, started="2026-11-18T12:05:00Z")
        for number, held in enumerate((self.home, self.home / "none"), 2):
            self.file(f"--resources={held}", started=f"2026-11-18T12:{number}0:00Z")
        (entry,) = self.read()["entries"]
        runs = entry["invocations"]
        self.assertEqual(runs[1]["resources"]["cpu"], {"seconds": 9.0})
        self.assertEqual(
            ["resources" in run for run in runs], [True, True, False, False]
        )

    def test_the_server_of_a_run(self) -> None:
        for name, peak in (("cgroup", 4096), ("server", 8192)):
            (self.home / name).mkdir()
            (self.home / name / "memory.peak").write_text(f"{peak}\n")
        self.file(
            f"--resources={self.home / 'cgroup'}", f"--server={self.home / 'server'}"
        )
        (entry,) = self.read()["entries"]
        (run,) = entry["invocations"]
        self.assertEqual(run["resources"], {"memory": {"peak": 4096}})
        self.assertEqual(run["server"], {"memory": {"peak": 8192}})

    def test_resources_and_server_unit_and_processes(self) -> None:
        for name, peak, unit, cgroup_path, procs in (
            (
                "cgroup",
                4096,
                "bench.service\n",
                "/user.slice/bench.service\n",
                "fio\n\nfio\n",
            ),
            (
                "server",
                8192,
                "vllm@lmcache-fs.service\n",
                "/user.slice/vllm@lmcache-fs.service\n",
                "python3.13\n.vllm-wrapped\nVLLM::EngineCor\npython3.13\n",
            ),
        ):
            directory = self.home / name
            directory.mkdir()
            (directory / "memory.peak").write_text(f"{peak}\n")
            (directory / "unit").write_text(unit)
            (directory / "cgroup").write_text(cgroup_path)
            (directory / "processes").write_text(procs)
        self.file(
            f"--resources={self.home / 'cgroup'}", f"--server={self.home / 'server'}"
        )
        (entry,) = self.read()["entries"]
        (run,) = entry["invocations"]
        self.assertEqual(
            run["resources"],
            {
                "memory": {"peak": 4096},
                "unit": "bench.service",
                "cgroup": "/user.slice/bench.service",
                "processes": ["fio"],
            },
        )
        self.assertEqual(
            run["server"],
            {
                "memory": {"peak": 8192},
                "unit": "vllm@lmcache-fs.service",
                "cgroup": "/user.slice/vllm@lmcache-fs.service",
                "processes": [".vllm-wrapped", "VLLM::EngineCor", "python3.13"],
            },
        )

    def device(self, held: object) -> str:
        """Return why a device's file leaves no record, less the file's name."""
        file = self.home / "device.json"
        file.write_text(held if isinstance(held, str) else json.dumps(held))
        said = self.file(f"--device={file}")
        self.assertFalse(self.records.exists())
        return said.removeprefix(f"no record: {file}")

    def test_the_device_the_run_was_on(self) -> None:
        file = self.home / "device.json"
        file.write_text(json.dumps(DEVICE))
        self.file(f"--device={file}")
        (entry,) = self.read()["entries"]
        self.assertEqual(entry["invocations"][0]["machine"]["device"], DEVICE)
        # The model and the size alone are a device.
        file.write_text(json.dumps({"model": "QEMU NVMe Ctrl", "size": 1}))
        self.file(f"--device={file}", started="2026-11-18T12:05:00Z")
        (entry,) = self.read()["entries"]
        held = entry["invocations"][1]["machine"]["device"]
        self.assertEqual(held, {"model": "QEMU NVMe Ctrl", "size": 1})
        # Optional product and spec fields are accepted.
        with_spec = DEVICE | {
            "product": "PM9E1",
            "spec": {
                "segment": "oem",
                "seq_read_b_s": 14500000000,
                "seq_write_b_s": 12600000000,
                "rand_read_iops": 2000000,
                "rand_write_iops": 2640000,
                "url": "https://semiconductor.samsung.com/ssd/pc-ssd/pm9e1/",
                "source_url": "https://semiconductor.samsung.com/news-events/tech-blog/samsung-pm9e1-inside-the-leading-ai-optimized-pcie-gen5-ssd/",
            },
        }
        file.write_text(json.dumps(with_spec))
        self.file(f"--device={file}", started="2026-11-18T12:10:00Z")
        (entry,) = self.read()["entries"]
        self.assertEqual(entry["invocations"][2]["machine"]["device"], with_spec)

    def test_a_record_is_named_for_the_model_of_its_device(self) -> None:
        for model, slug in (
            ("QEMU NVMe Ctrl", "qemu-nvme-ctrl"),
            (" Samsung SSD 990 PRO 2TB ", "samsung-ssd-990-pro-2tb"),
            ("WDC_WD40EFAX-68JH4N1", "wdc-wd40efax-68jh4n1"),
            ("a/../b", "a-b"),
        ):
            with self.subTest(model=model):
                self.assertEqual(sample.device_slug(model), slug)
        file = self.home / "device.json"
        file.write_text(json.dumps(DEVICE | {"model": "Other Ctrl"}))
        said = self.file(f"--device={file}")
        why = f"--output {RECORD} lies under qemu-nvme-ctrl, and the device is"
        self.assertEqual(said, f"no record: {why} other-ctrl\n")
        self.assertFalse(self.records.exists())

    def test_a_device_file_that_does_not_fit_leaves_no_record(self) -> None:
        cases: tuple[tuple[object, str], ...] = (
            ("{", " is not JSON\n"),
            ([DEVICE], " is no JSON object\n"),
            (
                DEVICE | {"serial": "1234", "wwid": "eui.1"},
                " has serial, wwid, which a record holds of no device\n",
            ),
            ({"size": 1}, " has no model\n"),
            ({"model": "QEMU NVMe Ctrl"}, " has no size\n"),
            (DEVICE | {"model": ""}, ": model is no text\n"),
            (DEVICE | {"model": "..."}, ": model names no directory\n"),
            (DEVICE | {"firmware": 11}, ": firmware is no text\n"),
            (DEVICE | {"transport": ""}, ": transport is no text\n"),
            (DEVICE | {"size": 0}, ": size is no number of bytes\n"),
            (DEVICE | {"size": "1G"}, ": size is no number of bytes\n"),
            (DEVICE | {"size": True}, ": size is no number of bytes\n"),
            (DEVICE | {"queue": list[str]()}, ": queue is no JSON object\n"),
            (DEVICE | {"queue": {"Scheduler": "none"}}, ": queue names 'Scheduler'\n"),
            (DEVICE | {"queue": {"nr_requests": 2}}, ": nr_requests of queue is 2\n"),
            (DEVICE | {"nvme": {"mdts": 7.5}}, ": mdts of nvme is 7.5\n"),
            (DEVICE | {"nvme": {"mdts": True}}, ": mdts of nvme is True\n"),
            (DEVICE | {"smart": [3]}, ": smart is no JSON object\n"),
            (DEVICE | {"smart": {"Percent": 3}}, ": smart names 'Percent'\n"),
            (
                DEVICE | {"smart": {"percent_used": "3"}},
                ": percent_used of smart is '3'\n",
            ),
            (
                DEVICE | {"smart": {"media_errors": False}},
                ": media_errors of smart is False\n",
            ),
            (DEVICE | {"filesystem": "ext4"}, ": filesystem is no JSON object\n"),
            (
                DEVICE | {"filesystem": {"type": "ext4"}},
                ": filesystem has no options\n",
            ),
            (
                DEVICE
                | {"filesystem": {"type": "ext4", "options": list[str](), "uuid": "a"}},
                ": filesystem has uuid, which a record holds of no file system\n",
            ),
            (
                DEVICE | {"filesystem": {"type": "", "options": list[str]()}},
                ": type of filesystem is no text\n",
            ),
            (
                DEVICE | {"filesystem": {"type": "ext4", "options": "rw"}},
                ": options of filesystem is no list\n",
            ),
            (
                DEVICE | {"filesystem": {"type": "ext4", "options": ["rw", 1]}},
                ": 1 of filesystem is no mount option\n",
            ),
        )
        for held, why in cases:
            with self.subTest(held=held):
                self.assertEqual(self.device(held), why)
        none = self.home / "none.json"
        said = self.file(f"--device={none}")
        self.assertEqual(said, f"no record: {none} does not exist\n")

    def test_another_job_is_another_entry(self) -> None:
        self.file("--job=atomic-merge.fio")
        (self.tree / "atomic-merge.fio").write_text(JOB + "bs=8k\n")
        self.file("--job=atomic-merge.fio", started="2026-11-18T12:05:00Z")
        jobs = {entry["job"] for entry in self.read()["entries"]}
        self.assertEqual(len(jobs), 2)

    def test_a_run_that_failed_keeps_its_errors(self) -> None:
        errors = self.home / "fio.stderr"
        errors.write_text(f"fio: {self.home}/img: No such file\n")
        self.file("--exit=1", f"--output-file={errors}")
        (entry,) = self.read()["entries"]
        self.assertEqual((entry["status"], entry["exit"]), ("fail", 1))
        self.assertEqual(entry["output"], "fio: ~/img: No such file\n")
        self.assertNotIn("metrics", entry["invocations"][0])

    def test_a_metrics_file_that_cannot_be_read_leaves_no_record(self) -> None:
        for text, why in (
            ("iops\t1\t1/s\n", "1 is not four fields between tabs\n"),
            ("\t1\t1/s\thigher\n", "1 names no metric\n"),
            ("iops\t1\t\tlower\niops\t2\t\tlower\n", "2 names iops again\n"),
            ("iops\tfast\t1/s\thigher\n", "1: 'fast' is no number\n"),
            ("iops\tnan\t1/s\thigher\n", "1: 'nan' is no number\n"),
            ("iops\t1e999\t1/s\thigher\n", "1: 1e999 is no number a record holds\n"),
            ("iops\t1\t1/s\tmore\n", "1: 'more' is neither higher nor lower\n"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.metrics(text), why)

    def histograms(self, text: str) -> str:
        """Return what filing a run with a histograms file said."""
        (self.home / "histograms").write_text(text)
        return self.file(f"--histograms={self.home / 'histograms'}")

    def test_a_run_with_its_histograms(self) -> None:
        # Lines of one name in any order, and a slot that counted nothing.
        self.histograms(
            "size\tB\t65536\t131072\t12\n"
            "latency\tns\t1024\t2048\t5\n"
            "size\tB\t4096\t\t70479594\n"
            "size\tB\t8192\t\t0\n"
            "empty\t\t0\t1\t0\n"
        )
        (entry,) = self.read()["entries"]
        expected = [
            {
                "name": "size",
                "unit": "B",
                "buckets": [
                    {"from": 4096, "count": 70479594},
                    {"from": 65536, "to": 131072, "count": 12},
                ],
            },
            {
                "name": "latency",
                "unit": "ns",
                "buckets": [{"from": 1024, "to": 2048, "count": 5}],
            },
        ]
        self.assertEqual(entry["invocations"][0]["histograms"], expected)
        self.assertEqual(list(validate.check(self.records)), [])

    def test_a_run_whose_histograms_counted_nothing_has_none(self) -> None:
        self.histograms("size\tB\t4096\t\t0\n")
        (entry,) = self.read()["entries"]
        self.assertNotIn("histograms", entry["invocations"][0])

    def test_a_histograms_file_that_cannot_be_read_leaves_no_record(self) -> None:
        for text, why in (
            ("size\tB\t1\t2\n", "1 is not five fields between tabs\n"),
            ("\tB\t1\t2\t3\n", "1 names no histogram\n"),
            ("size\tB\t1.5\t2\t3\n", "1: '1.5' is no integer\n"),
            ("size\tB\t1\tmore\t3\n", "1: 'more' is no integer\n"),
            ("size\tB\t1\t2\t-3\n", "1: '-3' is no count\n"),
            ("size\tB\t1\t2\t\n", "1: '' is no count\n"),
            ("size\tB\t2\t2\t0\n", "1: a bucket from 2 ends at 2\n"),
            (
                "size\tB\t1\t2\t3\nsize\tns\t2\t4\t3\n",
                "2 gives size in 'ns', and it is in 'B'\n",
            ),
            (
                "size\tB\t4\t8\t3\nsize\tB\t1\t5\t3\n",
                "1: a bucket from 4 starts before 5, where the one before ends\n",
            ),
            (
                "size\tB\t4\t\t3\nsize\tB\t4\t\t3\n",
                "2: a bucket from 4 follows the bucket from 4\n",
            ),
        ):
            with self.subTest(text=text):
                said = self.histograms(text)
                self.assertFalse(self.records.exists())
                where = f"no record: {self.home / 'histograms'}:"
                self.assertEqual(said.removeprefix(where), why)

    def test_what_is_not_given_right_leaves_no_record(self) -> None:
        said = self.file(started="yesterday")
        self.assertIn("--started yesterday is no time in UTC", said)
        (self.facts / "meminfo").unlink()
        why = f"{self.facts / 'meminfo'} does not exist"
        self.assertEqual(self.file(), f"no record: {why}\n")
        self.assertEqual(
            self.file("--job=none.fio"), "no record: none.fio does not exist\n"
        )
        self.assertFalse(self.records.exists())


if __name__ == "__main__":
    unittest.main()
