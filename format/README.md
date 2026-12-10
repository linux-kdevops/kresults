<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->

# Record format

This is version 1 of the format of the records ([CHANGES.md]), which
this repository keeps on its `records` branch. Any producer may write
them: a CI system, or a developer's own scripts.
[record.schema.json], [series.schema.json], [posted.schema.json] and
[objects.schema.json] define each field.

## Record fields

A record is what tools reported on one subject: a commit of a project,
a file, object or test in it, or a series by its Message-ID. It holds
one entry per distinct run. An entry is the tools with their versions
and builds, the command, its environment, `.config` and job file, the
build it ran in, and what the run reported: the verdict, the exit status
and the output. A run equal to an entry in all of these is added to its
`invocations`, and any difference makes a new entry. Two entries that
differ only in what they reported are a flaky test or tool. A record
holds the runs of its subject in every build of the commit, each build
its own entries.

The producer that ran a command is not part of the entry. An invocation
names it, with the lab, the run, the time and the machine.

`subject` names the project and the whole commit, then what narrows it:

- `file`, a file, an object or a name, as the command names it, for a
  tool that worked on it alone;
- `test`, a test as its suite names it, such as `generic/001`;
- `range`, `BASE..COMMIT` with both whole, for a tool that read the
  commits as patches.

The subject of a series is the project and its `message_id`.

sparse on `init/main.o` of a series, run by two labs with the same
sparse, built two ways:

```json
{
  "schema": 1,
  "subject": {"project": "linux", "commit": "1da4e6e1d71d…",
              "file": "init/main.o"},
  "entries": [
    {
      "tools": [
        {"name": "sparse", "version": "0.6.4",
         "build": "/nix/store/…-sparse-0.6.4"},
        {"name": "clang", "version": "21.1.8",
         "build": "/nix/store/…-clang-21.1.8"}
      ],
      "command": "make -s C=2 CF=-Wsparse-error init/main.o",
      "env": {"ARCH": "x86_64", "LLVM": "1"},
      "build": {"configuration": ["tinyconfig"],
                "arch": "x86_64", "compiler": "clang"},
      "config": "sha256:1b15d805…",
      "status": "fail", "exit": 2,
      "output": "init/main.c:15:2: warning: …",
      "invocations": [
        {"producer": {"name": "kdevops-ng", "version": "5c2e9a41d0b7…"},
         "origin": "lab-a", "run": "1042",
         "started": "2026-11-10T09:12:03Z", "seconds": 3,
         "machine": {"arch": "x86_64", "cpu": "AMD Ryzen 9 7950X",
                     "cpus": 32, "memory": 134217728000}}
      ]
    },
    {
      "tools": [
        {"name": "sparse", "version": "0.6.4", "build": "v0.6.4"},
        {"name": "clang", "version": "21.1.8", "build": "llvmorg-21.1.8"}
      ],
      "command": "make -s C=2 CF=-Wsparse-error init/main.o",
      "env": {"ARCH": "x86_64", "LLVM": "1"},
      "build": {"configuration": ["tinyconfig"],
                "arch": "x86_64", "compiler": "clang"},
      "config": "sha256:1b15d805…",
      "status": "fail", "exit": 2,
      "output": "init/main.c:15:2: warning: …",
      "invocations": [
        {"producer": {"name": "other-ci", "version": "4.2"},
         "origin": "lab-b", "…": "…"}
      ]
    }
  ]
}
```

A producer adds a run to the entry it equals, or adds an entry, and
writes the file whole. One whose push is refused fetches, adds its runs
to the records as they now stand, and pushes again. An entry of a series
is set against the entry of its base with the same build, command and
environment, and a benchmark's entry with the same `job` and `shape` as
well. Their tools may differ: of several such entries of the base, the
one with the series' tools comes first, then the one that shares the
most of them, then the latest. A reader says when their `.config` or
their tools differ.

A run filed can stand for one that would repeat it: on the same commit,
under a `.config` of the same SHA-256, with the same tools of the same
builds, and with a verdict, as an `error` has none. A run of a whole
blktests group must also have the same `shape` (below). A tree with
uncommitted changes is never one filed before. `krecord find` and
`krecord blktests --find` say whether the records hold such a run. A
search for a suite's whole run is asked before the machine under test
runs, and names the suite and the QEMU alone: a run with both stands for
it, whatever other tools its machine captured (below).

## Tools

`tools` lists the tool the command runs first, then each tool whose
version changes what it reports: the compiler under sparse, the
filesystem's utilities under fstests, the QEMU the machine under test
runs on under blktests. `version` is the version the tool prints of
itself, as `sparse --version` does, and is empty for a tool that prints
none. A patched tool prints the version it was patched from, so `build`
names the exact build, as one of:

- a Nix store path, `/nix/store/<hash>-sparse-0.6.4`;
- `git describe` of the source it was built from,
  `v0.6.4-12-g0123456789ab`, which a tool outside the store and the
  packages prints as its version;
- a distribution's package and its version, `debian:sparse 0.6.4-4`;
- `tree` for a tool in the tree under test, such as
  `scripts/checkpatch.pl`, which is built from the subject's commit.

Two runs whose builds differ are two entries, even when their versions
agree.

A tool is named as the machine that ran the command had it as the run
started. A run on a machine under test is filed from another host, and
later, so the producer captures the tools on the machine in a file
`tools`, among the machine's facts. Each line is one tool, in four fields
with a tab between them: `NAME<TAB>BUILD<TAB>URL<TAB>PRINTED`. `BUILD` is
the tool's `build` as above, `URL` its `url` or nothing, and `PRINTED`
the first line the tool printed of its version, or nothing for a tool
that prints none, which `version` is read from. `krecord sample` names
the tools of that file in its order, the command's tool first. The
readers of a suite's results name them after the suite, and before the
QEMU. `krecord lore --tools FILE` names the file's lorefetch. None of
them looks up on its own `PATH` a tool the file names.

A tool built from a public tree may have `url`, where the source its
`build` names can be read, as
`https://github.com/linux-blktests/blktests/commit/79c32fb31b7b`. A tool
with none has no `url`.

## Command and environment

`command` is the command as a developer runs it at the top of the tree,
its paths relative to it: `make -s C=2 CF=-Wsparse-error init/main.o`.
It leaves out the options that only place files, such as make's `-C`
and `O=`, and the variables in `env`. It is not the full command line: an
invocation's `line` is. A test's `command` is the command that runs the
test alone, `check block/001`, where its suite ran it in a group. Where
the command read a range of commits,
it names the range whole, as `git rev-parse` resolves its ends: the same
commits, wherever `HEAD` has moved. One that takes one end of the range
by itself names that commit whole too, as `scripts/check-uapi.sh -b
HEAD -p BASE` names the base. `env` holds each environment
variable that changes what the command reports, as it was set. Running
`command` with `env`'s variables, at the top of a tree at the same
commit and build, repeats the run.

`env` lists at least these, each when set and not empty:

- the variables [commands.json] lists under the project's `env` for the
  command's tool, as `ARCH` and `LLVM` for make in a kernel tree;
- fstests: each variable of the section that `check -s` runs, as its
  configuration file sets it;
- blktests: `TEST_DEVS`, the device the test ran on, `/dev/nvme0n1`,
  and none for a test that makes its own device.

`build` is the build the command ran in (below), and `config` is
`sha256:` and the SHA-256 of the `.config` it ran under, both absent for
a command that reads no build. A profile's fragments can change under
the same name, so two runs of one build may differ in `config`, and then
they are two entries. The commit keeps each `.config` an entry names
(below), and one may be missing ([CHANGES.md]). A command that only
prepares the `.config`, such as copying a defconfig or editing it with
`scripts/config`, prints nothing and leaves no record: the `.config` it
made is the `config` of the command that runs next.

`job` is `sha256:` and the SHA-256 of the job file a benchmark ran, as
`fio` takes one, absent for a command that takes none. A job changed
under the same name measures something else, so its runs are another
entry. The commit keeps each job file an entry names (below).

A benchmark's entry may have `shape`, as the run of a whole group has it
(below): `sha256:` and the SHA-256 of what makes the machine under test.
Two runs on machines made of different files, as with and without a
drop-in of QEMU, are two entries, and not samples of one. An entry of a
run on real hardware, which no files make, has none.

## Verdicts

- `pass`: the command exited 0, or the test passed.
- `fail`: the code failed: the command exited non-zero, the test failed,
  or the machine under test crashed or hung during the test.
- `skip`: the test or the check did not run, with the reason as its
  output. A test run only to check its requirements leaves no record.
- `error`: the tool did not finish for a cause outside the code under
  test, such as the machine that ran the tool or the tool itself
  failing. A comparison counts it neither introduced nor fixed.

`exit` is the command's exit status, and a test's `exit` is 1 when it
failed, else 0: a suite reports a verdict for a test and no exit status,
so the site shows a test's verdict alone. A `pass` has an exit status
of 0. A `fail` may have one too, for a tool that exits 0 whatever it
finds, where the producer reads the verdict from what the tool printed.
A `skip` always has its reason as `output`. A check that did not run is a
`skip` whatever its exit status: its producer gives the line the tool
prints where it did none of its work, as make's of a target the tree
lacks, and that line alone is the output. blktests writes no reason to a
test's result, only to its standard output: a test that it did not run
is a `skip` when the run kept what `check` printed, and leaves no record
otherwise. A group that it did not run is one `skip`, of the group: its
command is `check block`, and it started when `check` last wrote that
output. A test that the machine under test crashed or hung in leaves no
result: its `fail` holds the console from the line blktests wrote to the
kernel log as the test started, and it started at the date that line
gives. Its invocation names the console's line that first shows the
crash, as `crash`, and has no `seconds`: the verdict and the output then
come from the console, and a reader is told so. A run stopped on
purpose, as when its producer cancels it, leaves nothing.

The run of a whole group, once `check` exited, is one more record of the
group, `blktests/block.json`, with the command `check block`. Its entry
is of one run of `check`, as the service manager of the machine under
test shows it once the unit ends: `exit` is `check`'s own exit status, 1
where a test failed, and its invocation has the full command line as
`line`, the start time the manager stamped, and the `seconds` to its
stop. A unit that runs `check` twice leaves two. Nothing of it is worked
out from the tests' records but `tests`, how many runs of tests the
producer filed of the group, a test on each device and under each
condition one, since the first test whose result the run holds: a run
that the machine under test cut, by a crash or a stop, and that a later
run resumed counts the tests of both, by the same producer, whatever its
version, in the same lab and on the same machine. `shape` is `sha256:`
and the SHA-256 of what makes the machine under test, as its producer
hashes the files that make it before the machine starts. Two runs of one
shape ran on the same machine. A producer that gives no shape files no
run of a group, and nor does a unit that keeps no account of how `check`
ran.

A `skip` may have `expected`, the producer's verdict on it from its list
of the skips its machines make: `true` where the list names the test
where it ran, `false` where the producer gave a list that does not. A
skip has none where the producer gave no list, and no other verdict has
one. The list names a skip as the record's path does, as blktests' device
and condition and the test, and not by its reason: a reason can name a
kernel device, `/dev/nvme0n2`, that another boot names otherwise. A skip
judged otherwise is another entry, as any difference makes one.

A benchmark's verdict says whether it ran to the end, and never whether
its numbers are good: they are the `metrics` of its invocations (below).

## Output

`output` holds the errors and warnings the tool printed: what it wrote
to standard error, and to standard output for a tool that reports
there, such as `checkpatch.pl`. For a test it is what the suite
reported of it: its failure, standard error and kernel log, or why it
skipped. Nothing parses it, so a run keeps progress out with the tool's
own options, as `make -s` does. `output` is absent when the tool printed
nothing. A benchmark's output is its errors alone: a number there would
make each run an entry of its own.

Two outputs are the same when they hold the same lines, each as many
times, in any order, once every line has lost what moves from one run to
the next: a kernel log's time stamp, `[ 6405.509403]`, a code address,
`0x` and six or more hexadecimal digits, and the time `diff` prints after
a file's name. `make --jobs` prints two errors in either order, and they
are one output. `output` keeps what the first run printed. A reader that
sets a series against its base matches lines the same way, and drops a
file's line and column as well, since a series moves code.

The records may be public. `output`, `command` and `env`:

- give paths in the tree relative to it, and leave out the absolute
  paths of the build directory and of the producer;
- write the home directory as `~`;
- name no host.

## Invocations

Each invocation carries every field:

- `producer`: the name and version of what ran the command;
- `origin`: the lab, by the name it records under, in lowercase
  letters, digits and `-`;
- `run`: the producer's name for the run, such as its run id;
- `started`: when the command started, in UTC, `2026-11-10T09:12:03Z`;
- `line`: the full command line the service manager ran, as it shows it
  for the unit, with the host's paths as an output has them. The entry's
  `command` is how a developer runs the same, and `line` is the command
  line that ran, with every flag its producer gave. Absent where no
  service manager kept it;
- `job_url`: the address of the job file the run read, at the commit of
  the producer's tree that ran it, so that a reader opens the file the
  entry's `job` hashes. Absent where no public remote holds that commit;
- `seconds`: how long it ran, as the tool or the service manager that
  ran it gives it, absent where neither does: a test that did not run
  has none;
- `machine`: what it ran on, never its name: `arch` as `uname --machine`
  gives it, `cpu` as lscpu's Model name, `cpus` as nproc counts them,
  and `memory` in bytes. For a test, the machine under test. A machine
  with cores of several models names each once, with `, ` between them.

A `machine` may also say more of its CPUs, each where the machine gives
it:

- `caches`: each level as lscpu names it, `L1d`, `L1i`, `L2` and `L3`,
  with the `size` of its caches together in bytes and how many
  `instances` it has, as lscpu sums them over the machine;
- `numa_nodes`: lscpu's count of NUMA nodes;
- `smt`: whether a core runs more than one thread;
- `governor`: the cpufreq governor of the CPUs as the run started, each
  one once with `, ` between them. A guest has none.

A `machine` whose producer kept what `nvidia-smi --query --xml-format`
printed, as the file `nvidia-smi` beside its other facts, names its
GPUs in `gpu`:

- `model`: the product name of the GPUs, each one once with `, `
  between them;
- `count`: how many GPUs it has;
- `driver`: the version of their driver;
- `cuda`: the newest CUDA release that driver takes, where nvidia-smi
  says it.

A `machine` whose producer kept its `/etc/os-release`, as the file
`os-release` beside its other facts, names its distribution in `os`:

- `id`: the file's `ID`, as `debian`;
- `version`: its `VERSION_ID`, as `13`, left out where the file has
  none, as that of a rolling release.

A `machine` whose producer kept its `/proc/cmdline`, as the file
`cmdline`, has the kernel command line in `cmdline`: the words of the
file with one space between them. The records are published, so a word
that names the machine, or one installation or device apart from
another, is left out:

- one that starts with `BOOT_IMAGE=`, whose path names the kernel's
  version, which the record has, and on some systems a UUID;
- one that starts with `hostname=` or `systemd.hostname=`;
- one that holds `UUID=`, `LABEL=` or `/dev/disk/by-`, as a
  `root=PARTUUID=` and a `resume=/dev/disk/by-uuid/` do.

Words in double quotes are one word, as the kernel reads them. A device
by the kernel's name stays, as `root=/dev/nvme0n1p2`: it holds no serial
number. A command line with no word left is not recorded.

A `machine` whose `/proc/meminfo` has a nonzero `SwapTotal` records that
configured swap size in bytes as `swap`. Where its producer kept a
`memory` file of `key=value` lines beside its other facts, `machine`
also records:

- `page_size`: the kernel's base page size in bytes (`getconf PAGESIZE`);
- `mm`: how the kernel's memory management was configured as the run
  started, with any group absent on that kernel left out:
  - `thp`: `enabled`, `defrag`, `shmem_enabled` (the bracketed choice of
    each sysfs file under `/sys/kernel/mm/transparent_hugepage`),
    `use_zero_page`, `shrink_underused`, `hpage_pmd_size`, `khugepaged`
    (its configuration knobs, without its scan or collapse counters),
    and `sizes` (each `hugepages-<size>kB` directory's `enabled` and
    `shmem_enabled` where present);
  - `hugetlb`: each `hugepages-<size>kB` pool under
    `/sys/kernel/mm/hugepages`, with `nr_hugepages` and
    `nr_overcommit_hugepages`;
  - `lru_gen`: `enabled` and `min_ttl_ms` from `/sys/kernel/mm/lru_gen`;
  - `zswap`: `enabled`, `compressor`, `max_pool_percent` and
    `shrinker_enabled` from `/sys/module/zswap/parameters`;
  - `ksm`: `run` and `merge_across_nodes` from `/sys/kernel/mm/ksm`;
  - `numa`: `balancing` (`/proc/sys/kernel/numa_balancing`),
    `demotion_enabled` (`/sys/kernel/mm/numa/demotion_enabled`) and, on
    a machine of two or more nodes, `distances`
    (`/sys/devices/system/node/node*/distance`);
  - `swap`: `vma_ra_enabled` (`/sys/kernel/mm/swap/vma_ra_enabled`) and
    `page_cluster` (`/proc/sys/vm/page-cluster`);
  - `vm`: the virtual memory sysctls of `/proc/sys/vm` (`swappiness`,
    `vfs_cache_pressure`, `min_free_kbytes`, `watermark_scale_factor`,
    `dirty_ratio`, `dirty_background_ratio`, `dirty_bytes`,
    `dirty_background_bytes`, `dirty_expire_centisecs`,
    `dirty_writeback_centisecs`, `overcommit_memory`,
    `overcommit_ratio`, `max_map_count` and `zone_reclaim_mode`).

A `machine` may also say whether it is `virtual`, a guest of a
hypervisor: `true` or `false`, and absent where the producer does not
say. `krecord sample` writes `true` for a run given the QEMU the machine
ran on, and `false` for any other.

The `machine` of a benchmark's run may carry `device`, the device under
test, as the producer read it on the machine:

```json
{"model": "QEMU NVMe Ctrl", "firmware": "11.1.3", "transport": "pcie",
 "size": 1073741824,
 "queue": {"logical_block_size": "4096",
           "atomic_write_max_bytes": "65536",
           "scheduler": "[none] mq-deadline"},
 "nvme": {"nsfeat": 118, "nawun": 15, "awupf": 15, "mdts": 7},
 "smart": {"critical_warning": 0, "percent_used": 3,
           "data_units_written": 81234567},
 "filesystem": {"type": "ext4", "options": ["rw", "noatime"]}}
```

- `model`: the model the device reports;
- `size`: its size in bytes;
- `firmware` and `transport`: its firmware revision, and how it is
  attached, as `pcie`, each where known;
- `queue`: the attributes of the device's `queue/` directory in sysfs,
  each name with the string sysfs prints;
- `nvme`: fields of the NVMe Identify Controller and Identify Namespace
  structures that the block layer does not show, each by its name there,
  with its number or its text;
- `smart`: fields of the device's SMART / Health Information log as the
  producer read it before the run started, each by its name there, with
  its integer;
- `filesystem`: the file system the benchmark's files lay on, where it
  ran on a file system and not on the device itself: its `type`, as
  `ext4`, and its mount `options`, each as the kernel lists it and in
  the kernel's order.

A name in `queue`, `nvme` or `smart` is of lowercase letters, digits and
`_`. An integer of `smart` has no bound: the NVMe log counts data units
and commands in 128 bits, and a reader that keeps a JSON number as a
double has a count past 2^53 rounded. A device has no other field. The
records are published, so nothing that tells one device from another of
its model is recorded: no serial number, wwid, uuid, nguid or eui. The
producer assembles the object, as it extracts the metrics. `queue` is
what the kernel under test makes of the device, so a series may change
it, and `smart` changes with every run. Neither takes part in whether
two runs were on like machines; every other field of a `machine` does.

An invocation may also carry `resources`, the resource usage of the run,
as the kernel accounts for it in the cgroup of the command. Every figure
is a total or a peak over the whole run, and one the host cannot give is
left out:

- `cpu`: `seconds` of processor time, with `user_seconds` and
  `system_seconds` apart, and `stalled_seconds`, how long some process
  waited for a processor;
- `memory`: `peak` and `swap_peak` in bytes, `stalled_seconds` waiting
  for memory, `high_events` and `max_events`, the times the run met a
  limit, `oom_kills`, and `major_faults`, the pages read back from disk;
- `io`: `stalled_seconds` waiting for I/O, and `read_bytes`,
  `write_bytes`, `read_operations` and `write_operations` where the io
  controller is delegated to the user's service manager;
- `tasks`: the `peak` number of processes and threads.

`krecord` reads them as the command exits, from `cpu.stat`, the three
`pressure` files, `memory.peak`, `memory.swap.peak`, `memory.events`,
`memory.stat`, `pids.peak` and `io.stat`. Its own run is in the figures,
some tens of milliseconds. They take no part in whether two runs are
equal.

The `resources` of a blktests test are those of the scope `check` ran it
in, whose files `check` keeps beside the test's result, and those of a
group are the totals of its tests and the greatest of their peaks. The
`resources` of a benchmark are those of the unit that ran it on the
machine under test, from a copy of its cgroup's files, those named
above, that the producer made as the unit ended and gives `krecord
sample` as `--resources`.

A benchmark that ran against a server may carry `server` too: the same
figures for the server's unit, which is not the command's, from a copy
the producer made as the command ended, given as `--server`. The server
may have run before the command and may run after it, so its totals are
of the server's whole life until then.

An invocation of a test whose kernel log the producer read, as blktests'
from the console of the machine under test, carries `fingerprint`: the
kinds of warning the log held, from the test's start to the next test's,
sorted. A kind is a line of the kernel's, which stamps its time, that
warns, as a crash, a hang, a `WARNING:` or an error does, less its time
stamp and every number, so that two runs that warn alike have one kind:
`WARNING: CPU: # PID: # at block/blk-core.c:# f+#/#`. An empty list is a
log that warned of nothing, and an invocation without one had no log of
its own read: a skip writes no mark in the log, and two runs that
started in the same second share one. Like `seconds`, it takes no part in
whether two runs are equal: a run filed with its log and without it is
one entry.

An invocation of a test that timed out, on any commit, with `exit` 124,
and of a series' test that regressed against its base, also carries
`kmsg`, `sha256:` and the SHA-256 of that kernel log, which the commit
keeps as `kmsg/HEX.log`. The run is set against the entry of the base's
record of the same test that a page sets the series' entry against: one
that ran the same command and environment, under the same `.config`
first, then with the same tools. It regressed when it failed where that entry passed,
when it crashed the machine where that entry did not fail, when the
series' runs of its verdict are slower than that entry's runs by the
rule a page shows a run time slower by, on the same type of machine, or
when it warned of a kind that no run of that entry with a `fingerprint`
did. No other run keeps its log: a whole log is large, and only a
regression's is read. The records of the base are filed before the
records of the series, to be set against.

An invocation of a benchmark may carry `metrics`, the numbers that run
measured, each with:

- `name`: what was measured, as the producer names it, once in an
  invocation: `iops`, `clat_p99`;
- `value`: the number;
- `unit`: its unit, `ns` or `1/s`, and empty for a count;
- `better`: `higher` or `lower`, the way the value improves.

The producer takes them from what the tool wrote; the format parses no
tool's output. Like `seconds` and `resources`, they take no part in
whether two runs are equal, so each further run of a benchmark is one
more invocation of its entry and the entry holds the samples. Nothing
else keeps how they spread: a reader computes what it shows from them,
and sets samples against each other only where they are of like machines
(above).

An invocation may carry `histograms` too, the distributions that run
counted, as a monitor beside a benchmark counts the size of each I/O.
Each has:

- `name`: what was counted, as the producer names it, once in an
  invocation: `nvme_read_size`;
- `unit`: the unit of its buckets' bounds, `ns` or `B`, and empty for a
  plain number;
- `buckets`: at least one, each with `from`, the lowest value it counts,
  `to`, the value it ends before, and `count`, how many values it
  counted. A bucket without `to` counts the one value `from`, as an
  exact I/O size.

```json
{"name": "nvme_read_size", "unit": "B",
 "buckets": [{"from": 4096, "count": 70479594},
             {"from": 65536, "to": 131072, "count": 12}]}
```

Both bounds are integers, and `to` is greater than `from`. The buckets
ascend by `from` and none overlaps another: each starts after the start
of the bucket before it, and not before that bucket's `to`. A bucket
that counted nothing is not written, so a `count` is 1 or more. The
buckets need not be of one width, nor powers of two: the producer writes
the bounds its tool counted by. A histogram has no `better`, since a
distribution is read and not judged. Like `metrics`, histograms take no
part in whether two runs are equal. A reader adds the counts of two
runs' buckets where both bounds are the same.

Invocations are kept oldest first.

## Record paths

A record's path names its subject, and the subject names it whole.
Under a project lie its days and its releases. A day holds the series
posted on it, each with the commits it became, and the tips of branches
committed on it. A release holds the commits whose `series.json` lists
none:

```text
linux/                                   the project
├── 2026/09/29/                          a day, in UTC
│   └── v7.3-rc5-135-gc8c68c8ed043/      the tip of a branch, from no message
│       └── series.json
├── 2026/11/15/
│   └── <message-id>/                    a series
│       ├── series.json                  what its first message says
│       ├── b4/
│       │   ├── mbox.json                b4 mbox, or lorefetch
│       │   └── shazam.json              b4 shazam
│       └── v7.4-rc2-472-gc05380122469/  a commit the series became
│           ├── series.json              how it came, and its base
│           ├── config/HEX.config        each .config an entry names
│           ├── objects/HEX.json         what a .config compiles
│           ├── kmsg/HEX.log             the kernel log of a timeout or a regression
│           ├── job/HEX.job              each job file an entry names
│           ├── checkpatch.pl.json       a tool that reads no build
│           ├── make/
│           │   ├── htmldocs/filesystems.json
│           │   ├── tinyconfig.json      make tinyconfig
│           │   ├── all.json             make, of each build
│           │   ├── dir-pkg.json         make dir-pkg
│           │   └── checkstack.json
│           ├── clang-tidy/init/main.o.json
│           ├── sparse/init/main.o.json  make C=2 init/main.o
│           ├── blktests/nvme0n1/block/003.json
│           ├── fio/qemu-nvme-ctrl/atomic-merge.json
│           └── fstests/xfs_bs4k_ss512/generic/001.json
└── v7.4/                                a release
    └── v7.4-rc2-470-g7e1392a42ea2/      a base, of every series on it
        ├── series.json                  lists no commits
        ├── config/HEX.config
        └── make/all.json
qemu/                                    another project
└── v11.1.0/
    └── v11.1.0-rc2-13-g7a34f7b8794b/    a commit
        ├── series.json
        ├── configure.json               configure --target-list=LIST
        └── make/all.json                make, the build
```

- A commit is named as `git describe --tags --match 'v[0-9]*'
  --abbrev=12 --always --dirty` names it in a clone with the project's
  release tags. A tree with uncommitted changes is thus filed apart,
  under a name that ends in `-dirty`, and `subject.commit` is the commit
  the changes lie on. A tool that read a range of commits read no working
  tree: its record takes no `-dirty`, for the commits it read are the
  same whatever the tree wears.
- A series is named by the Message-ID of its first message, without
  `<>`: the message posted, or the first of a local mbox. It lies under
  the day of that message's `Date` in UTC, `YYYY/MM/DD`. Each commit it
  became lies in the series' directory, whatever date the commit's
  cover letter has: one series becomes several commits when it is
  applied again, on a newer base. A series that came from no message,
  such as a branch, lies under the day of its tip's committer date in
  UTC, as the tip's own directory. A Message-ID holds an `@`, and no
  commit's name does. A Message-ID that holds a `/` would be two
  directories, and its series is not recorded.
- In a series' directory, a directory that holds `series.json` is a
  commit directory, and any other is a tool directory, as `b4/` is: no
  record of a series is named `series.json` at the top of its tool's
  directory.
- A commit whose `series.json` lists no commits, a base or a commit run
  alone, lies under its release: the tag its name starts with, without an
  `-rcN` suffix. `v7.4-rc2-470-g7e1392a42ea2`, `v7.4` and
  `v7.4-12-g0123456789ab-dirty` lie under `v7.4/`,
  `v7.3.2-5-g0123456789ab` under `v7.3.2/`, and QEMU's
  `v11.1.0-rc2-13-g0123456789ab` under `v11.1.0/`. A name that is a hash
  alone lies under `untagged/`. A base is recorded once, there, and every
  series on it names it by `base_name`.
- A producer files a commit's records where its directory lies: in its
  series or under its day, and else in its release. A tip whose records
  were filed before its series was named moves there, as
  `krecord series` moves it.
- Under a project lie only years, as `2026`, releases, as `v7.4`, and
  `untagged`. Under a year lie only its months, `01` to `12`, under a
  month only its days, and under a day only its series and the tips of
  branches. No directory or file is a symbolic link.
- A writer writes each file under a hidden name beside it, a dot, its
  name and a suffix that ends in `.tmp`, and renames it when it is
  whole. A writer killed before the rename leaves the hidden file, which
  no record names: a repository of records ignores `.*.tmp`.
- A build is its configuration, kbuild's `ARCH` and the compiler, and
  an entry names it as `build`. The compiler is `clang` when `LLVM` is
  set and not empty, else `gcc`. A record's name may name the compiler of
  its build as well, as `W=1e`'s does; a producer reads it from the
  `.config`. The `ARCH` is the machine the kernel built for, which the
  `.config` names whatever the run set `ARCH` to: its header names the
  arch, and an arch that builds two word sizes has its symbols name the
  machine, as kbuild's `UTS_MACHINE` does. On x86, `CONFIG_X86_64=y`
  names `x86_64` and `CONFIG_X86_32=y` names `i386`, so a tinyconfig on
  an x86_64 host is `i386`. The configuration is the make target that
  wrote the `.config`, such as `tinyconfig`, or the profiles of fragments
  merged into it, a list in the order of `LC_ALL=C sort`. A profile is
  named after the `MAINTAINERS` entry whose code it configures: the
  entry's title in lower case, each run of other characters a hyphen,
  `block-layer` for BLOCK LAYER. A profile for no entry's code is named
  for what it configures, `fstests` for the guest fstests runs in. Where
  a build is named as text, as `krecord` takes it and a page's address
  names it, `+` joins its profiles: `block-layer+nvm-express-driver`,
  which `krecord` takes in any order, `nvm-express-driver+block-layer`.
  No profile's name holds a `+`, and the profiles joined are at most 255
  bytes.
- A record of a commit lies directly under it, whatever build its
  command ran in. `checkpatch.pl` reads the commits alone and no build,
  so one run serves every build.
  A tool that read a range of commits lies under its last commit, and a
  run on another range that ends there replaces the record: it holds the
  latest range checked alone.
- Directly under a commit, `config/HEX.config` is a `.config`, and
  `objects/HEX.json` what it compiles of a series (below), HEX the
  SHA-256 of the `.config`, as an entry's `config` names it. Two builds
  of one `.config`, under two configurations, share both files. No
  tool's directory under a commit is named `config` or `objects`.
  `kmsg/HEX.log` is the kernel log an invocation names as `kmsg`, HEX
  its SHA-256, and no tool's directory is named `kmsg` either.
  `job/HEX.job` is the job file an entry names as `job`, HEX its
  SHA-256, whatever name the file had where it ran, and no tool's
  directory is named `job`. A commit filed before job files were kept
  has none.
- An entry of QEMU names no build: configure run with another
  `--target-list` is another entry of `configure.json`.
- Under a commit or a series, a record is named for the tool
  that was run, as the tool names itself, then for what it was run on:
  - a make target under `make/`, `make/htmldocs/filesystems.json` for
    `make SPHINXDIRS=filesystems htmldocs`, and `make/all.json` for
    make with no target, whose default goal is `all`;
  - a checker that make runs on an object, with `C=2` or `W=`, or that
    a launcher in the tree runs, by the checker's name, since the target
    there is the object:
    `sparse/init/main.o.json`, `clang/init/main.o.json` under `W=1e`,
    `clang-tidy/init/main.o.json` from `run-clang-tools.py`;
  - a program or a script run directly by its own name:
    `checkpatch.pl.json`, `kernel-doc/init/main.c.json`; a program run
    with a subcommand by the program, then the subcommand,
    `b4/shazam.json`;
  - a test suite by its name, then what ran the test, the section of
    fstests and the device of blktests:
    `fstests/xfs_bs4k_ss512/generic/001.json`,
    `blktests/nvme0n1/block/003.json`, and
    `blktests/nodev/loop/001.json` for a test that makes its own device.
    blktests names the directory, and adds the condition a test ran
    under: `blktests/nvme0n1_tr_loop/nvme/035.json`. A group that did not
    run is named alone, `blktests/nvme0n1/block.json`, and a group's whole
    run is named alone under `blktests/`, `blktests/block.json`;
  - a benchmark by its tool, then the model of the device it ran on and
    its job file's name without the suffix:
    `fio/qemu-nvme-ctrl/atomic-merge.json` for `fio atomic-merge.fio` on
    a QEMU NVMe Ctrl. The model is in lower case, each run of characters
    other than `a` to `z` and `0` to `9` one `-`, with none at either
    end. A kernel's name for a device, `nvme0n1`, can change with a boot,
    and a link of `/dev/disk/by-id` holds the serial number. A benchmark
    of a server is named by the server's configuration and its preset,
    `kvcache-bench/lmcache/swebench-realistic.json`, with the model of
    the device between them where the configuration keeps its cache on
    one.

  The same tool run with other flags is another entry of the same
  record, as `checkpatch.pl` is with and without `--strict`.
- A directory or file name is at most 255 bytes, the limit of Linux
  filesystems.

## Known commands

[commands.json] lists, under `projects`, each project by the name of its
directory. A project has `env`, the variables to record for each tool,
and `commands`: each command a producer runs in its tree, with the name
of its record and what it `reads`: `build`, `commit` or `series`. In a
record's name, `*` stands for one name, or part of one, and `**` for a
path. `validate` holds a record to the commands of the project it lies
under and refuses one the list lacks, so a project and a command get
their lines there before a producer files a record.

A line may also give `argv`, the command as a record holds it, with `*`
standing for the same text as in the record's name: `make tinyconfig`
matches `make *config` and is filed as `make/tinyconfig.json`. `krecord`
names a record by it.

A command reads the `build` when it reads the `.config` or what the
build made, and the `commit` when it reads neither. kbuild's
`no-dot-config-targets` names the make targets that read no `.config`.
`checkstack` is one of them and still reads the build, since it reads
`vmlinux`. The same command may read otherwise in another project: make
reads the build in `linux` and the commit in `qemu`. A command that
reads the `series` took it by its Message-ID, and its record lies under
the series.

## Series files

Each commit that has a record holds `series.json`, which says how the
commit came and what its records are set against. A commit that came from
no message has one as well, with an empty `message_id`:

- `commit`: the commit, whole;
- `message_id`: the series it was applied from, in whose directory the
  commit's lies; empty for a commit that came from no message. The
  commits came from a thread when the subject of each is
  that of one of its patches, at the revision of the message that
  starts it; a thread left from another series names none;
- `lists`: the series' mailing lists, the addresses of its cover
  letter's To and Cc, or of its first patch's without one, that the
  base's `MAINTAINERS` names on an `L:` line, lowercased and sorted;
  empty for a commit that came from no message;
- `ref`: the ref the run was given, such as `xfs-fix`, `for-next` or
  `v7.3`; empty for a series taken by its Message-ID;
- `trees`: the public trees with a branch that holds the commit, the
  first one to link it to; empty for a local branch;
- `base`, `base_name` and `base_trees`: the commit the series starts
  from, the name of the directory its records lie under in its release,
  and the public trees with a branch that holds it;
- `commits`: the commits the base lacks, oldest first, each with its
  subject, author and last `Link:` trailer. A `series.json` that lists
  none is that of a base;
- `cover`, only of a series with a cover letter: the letter as
  `b4 prep` keeps it, in a first commit that changes no file and that
  `commits` leaves out. It holds the commit's `subject`, `author` and
  author `date`, the `change_id` and `revision` of b4's tracking block,
  and the `text`: the message between the subject and the tracking
  block, without the lines that start with `#`. A series applied from a
  mailing list with no such commit takes it from the message it was
  posted as, when its subject counts it as patch 0, `[PATCH v2 0/5]`:
  the subject without its prefixes, the `From` and the `Date`, the
  `revision` of the prefix, and the body up to the `---` line above
  b4's `base-commit:` and `change-id:` lines, or up to the signature.
  It may hold `prefixes`, the prefixes the series is posted with other
  than `PATCH`, its revision and its count, as `["RFC"]`, each once: of
  a cover commit, those of the tracking block's `prefixes`, then those
  in brackets before its subject, as `b4 send` joins them; of a
  message, those of its subject. A letter with none has no `prefixes`;
- `sources`, `docs` and `added`: the C files and headers the commits
  change, the directories of Documentation with an `index.rst` they
  change, and the files they add.

For each `.config` a series was built with, `objects/HEX.json` holds the
objects it compiles from the series' C files, and the C files outside
`tools/`, `scripts/` and `Documentation/` it does not compile. It names
its commit, and its `.config` as an entry's `config` does, and no build:
the `.config` alone decides what compiles. No tool prints these lists:
the producer reads them from the `.cmd` file kbuild writes for each
object.

A series' own records lie under its Message-ID: `b4/mbox.json` for
fetching the thread posted, and `b4/shazam.json` for applying the
series, its output what b4 printed. A series that does not apply has
these records alone.

Beside them lies the series' own `series.json`, which belongs to no commit:
what the message of that Message-ID says of the series
([posted.schema.json]). A reader takes the series' subject, author and
date from it. The thread is no part of the records: its mails stay on
the list, where the Message-ID finds them. The file holds:

- `message_id`: the Message-ID, as the directory has it;
- `subject`: the message's subject, whole, with its prefixes, as
  `[PATCH v2 0/5]`, and its blanks single;
- `author` and `date`: its `From`, as `Name <address>`, and its `Date`,
  in UTC;
- `revision`: the `vN` of the prefixes, and 1 without one;
- `patches`: how many patches the series has, the `M` of the prefixes'
  `N/M`, and 1 without one;
- `change_id` and `text`: as a commit's `cover` has them of a message
  (above), the text empty for a series whose first message is a patch.

Whatever fetches the thread writes the file: `krecord run` from the mbox
`--mbox` names, when it holds the message, and `krecord lore` from the
maildir. A fetch that failed leaves none.

A thread that lorefetch fetched is filed as `b4/mbox.json` as well, with
lorefetch as the tool of its entry and `lorefetch --query QUERY` as its
command, so a reader finds how a series was fetched in one place whatever
fetched it. A series with `series.json` and `mbox.json` alone was fetched,
and nothing has applied it. `krecord lore` files the threads of the maildir
lorefetch fills. A thread is a series when the message that starts it
has a subject whose prefixes hold `PATCH`, as `[PATCH v3 0/2]` and
`[RFC PATCH]` do: a reply whose thread the maildir lacks is none, nor is
a `FAILED:` notice. A series with a prefix that names a kernel version,
as `[PATCH 6.12 000/670]` and `[PATCH 6.6.y]` do, is for a stable tree
and is not recorded. An invocation starts when lorefetch wrote the
thread's last mail, and has no `seconds`: nothing keeps how long one
thread of a query took. A series filed is fetched once: mail that joins
its thread later adds no invocation.

## Versions

Each file names the version it follows as `schema`, one of
[CHANGES.md].

[CHANGES.md]: https://github.com/linux-kdevops/kresults/blob/main/format/CHANGES.md
[commands.json]: https://github.com/linux-kdevops/kresults/blob/main/format/commands.json
[objects.schema.json]: https://github.com/linux-kdevops/kresults/blob/main/format/objects.schema.json
[posted.schema.json]: https://github.com/linux-kdevops/kresults/blob/main/format/posted.schema.json
[record.schema.json]: https://github.com/linux-kdevops/kresults/blob/main/format/record.schema.json
[series.schema.json]: https://github.com/linux-kdevops/kresults/blob/main/format/series.schema.json
