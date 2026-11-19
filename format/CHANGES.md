<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->

# Format versions

The versions of the format, newest first. A change to the format,
including a change of meaning that leaves the fields as they are, raises
the version by one and adds its entry here: what was added, changed and
removed, and what a reader of the version before must do.

## 1

The first version, as [README.md] gives it. It changed in place until
the first tree of records was published, and a tree written before its
last change is not read: one that keeps a project's series under
`series/` and its commits directly under the project, a commit beside
the series it came from, a build's profiles a directory each, or a
series with `b4/mbox.mbx` and no `series.json`. `scripts/migrate-layout.py`
moves a tree of the first three layouts to this one.

[README.md]: https://github.com/linux-kdevops/kresults/blob/main/format/README.md
