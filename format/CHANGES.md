<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->

# Format versions

The versions of the format, newest first. A change to the format,
including a change of meaning that leaves the fields as they are, raises
the version by one and adds its entry here: what was added, changed and
removed, and what a reader of the version before must do.

## 4

Added: `prefixes` in a commit's `cover`, the prefixes its series is
posted with other than `PATCH`, the revision and the count, as `RFC`. A
cover's subject is kept without them, and b4 keeps those of a branch in
its tracking block, so nothing in version 3 said that a series is an RFC.

A file of version 3 has none, and is a file of version 4 as it stands: a
reader of version 4 reads both. A reader of version 3 refuses a file of
version 4.

## 3

Added: `shape` on a benchmark's entry, which a run of a group of tests
alone had; `virtual` in an invocation's `machine`, whether it is a guest;
and `device` there, the device a benchmark ran on. Changed: a benchmark's
record is named for the model of its device, `fio/MODEL/JOB.json`, one
directory where version 2 allowed a path.

A file of version 2 holds none of the three, and is a file of version 3
as it stands: a reader of version 3 reads both. A benchmark's record of
version 2 that lies under more than one directory is moved under its
device's model. A reader of version 2 refuses a file of version 3.

## 2

Added: an entry's `shape`, the machine under test as its producer hashes
what makes it, and `tests`, how many tests a run of a group filed;
`blktests/GROUP.json`, the record of a blktests group's whole run; an
invocation's `fingerprint`, the kinds of warning its kernel log held, and
`kmsg`, the kernel log of a run that timed out or a series' run that
regressed, kept as `kmsg/HEX.log` under its commit.

A file of version 1 holds none of these, and is a file of version 2 as it
stands: a reader of version 2 reads both. A reader of version 1 refuses a
file of version 2.

## 1

The first version, as [README.md] gives it. It changed in place until
the first tree of records was published, and a tree written before its
last change is not read: one that keeps a project's series under
`series/` and its commits directly under the project, a commit beside
the series it came from, a build's profiles a directory each, each build
a directory under its commit, or a series with `b4/mbox.mbx` and no
`series.json`. `scripts/migrate-layout.py` moves a tree of the first four
layouts to this one. A tree with a directory for each build kept the
`.config` of its latest run alone, so an entry it moves may name a
`.config` the commit does not keep.

[README.md]: https://github.com/linux-kdevops/kresults/blob/main/format/README.md
