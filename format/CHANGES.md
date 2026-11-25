<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->

# Format versions

The versions of the format, newest first. A change to the format,
including a change of meaning that leaves the fields as they are, raises
the version by one and adds its entry here: what was added, changed and
removed, and what a reader of the version before must do. No version is
released yet. Until one is, version 1 changes in place, and a reader
refuses a file of any other number.

## 1

The first version, as [README.md] gives it. A tree written before its
last change is not read: one that keeps a project's series under
`series/` and its commits directly under the project, a commit beside
the series it came from, a build's profiles a directory each, each build
a directory under its commit, or a series with `b4/mbox.mbx` and no
`series.json`. `scripts/migrate-layout.py` moves a tree of the first four
layouts to this one. A tree with a directory for each build kept the
`.config` of its latest run alone, so an entry it moves may name a
`.config` the commit does not keep.

[README.md]: https://github.com/linux-kdevops/kresults/blob/main/format/README.md
