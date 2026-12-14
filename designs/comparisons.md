<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->

# A/B comparisons

`format/render.py` compares a patch series against its base commit along
the same record path. A benchmark baseline under `linux/<commit>/` is
also used for A/B studies where the kernel commit stays fixed and one
other factor changes: a kernel `.config`, a server or workload
configuration, a tool build, a kernel boot parameter or memory setting,
or a storage device attribute such as an NVMe LBA format (`512 B` versus
`4 KiB`), filesystem type, or block queue tuning.

## Problem

Two limits block non-commit A/B comparisons.

### Entry grouping and visibility

`format/record.py` merges a new invocation into an existing entry when
`run_of(entry)` matches (`tools`, `command`, `env`, `build`, `config`,
`job`, `shape`, `status`, `exit`, and `output`). Every machine and device
attribute lives on the invocation under `machine`, not on the entry:

- `machine.device.nvme` (`lbads`, `flbas`, `mdts`, `ms`)
- `machine.device.queue` (`logical_block_size`, `physical_block_size`,
  `max_hw_sectors_kb`, `scheduler`, `read_ahead_kb`, `write_cache`)
- `machine.device.filesystem` (type and mount options)
- `machine.mm`, `machine.page_size`, `machine.swap`, `machine.governor`
- `machine.cmdline`

Two failure modes follow on the same commit:

1. `Host.kind` in `format/render.py` includes `device.hardware` (`nvme`
   and `filesystem`), `cmdline`, and `mm`. When a second run changes one
   of those attributes (such as reformatting an NVMe namespace from
   `512 B` to `4 KiB`, switching `ext4` to `xfs`, or changing
   `iommu.passthrough=0` to `1`), `record.py` appends the new invocation
   to the existing entry. The renderer picks the latest invocation's
   `Host` and `like()` drops all earlier invocations whose `Host.kind`
   differs, hiding the earlier baseline from the page.
2. `Host.kind` excludes `device.queue` so a series that changes a kernel
   queue limit still compares against its base. On a single commit,
   tuning `scheduler` or `read_ahead_kb` and re-running keeps the same
   `Host.kind`, so `like()` averages both configurations together as one
   sample set.

For QEMU guests, a per-machine drop-in such as NVMe geometry
(`20-nvme-geometry.conf`) also needs to participate in `shape` so two
guest hardware geometries do not share one `shape` hash.

### One-dimensional comparison

`compare(tree, base, series)` only pairs a series commit with its base
commit at the same record path. It cannot compare:

- two entries inside one record (`512 B` versus `4 KiB`, `job.yaml` A
  versus B, or two `vllm` builds);
- two sibling records on the same commit (`prefix` versus `lmcache`
  versus `lmcache-fs`, or two `fio` jobs or devices);
- two builds of the same commit with different `.config` names;
- two records from different suites or architectures (a live
  `kvcache-bench` capture versus a QEMU `syscall-replay` run).

## Decisions

### Target configuration separation

- When a measured entry holds invocations from more than one target
  configuration, `by_build()` calls `split_targets()` to split them into
  separate rendered `Record` slices keyed by `(Host.kind, sorted
  device.queue)`, preserving order of first appearance. Earlier
  `Host.kind` runs remain visible on the page and distinct `device.queue`
  tunings on one commit are not averaged together.
- In cross-commit comparisons, `ran_same()` prefers a base slice with
  the same `(Host.kind, sorted device.queue)`, then a base slice with
  the same `Host.kind` so a kernel series that changes `device.queue`
  still compares against its matching base.
- `record.schema.json` and existing `krecords` files stay valid with no
  schema change. Splitting at render time makes multi-configuration
  entries visible without rewriting stored records.
- In `kdevops-ng`, `tasks/qemu-system/shape` accepts a drop-in directory
  and hashes its `*.conf` files by relative name so distinct QEMU NVMe
  geometries produce distinct `shape` hashes across hosts and machine
  names.

### Cross-entry A/B comparison (open)

Once every distinct target configuration renders as its own entry slice,
an A/B comparison compares one rendered entry A against another rendered
entry B.

An A/B view presents two parts:

1. A configuration diff listing every non-metric field that differs
   between A and B (`commit`, `.config`, `tools`, `env`, `job`,
   `device.nvme`, `device.queue`, `device.filesystem`, `machine.mm`,
   `machine.cmdline`), exposing both the controlled variable and any
   accidental drift.
2. Metric and histogram deltas showing A, B, and percentage change
   coloured by `better` (`higher` or `lower`), reusing the comparison
   logic of `format/render.py`, plus side-by-side histogram shifts.

Two interfaces cover interactive and static use:

- A client-side "Pin as A / Compare with B" control on each entry
  (backed by `localStorage` and URL parameters) that works across
  entries on one page or across pages with no server component.
- A `kcompare` CLI and optional comparison manifest rendered by
  `krender` into static HTML pages for saved studies (such as `512 B`
  versus `4 KiB` or `prefix` versus `lmcache` versus `lmcache-fs`).
