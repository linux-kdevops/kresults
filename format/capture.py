# SPDX-License-Identifier: copyleft-next-0.3.1
"""Capture machine, block device, and tool provenance snapshots for krecord.

krecord capture machine --output DIR
krecord capture device --output DIR --device PATH
krecord capture tools --output FILE --list FILE
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

SUBPROCESS_TIMEOUT_S = 10
PCI_NVME_CLASS = "::0108"  # PCI Base 01 (storage) / Subclass 08 (NVMe), man lspci(8)

THP_KNOBS = (
    "enabled",
    "defrag",
    "shmem_enabled",
    "use_zero_page",
    "shrink_underused",
    "hpage_pmd_size",
)
KHUGEPAGED_KNOBS = (
    "defrag",
    "pages_to_scan",
    "scan_sleep_millisecs",
    "alloc_sleep_millisecs",
    "max_ptes_none",
    "max_ptes_swap",
    "max_ptes_shared",
)
ZSWAP_KNOBS = ("enabled", "compressor", "max_pool_percent", "shrinker_enabled")
VM_KNOBS = (
    "swappiness",
    "vfs_cache_pressure",
    "min_free_kbytes",
    "watermark_scale_factor",
    "dirty_ratio",
    "dirty_background_ratio",
    "dirty_bytes",
    "dirty_background_bytes",
    "dirty_expire_centisecs",
    "dirty_writeback_centisecs",
    "overcommit_memory",
    "overcommit_ratio",
    "max_map_count",
    "zone_reclaim_mode",
)


def _read_first_line(path: Path) -> str | None:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            value = handle.readline().rstrip("\r\n")
    except OSError:
        return None
    return value or None


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _reset_dir(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _run_capture(
    argv: list[str], *, extra_path: str | None = None
) -> subprocess.CompletedProcess[str] | None:
    env = None
    if extra_path:
        env = dict(os.environ)
        cur = env.get("PATH", "")
        env["PATH"] = f"{cur}:{extra_path}" if cur else extra_path
    try:
        return subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=SUBPROCESS_TIMEOUT_S,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _collect_memory_config(root: Path) -> str:
    """Collect static kernel MM configuration knobs as key=value lines."""
    lines: list[str] = []

    def emit(key: str, path: Path) -> None:
        val = _read_first_line(path)
        if val is not None:
            lines.append(f"{key}={val}\n")

    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError):
        page_size = 0
    if page_size > 0:
        lines.append(f"page_size={page_size}\n")

    thp = root / "sys/kernel/mm/transparent_hugepage"
    for knob in THP_KNOBS:
        emit(f"thp.{knob}", thp / knob)
    for knob in KHUGEPAGED_KNOBS:
        emit(f"thp.khugepaged.{knob}", thp / "khugepaged" / knob)
    if thp.is_dir():
        for hdir in sorted(thp.glob("hugepages-*kB")):
            size = hdir.name.removeprefix("hugepages-")
            emit(f"thp.size.{size}.enabled", hdir / "enabled")
            emit(f"thp.size.{size}.shmem_enabled", hdir / "shmem_enabled")

    huge = root / "sys/kernel/mm/hugepages"
    if huge.is_dir():
        for hdir in sorted(huge.glob("hugepages-*kB")):
            size = hdir.name.removeprefix("hugepages-")
            emit(f"hugetlb.{size}.nr_hugepages", hdir / "nr_hugepages")
            emit(
                f"hugetlb.{size}.nr_overcommit_hugepages",
                hdir / "nr_overcommit_hugepages",
            )

    emit("lru_gen.enabled", root / "sys/kernel/mm/lru_gen/enabled")
    emit("lru_gen.min_ttl_ms", root / "sys/kernel/mm/lru_gen/min_ttl_ms")
    for knob in ZSWAP_KNOBS:
        emit(f"zswap.{knob}", root / "sys/module/zswap/parameters" / knob)
    emit("ksm.run", root / "sys/kernel/mm/ksm/run")
    emit("ksm.merge_across_nodes", root / "sys/kernel/mm/ksm/merge_across_nodes")
    emit("numa.balancing", root / "proc/sys/kernel/numa_balancing")
    emit("numa.demotion_enabled", root / "sys/kernel/mm/numa/demotion_enabled")
    node_root = root / "sys/devices/system/node"
    if node_root.is_dir():
        for ndir in sorted(node_root.glob("node[0-9]*")):
            node = ndir.name.removeprefix("node")
            if node.isdigit():
                emit(f"numa.distance.{node}", ndir / "distance")
    emit("swap.vma_ra_enabled", root / "sys/kernel/mm/swap/vma_ra_enabled")
    emit("swap.page_cluster", root / "proc/sys/vm/page-cluster")
    for knob in VM_KNOBS:
        emit(f"vm.{knob}", root / "proc/sys/vm" / knob)
    return "".join(lines)


def _collect_nvme_facts(sys_dir: Path) -> list[dict[str, Any]]:
    """Collect rootless NVMe controller models and PCIe sysfs link attributes."""
    nvme_root = sys_dir / "class/nvme"
    if not nvme_root.is_dir():
        return []
    devices: list[dict[str, Any]] = []
    for ctrl in sorted(nvme_root.glob("nvme*")):
        entry: dict[str, Any] = {"name": ctrl.name}
        for key in ("model", "firmware_rev", "transport"):
            val = _read_first_line(ctrl / key)
            if val is not None:
                entry[key] = val.strip()
        dev_link = ctrl / "device"
        if dev_link.exists():
            try:
                pci_dir = dev_link.resolve()
                subsys = pci_dir / "subsystem"
                is_pci = subsys.exists() and subsys.resolve().name == "pci"
            except OSError:
                is_pci = False
                pci_dir = dev_link
            if is_pci:
                pcie: dict[str, Any] = {"bdf": pci_dir.name}
                for pkey in (
                    "current_link_speed",
                    "max_link_speed",
                    "current_link_width",
                    "max_link_width",
                    "numa_node",
                ):
                    pval = _read_first_line(pci_dir / pkey)
                    if pval is not None:
                        pcie[pkey] = pval.strip()
                entry["pcie"] = pcie
        devices.append(entry)
    return devices


def _capture_devices(dev_dir: Path, output_dir: Path) -> None:
    """List /dev/disk/by-id/* and /dev/mapper/* entries (matching bash nullglob)."""
    lines: list[str] = []
    for sub, prefix in (("disk/by-id", "/dev/disk/by-id"), ("mapper", "/dev/mapper")):
        sub_dir = dev_dir / sub
        if not sub_dir.is_dir():
            continue
        try:
            names = sorted(
                entry.name
                for entry in sub_dir.iterdir()
                if not entry.name.startswith(".")
            )
        except OSError:
            continue
        lines.extend(f"{prefix}/{name}\n" for name in names)
    (output_dir / "devices").write_text("".join(lines), encoding="utf-8")


def _capture_kernel(proc_dir: Path, output_dir: Path) -> None:
    """Record <release>-<sha256[:12]> when /proc/config.gz is readable."""
    cfg_gz = proc_dir / "config.gz"
    if not cfg_gz.is_file():
        return
    digest = hashlib.sha256()
    try:
        with gzip.open(cfg_gz, "rb") as handle:
            while chunk := handle.read(65536):
                digest.update(chunk)
    except (OSError, gzip.BadGzipFile, EOFError) as exc:
        sys.stderr.write(f"krecord capture machine: failed to read {cfg_gz}: {exc}\n")
        return
    release = os.environ.get("MACHINE_KERNEL_RELEASE") or os.uname().release
    (output_dir / "kernel").write_text(
        f"{release}-{digest.hexdigest()[:12]}\n", encoding="utf-8"
    )


def _copy_suite_provenance(suite: Path, output_dir: Path) -> int:
    """Copy suite version and url provenance files into output_dir."""
    for name in ("version", "url"):
        src = suite / name
        if not src.is_file():
            sys.stderr.write(f"krecord capture machine: {src} does not exist\n")
            return 1
        try:
            (output_dir / name).write_bytes(src.read_bytes())
        except OSError as exc:
            sys.stderr.write(f"krecord capture machine: failed to copy {src}: {exc}\n")
            return 1
    return 0


def capture_machine(
    output_dir: Path,
    *,
    suite: Path | None = None,
    tools_list: Path | None = None,
) -> int:
    """Snapshot machine /proc, /sys, /dev, kernel config, MM config, and suite/tools."""
    proc_dir = Path(os.environ.get("MACHINE_PROC_DIR") or "/proc")
    etc_dir = Path(os.environ.get("MACHINE_ETC_DIR") or "/etc")
    sys_dir = Path(os.environ.get("MACHINE_SYS_DIR") or "/sys")
    dev_dir = Path(os.environ.get("MACHINE_DEV_DIR") or "/dev")
    mem_root = Path(os.environ.get("MEMORY_ROOT") or "/")

    _reset_dir(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    for src, name in (
        (proc_dir / "cpuinfo", "cpuinfo"),
        (proc_dir / "meminfo", "meminfo"),
        (proc_dir / "sys/kernel/arch", "arch"),
        (proc_dir / "cmdline", "cmdline"),
        (etc_dir / "os-release", "os-release"),
    ):
        try:
            data = src.read_bytes()
        except OSError:
            continue
        (output_dir / name).write_bytes(data)

    arch_file = output_dir / "arch"
    if (
        not arch_file.exists()
        or not arch_file.read_text("utf-8", errors="replace").strip()
    ):
        arch_file.write_text(f"{os.uname().machine}\n", encoding="utf-8")

    gov_lines: list[str] = []
    for gov_path in sorted(
        sys_dir.glob("devices/system/cpu/cpu*/cpufreq/scaling_governor")
    ):
        val = _read_first_line(gov_path)
        if val is not None:
            gov_lines.append(f"{val}\n")
    (output_dir / "governor").write_text("".join(gov_lines), encoding="utf-8")

    max_freq = _read_first_line(
        sys_dir / "devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq"
    )
    if max_freq is not None:
        (output_dir / "cpuinfo_max_freq").write_text(f"{max_freq}\n", encoding="utf-8")

    nvme_devices = _collect_nvme_facts(sys_dir)
    if nvme_devices:
        (output_dir / "nvme.json").write_text(
            json.dumps(nvme_devices, indent=2) + "\n", encoding="utf-8"
        )

    (output_dir / "memory").write_text(
        _collect_memory_config(mem_root), encoding="utf-8"
    )

    if (lscpu := shutil.which("lscpu")) and (res := _run_capture([lscpu])):
        if res.returncode == 0 and res.stdout:
            (output_dir / "lscpu").write_text(res.stdout, encoding="utf-8")

    if (dmi := shutil.which("dmidecode")) and (
        res := _run_capture([dmi, "--type", "memory"])
    ):
        if res.returncode == 0 and "Memory Device" in res.stdout:
            (output_dir / "dmidecode-memory").write_text(res.stdout, encoding="utf-8")

    if (lspci := shutil.which("lspci")) and (
        res := _run_capture([lspci, "-D", "-vv", "-d", PCI_NVME_CLASS])
    ):
        if res.returncode == 0 and res.stdout.strip():
            (output_dir / "lspci-nvme").write_text(res.stdout, encoding="utf-8")

    # nvidia-smi ships with the host driver outside Nix shells.
    extra = "/usr/bin:/run/current-system/sw/bin"
    cur_path = os.environ.get("PATH", "")
    smi_path = f"{cur_path}:{extra}" if cur_path else extra
    smi = shutil.which("nvidia-smi", path=smi_path)
    if smi and (
        res := _run_capture([smi, "--query", "--xml-format"], extra_path=extra)
    ):
        if res.returncode == 0 and res.stdout.strip():
            (output_dir / "nvidia-smi").write_text(res.stdout, encoding="utf-8")

    _capture_devices(dev_dir, output_dir)
    _capture_kernel(proc_dir, output_dir)

    if suite is not None:
        rc = _copy_suite_provenance(suite, output_dir)
        if rc != 0:
            return rc

    if tools_list is not None:
        rc = capture_tools(output_dir / "tools", tools_list)
        if rc != 0:
            return rc

    return 0


def _resolve_block_name(target: str, sys_block: Path) -> str | None:
    if (
        "/" not in target
        and target not in ("", ".", "..")
        and (sys_block / target).is_dir()
    ):
        name = target
    else:
        try:
            path = Path(target).resolve()
        except OSError:
            return None
        if path.is_block_device():
            pass
        elif path.is_char_device() and path.name.startswith("ng"):
            blk = Path("/dev") / f"nvme{path.name.removeprefix('ng')}"
            if blk.is_block_device():
                path = blk
        elif (
            path.is_dir()
            or path.is_file()
            or (not path.exists() and path.parent.is_dir())
        ):
            mnt_target = path if path.is_dir() else path.parent
            findmnt = shutil.which("findmnt")
            if not findmnt:
                return None
            res = _run_capture(
                [
                    findmnt,
                    "--noheadings",
                    "--output",
                    "SOURCE",
                    "--target",
                    str(mnt_target),
                ]
            )
            if not res or res.returncode != 0 or not res.stdout.strip():
                return None
            src = re.sub(r"\[.*\]$", "", res.stdout.strip().splitlines()[0])
            try:
                path = Path(src).resolve()
            except OSError:
                return None
        if not path.is_block_device():
            return None
        name = path.name
    part = sys_block / name / "partition"
    if part.is_file():
        try:
            name = (sys_block / name).resolve().parent.name
        except OSError:
            return None
    return name


def _resolve_controller(sys_block: Path, name: str) -> str:
    counters = name
    mp_dir = sys_block / name / "multipath"
    if mp_dir.is_dir():
        try:
            mp_paths = sorted(mp_dir.iterdir())
        except OSError:
            mp_paths = []
        if len(mp_paths) == 1:
            counters = mp_paths[0].name
    dev_link = sys_block / counters / "device"
    if not dev_link.is_symlink():
        return ""
    try:
        return dev_link.resolve(strict=True).name
    except OSError:
        return ""


def capture_device(output_dir: Path, target: str) -> int:
    """Snapshot sysfs, NVMe Identify, and mount facts for the block device backing target."""
    sys_block = Path(os.environ.get("SYS_BLOCK_DIR") or "/sys/class/block")
    _reset_dir(output_dir)

    name = _resolve_block_name(target, sys_block)
    if not name:
        return 0

    bdir = sys_block / name
    if not bdir.is_dir():
        return 0

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "name").write_text(f"{name}\n", encoding="utf-8")

    if ctrl := _resolve_controller(sys_block, name):
        (output_dir / "controller").write_text(f"{ctrl}\n", encoding="utf-8")

    if (size_val := _read_first_line(bdir / "size")) is not None:
        (output_dir / "size").write_text(f"{size_val}\n", encoding="utf-8")

    queue_lines: list[str] = []
    qdir = bdir / "queue"
    if qdir.is_dir():
        try:
            entries = sorted(qdir.iterdir())
        except OSError:
            entries = []
        for attr in entries:
            if not attr.is_file():
                continue
            val = _read_first_line(attr)
            if val is not None:
                queue_lines.append(f"queue/{attr.name}:{val}\n")
    (output_dir / "queue").write_text("".join(queue_lines), encoding="utf-8")

    if (model := _read_first_line(bdir / "device/model")) is not None:
        (output_dir / "model").write_text(f"{model}\n", encoding="utf-8")

    fw = _read_first_line(bdir / "device/firmware_rev") or _read_first_line(
        bdir / "device/rev"
    )
    (output_dir / "firmware").write_text(f"{fw}\n" if fw else "", encoding="utf-8")

    transport = _read_first_line(bdir / "device/transport")
    if transport is None and (bdir / "device").is_dir():
        for tp in sorted((bdir / "device").glob("nvme*/transport")):
            transport = _read_first_line(tp)
            if transport is not None:
                break
    (output_dir / "transport").write_text(
        f"{transport}\n" if transport else "", encoding="utf-8"
    )

    if nvme := shutil.which("nvme"):
        for subcmd, fname in (("id-ctrl", "id-ctrl.json"), ("id-ns", "id-ns.json")):
            res = _run_capture([nvme, subcmd, "--output-format=json", f"/dev/{name}"])
            if res and res.returncode == 0 and res.stdout.strip():
                (output_dir / fname).write_text(res.stdout, encoding="utf-8")

    fs_text = ""
    tpath = Path(target)
    if (
        tpath.is_dir()
        or tpath.is_file()
        or (not tpath.exists() and tpath.parent.is_dir())
    ) and (findmnt := shutil.which("findmnt")):
        mnt_target = tpath if tpath.is_dir() else tpath.parent
        res = _run_capture(
            [
                findmnt,
                "--noheadings",
                "--output",
                "FSTYPE,OPTIONS",
                "--target",
                str(mnt_target),
            ]
        )
        if res and res.returncode == 0 and res.stdout.strip():
            fs_text = res.stdout.strip().splitlines()[0] + "\n"
    (output_dir / "filesystem").write_text(fs_text, encoding="utf-8")
    return 0


def _os_id(os_release: Path) -> str:
    if not os_release.is_file():
        return ""
    for line in os_release.read_text("utf-8", errors="replace").splitlines():
        if m := re.match(r'^ID=["\']?([^"\']+)["\']?$', line):
            return m.group(1)
    return ""


def _package_owner(path: str) -> str:
    if dpkg := shutil.which("dpkg-query"):
        res = _run_capture([dpkg, "--search", path])
        if res and res.returncode == 0 and ":" in res.stdout:
            owner = res.stdout.splitlines()[0].split(":", 1)[0].split(",", 1)[0]
            if owner:
                ver = _run_capture(
                    [dpkg, "--show", "--showformat=${Package} ${Version}", owner]
                )
                if ver and ver.returncode == 0 and ver.stdout.strip():
                    return ver.stdout.strip()
    elif rpm := shutil.which("rpm"):
        res = _run_capture(
            [
                rpm,
                "--query",
                "--file",
                path,
                "--queryformat",
                "%{NAME} %{VERSION}-%{RELEASE}",
            ]
        )
        if res and res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    return ""


def capture_tools(output_file: Path, list_file: Path) -> int:
    """Resolve build provenance and --version for each tool listed in list_file."""
    if not list_file.is_file():
        sys.stderr.write(f"krecord capture tools: {list_file} does not exist\n")
        return 1
    distro_id = _os_id(Path(os.environ.get("OS_RELEASE_FILE") or "/etc/os-release"))
    rows: list[str] = []

    for raw_line in list_file.read_text("utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        name = parts[0]
        option = parts[1].strip() if len(parts) > 1 else ""
        optional = name.startswith("-")
        if optional:
            name = name[1:]
        found = shutil.which(name)
        if not found:
            if optional:
                continue
            sys.stderr.write(f"krecord capture tools: {name} is not on PATH\n")
            return 1

        try:
            resolved = Path(found).resolve()
        except OSError:
            resolved = Path(found)
        install = resolved.parent.parent
        url = ""
        if (install / "version").is_file():
            build = _read_first_line(install / "version") or ""
            url = _read_first_line(install / "url") or ""
        elif str(resolved).startswith("/nix/store/") and len(resolved.parts) >= 4:
            build = str(Path(*resolved.parts[:4]))
        else:
            owned = _package_owner(str(resolved)) or _package_owner(found)
            if not owned:
                sys.stderr.write(
                    f"krecord capture tools: {resolved} is of no install, no store "
                    f"and no package of {distro_id}\n"
                )
                return 1
            build = f"{distro_id}:{owned}"

        printed = ""
        if option != "none":
            may_lack = option.startswith("?")
            flag = (option[1:] if may_lack else option) or "--version"
            res = _run_capture([found, flag])
            if res and res.returncode == 0:
                text = res.stdout if res.stdout.strip() else res.stderr
                first = text.splitlines()[0] if text.splitlines() else ""
                printed = first
            elif not may_lack:
                sys.stderr.write(f"krecord capture tools: {found} {flag} failed\n")
                return 1

        rows.append(f"{name}\t{build}\t{url}\t{printed}\n")

    _write_atomic(output_file, "".join(rows))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="krecord capture",
        description="Capture machine, device, and tool provenance snapshots.",
    )
    sub = parser.add_subparsers(dest="kind", required=True)

    p_mach = sub.add_parser("machine", help="Snapshot machine facts into DIR.")
    p_mach.add_argument("--output", type=Path, required=True, metavar="DIR")
    p_mach.add_argument(
        "--suite",
        type=Path,
        metavar="DIR",
        help="Copy suite version and url files into DIR.",
    )
    p_mach.add_argument(
        "--tools-list",
        type=Path,
        metavar="FILE",
        help="Snapshot tool builds from FILE into DIR/tools.",
    )

    p_dev = sub.add_parser("device", help="Snapshot block device facts into DIR.")
    p_dev.add_argument("--output", type=Path, required=True, metavar="DIR")
    p_dev.add_argument("--device", required=True, metavar="PATH")

    p_tools = sub.add_parser("tools", help="Snapshot tool builds into FILE.")
    p_tools.add_argument("--output", type=Path, required=True, metavar="FILE")
    p_tools.add_argument("--list", type=Path, required=True, metavar="FILE")

    args = parser.parse_args(argv)
    if args.kind == "machine":
        return capture_machine(
            args.output, suite=args.suite, tools_list=args.tools_list
        )
    if args.kind == "device":
        return capture_device(args.output, args.device)
    return capture_tools(args.output, args.list)
