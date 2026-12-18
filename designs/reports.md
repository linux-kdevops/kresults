<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->

# Reports

`kresults` renders Markdown reports at three distinct scopes, each with
its own file location and purpose:

- Per-run report (`<record>.md`): sits beside `<record>.json` under a
  suite directory and summarizes a single benchmark record. `render.py`
  opens it by default at the top of the entry, above `Full command line`.
- Commit report (`report.md`): sits at a commit directory root and
  summarizes a commit or scopes findings to specific records via
  frontmatter.
- Comparison study report (`comparisons/<slug>.md`): sits beside
  `comparisons/<slug>.json` at the records root and summarizes an N-way
  study across multiple runs.

Do not mix scopes: an executive summary of one run belongs in
`<record>.md`, not in the commit `report.md` or under `comparisons/`.

## Format of `<record>.md`

- Start with the SPDX comment (`<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->`)
  followed by `<!-- markdownlint-disable MD051 -->`. `render.py` strips
  HTML comments before rendering and expands relative entry anchors into
  full `#<entry>-...` fragment IDs, which `markdownlint` cannot resolve
  statically.
- Wrap prose at 80 columns and follow `designs/writing.md`: kernel
  register, no em or en dashes, no bold lead-ins, no title-case headings,
  no filler or hype, and plain verbs (`is` rather than `acts as` or
  `serves as`).
- Never repeat facts that already sit one line below in the entry
  metadata grid or command line (run duration, CPU/RAM/GPU counts, or raw
  environment dumps).

## Structure

- Open with `# Executive summary` and a short, natural opening paragraph
  (two to four sentences) that names the workload and states the core
  takeaway before any sub-headings. When naming a model, backend, or
  device for the first time, link its upstream page and add a brief
  parenthetical description when helpful.
- Group findings into short topical `##` sections (for example,
  `## Inference latency`, `## KV-cache offload`, `## NVMe and PCIe`,
  `## Host CPU and memory`).
- Begin each `##` section with a one-sentence lead paragraph stating the
  headline conclusion and its basis (for example, why a run is
  decode-bound or stall-heavy), followed by flat bullets of supporting
  facts. Avoid nesting a bullet list under a single summary bullet.

## Evidence and linking

- Verify every number against `krecords-mcp` or `krecord query` before
  writing it. Never estimate or recall numbers from memory.
- Link every stated metric, hardware fact, kernel parameter, or
  conclusion to its anchor on the entry page using the relative anchor
  shorthands that `render.py` expands:
  - `#command`: command line and environment variables
  - `#cmdline`: kernel boot command line
  - `#meta-device`, `#meta-memory`, `#meta-gpu`, `#meta-cgroup-server`,
    `#meta-cgroup-client`: metadata grid rows
  - `#m-<metric>`: metric table rows
  - `#h-<histogram>`: histogram sections
  - `#pcie-<field>`, `#nvme-<field>`, `#queue-<attr>`: device tables
  - `#server-<field>`, `#resources-<field>`: cgroup resource tables
- Link external sources for models, backends, and manufacturer drive
  specs. When a product page and a technical blog or datasheet publish
  different figures (such as sequential throughput versus 4 KiB random
  IOPS), link both.
- Expand unfamiliar acronyms in parentheses after plain English on first
  use (for example, `PCIe read-request size (MRRS)`). Keep internal
  kernel symbol names out of executive prose unless needed to explain a
  kernel patch.

## Units and comparisons

- Use human-readable binary units (`KiB`, `MiB`, `GiB`, `TiB`, `MiB/s`,
  `GiB/s`) rather than raw byte counts, and human-readable durations
  (`2h 04m` rather than `7,465 s`). Convert manufacturer decimal `MB/s` to
  `GiB/s` when comparing against binary block or PCIe measurements.
- Include explicit units on every number or range (`52 to 55 °C`, not
  `52 to 55 C`).
- Use compact percentile notation: `P50 / P95 = 23.1 / 111.1 s` or
  `P50 / P95 / P99 = 1.17 / 2.44 / 4.28 s`. Prefer percentiles over means
  whenever percentile data is available; label means explicitly when only
  means exist.
- When discussing storage or PCIe throughput, report both bandwidth and
  IOPS (observed, PCIe wire ceiling, and manufacturer rated spec) so
  neither bandwidth limits nor IOPS limits are hidden.
