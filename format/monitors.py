# SPDX-License-Identifier: copyleft-next-0.3.1
"""Reduce raw device directories and monitor outputs into krecord structures."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from pathlib import Path

    from record import Json

SUBPROCESS_TIMEOUT_S = 30
PCIE_INT_RE = re.compile(
    r"(_width|_node|^aspm_|^pcipm_|^clkpm$|mps|mrrs|^ext_tag$|^relax_ord$|^no_snoop$)"
)
SPEED_GTS_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)")
SAMSUNG_NQN_RE = re.compile(r"^nqn\.1994-11\.com\.samsung:nvme:([A-Za-z0-9_-]+):")
BLKTRACE_STAGES = frozenset({"Q2G", "G2I", "I2D", "D2C", "Q2C"})
MAX_SAFE_INT = 1 << 53
TOP_ALIGNMENT_SIZES = 8

NVME_NS_FIELDS = (
    "nsze",
    "ncap",
    "nsfeat",
    "flbas",
    "mc",
    "dpc",
    "dps",
    "nmic",
    "dlfeat",
    "nawun",
    "nawupf",
    "nacwu",
    "nabsn",
    "nabo",
    "nabspf",
    "noiob",
    "npwg",
    "npwa",
    "npdg",
    "npda",
    "nows",
)
NVME_CTRL_FIELDS = (
    "vid",
    "ssvid",
    "ver",
    "cntrltype",
    "cmic",
    "mdts",
    "ctratt",
    "oncs",
    "vwc",
    "awun",
    "awupf",
    "acwu",
    "sqes",
    "cqes",
    "nn",
    "sgls",
)
SMART_DEVICE_FIELDS = (
    "critical_warning",
    "temperature",
    "avail_spare",
    "spare_thresh",
    "percent_used",
    "data_units_read",
    "data_units_written",
    "host_read_commands",
    "host_write_commands",
    "controller_busy_time",
    "power_cycles",
    "power_on_hours",
    "unsafe_shutdowns",
    "media_errors",
    "num_err_log_entries",
)


def _read_text(path: Path) -> str:
    return path.read_text("utf-8", errors="replace") if path.is_file() else ""


def _read_json_dict(path: Path | None) -> dict[str, object]:
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text("utf-8", errors="replace"))
    except ValueError:
        return {}
    return cast("dict[str, object]", data) if isinstance(data, dict) else {}


def _opt_int(d: dict[str, object], key: str) -> int | None:
    val = d.get(key)
    if (
        isinstance(val, (int, float))
        and not isinstance(val, bool)
        and math.isfinite(val)
    ):
        return int(val)
    return None


def _as_int(val: object, default: int = 0) -> int:
    if (
        isinstance(val, (int, float))
        and not isinstance(val, bool)
        and math.isfinite(val)
    ):
        return int(val)
    return default


def _as_float(val: object, default: float = 0.0) -> float:
    if (
        isinstance(val, (int, float))
        and not isinstance(val, bool)
        and math.isfinite(val)
    ):
        return float(val)
    return default


def _speed_gts(raw: object) -> float | None:
    if not isinstance(raw, str):
        return None
    m = SPEED_GTS_RE.match(raw)
    return float(m.group(1)) if m else None


def _link_downgraded(pcie: dict[str, int | str]) -> str | None:
    cs = _speed_gts(pcie.get("current_link_speed"))
    ms = _speed_gts(pcie.get("max_link_speed"))
    cw = pcie.get("current_link_width")
    mw = pcie.get("max_link_width")
    sd = (cs < ms) if (cs and ms and cs > 0 and ms > 0) else None
    wd = (
        (cw < mw)
        if (
            isinstance(cw, int)
            and not isinstance(cw, bool)
            and isinstance(mw, int)
            and not isinstance(mw, bool)
            and 0 < cw < 255
            and 0 < mw < 255
        )
        else None
    )
    if sd is None and wd is None:
        return None
    if sd and wd:
        return "speed+width"
    if sd:
        return "speed"
    if wd:
        return "width"
    return "no"


def device_from_dir(
    device_dir: Path,
    *,
    smart_before: Path | None = None,
    specs_file: Path | None = None,
) -> Json:
    """Assemble a krecord device object from raw sysfs/NVMe/PCIe files in device_dir."""
    model = _read_text(device_dir / "model").strip()
    device: Json = {"model": model}
    size_text = _read_text(device_dir / "size").strip()
    if re.fullmatch(r"\d+", size_text):
        device["size"] = int(size_text) * 512

    ctrl = _read_json_dict(device_dir / "id-ctrl.json")
    ns = _read_json_dict(device_dir / "id-ns.json")
    specs_map = _read_json_dict(specs_file)
    known_raw = specs_map.get(model)
    known = cast("dict[str, object]", known_raw) if isinstance(known_raw, dict) else {}

    product = ""
    subnqn = ctrl.get("subnqn")
    sn = str(ctrl.get("sn") or "").strip()
    if isinstance(subnqn, str) and (m := SAMSUNG_NQN_RE.match(subnqn)):
        cand = m.group(1)
        if cand and cand != sn and cand not in model:
            product = cand
    if not product and isinstance(known.get("product"), str) and known["product"]:
        product = str(known["product"])
    if product:
        device["product"] = product
    if isinstance(known.get("spec"), dict):
        device["spec"] = known["spec"]

    for field in ("firmware", "transport"):
        first = (_read_text(device_dir / field).splitlines() or [""])[0].strip()
        if first:
            device[field] = first

    queue: dict[str, str] = {}
    for line in _read_text(device_dir / "queue").splitlines():
        if line.startswith("queue/") and ":" in line:
            key, _, val = line[len("queue/") :].partition(":")
            if key:
                queue[key] = val.strip()
    device["queue"] = dict(sorted(queue.items()))

    pcie: dict[str, int | str] = {}
    for line in _read_text(device_dir / "pcie").splitlines():
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        val = val.strip()
        if not re.fullmatch(r"[a-z0-9_]+", key) or not val:
            continue
        if PCIE_INT_RE.search(key) and re.fullmatch(r"-?[0-9]+", val):
            pcie[key] = int(val)
        else:
            pcie[key] = val
    if pcie:
        pcie = dict(sorted(pcie.items()))
        if (dg := _link_downgraded(pcie)) is not None:
            pcie["link_downgraded"] = dg
        device["pcie"] = pcie

    nvme: dict[str, object] = {}
    for field in NVME_NS_FIELDS:
        if ns.get(field) is not None:
            nvme[field] = ns[field]
    lbafs = ns.get("lbafs")
    flbas = ns.get("flbas", 0)
    if (
        isinstance(lbafs, list)
        and isinstance(flbas, int)
        and not isinstance(flbas, bool)
    ):
        idx = flbas % 16
        if 0 <= idx < len(lbafs) and isinstance(lbafs[idx], dict):
            fmt = cast("dict[str, object]", lbafs[idx])
            if fmt.get("ds") is not None:
                nvme["lbads"] = fmt["ds"]
            if fmt.get("ms") is not None:
                nvme["ms"] = fmt["ms"]
    for field in NVME_CTRL_FIELDS:
        if ctrl.get(field) is not None:
            nvme[field] = ctrl[field]
    if nvme:
        device["nvme"] = nvme

    smart_raw = _read_json_dict(smart_before)
    smart = {
        k: smart_raw[k] for k in SMART_DEVICE_FIELDS if smart_raw.get(k) is not None
    }
    if smart:
        device["smart"] = smart

    fs_text = _read_text(device_dir / "filesystem").strip()
    if m := re.match(r"^(\S+)\s+(\S+)$", fs_text):
        device["filesystem"] = {
            "type": m.group(1),
            "options": m.group(2).split(","),
        }

    return device


def _metric(name: str, value: int | float, unit: str, better: str) -> Json:
    return {"name": name, "value": value, "unit": unit, "better": better}


def smart_metrics_of(before_path: Path, after_path: Path) -> list[Json]:
    """Compute SMART log counter deltas and gauge changes between two snapshots."""
    b = _read_json_dict(before_path)
    a = _read_json_dict(after_path)
    b_read = _opt_int(b, "data_units_read")
    a_read = _opt_int(a, "data_units_read")
    b_write = _opt_int(b, "data_units_written")
    a_write = _opt_int(a, "data_units_written")
    b_rcmd = _opt_int(b, "host_read_commands")
    a_rcmd = _opt_int(a, "host_read_commands")
    b_wcmd = _opt_int(b, "host_write_commands")
    a_wcmd = _opt_int(a, "host_write_commands")
    if None in (b_read, a_read, b_write, a_write, b_rcmd, a_rcmd, b_wcmd, a_wcmd):
        return []
    assert (
        b_read is not None
        and a_read is not None
        and b_write is not None
        and a_write is not None
        and b_rcmd is not None
        and a_rcmd is not None
        and b_wcmd is not None
        and a_wcmd is not None
    )

    out: list[Json] = [
        _metric("smart_read_commands", a_rcmd - b_rcmd, "count", "lower"),
        _metric("smart_read_bytes", (a_read - b_read) * 512000, "B", "lower"),
        _metric("smart_write_commands", a_wcmd - b_wcmd, "count", "lower"),
        _metric("smart_write_bytes", (a_write - b_write) * 512000, "B", "lower"),
    ]
    for field, mname, scale, unit in (
        ("media_errors", "smart_media_errors", 1, "count"),
        ("num_err_log_entries", "smart_num_err_log_entries", 1, "count"),
        ("controller_busy_time", "smart_controller_busy_time", 60, "s"),
        ("power_on_hours", "smart_power_on_hours", 3600, "s"),
        ("unsafe_shutdowns", "smart_unsafe_shutdowns", 1, "count"),
    ):
        bv, av = _opt_int(b, field), _opt_int(a, field)
        if bv is not None and av is not None and av > bv:
            out.append(_metric(mname, (av - bv) * scale, unit, "lower"))
    for field, mname, unit, better in (
        ("critical_warning", "smart_critical_warning", "count", "lower"),
        ("avail_spare", "smart_avail_spare", "%", "higher"),
        ("percent_used", "smart_percent_used", "%", "lower"),
    ):
        bv, av = _opt_int(b, field), _opt_int(a, field)
        if bv is not None and av is not None and av != bv:
            out.append(_metric(f"{mname}_before", bv, unit, better))
            out.append(_metric(f"{mname}_after", av, unit, better))
            out.append(_metric(f"{mname}_delta", av - bv, unit, better))
    bt, at = _opt_int(b, "temperature"), _opt_int(a, "temperature")
    if bt is not None and at is not None:
        out.append(_metric("smart_temperature_before", bt, "K", "lower"))
        out.append(_metric("smart_temperature_after", at, "K", "lower"))
        if at != bt:
            out.append(_metric("smart_temperature_delta", at - bt, "K", "lower"))
    elif at is not None:
        out.append(_metric("smart_temperature", at, "K", "lower"))
    return out


def _percentile_log2(slots: list[int], p: float) -> int:
    total = sum(slots)
    if total <= 0:
        return 0
    target = total * p
    acc = 0
    for idx, count in enumerate(slots):
        acc += count
        if acc >= target:
            return 1 << (idx + 1)
    return 1 << len(slots)


def _int_list(raw: object) -> list[int]:
    if not isinstance(raw, list):
        return []
    return [
        int(x)
        for x in raw
        if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
    ]


def _ebpf_name(rec: dict[str, object]) -> str:
    ev = str(rec.get("event_type") or "")
    if ev.startswith("nvme"):
        return f"nvme_{rec.get('op_class') or ''}"
    if ev.startswith("syscall"):
        return f"syscall_{rec.get('name') or ''}"
    return f"io_uring_{str(rec.get('op_name') or '').lower()}"


def _ranges_buckets(slots: list[int]) -> list[Json]:
    n = len(slots)
    out: list[Json] = []
    for idx, count in enumerate(slots):
        if count <= 0:
            continue
        start = 0 if idx == 0 else (1 << idx)
        end = MAX_SAFE_INT if idx == n - 1 else (1 << (idx + 1))
        out.append({"from": start, "to": end, "count": count})
    return out


def _values_buckets(slots: list[int]) -> list[Json]:
    n = len(slots)
    out: list[Json] = []
    for idx, count in enumerate(slots):
        if count <= 0:
            continue
        start = 1 << idx
        if idx == n - 1:
            out.append({"from": start, "to": MAX_SAFE_INT, "count": count})
        else:
            out.append({"from": start, "count": count})
    return out


def ebpf_monitors_of(monitors_dir: Path) -> tuple[list[Json], list[Json]]:
    """Parse *_monitor JSONL files into (metrics, histograms)."""
    records: list[dict[str, object]] = []
    for path in sorted(monitors_dir.glob("*_monitor")):
        if not path.is_file():
            continue
        for line in path.read_text("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                records.append(cast("dict[str, object]", obj))

    metrics: list[Json] = []
    hist_units: dict[str, str] = {}
    hist_buckets: dict[str, list[Json]] = {}

    def add_hist(name: str, unit: str, buckets: list[Json]) -> None:
        if not buckets:
            return
        if name in hist_units and hist_units[name] != unit:
            return
        hist_units[name] = unit
        hist_buckets.setdefault(name, []).extend(buckets)

    sizes_by_name: dict[str, list[dict[str, object]]] = {}
    for rec in records:
        if str(rec.get("event_type") or "").endswith("size_alignment"):
            sizes_by_name.setdefault(_ebpf_name(rec), []).append(rec)

    for rec in records:
        ev = str(rec.get("event_type") or "")
        name = _ebpf_name(rec)
        if ev == "nvme_summary" and (cnt := _as_int(rec.get("lat_count"))) > 0:
            lat_sum = _as_float(rec.get("lat_sum_ns"))
            slots = _int_list(rec.get("lat_log2_ns"))
            metrics.append(_metric(f"{name}_lat_mean", lat_sum / cnt, "ns", "lower"))
            if sum(slots) > 0:
                metrics.append(
                    _metric(
                        f"{name}_lat_p50", _percentile_log2(slots, 0.5), "ns", "lower"
                    )
                )
                metrics.append(
                    _metric(
                        f"{name}_lat_p99", _percentile_log2(slots, 0.99), "ns", "lower"
                    )
                )
                add_hist(f"{name}_latency", "ns", _ranges_buckets(slots))
        elif ev == "summary" and _as_int(rec.get("completions")) > 0:
            slots = _int_list(rec.get("latency_ns_log2"))
            if sum(slots) > 0:
                metrics.append(
                    _metric(
                        f"{name}_lat_p50", _percentile_log2(slots, 0.5), "ns", "lower"
                    )
                )
                metrics.append(
                    _metric(
                        f"{name}_lat_p99", _percentile_log2(slots, 0.99), "ns", "lower"
                    )
                )
                add_hist(f"{name}_latency", "ns", _ranges_buckets(slots))
        elif ev == "syscall_summary" and (calls := _as_int(rec.get("calls"))) > 0:
            metrics.append(_metric(f"{name}_calls", calls, "count", "lower"))
            for fkey, mkey, unit in (
                ("errors", f"{name}_errors", "count"),
                ("req_bytes", f"{name}_req_bytes", "B"),
                ("ret_bytes", f"{name}_ret_bytes", "B"),
            ):
                val = _as_int(rec.get(fkey))
                if val > 0:
                    metrics.append(_metric(mkey, val, unit, "lower"))
            lat_sum = _as_float(rec.get("lat_sum_ns"))
            metrics.append(_metric(f"{name}_lat_mean", lat_sum / calls, "ns", "lower"))
            slots = _int_list(rec.get("lat_log2_ns"))
            if sum(slots) > 0:
                metrics.append(
                    _metric(
                        f"{name}_lat_p50", _percentile_log2(slots, 0.5), "ns", "lower"
                    )
                )
                metrics.append(
                    _metric(
                        f"{name}_lat_p99", _percentile_log2(slots, 0.99), "ns", "lower"
                    )
                )
                add_hist(f"{name}_latency", "ns", _ranges_buckets(slots))
        elif ev == "syscall_intent" and (cnt := _as_int(rec.get("count"))) > 0:
            metrics.append(
                _metric(
                    f"syscall_{rec.get('syscall') or ''}_{rec.get('flag') or ''}",
                    cnt,
                    "count",
                    "lower",
                )
            )
        elif (
            ev in ("nvme_alignment", "alignment", "syscall_alignment")
            and _as_int(rec.get("count")) > 0
        ):
            add_hist(
                f"{name}_alignment",
                "B",
                _values_buckets(_int_list(rec.get("both_log2"))),
            )
            add_hist(
                f"{name}_start_alignment",
                "B",
                _values_buckets(_int_list(rec.get("start_log2"))),
            )
            add_hist(
                f"{name}_length_alignment",
                "B",
                _values_buckets(_int_list(rec.get("len_log2"))),
            )
            size_recs = sizes_by_name.get(name, [])
            if _as_int(rec.get("size_overflow")) > 0 or "sizes" not in rec:
                add_hist(
                    f"{name}_size",
                    "B",
                    _ranges_buckets(_int_list(rec.get("size_log2"))),
                )
            else:
                size_buckets = [
                    {"from": bval, "count": cval}
                    for s in size_recs
                    if (bval := _opt_int(s, "bytes")) is not None
                    and (cval := _as_int(s.get("count"))) > 0
                ]
                add_hist(f"{name}_size", "B", size_buckets)
            top_sizes = sorted(
                size_recs,
                key=lambda s: -_as_int(s.get("count")),
            )[:TOP_ALIGNMENT_SIZES]
            for s in top_sizes:
                bval = _opt_int(s, "bytes")
                if bval is not None:
                    add_hist(
                        f"{name}_alignment_of_{bval}",
                        "B",
                        _values_buckets(_int_list(s.get("both_log2"))),
                    )
        elif (
            rec.get("table") == "folio_orders"
            and (ps := _as_int(rec.get("page_bytes"))) > 0
        ):
            orders = _int_list(rec.get("orders"))
            folio_buckets = [
                {"from": ps * (1 << idx), "count": count}
                for idx, count in enumerate(orders)
                if count > 0
            ]
            add_hist("pgcache_folio_size", "B", folio_buckets)

    histograms: list[Json] = []
    for hname, buckets in hist_buckets.items():
        buckets.sort(key=lambda b: _as_int(b.get("from")))
        histograms.append(
            {"name": hname, "unit": hist_units[hname], "buckets": buckets}
        )
    return metrics, histograms


def blktrace_metrics_of(avg_path: Path) -> list[Json]:
    """Parse btt's blktrace.avg stage latency table into metrics."""
    seen: set[str] = set()
    out: list[Json] = []
    for line in _read_text(avg_path).splitlines():
        parts = line.split()
        if len(parts) != 5 or parts[0] not in BLKTRACE_STAGES or parts[0] in seen:
            continue
        try:
            mean_s = float(parts[2])
            max_s = float(parts[3])
        except ValueError:
            continue
        if not (math.isfinite(mean_s) and math.isfinite(max_s)):
            continue
        mean_ns = round(mean_s * 1e9)
        max_ns = round(max_s * 1e9)
        seen.add(parts[0])
        stage = parts[0].lower()
        out.append(_metric(f"blk_{stage}_mean", mean_ns, "ns", "lower"))
        out.append(_metric(f"blk_{stage}_max", max_ns, "ns", "lower"))
    return out


def _run_kmon(kmon: str, args: list[str]) -> str:
    try:
        res = subprocess.run(
            [kmon, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=SUBPROCESS_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return res.stdout if res.returncode == 0 else ""


def _parse_tsv_metrics(text: str) -> list[Json]:
    out: list[Json] = []
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) != 4:
            continue
        name, val_s, unit, better = fields
        if not name or better not in ("higher", "lower"):
            continue
        try:
            val: int | float = (
                float(val_s) if any(c in val_s for c in ".eE") else int(val_s)
            )
        except ValueError:
            continue
        if math.isfinite(val):
            out.append(_metric(name, val, unit, better))
    return out


def _parse_tsv_histograms(text: str) -> list[Json]:
    units: dict[str, str] = {}
    grouped: dict[str, list[Json]] = {}
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) != 5:
            continue
        name, unit, start_s, end_s, count_s = fields
        if not name or not (count_s.isascii() and count_s.isdigit()):
            continue
        count = int(count_s)
        if count <= 0:
            continue
        if name in units and units[name] != unit:
            continue
        try:
            start = int(start_s)
            bucket: Json = {"from": start, "count": count}
            if end_s:
                bucket["to"] = int(end_s)
        except ValueError:
            continue
        units[name] = unit
        grouped.setdefault(name, []).append(bucket)
    out: list[Json] = []
    for name, buckets in grouped.items():
        buckets.sort(key=lambda b: _as_int(b.get("from")))
        out.append({"name": name, "unit": units[name], "buckets": buckets})
    return out


def monitors_in(
    monitors_dir: Path,
    *,
    seconds: float = 0.0,
    controller: str | None = None,
) -> tuple[list[Json], list[Json]]:
    """Reduce all monitor artifacts in monitors_dir into (metrics, histograms)."""
    if not monitors_dir.is_dir():
        return [], []
    metrics: list[Json] = []
    histograms: list[Json] = []

    smart_before = monitors_dir / "smart-log.before.json"
    smart_after = monitors_dir / "smart-log.after.json"
    if smart_before.is_file() and smart_after.is_file():
        metrics.extend(smart_metrics_of(smart_before, smart_after))

    ebpf_metrics, ebpf_hists = ebpf_monitors_of(monitors_dir)
    metrics.extend(ebpf_metrics)
    histograms.extend(ebpf_hists)

    avg_paths = sorted(monitors_dir.rglob("blktrace.avg"))
    if avg_paths:
        metrics.extend(blktrace_metrics_of(avg_paths[0]))

    kmon = shutil.which("kmon")
    if kmon:
        pairs: list[tuple[str, str, str, list[str]]] = [
            ("vmstat", "vmstat.before", "vmstat.after", []),
            ("mthp", "mthp-stats.before", "mthp-stats.after", []),
            ("buddyinfo", "buddyinfo.before", "buddyinfo.after", []),
            ("pagetypeinfo", "pagetypeinfo.before", "pagetypeinfo.after", []),
            (
                "procstat",
                "procstat.before",
                "procstat.after",
                ["--controller", controller] if controller else [],
            ),
            (
                "blockstat",
                "blockstat.before",
                "blockstat.after",
                ["--seconds", str(seconds)] if seconds > 0 else [],
            ),
            ("qemu-threads", "qemu-threads.before.json", "qemu-threads.after.json", []),
            ("slab", "slab.before.json", "slab.after.json", []),
            ("host-hw", "host-hw.before.json", "host-hw.after.json", []),
        ]
        for subcmd, bname, aname, extra in pairs:
            bp, ap = monitors_dir / bname, monitors_dir / aname
            if bp.is_file() and ap.is_file():
                out = _run_kmon(kmon, [subcmd, "diff", *extra, str(bp), str(ap)])
                metrics.extend(_parse_tsv_metrics(out))
        perf_csv = monitors_dir / "perf-stat.csv"
        if perf_csv.is_file():
            out = _run_kmon(kmon, ["perf-stat", "parse", str(perf_csv)])
            metrics.extend(_parse_tsv_metrics(out))
        b_before = monitors_dir / "buddyinfo.before"
        b_after = monitors_dir / "buddyinfo.after"
        if b_before.is_file() and b_after.is_file():
            out = _run_kmon(kmon, ["buddyinfo", "hist", str(b_before), str(b_after)])
            histograms.extend(_parse_tsv_histograms(out))
        elif b_after.is_file():
            out = _run_kmon(kmon, ["buddyinfo", "hist", str(b_after)])
            histograms.extend(_parse_tsv_histograms(out))

    return metrics, histograms
