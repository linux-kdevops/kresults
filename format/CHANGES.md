<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->

# Format versions

The versions of the format, newest first. A change to the format,
including a change of meaning that leaves the fields as they are, raises
the version by one and adds its entry here: what was added, changed and
removed, and what a reader of the version before must do. Until a version
is released, the newest version changes in place, and its entry with it.

## 2

Added: an entry's `shape`, the machine under test as its producer hashes
what makes it, on a run of a group of tests and on a benchmark's, and
`tests`, how many tests a run of a group filed; `blktests/GROUP.json`,
the record of a blktests group's whole run; an invocation's
`fingerprint`, the kinds of warning its kernel log held, and `kmsg`, the
kernel log of a run that timed out or a series' run that regressed, kept
as `kmsg/HEX.log` under its commit; `virtual` in an invocation's
`machine`, whether it is a guest, and `device` there, the device a
benchmark ran on; `prefixes` in a commit's `cover`, the prefixes its
series is posted with other than `PATCH`, the revision and the count, as
`RFC`. Changed: a benchmark's record is named for the model of its
device, `fio/MODEL/JOB.json`, one directory where version 1 allowed a
path, and its `resources` are those of the unit that ran it on the
machine under test.

A file of version 1 holds none of these, and is a file of version 2 as it
stands: a reader of version 2 reads both. A benchmark's record of version
1 that lies under more than one directory is moved under its device's
model. A reader of version 1 refuses a file of version 2.

## 1

The first version, as [README.md] gives it. It changed in place too,
and a tree written before its last change is not read: one that keeps a project's series under
`series/` and its commits directly under the project, a commit beside
the series it came from, a build's profiles a directory each, each build
a directory under its commit, or a series with `b4/mbox.mbx` and no
`series.json`. `scripts/migrate-layout.py` moves a tree of the first four
layouts to this one. A tree with a directory for each build kept the
`.config` of its latest run alone, so an entry it moves may name a
`.config` the commit does not keep.

[README.md]: https://github.com/linux-kdevops/kresults/blob/main/format/README.md
