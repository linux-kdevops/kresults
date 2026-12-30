# SPDX-License-Identifier: copyleft-next-0.3.1
"""Unpack tasks/systemd/run unit logs and parse benchmark workload outputs.

Replaces shell-side unit.awk, awk/jq metric extractors, and QEMU MainPID
lookups so krecord sample and suite subcommands ingest unit directories
directly.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from record import Json, NoRecordError, need

CGROUP_FILES = frozenset(
    {
        "cpu.stat",
        "cpu.pressure",
        "memory.peak",
        "memory.swap.peak",
        "memory.pressure",
        "memory.events",
        "memory.stat",
        "io.pressure",
        "io.stat",
        "pids.peak",
        "unit",
        "cgroup",
    }
)

WORKLOADS = ("fio", "fio-io-uring", "replay", "kvcache")

MIN_P10_SAMPLES = 5
COMPUTE_APP_FIELDS = 2

_IOPS_UNITS = {"G": 1e9, "M": 1e6, "K": 1e3}
_BW_UNITS = (
    ("TiB/s", 1099511627776.0),
    ("GiB/s", 1073741824.0),
    ("MiB/s", 1048576.0),
    ("KiB/s", 1024.0),
    ("TB/s", 1e12),
    ("GB/s", 1e9),
    ("MB/s", 1e6),
    ("KB/s", 1e3),
    ("B/s", 1.0),
)
_SIGNED_INT_RE = re.compile(r"-?[0-9]+")
_UNSIGNED_INT_RE = re.compile(r"[0-9]+")
_STAT_MIN_FIELDS = 7
_LAT_TOKEN_RE = re.compile(r"([0-9]+\.[0-9]+)th=\[\s*([0-9]+)\]")
_LAT_HEADERS = (
    ("percentiles (nsec):", "ns", 1.0),
    ("percentiles (usec):", "ns", 1000.0),
    ("percentiles (msec):", "ns", 1000000.0),
    ("percentiles (tsc ticks):", "ticks", 1.0),
)
_LAT_PERCENTILES = {
    50.0: "p50",
    90.0: "p90",
    95.0: "p95",
    99.0: "p99",
    99.9: "p99_9",
    99.99: "p99_99",
}
_LAT_ORDER = ("p50", "p90", "p95", "p99", "p99_9", "p99_99")
_INT_RE = re.compile(r"[0-9]+")
_XTRACE_RE = re.compile(r"^\$+ ")


def _empty_str_dict() -> dict[str, str]:
    return {}


def _empty_json_list() -> list[Json]:
    return []


@dataclass(slots=True)
class UnitRun:
    """Unpacked metadata and logs from a tasks/systemd/run directory."""

    kernel: str = ""
    exit_status: int | None = None
    timestamp: str = ""
    started: str = ""
    seconds: float = 0.0
    exec_start: str = ""
    stderr: str = ""
    cgroup: dict[str, str] = field(default_factory=_empty_str_dict)


@dataclass(slots=True)
class WorkloadData:
    """Metrics and metadata extracted from a workload's unit directory."""

    metrics: list[Json] = field(default_factory=_empty_json_list)
    command: str | None = None
    started: str | None = None
    seconds: float | None = None
    job_override: Path | None = None


def _metric(name: str, value: float, unit: str, better: str) -> Json:
    return {"name": name, "value": value, "unit": unit, "better": better}


def _to_utc_iso(timestamp: str) -> str:
    """Convert a systemd timestamp string into YYYY-MM-DDTHH:MM:SSZ."""
    ts = timestamp.strip()
    if not ts:
        return ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", ts):
        return ts
    for fmt in ("%a %Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M:%S UTC"):
        try:
            dt = datetime.strptime(ts, fmt).replace(tzinfo=UTC)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    date_bin = shutil.which("date")
    if not date_bin:
        return ""
    try:
        res = subprocess.run(  # noqa: S603
            [date_bin, "--utc", f"--date={ts}", "+%FT%TZ"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return res.stdout.strip() if res.returncode == 0 else ""


def read_environment_file(env_file: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines from a unit environment file."""
    env: dict[str, str] = {}
    if not env_file.is_file():
        return env
    for line in env_file.read_text("utf-8", errors="replace").splitlines():
        if "=" in line:
            key, _, val = line.partition("=")
            if key:
                env[key] = val
    return env


_UNIT_STR_KEYS = (
    ("machine.kernel:", "kernel"),
    ("ExecMainStartTimestamp=", "timestamp"),
)
_UNIT_INT_KEYS = (
    ("ExecMainStartTimestampMonotonic=", "start_us"),
    ("ExecMainExitTimestampMonotonic=", "stop_us"),
)


def _parse_unit_line(
    line: str,
    state: dict[str, object],
    cgroup_lines: dict[str, list[str]],
    filename: str,
) -> None:
    for prefix, key in _UNIT_STR_KEYS:
        if line.startswith(prefix):
            state[key] = line.removeprefix(prefix)
            return
    for prefix, key in _UNIT_INT_KEYS:
        if line.startswith(prefix):
            val = line.removeprefix(prefix).strip()
            if _UNSIGNED_INT_RE.fullmatch(val):
                state[key] = int(val)
            return
    if line.startswith("ExecStart="):
        if filename:
            line = re.sub(
                r" --filename [^ ]*",
                lambda _m: f" --filename {filename}",
                line,
                count=1,
            )
        state["exec_start"] = line
        return
    name, sep, rest = line.partition(":")
    if sep and name in cgroup_lines:
        cgroup_lines[name].append(rest)


def unpack_unit(unit_dir: Path, *, filename: str = "") -> UnitRun:
    """Unpack unit_dir/stderr written by tasks/systemd/run."""
    stderr_path = unit_dir / "stderr"
    need(stderr_path.is_file(), f"{stderr_path} does not exist")
    cgroup_lines: dict[str, list[str]] = {name: [] for name in CGROUP_FILES}
    stderr_lines: list[str] = []
    state: dict[str, object] = {
        "kernel": "",
        "timestamp": "",
        "start_us": 0,
        "stop_us": 0,
        "exec_start": "",
    }
    exit_status: int | None = None

    for raw in stderr_path.read_text("utf-8", errors="replace").splitlines():
        if raw.startswith("tool: EXIT_STATUS="):
            text = raw.removeprefix("tool: EXIT_STATUS=").strip()
            if _SIGNED_INT_RE.fullmatch(text):
                exit_status = int(text)
        elif _XTRACE_RE.match(raw):
            continue
        elif raw.startswith("unit: "):
            _parse_unit_line(raw.removeprefix("unit: "), state, cgroup_lines, filename)
        else:
            stderr_lines.append(raw)

    start_us = cast("int", state["start_us"])
    stop_us = cast("int", state["stop_us"])
    timestamp = cast("str", state["timestamp"])
    seconds = round((stop_us - start_us) / 1_000_000, 4) if stop_us >= start_us else 0.0
    cgroup = {
        name: "".join(f"{ln}\n" for ln in lines) for name, lines in cgroup_lines.items()
    }
    return UnitRun(
        kernel=cast("str", state["kernel"]),
        exit_status=exit_status,
        timestamp=timestamp,
        started=_to_utc_iso(timestamp),
        seconds=seconds,
        exec_start=cast("str", state["exec_start"]),
        stderr="".join(f"{ln}\n" for ln in stderr_lines),
        cgroup=cgroup,
    )


def resolve_qemu_exe(machine: str) -> Path:
    """Resolve the running QEMU binary path for qemu-system@<machine>.service."""
    systemctl = shutil.which("systemctl")
    need(systemctl is not None, "systemctl is not on PATH")
    try:
        res = subprocess.run(  # noqa: S603
            [
                str(systemctl),
                "--user",
                "show",
                "--property=MainPID",
                "--value",
                f"qemu-system@{machine}.service",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        why = f"cannot query qemu-system@{machine}.service: {exc}"
        raise NoRecordError(why) from None
    pid_text = res.stdout.strip()
    need(
        res.returncode == 0
        and _UNSIGNED_INT_RE.fullmatch(pid_text) is not None
        and int(pid_text) > 0,
        f"the machine {machine} does not run",
    )
    exe = Path(f"/proc/{pid_text}/exe")
    try:
        return exe.resolve(strict=True)
    except OSError as exc:
        why = f"cannot read {exe}: {exc}"
        raise NoRecordError(why) from None


def _parse_fio(unit_dir: Path, *, job: Path | None) -> WorkloadData:
    stdout_path = unit_dir / "stdout"
    need(stdout_path.is_file(), f"{stdout_path} does not exist")
    lines = stdout_path.read_text("utf-8", errors="replace").splitlines()
    start_idx = next((i for i, ln in enumerate(lines) if ln == "{"), None)
    if start_idx is None:
        why = f"{stdout_path} holds no fio JSON document"
        raise NoRecordError(why)
    try:
        raw_doc: object = json.loads("\n".join(lines[start_idx:]))
        need(isinstance(raw_doc, dict), f"{stdout_path} is no JSON object")
        doc = cast("Json", raw_doc)
        raw_jobs = doc.get("jobs")
        need(
            isinstance(raw_jobs, list) and len(cast("list[object]", raw_jobs)) > 0,
            f"{stdout_path} names no fio jobs",
        )
        job0 = cast("Json", cast("list[object]", raw_jobs)[0])
        job_start_ms = float(job0["job_start"])
        timestamp_ms = float(doc["timestamp_ms"])
        started = datetime.fromtimestamp(
            math.floor(job_start_ms / 1000.0), UTC
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        seconds = float(round((timestamp_ms - job_start_ms) / 1000.0))
        metrics: list[Json] = []
        if job0.get("error", 0) == 0:
            read_obj = cast("Json", job0["read"])
            way = "read" if read_obj["total_ios"] > 0 else "write"
            io_obj = cast("Json", job0[way])
            clat = cast("Json", io_obj["clat_ns"])
            pct = cast("Json", clat["percentile"])
            metrics = [
                _metric("iops", float(io_obj["iops"]), "1/s", "higher"),
                _metric("bw", float(io_obj["bw_bytes"]), "B/s", "higher"),
                _metric("clat_mean", float(clat["mean"]), "ns", "lower"),
                _metric("clat_p99", float(pct["99.000000"]), "ns", "lower"),
            ]
    except (ValueError, KeyError, TypeError) as exc:
        why = f"{stdout_path} is malformed fio JSON: {exc}"
        raise NoRecordError(why) from None
    cmd = f"fio {job.stem}.fio" if job else None
    return WorkloadData(metrics=metrics, command=cmd, started=started, seconds=seconds)


def _parse_iops_value(text: str) -> float:
    s = text.strip()
    if s and s[-1] in _IOPS_UNITS:
        return float(s[:-1]) * _IOPS_UNITS[s[-1]]
    return float(s)


def _parse_bw_value(text: str) -> float:
    s = text.strip()
    for suffix, mult in _BW_UNITS:
        if s.endswith(suffix):
            return float(s[: -len(suffix)]) * mult
    return float(s)


def _quantile_r7(sorted_vals: list[float], p: float) -> float:
    """Hyndman & Fan Type 7 (R-7 / NumPy linear) quantile on a sorted list."""
    n = len(sorted_vals)
    if n <= 1:
        return sorted_vals[0]
    idx = (p / 100.0) * (n - 1)
    lo = int(idx)
    hi = min(lo + 1, n - 1)
    frac = idx - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


def _series_metrics(
    prefix: str, vals: list[float], unit: str, *, max_override: float | None = None
) -> list[Json]:
    if not vals:
        if max_override is not None:
            return [_metric(f"{prefix}_max", round(max_override, 2), unit, "higher")]
        return []
    ordered = sorted(vals)
    peak = max_override if max_override is not None else ordered[-1]
    out = [
        _metric(f"{prefix}_max", round(peak, 2), unit, "higher"),
        _metric(
            f"{prefix}_mean", round(sum(ordered) / len(ordered), 2), unit, "higher"
        ),
        _metric(f"{prefix}_min", round(ordered[0], 2), unit, "higher"),
    ]
    if len(ordered) >= MIN_P10_SAMPLES:
        out.append(
            _metric(
                f"{prefix}_p10", round(_quantile_r7(ordered, 10), 2), unit, "higher"
            )
        )
    out.append(
        _metric(f"{prefix}_p50", round(_quantile_r7(ordered, 50), 2), unit, "higher")
    )
    return out


def _parse_iops_line(
    line: str,
    iops_vals: list[float],
    bw_vals: list[float],
    batches: list[tuple[float, float]],
) -> None:
    for part in re.split(r",\s*", line):
        try:
            if part.startswith("IOPS="):
                iops_vals.append(_parse_iops_value(part.removeprefix("IOPS=")))
            elif part.startswith("BW="):
                bw_vals.append(_parse_bw_value(part.removeprefix("BW=")))
            elif part.startswith("IOS/call="):
                sub_s, _, cmp_s = part.removeprefix("IOS/call=").partition("/")
                batches.append((float(sub_s or 0), float(cmp_s or 0)))
        except ValueError:
            continue


def _parse_lat_line(line: str, scale: float, lat_max: dict[str, float]) -> None:
    for m in _LAT_TOKEN_RE.finditer(line):
        key = _LAT_PERCENTILES.get(float(m.group(1)))
        if key is not None:
            val = float(m.group(2)) * scale
            if key not in lat_max or val > lat_max[key]:
                lat_max[key] = val


def _parse_fio_io_uring_stdout(stdout_path: Path) -> list[Json]:
    iops_vals: list[float] = []
    bw_vals: list[float] = []
    batches: list[tuple[float, float]] = []
    max_iops: float | None = None
    lat_unit = ""
    lat_scale = 1.0
    in_lat = False
    lat_max: dict[str, float] = {}

    for raw in stdout_path.read_text("utf-8", errors="replace").splitlines():
        line = raw.rstrip("\r")
        if line.startswith("IOPS="):
            _parse_iops_line(line, iops_vals, bw_vals, batches)
        elif line.startswith("Maximum IOPS="):
            max_iops = _parse_iops_value(line.removeprefix("Maximum IOPS="))
        elif hdr := next((h for h in _LAT_HEADERS if h[0] in line), None):
            _, lat_unit, lat_scale = hdr
            in_lat = True
        elif in_lat and re.match(r"^\s*\|", line):
            _parse_lat_line(line, lat_scale, lat_max)
        elif in_lat:
            in_lat = False

    metrics = _series_metrics("iops", iops_vals, "1/s", max_override=max_iops)
    metrics.extend(_series_metrics("bw", bw_vals, "B/s"))
    if batches:
        metrics.append(
            _metric(
                "submit_batch",
                round(sum(b[0] for b in batches) / len(batches), 2),
                "count",
                "higher",
            )
        )
        metrics.append(
            _metric(
                "complete_batch",
                round(sum(b[1] for b in batches) / len(batches), 2),
                "count",
                "higher",
            )
        )
    if lat_unit:
        metrics.extend(
            _metric(f"lat_{key}", round(lat_max[key], 2), lat_unit, "lower")
            for key in _LAT_ORDER
            if key in lat_max
        )
    return metrics


def _parse_fio_io_uring(unit_dir: Path, *, label: str) -> WorkloadData:
    stdout_path = unit_dir / "stdout"
    metrics = _parse_fio_io_uring_stdout(stdout_path) if stdout_path.is_file() else []
    cmd = ""
    stderr_path = unit_dir / "stderr"
    if stderr_path.is_file():
        for raw in stderr_path.read_text("utf-8", errors="replace").splitlines():
            if raw.startswith("$ fio-io-uring "):
                cmd = re.sub(r" -- .*$", "", raw.removeprefix("$ "))
    if not cmd:
        cmd = f"fio-io-uring {label}" if label else "fio-io-uring"
    return WorkloadData(metrics=metrics, command=cmd)


def _parse_replay(unit_dir: Path, *, label: str) -> WorkloadData:
    metrics: list[Json] = []
    seconds: float | None = None
    summary_path = unit_dir / "summary.json"
    if summary_path.is_file():
        try:
            raw_summary: object = json.loads(summary_path.read_bytes())
            need(isinstance(raw_summary, dict), f"{summary_path} is no JSON object")
            summary = cast("Json", raw_summary)
            elapsed = float(summary["elapsed_ns"]) / 1_000_000_000
            seconds = elapsed
            metrics = [
                _metric("replay_records", summary["records"], "count", "higher"),
                _metric("replay_ok", summary["ok"], "count", "higher"),
                _metric("replay_failed", summary["failed"], "count", "lower"),
                _metric("replay_mismatch", summary["mismatch"], "count", "lower"),
                _metric("replay_bytes_read", summary["bytes_read"], "B", "higher"),
                _metric("replay_elapsed", elapsed, "s", "lower"),
            ]
        except (ValueError, KeyError, TypeError) as exc:
            why = f"{summary_path} is malformed replay summary: {exc}"
            raise NoRecordError(why) from None
    cmd = f"syscall_replayer {label}" if label else "syscall_replayer"
    return WorkloadData(metrics=metrics, command=cmd, seconds=seconds)


def _dmon_power_metrics(pwr: list[float], completion_tokens: float) -> list[Json]:
    total = sum(pwr)
    out = [
        _metric("gpu_power_mean", total / len(pwr), "W", "lower"),
        _metric("gpu_power_peak", max(pwr), "W", "lower"),
        _metric("gpu_energy", total, "J", "lower"),
    ]
    if total > 0:
        out.append(
            _metric(
                "completion_tokens_per_joule",
                completion_tokens / total,
                "1/J",
                "higher",
            )
        )
    return out


def _dmon_temp_metrics(gtemp: list[float]) -> list[Json]:
    out = [
        _metric("gpu_temperature_before", gtemp[0], "C", "lower"),
        _metric("gpu_temperature_after", gtemp[-1], "C", "lower"),
    ]
    if gtemp[-1] != gtemp[0]:
        out.append(_metric("gpu_temperature_delta", gtemp[-1] - gtemp[0], "C", "lower"))
    out.append(_metric("gpu_temperature_peak", max(gtemp), "C", "lower"))
    return out


def _dmon_col(rows: list[dict[str, str]], name: str) -> list[float]:
    vals: list[float] = []
    for r in rows:
        raw = r.get(name)
        if raw is None or raw == "-":
            continue
        try:
            v = float(raw)
        except ValueError:
            continue
        if math.isfinite(v):
            vals.append(v)
    return vals


def _parse_kvcache_dmon(dmon_path: Path, completion_tokens: float) -> list[Json]:
    lines = dmon_path.read_text("utf-8", errors="replace").splitlines()
    header_line = next((ln for ln in lines if ln.startswith("# gpu")), "")
    names = header_line.lstrip("#").split()
    rows = [
        {names[i] if i < len(names) else "none": w for i, w in enumerate(ln.split())}
        for ln in lines
        if re.match(r"^ *[0-9]", ln)
    ]

    out: list[Json] = []
    if sm := _dmon_col(rows, "sm"):
        out.append(_metric("gpu_utilization_mean", sum(sm) / len(sm), "%", "higher"))
        out.append(_metric("gpu_utilization_peak", max(sm), "%", "higher"))
    if pwr := _dmon_col(rows, "pwr"):
        out.extend(_dmon_power_metrics(pwr, completion_tokens))
    if gtemp := _dmon_col(rows, "gtemp"):
        out.extend(_dmon_temp_metrics(gtemp))
    if pclk := _dmon_col(rows, "pclk"):
        out.append(_metric("gpu_clock_mean", sum(pclk) / len(pclk), "MHz", "higher"))
        out.append(_metric("gpu_clock_min", min(pclk), "MHz", "higher"))
    if pviol := _dmon_col(rows, "pviol"):
        out.append(_metric("gpu_power_violation_peak", max(pviol), "%", "lower"))
    if tviol := _dmon_col(rows, "tviol"):
        out.append(_metric("gpu_thermal_violation_peak", max(tviol), "", "lower"))
    return out


def _parse_kvcache_compute_apps(
    apps_path: Path, before_path: Path, procs_path: Path
) -> list[Json]:
    if not procs_path.is_file():
        return []
    server_pids = set(_INT_RE.findall(procs_path.read_text("utf-8", errors="replace")))

    def gpu_mib(path: Path) -> int:
        if not path.is_file():
            return 0
        total = 0
        for ln in path.read_text("utf-8", errors="replace").splitlines():
            nums = _INT_RE.findall(ln)
            if len(nums) == COMPUTE_APP_FIELDS and nums[0] in server_pids:
                total += int(nums[1])
        return total

    before = gpu_mib(before_path)
    after = gpu_mib(apps_path)
    if before > 0 and after > 0:
        out = [
            _metric("server_gpu_memory_before", before * 1048576, "B", "lower"),
            _metric("server_gpu_memory_after", after * 1048576, "B", "lower"),
        ]
        if after != before:
            out.append(
                _metric(
                    "server_gpu_memory_delta", (after - before) * 1048576, "B", "lower"
                )
            )
        return out
    if after > 0:
        return [_metric("server_gpu_memory", after * 1048576, "B", "lower")]
    return []


def _parse_kvcache_stat(before_path: Path, after_path: Path) -> list[Json]:
    b_nums = [
        int(x)
        for x in _INT_RE.findall(before_path.read_text("utf-8", errors="replace"))
    ]
    a_nums = [
        int(x) for x in _INT_RE.findall(after_path.read_text("utf-8", errors="replace"))
    ]
    if len(b_nums) < _STAT_MIN_FIELDS or len(a_nums) < _STAT_MIN_FIELDS:
        return []
    return [
        _metric("device_read_ios", a_nums[0] - b_nums[0], "count", "lower"),
        _metric("device_read_bytes", (a_nums[2] - b_nums[2]) * 512, "B", "lower"),
        _metric("device_write_ios", a_nums[4] - b_nums[4], "count", "lower"),
        _metric("device_write_bytes", (a_nums[6] - b_nums[6]) * 512, "B", "lower"),
    ]


def _kvcache_cache_metrics(vllm: Json, lmcache: Json) -> list[Json]:
    metrics: list[Json] = []
    queries = float(vllm.get("vllm:prefix_cache_queries_total") or 0)
    if queries > 0:
        hits = float(vllm.get("vllm:prefix_cache_hits_total") or 0)
        metrics.append(_metric("prefix_cache_hit_ratio", hits / queries, "", "higher"))
    for key, alias in (
        ("vllm:request_queue_time_seconds", "server_queue_mean"),
        ("vllm:request_prefill_time_seconds", "server_prefill_mean"),
        ("vllm:request_decode_time_seconds", "server_decode_mean"),
        ("vllm:time_to_first_token_seconds", "server_ttft_mean"),
    ):
        cnt = float(vllm.get(f"{key}_count") or 0)
        if cnt > 0:
            total = float(vllm.get(f"{key}_sum") or 0)
            metrics.append(_metric(alias, total / cnt, "s", "lower"))

    def counted(prefix: str) -> float:
        return sum(float(v) for k, v in lmcache.items() if k.startswith(prefix))

    asked = counted("lmcache_mp_lookup_requested")
    if asked > 0:
        metrics.append(
            _metric(
                "lmcache_hit_ratio",
                counted("lmcache_mp_lookup_hit") / asked,
                "",
                "higher",
            )
        )
    for name in ("l1_evicted", "l2_store_completed", "l2_load_completed"):
        cnt = counted(f"lmcache_mp_{name}_total")
        if cnt > 0:
            metrics.append(_metric(f"lmcache_{name}", cnt, "count", "lower"))
    return metrics


def _kvcache_summary_metrics(s: Json, wall: float) -> list[Json]:
    out: list[Json] = [
        _metric("ttft_p50", float(s["ttft_p50"]), "s", "lower"),
        _metric("ttft_p95", float(s["ttft_p95"]), "s", "lower"),
        _metric("ttft_p99", float(s["ttft_p99"]), "s", "lower"),
        _metric("latency_p50", float(s["latency_p50"]), "s", "lower"),
        _metric("latency_p95", float(s["latency_p95"]), "s", "lower"),
        _metric("turns_completed", s["turns_completed"], "count", "higher"),
        _metric("sessions_failed", s["sessions_failed"], "count", "lower"),
    ]
    if wall > 0:
        out.append(
            _metric(
                "completion_tokens_rate",
                float(s["completion_tokens"]) / wall,
                "1/s",
                "higher",
            )
        )
    return out


def _parse_kvcache(unit_dir: Path, *, label: str) -> WorkloadData:
    metrics: list[Json] = []
    seconds: float | None = None
    summary_path = unit_dir / "summary.json"
    if summary_path.is_file():
        try:
            raw_s: object = json.loads(summary_path.read_bytes())
            need(isinstance(raw_s, dict), f"{summary_path} is no JSON object")
            s = cast("Json", raw_s)
            vllm = cast("Json", s.get("cache_metrics_delta") or {})
            lmcache = cast("Json", s.get("cache_server_metrics_delta") or {})
            wall = float(s["wall_seconds"])
            seconds = wall
            metrics.extend(_kvcache_summary_metrics(s, wall))
            metrics.extend(_kvcache_cache_metrics(vllm, lmcache))
            tokens = float(s["completion_tokens"])
        except (ValueError, KeyError, TypeError) as exc:
            why = f"{summary_path} is malformed kvcache summary: {exc}"
            raise NoRecordError(why) from None
        if (unit_dir / "dmon").is_file():
            metrics.extend(_parse_kvcache_dmon(unit_dir / "dmon", tokens))
        if (unit_dir / "compute-apps").is_file():
            metrics.extend(
                _parse_kvcache_compute_apps(
                    unit_dir / "compute-apps",
                    unit_dir / "compute-apps.before",
                    unit_dir / "server/cgroup.procs",
                )
            )
        if (unit_dir / "stat.after").is_file() and (unit_dir / "stat.before").is_file():
            metrics.extend(
                _parse_kvcache_stat(unit_dir / "stat.before", unit_dir / "stat.after")
            )

    job_override = unit_dir / "job.yaml" if (unit_dir / "job.yaml").is_file() else None
    cmd = f"kvcache-bench --preset {label}" if label else "kvcache-bench"
    return WorkloadData(
        metrics=metrics, command=cmd, seconds=seconds, job_override=job_override
    )


def parse_workload(
    workload: str,
    unit_dir: Path,
    *,
    label: str = "",
    job: Path | None = None,
) -> WorkloadData:
    """Extract workload metrics and metadata from unit_dir."""
    if workload == "fio":
        return _parse_fio(unit_dir, job=job)
    if workload == "fio-io-uring":
        return _parse_fio_io_uring(unit_dir, label=label)
    if workload == "replay":
        return _parse_replay(unit_dir, label=label)
    if workload == "kvcache":
        return _parse_kvcache(unit_dir, label=label)
    why = f"{workload} is no workload of {', '.join(WORKLOADS)}"
    raise NoRecordError(why)


def resolve_suite_machine(
    suite: str,
    machine: str,
    config: Path,
    marker_glob: str,
) -> tuple[Path, Path, Path] | None:
    """Resolve (results, qemu_exe, state_dir) for a guest test suite run.

    Returns None and prints filed=no when results for the current kernel
    build do not exist yet.
    """
    need(
        "/" not in machine and machine not in ("", ".", ".."),
        f"invalid machine name: {machine!r}",
    )
    need(config.is_file(), f"{config} does not exist")
    release_file = config.parent / "include/config/kernel.release"
    need(release_file.is_file(), f"{release_file} does not exist")
    release = release_file.read_text("utf-8", errors="replace").strip()
    digest = hashlib.sha256(config.read_bytes()).hexdigest()[:12]
    built = f"{release}-{digest}"
    xdg_state = os.environ.get("XDG_STATE_HOME")
    state_root = Path(xdg_state) if xdg_state else (Path.home() / ".local/state")
    state = state_root / "qemu-system" / machine
    results = state / suite / release / "results"
    kernel_file = results / "machine/kernel"
    ran_kernel = (
        kernel_file.read_text("utf-8", errors="replace").strip()
        if kernel_file.is_file()
        else ""
    )
    if ran_kernel != built or not any(results.glob(marker_glob)):
        sys.stdout.write("filed=no\n")
        return None
    qemu = resolve_qemu_exe(machine)
    return results, qemu, state


def _systemd_escape(text: str) -> str:
    esc = shutil.which("systemd-escape")
    if esc:
        try:
            res = subprocess.run(  # noqa: S603
                [esc, "--", text],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    return re.sub(r"[^A-Za-z0-9:_.]", lambda m: f"\\x{ord(m.group(0)):02x}", text)


def update_crashed_file(
    results: Path, group: str, facts: list[str], prefix: str = "crashed="
) -> None:
    """Merge newly crashed test names into results/<escaped-group>.crashed."""
    newly = [
        fact.removeprefix(prefix).strip() for fact in facts if fact.startswith(prefix)
    ]
    if not newly:
        return
    crashed_path = results / f"{_systemd_escape(group)}.crashed"
    existing: set[str] = set()
    if crashed_path.is_file():
        existing = {
            ln.strip()
            for ln in crashed_path.read_text("utf-8", errors="replace").splitlines()
            if ln.strip()
        }
    merged = sorted(existing | set(newly))
    tmp = crashed_path.with_name(f".{crashed_path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text("".join(f"{name}\n" for name in merged), encoding="utf-8")
        tmp.replace(crashed_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
