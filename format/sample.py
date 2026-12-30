# SPDX-License-Identifier: copyleft-next-0.3.1
"""File one run a machine under test made as a record under --records (README.md).

Run in the tree of the kernel that ran, once the run is over, with what
krecord run reads of its unit and its host given instead:

    krecord sample --command 'fio atomic-merge.fio' \
        --output fio/qemu-nvme-ctrl/atomic-merge.json --exit 0 \
        --started 2026-11-18T12:00:00Z --seconds 60 \
        --machine DIR --install DIR --config build/.config ...

--machine names the facts of the machine under test: arch, cpuinfo and
meminfo, and lscpu, what lscpu printed there, where cpuinfo names no
model. Its os-release and its cmdline, copies of /etc/os-release and of
/proc/cmdline, name the distribution and the kernel command line where
the directory holds them, and its memory file holds the page size and
the kernel's memory management settings. --install names the directory the install of
the command's tool left: version, the `git describe` of its source, and
url, where that source can be read. A tools file in --machine's directory, which lists
the tools the machine had as the run started (README.md, "Tools"), names
them instead: the command's tool first, then the others, and --install is
not read. Without the file --install is required. --qemu names the QEMU
the machine ran on, one more tool: the invocation says the machine is
virtual with it, and that it is not without. --env names a variable the
command read, as this program's environment sets it.

--shape names the machine under test, by the SHA-256 of what makes it, in
hexadecimal: runs on machines of two shapes are two entries. --device
names a file of the device the command ran on, a JSON object as README.md
gives an invocation's: its model and size, and where known its firmware,
transport, queue, nvme, smart and filesystem. --output then names the
record's directory for the model, as device_slug() spells it.

--line names a file with what the service manager of the machine showed
of the unit that ran the command, as `systemctl show --property=ExecStart`
prints it: the invocation keeps the line that ran from it.

--metrics names a file of the numbers the run measured, one a line: its
name, its value, its unit and higher or lower, the way it improves, with
a tab between them. --job names the job file the command ran, and --job-url
its address at the commit that ran it, which the invocation keeps.

--histograms names a file of the distributions the run counted, one
bucket a line: its histogram's name, the unit of its bounds, where it
starts, where it ends, which is empty for a bucket of one value, and its
count, with a tab between them. The lines of one name make one histogram,
in any order, each with the same unit. A line with a count of 0 is left
out of the record, so a tool's histogram can be given slot by slot as
the tool keeps it.

--resources names a directory with a copy of the files of the cgroup the
command's unit ran in, read once the unit ended: those RESOURCES of
record.py names. The invocation keeps what they count as its resources,
and a file that is not there leaves its figures out. --server names such
a directory for the unit of the server the command ran against, read as
the command ended, which the invocation keeps as its server.

Print each file written, or why the run leaves no record. Exit 1 for a
run that could not be filed, unlike krecord run: this is its unit's own
command, and a task that filed nothing has failed. A run filed already
exits 0.
"""

import argparse
import contextlib
import json
import math
import os
import re
import tempfile
from collections.abc import Generator, Sequence
from datetime import datetime
from pathlib import Path
from typing import cast

from blktests import shape_of
from capture import capture_machine
from monitors import device_from_dir, monitors_in
from record import (
    CAPTURED,
    FiledAlreadyError,
    Json,
    NoRecordError,
    add_build,
    add_producer,
    add_tree,
    built,
    commit_under,
    configuration_of,
    digest_of,
    env_of,
    exit_of,
    filed_from,
    installed,
    keep_config,
    keep_job,
    line_of,
    machine_of,
    made_by,
    merged,
    misplaced,
    need,
    output_of,
    parser_of,
    placed,
    printed_in,
    qemu_of,
    recorded,
    resources_in,
    tools_in,
    touch,
    write,
    write_base,
)
from workloads import (
    WORKLOADS,
    UnitRun,
    parse_workload,
    read_environment_file,
    resolve_qemu_exe,
    unpack_unit,
)

STARTED = "%Y-%m-%dT%H:%M:%SZ"
NUMBER = re.compile(r"-?\d+(\.\d+)?([eE][-+]?\d+)?")
BETTER = ("higher", "lower")
# A line of --metrics: a name, a value, a unit and a way.
FIELDS = 4
# A line of --histograms: a name, a unit, both bounds and a count.
BUCKET = 5
WHOLE = re.compile(r"-?\d+")
# What a device's file may hold. Nothing that names one device apart from
# another of its model is among them, as a serial number is: a record is
# published (README.md).
TEXTS = ("model", "product", "firmware", "transport")
# sysfs prints text, an Identify field is a number or text, and a field of
# the SMART log a number.
MAPS: dict[str, tuple[type, ...]] = {
    "queue": (str,),
    "pcie": (str, int),
    "nvme": (str, int),
    "smart": (int,),
}
MOUNTED = frozenset({"type", "options"})
SPEC_INTS = frozenset(
    {
        "seq_read_b_s",
        "seq_write_b_s",
        "rand_read_iops",
        "rand_write_iops",
        "seq_io_size",
        "seq_qd",
        "rand_io_size",
        "rand_read_qd",
        "rand_write_qd",
        "lba_size",
    }
)
SPEC_URLS = frozenset({"url", "source_url"})
SPEC_SEGMENTS = frozenset({"consumer", "oem", "datacenter", "enterprise", "automotive"})
SPEC_KEYS = SPEC_INTS | SPEC_URLS | frozenset({"steady_state", "segment", "dwpd"})
DEVICE = frozenset({*TEXTS, "size", *MAPS, "filesystem", "spec"})
NAME = re.compile(r"[a-z0-9_]+")


def metrics_in(file: Path) -> list[Json]:
    """Return the numbers a file holds, as an invocation's metrics."""
    need(file.is_file(), f"{file} does not exist")
    metrics: dict[str, Json] = {}
    for number, line in enumerate(file.read_text("utf-8").splitlines(), 1):
        where = f"{file}:{number}"
        fields = line.split("\t")
        need(len(fields) == FIELDS, f"{where} is not four fields between tabs")
        name, text, unit, better = fields
        need(name, f"{where} names no metric")
        need(name not in metrics, f"{where} names {name} again")
        need(NUMBER.fullmatch(text), f"{where}: {text!r} is no number")
        value = float(text) if re.search("[.eE]", text) else int(text)
        need(math.isfinite(value), f"{where}: {text} is no number a record holds")
        need(better in BETTER, f"{where}: {better!r} is neither higher nor lower")
        metrics[name] = {"name": name, "value": value, "unit": unit, "better": better}
    return list(metrics.values())


def histograms_in(file: Path) -> list[Json]:
    """Return the buckets a file holds, as an invocation's histograms."""
    need(file.is_file(), f"{file} does not exist")
    units: dict[str, str] = {}
    counted: dict[str, list[tuple[int, Json]]] = {}
    for number, line in enumerate(file.read_text("utf-8").splitlines(), 1):
        where = f"{file}:{number}"
        fields = line.split("\t")
        need(len(fields) == BUCKET, f"{where} is not five fields between tabs")
        name, unit, start, end, count = fields
        need(name, f"{where} names no histogram")
        first = units.setdefault(name, unit)
        need(unit == first, f"{where} gives {name} in {unit!r}, and it is in {first!r}")
        for text in (start, end or start):
            need(WHOLE.fullmatch(text), f"{where}: {text!r} is no integer")
        need(count.isascii() and count.isdigit(), f"{where}: {count!r} is no count")
        bucket = {"from": int(start)} | ({"to": int(end)} if end else {})
        why = misplaced(bucket, None)
        need(not why, f"{where}: {why}")
        if int(count):
            counted.setdefault(name, []).append(
                (number, bucket | {"count": int(count)})
            )
    histograms: list[Json] = []
    for name, held in counted.items():
        held.sort(key=lambda numbered: numbered[1]["from"])
        buckets = [bucket for _, bucket in held]
        for (number, bucket), before in zip(held, [None, *buckets], strict=False):
            why = misplaced(bucket, before)
            need(not why, f"{file}:{number}: {why}")
        histograms.append({"name": name, "unit": units[name], "buckets": buckets})
    return histograms


def counted_in(args: argparse.Namespace, extra_metrics: Sequence[Json] = ()) -> Json:
    """Return the metrics and the histograms of the files and monitors directory."""
    metrics: list[Json] = list(extra_metrics)
    if args.metrics:
        seen_file = {str(m["name"]) for m in metrics}
        for m in metrics_in(args.metrics):
            name = str(m["name"])
            need(name not in seen_file, f"{args.metrics} names {name} again")
            seen_file.add(name)
            metrics.append(m)
    histograms: list[Json] = histograms_in(args.histograms) if args.histograms else []
    if args.monitors:
        controller: str | None = None
        if args.controller and args.controller.is_file():
            controller = (
                args.controller.read_text("utf-8", errors="replace").strip() or None
            )
        mon_metrics, mon_hists = monitors_in(
            args.monitors, seconds=args.seconds, controller=controller
        )
        seen = {str(m["name"]) for m in metrics}
        for m in mon_metrics:
            name = str(m["name"])
            need(name not in seen, f"{args.monitors} names {name} again")
            seen.add(name)
            metrics.append(m)
        seen_hists = {str(h["name"]) for h in histograms}
        for h in mon_hists:
            hname = str(h["name"])
            need(
                hname not in seen_hists,
                f"{args.monitors} names histogram {hname} again",
            )
            seen_hists.add(hname)
            histograms.append(h)
    out: Json = {}
    if metrics:
        out["metrics"] = metrics
    if histograms:
        out["histograms"] = histograms
    return out


def device_slug(model: str) -> str:
    """Return a device's model as a record's directory names it."""
    return re.sub(r"[^a-z0-9]+", "-", model.lower()).strip("-")


def need_filesystem(file: Path, held: object) -> None:
    """Raise why a device's file names no file system as a record holds one."""
    need(isinstance(held, dict), f"{file}: filesystem is no JSON object")
    mounted = cast("Json", held)
    other = ", ".join(sorted(mounted.keys() - MOUNTED))
    why = f"{file}: filesystem has {other}, which a record holds of no file system"
    need(not other, why)
    for name in sorted(MOUNTED):
        need(name in mounted, f"{file}: filesystem has no {name}")
    kind, options = mounted["type"], mounted["options"]
    need(isinstance(kind, str) and kind, f"{file}: type of filesystem is no text")
    need(isinstance(options, list), f"{file}: options of filesystem is no list")
    for option in cast("list[object]", options):
        fits = isinstance(option, str) and option
        need(fits, f"{file}: {option!r} of filesystem is no mount option")


def need_spec(file: Path, held: object) -> None:
    """Raise why a device's spec does not match record.schema.json."""
    need(isinstance(held, dict), f"{file}: spec is no JSON object")
    spec = cast("Json", held)
    other = ", ".join(sorted(spec.keys() - SPEC_KEYS))
    why = f"{file}: spec has {other}, which a record holds of no device spec"
    need(not other, why)
    for key in SPEC_INTS:
        if key in spec:
            val = spec[key]
            ok = isinstance(val, int) and not isinstance(val, bool) and val >= 1
            need(ok, f"{file}: {key} of spec is {val!r}")
    for key in SPEC_URLS:
        if key in spec:
            val = spec[key]
            ok = isinstance(val, str) and val.startswith(("http://", "https://"))
            need(ok, f"{file}: {key} of spec is {val!r}")
    if "steady_state" in spec:
        val = spec["steady_state"]
        need(isinstance(val, bool), f"{file}: steady_state of spec is {val!r}")
    if "segment" in spec:
        val = spec["segment"]
        ok = isinstance(val, str) and val in SPEC_SEGMENTS
        need(ok, f"{file}: segment of spec is {val!r}")
    if "dwpd" in spec:
        val = spec["dwpd"]
        ok = (
            isinstance(val, (int, float))
            and not isinstance(val, bool)
            and math.isfinite(val)
            and val > 0
        )
        need(ok, f"{file}: dwpd of spec is {val!r}")


def validate_device(source: Path, device: Json) -> Json:
    """Validate a device dict against the record schema."""
    other = ", ".join(sorted(device.keys() - DEVICE))
    need(not other, f"{source} has {other}, which a record holds of no device")
    for name in ("model", "size"):
        need(name in device, f"{source} has no {name}")
    for name in TEXTS:
        text = device.get(name, "-")
        need(isinstance(text, str) and text, f"{source}: {name} is no text")
    size = device["size"]
    whole = isinstance(size, int) and not isinstance(size, bool)
    need(whole and size >= 1, f"{source}: size is no number of bytes")
    need(device_slug(device["model"]), f"{source}: model names no directory")
    for name, kinds in MAPS.items():
        held = device.get(name, {})
        need(isinstance(held, dict), f"{source}: {name} is no JSON object")
        for key, value in held.items():
            need(NAME.fullmatch(key), f"{source}: {name} names {key!r}")
            fits = isinstance(value, kinds) and not isinstance(value, bool)
            need(fits, f"{source}: {key} of {name} is {value!r}")
    if "filesystem" in device:
        need_filesystem(source, device["filesystem"])
    if "spec" in device:
        need_spec(source, device["spec"])
    return device


def device_in(file: Path) -> Json:
    """Return the device a file holds, as an invocation's machine names it."""
    need(file.is_file(), f"{file} does not exist")
    try:
        device = json.loads(file.read_bytes())
    except ValueError:
        why = f"{file} is not JSON"
        raise NoRecordError(why) from None
    need(isinstance(device, dict), f"{file} is no JSON object")
    return validate_device(file, device)


def tools_for(args: argparse.Namespace, first: str) -> list[Json]:
    """Return the tools of the machine under test, the command's tool first."""
    captured: Path = args.machine / CAPTURED
    if not captured.is_file():
        need(args.install, f"{captured} does not exist, and --install names no tool")
        return [installed(first, args.install)]
    tools = tools_in(captured)
    need(tools, f"{captured} names no tool")
    led = tools[0]["name"]
    need(led == first, f"{captured} names {led} first, and {first} ran")
    return tools


def keep_files(directory: Path, settings: bytes, job: Path | None) -> None:
    """Keep the .config and the job file an entry names, before its record."""
    keep_config(directory, settings)
    if job:
        keep_job(directory, job.read_bytes())


@contextlib.contextmanager
def with_env(extra: dict[str, str]) -> Generator[None]:
    if not extra:
        yield
        return
    saved = {k: os.environ.get(k) for k in extra}
    os.environ.update(extra)
    try:
        yield
    finally:
        for k, prev in saved.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev


def _resolve_machine_name(args: argparse.Namespace, tmp_path: Path) -> None:
    if args.machine_name is None:
        return
    if args.machine_name == ".host":
        need(not args.shape, "a run on this host has no shape: give --shape ''")
        return
    if args.qemu is None:
        args.qemu = resolve_qemu_exe(args.machine_name)
    if args.host is None and args.workload != "kvcache":
        host_dir = tmp_path / "host"
        capture_machine(host_dir)
        args.host = host_dir


def _discover_unit_paths(
    args: argparse.Namespace, unit_dir: Path, unit_run: UnitRun, tmp_path: Path
) -> None:
    cgroup_dir = tmp_path / "cgroup"
    cgroup_dir.mkdir(parents=True, exist_ok=True)
    for name, content in unit_run.cgroup.items():
        (cgroup_dir / name).write_text(content, encoding="utf-8")
    unit_line = tmp_path / "unit"
    unit_line.write_text(
        f"{unit_run.exec_start}\n" if unit_run.exec_start else "", encoding="utf-8"
    )
    stderr_file = tmp_path / "stderr"
    stderr_file.write_text(unit_run.stderr, encoding="utf-8")

    args.resources = args.resources or cgroup_dir
    args.line = args.line or unit_line
    args.output_file = args.output_file or [stderr_file]
    args.machine = args.machine or (unit_dir / "machine")
    if (
        args.device is None
        and args.device_dir is None
        and (unit_dir / "device").is_dir()
    ):
        args.device_dir = unit_dir / "device"
    ctrl = unit_dir / "device/controller"
    if args.controller is None and ctrl.is_file() and ctrl.stat().st_size > 0:
        args.controller = ctrl
    if args.monitors is None and (unit_dir / "monitors").is_dir():
        args.monitors = unit_dir / "monitors"
    if args.server is None and (unit_dir / "server").is_dir():
        args.server = unit_dir / "server"


def _apply_workload(args: argparse.Namespace, unit_dir: Path) -> list[Json]:
    if args.workload is None:
        return []
    wdata = parse_workload(
        args.workload, unit_dir, label=args.label or "", job=args.job
    )
    if not args.command and wdata.command:
        args.command = wdata.command
    if args.started is None and wdata.started:
        args.started = wdata.started
    if args.seconds is None and wdata.seconds is not None:
        args.seconds = wdata.seconds
    if wdata.job_override is not None:
        args.job = wdata.job_override
    return wdata.metrics


def _prepare_unit(
    args: argparse.Namespace, tmp_path: Path
) -> tuple[list[Json], dict[str, str]]:
    """Populate args from --unit, --workload, and --machine-name."""
    _resolve_machine_name(args, tmp_path)
    if args.unit is None:
        return [], {}
    unit_dir: Path = args.unit
    need(unit_dir.is_dir(), f"{unit_dir} does not exist")
    unit_env = read_environment_file(unit_dir / "environment")
    filename = unit_env.get("FILENAME", "") if args.workload == "fio" else ""
    unit_run = unpack_unit(unit_dir, filename=filename)

    release_file = args.config.parent / "include/config/kernel.release"
    if release_file.is_file():
        release = release_file.read_text("utf-8", errors="replace").strip()
        need(
            unit_run.kernel == release,
            f"the run in {unit_dir} was on the kernel "
            f"{unit_run.kernel or 'of no unit'}, not {release}",
        )
    need(unit_run.exit_status is not None, f"the command did not run in {unit_dir}")
    if args.exit is None and unit_run.exit_status is not None:
        args.exit = unit_run.exit_status

    _discover_unit_paths(args, unit_dir, unit_run, tmp_path)
    extra_metrics = _apply_workload(args, unit_dir)
    if args.started is None:
        args.started = unit_run.started
    if args.seconds is None:
        args.seconds = unit_run.seconds
    return extra_metrics, unit_env


def _resolve_device_output(args: argparse.Namespace, machine: Json) -> str:
    output_rel: str = args.output
    device_obj: Json | None = None
    if args.device:
        device_obj = device_in(args.device)
    elif args.device_dir:
        need(args.device_dir.is_dir(), f"{args.device_dir} does not exist")
        smart_before: Path | None = None
        if args.monitors and (args.monitors / "smart-log.before.json").is_file():
            smart_before = args.monitors / "smart-log.before.json"
        device_obj = validate_device(
            args.device_dir,
            device_from_dir(
                args.device_dir,
                smart_before=smart_before,
                specs_file=args.device_specs,
            ),
        )
    if device_obj is not None:
        machine["device"] = device_obj
        slug = device_slug(device_obj["model"])
        if "{/device}" in output_rel:
            output_rel = output_rel.replace("{/device}", f"/{slug}")
        elif "{device}" in output_rel:
            output_rel = output_rel.replace("{device}", slug)
        named = Path(output_rel).parent.name
        why = f"--output {output_rel} lies under {named}, and the device is {slug}"
        need(named == slug, why)
    elif "{/device}" in output_rel:
        output_rel = output_rel.replace("{/device}", "")
    elif "{device}" in output_rel:
        output_rel = output_rel.replace("{device}", "file")
    return output_rel


def file_sample(args: argparse.Namespace) -> None:
    """File the run the options name, or raise why it leaves no record."""
    with tempfile.TemporaryDirectory(prefix="krecord-sample-") as tmp:
        extra_metrics, unit_env = _prepare_unit(args, Path(tmp))
        with with_env(unit_env):
            _file_sample_resolved(args, extra_metrics)


def _file_sample_resolved(
    args: argparse.Namespace, extra_metrics: Sequence[Json]
) -> None:
    """File a fully resolved sample invocation."""
    lab, top, commit = filed_from()
    config: Path = args.config
    job: Path | None = args.job
    need(config.is_file(), f"{config} does not exist")
    need(job is None or job.is_file(), f"{job} does not exist")
    need(
        args.command and args.machine is not None,
        "--command and --machine are required",
    )
    need(
        args.exit is not None and args.started is not None and args.seconds is not None,
        "--exit, --started, and --seconds are required",
    )
    exit_code = cast("int", args.exit)
    seconds = cast("float", args.seconds)
    started = cast("str", args.started)
    machine_dir = cast("Path", args.machine)
    need(
        exit_code >= 0 and math.isfinite(seconds) and seconds >= 0,
        "--exit and --seconds are not negative",
    )
    try:
        datetime.strptime(started, STARTED)  # noqa: DTZ007
    except ValueError:
        why = f"--started {started} is no time in UTC, as 2026-11-18T12:00:00Z"
        raise NoRecordError(why) from None
    who = made_by(args, lab)
    settings = config.read_bytes()
    subject, name = placed(None, commit, args.project)
    directory = commit_under(args.records / args.project, name)
    first = Path(args.command.partition(" ")[0]).name
    need(first, "the command is empty")
    tools = tools_for(args, first)
    tools += [qemu_of(args.qemu)] if args.qemu else []
    entry: Json = {
        "tools": tools,
        "command": args.command,
        "env": env_of(args, first),
        "build": built(config, settings, str(configuration_of(args))),
        "config": digest_of(settings),
        "status": "fail" if exit_code else "pass",
        "exit": exit_code,
    }
    entry |= {"job": digest_of(job.read_bytes())} if job else {}
    entry |= {"shape": shape_of(args.shape)} if args.shape else {}
    printed = printed_in(args.output_file)
    if any(printed):
        entry["output"] = output_of(printed, top)
    counted = counted_in(args, extra_metrics=extra_metrics)
    machine = machine_of(machine_dir) | {"virtual": args.qemu is not None}
    output_rel = _resolve_device_output(args, machine)
    invocation = {**who, "started": started, "seconds": seconds}
    if args.line and args.line.is_file() and (line := line_of(args.line.read_text())):
        invocation["line"] = line
    invocation |= {"job_url": args.job_url} if args.job_url else {}
    invocation |= resources_in(args.resources) | resources_in(args.server, "server")
    invocation |= counted | (
        {"host": machine_of(args.host) | {"virtual": False}} if args.host else {}
    )
    entry["invocations"] = [invocation | {"machine": machine}]
    filed = directory / output_rel
    need(
        not recorded(filed, subject, entry),
        f"{filed} holds the run already",
        FiledAlreadyError,
    )
    keep_files(directory, settings, job)
    write(filed, merged(filed, subject, entry))
    write_base(directory, subject["commit"], name)
    touch(args.records)


def main(argv: Sequence[str] | None = None) -> int:
    parser = parser_of(__doc__, "sample")
    add_tree(parser)
    parser.add_argument("--command")
    parser.add_argument("--output", required=True, metavar="NAME")
    add_producer(parser)
    # A run names the build of the kernel it ran on.
    add_build(parser, required=True)
    # Unit-based ingestion: unpack tasks/systemd/run output and parse workload metrics.
    parser.add_argument("--unit", type=Path, metavar="DIR")
    parser.add_argument("--workload", choices=WORKLOADS, metavar="NAME")
    parser.add_argument("--label", metavar="NAME")
    parser.add_argument("--machine-name", metavar="NAME")
    parser.add_argument("--propagate-exit", action="store_true")
    # What krecord run reads of its unit, and of the host it runs on.
    parser.add_argument("--exit", type=int, metavar="STATUS")
    parser.add_argument("--started", metavar="TIME")
    parser.add_argument("--seconds", type=float, metavar="SECONDS")
    parser.add_argument("--machine", type=Path, metavar="DIR")
    parser.add_argument("--host", type=Path, metavar="DIR")
    parser.add_argument("--install", type=Path, metavar="DIR")
    parser.add_argument("--qemu", type=Path, metavar="FILE")
    parser.add_argument("--env", action="append", default=[], metavar="VAR")
    parser.add_argument(
        "--output-file", type=Path, action="append", default=[], metavar="FILE"
    )
    parser.add_argument("--line", type=Path, metavar="FILE")
    parser.add_argument("--metrics", type=Path, metavar="FILE")
    parser.add_argument("--histograms", type=Path, metavar="FILE")
    parser.add_argument("--monitors", type=Path, metavar="DIR")
    parser.add_argument("--controller", type=Path, metavar="FILE")
    parser.add_argument("--job", type=Path, metavar="FILE")
    parser.add_argument("--job-url", metavar="URL")
    parser.add_argument("--shape", metavar="HEX")
    dev_group = parser.add_mutually_exclusive_group()
    dev_group.add_argument("--device", type=Path, metavar="FILE")
    dev_group.add_argument("--device-dir", type=Path, metavar="DIR")
    parser.add_argument("--device-specs", type=Path, metavar="FILE")
    parser.add_argument("--resources", type=Path, metavar="DIR")
    parser.add_argument("--server", type=Path, metavar="DIR")
    args = parser.parse_args(argv)
    if args.workload and not args.unit:
        parser.error("--workload requires --unit")
    if not args.unit:
        for flag in ("command", "exit", "started", "seconds", "machine"):
            if getattr(args, flag) is None:
                parser.error(f"--{flag} is required without --unit")
        if not args.install and not (args.machine / CAPTURED).is_file():
            parser.error(f"--install is required: --machine holds no {CAPTURED}")
    rc = exit_of(lambda: file_sample(args), fails=True)
    if rc == 0 and args.propagate_exit and args.exit:
        return int(args.exit)
    return rc
