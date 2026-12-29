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
import json
import math
import re
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import cast

from blktests import shape_of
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


def counted_in(args: argparse.Namespace) -> Json:
    """Return the metrics and the histograms of the files and monitors directory."""
    metrics: list[Json] = metrics_in(args.metrics) if args.metrics else []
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


def file_sample(args: argparse.Namespace) -> None:
    """File the run the options name, or raise why it leaves no record."""
    lab, top, commit = filed_from()
    config: Path = args.config
    job: Path | None = args.job
    need(config.is_file(), f"{config} does not exist")
    need(job is None or job.is_file(), f"{job} does not exist")
    need(min(args.exit, args.seconds) >= 0, "--exit and --seconds are not negative")
    try:
        datetime.strptime(args.started, STARTED)  # noqa: DTZ007
    except ValueError:
        why = f"--started {args.started} is no time in UTC, as 2026-11-18T12:00:00Z"
        raise NoRecordError(why) from None
    who = made_by(args, lab)
    settings = config.read_bytes()
    subject, name = placed(None, commit, args.project)
    directory = commit_under(args.records / args.project, name)
    # A tool in the tree is named without its directory (README.md, "Tools").
    first = Path(args.command.partition(" ")[0]).name
    need(first, "the command is empty")
    tools = tools_for(args, first)
    tools += [qemu_of(args.qemu)] if args.qemu else []
    entry: Json = {"tools": tools, "command": args.command}
    entry |= {"env": env_of(args, first)}
    entry |= {"build": built(config, settings, str(configuration_of(args)))}
    entry |= {"config": digest_of(settings)}
    entry |= {"job": digest_of(job.read_bytes())} if job else {}
    entry |= {"shape": shape_of(args.shape)} if args.shape else {}
    entry |= {"status": "fail" if args.exit else "pass", "exit": args.exit}
    printed = printed_in(args.output_file)
    if any(printed):
        entry["output"] = output_of(printed, top)
    counted = counted_in(args)
    output_rel = args.output
    machine = machine_of(args.machine) | {"virtual": args.qemu is not None}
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
        if "{device}" in output_rel:
            output_rel = output_rel.replace("{device}", slug)
        named = Path(output_rel).parent.name
        why = f"--output {output_rel} lies under {named}, and the device is {slug}"
        need(named == slug, why)
    elif "{device}" in output_rel:
        output_rel = output_rel.replace("{device}", "file")
    invocation = {**who, "started": args.started, "seconds": args.seconds}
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
    parser.add_argument("--command", required=True)
    parser.add_argument("--output", required=True, metavar="NAME")
    add_producer(parser)
    # A run names the build of the kernel it ran on.
    add_build(parser, required=True)
    # What krecord run reads of its unit, and of the host it runs on.
    parser.add_argument("--exit", type=int, required=True, metavar="STATUS")
    parser.add_argument("--started", required=True, metavar="TIME")
    parser.add_argument("--seconds", type=float, required=True, metavar="SECONDS")
    parser.add_argument("--machine", type=Path, required=True, metavar="DIR")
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
    if not args.install and not (args.machine / CAPTURED).is_file():
        parser.error(f"--install is required: --machine holds no {CAPTURED}")
    return exit_of(lambda: file_sample(args), fails=True)
