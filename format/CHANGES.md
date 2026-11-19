<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->

# Format versions

The versions of the format, newest first. A change to the format,
including a change of meaning that leaves the fields as they are, raises
the version by one and adds its entry here: what was added, changed and
removed, and what a reader of the version before must do.

## 1

The first version, as [README.md] gives it. It changed in place until
the first tree of records was published: a tree written before a
project's series and commits lay under its days and releases, each
series with its `series.json` and no `b4/mbox.mbx`, is not read.
`scripts/migrate-layout.py` moves a tree that kept its series under
`series/` and its commits under the project.

[README.md]: https://github.com/linux-kdevops/kresults/blob/main/format/README.md
