<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->

# Format decisions

`format/README.md` is the format as it stands. A change to it raises the
version (`format/CHANGES.md`) once a version is released. Until then the
format has one version, 1, and a decision changes it in place, as the
days and releases and the thread left out of the records did: a version
tells a reader of published records what to expect, and with none
published it tells nobody anything. No field is refused by the version
of its file, and a reader refuses a file of any other number.

## Decisions

- A commit's directory keeps its `git describe` name. The tree has to
  read: `v7.3-2-g1da4e6e1d71d` says where a commit sits, and a hash says
  nothing. The price is that two clones with different tags can name one
  commit twice. `subject.commit`, the whole hash, tells that they are one.
- Every record of a commit lies directly under it, and an entry names
  the build its command ran in. The build is part of what ran, as the
  tools are: runs in two builds are two entries, and two that differ only
  in what they reported are a flaky test within one build. One record
  holds a subject's runs in every build, so a test that passes in one
  build and fails in another reads in one file. A directory for each
  build would have to be told from a tool's, and would keep each
  configuration off the names of tools. An entry of a tool that reads no
  build, as `checkpatch.pl`, names none, and one run serves every build.
  The cost is that every build of a commit writes to the same records
  (Open, 5).
- The entry's field is `build`, the glossary's word for a configuration,
  `ARCH` and compiler. A tool's exact build is `build` as well, a string
  in `tools`, a level down: where each lies tells them apart, and another
  name for the entry's would give the glossary's build two.
- What writes records is a producer, the schema's word. kdevops-ng, one
  of them, calls what runs its workflows an engine.
- Two outputs are compared as counted lines, in any order, without what
  moves between two runs: a kernel log's time stamp, a code address, the
  time `diff` prints. `make --jobs` prints two errors in either order, and
  the raw text would file one failing build once for each. A reader that
  sets a series against its base uses the same rule.
- A producer whose push is refused fetches, adds its runs again and
  pushes. A merge would conflict in every record two runs share, and each
  conflict resolves the same way, by keeping both sides. That is the write
  the producer already does, so it writes again and no person merges.
- A commit keeps every `.config` an entry names, as `config/HEX.config`,
  HEX its SHA-256, and what one compiles of a series as
  `objects/HEX.json`. Named for what it holds, a `.config` is one file
  whatever builds and producers write it: two configurations that make
  one `.config` share it, and two producers write the same bytes.
  `objects/HEX.json` names no build, since the `.config` alone decides
  what compiles: with a build in it, two builds of one `.config` would
  write two versions of one file. A build that kept its latest `.config`
  alone could not show an earlier entry's. No tool's directory under a
  commit is named `config` or `objects`.
- An entry's `.config` may be missing, and `validate` refuses only a file
  in `config/` whose name is not its SHA-256. A tree with a directory for
  each build kept the latest `.config` of each and moves without the
  rest: in one tree of 7 builds, 931 of 1,914 entries name a `.config`
  it no longer holds. The hash still tells two runs apart, which is all
  a comparison needs.
- The format lists each known command with its record and what it
  reads. The naming rule takes a reading for some commands, as for
  `make W=1e` on an object, and two producers that read it differently
  file one result twice. A command reads the build when it reads the
  `.config` or what the build made, as kbuild's `no-dot-config-targets`
  and each script's source say, and its entries then name the build and
  its `.config`. The field is `reads`, since no record lies under a
  build. `series` also says that a record lies under a Message-ID.
- Profiles are sorted by the code points of their names, as `LC_ALL=C
  sort` does. A locale's order differs between hosts, and two of them
  would name one build twice.
- An entry holds a configuration's profiles as a list, which a reader
  takes without splitting a name. Where a build is named as text, in
  `krecord --configuration` and a page's address, `+` joins them, and no
  profile's name holds one. A page's address makes the joined name a
  directory, at most 255 bytes: room for 15 profiles of 16 characters.
- The text describes every field of a subject and of `series.json`, so
  that a producer can write a record from it. The schemas stay the exact
  form.
- A tool may carry `url`, where the source its `build` names can be
  read. A `git describe` names a commit and no tree, and a reader of a
  record has no checkout to look it up in. It is optional: most tools
  come from a package or a store path, which name their own source.
- A record names a tool as the machine that ran had it when the run
  started, from a file the producer captured there. `krecord` files a
  machine's run on another host and later, where `PATH` holds another
  build or none, and a record that named that one would be wrong with
  nothing to show it. The file's `build` is final, so `krecord` needs no
  package manager of the machine's distribution. The search for a
  suite's whole run is asked before the machine runs and knows the suite
  and the QEMU alone, so it matches an entry that names both, whatever
  else the entry names.
- A series' entry is set against the base's entry of the same command,
  environment, `job` and `shape`, whatever tools each names, and every
  comparison names the tools the two differ in. Whether a comparison
  across two binaries holds is for its reader to decide, who knows what
  the tool that changed does. A base is not run again for a tool that
  changed, so a base filed before its machine captured any tool stands
  for a series filed since. Of several entries of the base,
  `stand_in()` in `format/record.py` takes the one under the series'
  `.config` first, then the one whose tools are the series' own, then
  the one that shares the most tools with it by name, version and
  build, then the latest, and of two that tie the first in the record.
  Filing is not changed by it: two runs whose tools differ are still
  two entries, and `krecord find` still matches the tools it is given
  and no other.
- A series whose Message-ID holds a `/` is not recorded. No tool that
  sends patches makes one, and an escape would be a rule to write and to
  check for a case not yet met.
- `validate` holds every record to `commands.json`, and refuses one the
  list lacks. A table in the text alone was advice: a `checkpatch.pl`
  entry that named a build still passed.
- A build made with no `ARCH` set is named for the machine its `.config`
  names, like every build. The kernel picks its machine by itself, and a
  format that asked a developer to set it would refuse the plainest build
  there is.
- A build's `ARCH` is the machine the kernel built for, which the `.config`
  names whatever the run set `ARCH` to. The `.config`'s header names the
  arch, and x86 builds two word sizes under one header: a tinyconfig is an
  i386 kernel built on an x86_64 host, and both headers say `Linux/x86`.
  Its symbols name the machine, as kbuild's `UTS_MACHINE` does; the `ARCH`
  the run set stays in `env`. Other arches that build two word sizes name
  their symbols when a producer meets them.
- A commit that has a record holds `series.json`, which says how the
  commit came, with or without a message. The files of its `config/` and
  `objects/` are not required, so a tree stays valid while a run is still
  writing it.
- A `pass` has an exit status of 0 and a `skip` gives its reason. A `fail`
  may exit 0, since some tools exit 0 whatever they find and the producer
  reads the verdict from what they printed.
- A tree with changes not committed is filed under its commit's name with
  `-dirty`, which `git describe --dirty` gives. What ran was not the
  commit, and its records must not pass for the commit's.
- A series names its mailing lists in `series.json`, as the base's
  `MAINTAINERS` names them on `L:` lines. A reader told a list from a
  person by a table of known lists, and the only one at hand was
  sashiko's, under Apache-2.0. Each project names its own lists, QEMU's
  as well. A series that did not apply has no `series.json`, and so no
  lists.
- A series that came from no message keeps its cover letter in
  `series.json`, read from the commit `b4 prep` holds it in. No mail
  holds the letter of a series not yet sent, and its page would say
  none was recorded. The commit is no patch, so `commits` leaves it
  out. One with b4's tracking line that changes a file stays a commit.
- A cover keeps its series' prefixes other than `PATCH`, the revision
  and the count, as `prefixes`. Its subject has none: `b4 prep` keeps a
  branch's in the tracking block, as `--set-prefixes` writes them, and
  the letter of a message is kept without its brackets, so a page could
  not tell an RFC. Those of a cover commit are the tracking block's,
  then the subject's own, since `b4 send` posts both
  (`get_prep_branch_as_patches()`). `b4 shazam` and `git am` drop a
  message's from every commit they make, so those of a series applied
  from a list come from the subject of the thread's first message.
  `X-B4-Tracking` holds the block too, but only of a series b4 sent.
  `PATCH`, `v2` and `0/3` are left out: `revision` holds the second, and
  the others say nothing of a series. The series' own `series.json`
  keeps its subject whole, and gains nothing.
- A series applied from a mailing list keeps its cover letter in
  `series.json` as well, read from the mail its producer fetched. A
  producer that applies the series itself records nothing under its
  Message-ID. The letter of a
  cover commit comes first: it is the tree's own, and the mail may be
  of an older revision. krecord series fetches nothing. It uses a thread
  only when each commit of the range has the subject of one of its
  patches, since a tree keeps the thread of the series it held before.
- A run that read commits as patches gives its range, on krecord's
  command line or in a file. The record holds the range
  whole, in `subject.range` and in the command, and lies under its last
  commit, with no `-dirty`: the tool read the commits, not the working
  tree. The range as typed, `HEAD~3..`, would name other commits once
  HEAD moves.
- A run that worked one file names it on krecord's command line. The
  record holds it in `subject.file`, and `{file}` fills it in the command and
  the record's name, so a producer gives krecord one line for every
  file it checks.
- A run that took a series gives its Message-ID in a file, as a run
  that read commits gives its range in one. The record holds it in
  `subject.message_id` and lies under the Message-ID, with no commit's
  `series.json`: the series is recorded before it applies to any commit,
  and one that did not apply has no commit to lie under.
- A series lies under the day it was posted, `YYYY/MM/DD` in UTC, and
  each commit it became, one for each base it was applied on, in the
  series' directory. A commit whose `series.json` lists none lies under
  its release. GitHub caps a directory at 3,000 entries, and a project's
  series or commits in one directory grow without bound: one MAINTAINERS
  entry, NVMe, fetched 104 series in 31 days, at most 9 on a day. A day
  holds what one day brought, a series' records are one directory, and
  no commit lies on another day than its series. A base is shared by
  every series on it. It is recorded once, under the release its name
  starts with: a base that many series use costs one run. A release also
  bounds a base's directory to one release cycle. This rules out a copy
  of a base under each day that uses it. A series from no message takes
  its tip's committer date, when the branch last changed, and its tip
  lies directly under that day. Every Message-ID holds an `@` and no
  commit's name does, so a day tells the two apart by name.
- In a series' directory, a directory that holds `series.json` is a
  commit's, and one that holds none a tool's. No name tells them apart:
  a tool's name may start with `v` and a digit, as `v4l2-compliance`
  does, and a commit that no tag precedes is named by its hash alone. A
  record of a series named `series.json` at the top of its tool's
  directory would make that directory a commit's, and `validate` refuses
  it.
- A record of a series by its Message-ID lies under the day of its
  first message, which an mbox gives or a directory filed before names.
  With neither, the run leaves no record: nothing at hand dates the
  series, and a guess would file it on a day it was not posted.
- The thread of a series is no part of the records. What a reader shows
  of it is in the series' own `series.json`: the subject, author and
  date of its first message, its revision, how many patches it has, and
  its cover letter's text. The records are published as a Git tree, and
  104 threads took 9.3 MB of its 11.7 MB, about 100 MB a year for each
  entry watched; their 104 `series.json` take 174 kB, the longest 13 kB.
  The mails stay on the list, where the Message-ID finds them. The file
  has the fields of a commit's `cover` and more, under another schema: a
  commit's `series.json` requires a commit and a base, and a series not
  yet applied has neither. The subject is kept whole, since its prefixes
  say more than the revision: `RFC`, and the tree it is for.
- What fetches a thread writes the series' `series.json`: `krecord lore`
  from the maildir, and `krecord run` from the mbox `--mbox` names. A
  second subcommand would have a producer run two programs for one
  fetch, and a series with a record and no subject between them. The
  mbox is used only when it holds the message of the Message-ID: a tree
  keeps the thread of the series it fetched before, and a fetch that
  fails leaves that one in place.
- `krecord lore` files a series once, and a thread that gains mail adds
  no invocation. It filed a grown thread again to save its mbox whole,
  and no mbox is saved.
- A thread lorefetch fetched is filed as `b4/mbox`, with lorefetch as its
  entry's tool. A record is named for the tool that ran, and this one is
  not: the site and every reader take how a series was fetched from that
  one name, and a second name would have each of them look in two places.
  The entry still says what ran. Its command names the query and no
  maildir, which only places files, so `krecord lore` is given the query: the
  maildir keeps none.
- A benchmark's numbers are `metrics` of an invocation, and take no part
  in whether two runs are equal. No two runs measure the same number, so
  as a part of the entry, or of its output, each run would be an entry
  and none would have a second sample. The entry's invocations are the
  samples, and nothing stores their spread: a figure kept beside them
  could disagree with them. The producer extracts the numbers, since a
  format that read fio's output would follow each tool's own.
- A distribution a run counted is one of the invocation's `histograms`,
  beside its `metrics`, and like them takes no part in whether two runs
  are equal. It is no metric. A metric is one number with a better way,
  which a reader sets against the base's, and a histogram of 30 buckets
  kept as 30 metrics would be judged bucket by bucket. A distribution
  has no better way, so a histogram has no `better`. A bucket names both
  its bounds, `from` and `to`, and has no slot number: the monitors of
  one benchmark count latencies by powers of two and I/O sizes by their
  exact value, and a format of log2 slots would follow one tool's own,
  as one that read fio's output would. A bucket without `to` is of the
  one value. A bucket that counted nothing is not written: a log2
  histogram of 64 slots fills a few of them, and a reader that adds two
  runs matches their buckets by the bounds, which takes no empty one.
  The bounds are integers, since two buckets are one where their bounds
  are equal, and two fractions are equal or not by how each producer
  printed them. A producer takes a unit small enough, as `ns`.
  `validate` checks what no schema says: a name once in an invocation,
  and each bucket after the one before it.
- A benchmark's `resources` are those of its unit on the machine under
  test, which `krecord sample` reads from a copy of the unit's cgroup
  files, as `krecord blktests` reads a test's. `krecord sample` runs
  after the machine is gone, and on another: its own cgroup counts
  nothing of the benchmark. A file the copy lacks leaves its figures
  out, and a directory that is not there leaves them all out: a host
  that delegates no io controller writes no `io.stat`, and the run is
  filed all the same.
- A benchmark that loads a server has two units, and the work under
  test is the server's: a replay's own unit counts the client. The
  invocation keeps the server's figures as `server`, a second object of
  the shape of `resources`, and not as metrics: a metric has a better
  way and is compared, and a figure of a cgroup has none. One object
  with both units summed would hide which of them took the memory.
- A benchmark's verdict is whether it ran to the end. A threshold on a
  number is a choice of whoever reads it, and differs by machine.
- An entry names its job file by hash, as `job`, the way it names its
  `.config`, and the commit keeps the file the same way, as
  `job/HEX.job`: a host may run a job the producer's tree does not
  hold, as a server's configuration with one line of its own, and the
  hash alone would not say what differed. The file's name is in the command and its content is not:
  the numbers of two jobs under one name must not be read as samples of
  one.
- A benchmark's entry may name the `shape` of its machine, as a group's
  whole run does. The facts of a machine do not tell two guests apart
  that differ in a drop-in of QEMU, and their numbers would be samples
  of one entry. Real hardware is made of no files and has no shape, so
  the field stays optional, and an entry without one is set against one
  without.
- An invocation's `machine` says whether it is `virtual` and, for a
  benchmark, names the `device` under test. A number means nothing
  without the device it was measured on, and a guest may show its host's
  CPU model, so `cpu` does not say that a machine is a guest. The
  producer assembles the device, as it extracts the metrics: sysfs and
  `nvme id-ctrl` are each a tool's output. A device has the fields the
  schema lists and no other, so that no producer adds a serial number, a
  wwid, a uuid, an nguid or an eui to a tree that is published. `queue`
  is the kernel's view of the device, which a series under test changes,
  so it takes no part in whether two runs were on like machines; what
  the device reports of itself does. `krecord sample` alone writes
  `virtual`, from whether it was given a QEMU; the suites' subcommands
  leave it out.
- A `machine` names its caches, its NUMA nodes, whether its cores run
  several threads and its cpufreq governor, and each takes part in
  whether two runs were on like machines. A benchmark's numbers move
  with the governor and with SMT, and the model, the count and the
  memory of two such hosts are the same. The caches are lscpu's
  sums and not each CPU's: a record says what tells two machines apart,
  not their topology. The governor is read as the run starts, by the
  producer on the machine under test, since nothing later tells it.
- A `machine` names its GPUs, their driver and the CUDA release the
  driver takes, and they take part in whether two runs were on like
  machines: a server that computes on a GPU measures the driver as much
  as the kernel. Only `krecord sample` writes them, from a query the
  producer kept on the machine under test. krecord runs no `nvidia-smi`
  itself: the one on its PATH need not be the driver's.
- A `machine` names its distribution, as `os`, and its kernel command
  line, as `cmdline`, and both take part in whether two runs were on
  like machines. `mitigations=off`, `isolcpus` and a count of huge pages
  move a benchmark's numbers, as a distribution's libraries and services
  do, and no other fact of two such machines differs. `os` holds the
  `ID` and the `VERSION_ID` of os-release alone: the file's other names
  say the same for people. The command line is one string and no map of
  parameters, since a parameter may come twice and some have no value.
  The producer copies the two files and `krecord` reads them, as it does
  `cpuinfo`: the words a published record leaves out are then one rule
  for every producer, and the schema refuses a command line that holds
  one. A word is left out by the rule on a device's serial number. A
  UUID or a label of a file system and a link of `/dev/disk/by-id` name
  one installation, and a host name is the machine's name, which a
  `machine` never holds. `BOOT_IMAGE=` names the kernel's version, which
  the commit gives, and with it no series would be on a machine like its
  base's. A device by the kernel's name stays, as `root=/dev/nvme0n1p2`:
  it names no serial number, and where the root lies is part of what
  ran. The cost is that a boot that numbers its drives otherwise is
  unlike the one before it. Any other path stays too, as the `init=` of
  a NixOS system, a store path: two systems are two machines.
  `krecord run` records neither fact of the host it runs on: its runs
  are builds and checks, and none has a metric to set against another.
- A `machine` records its base `page_size`, its configured `swap` from
  `/proc/meminfo` (never `/proc/swaps`, whose device paths name the
  host's installation) and its `mm` configuration from a `memory` file
  the producer writes from `getconf PAGESIZE`, `/sys/kernel/mm`,
  `/sys/module/zswap/parameters` and `/proc/sys/vm`. THP, mTHP,
  HugeTLB, MGLRU, zswap, KSM, NUMA balancing and VM reclaim settings
  change page-fault, cache and I/O numbers without changing the kernel
  command line. Only static configuration knobs go into `machine.mm`,
  never runtime counters such as `khugepaged/pages_collapsed` or
  `free_hugepages`, so samples of one run match; every available HugeTLB
  size is kept even at zero so the pool sizes the kernel offers stay
  explicit.
- A `device` names the `filesystem` a benchmark's files lay on, by its
  type and its mount options. A job on a file measures the file system
  as much as the drive, and `noatime` or a journal's mode moves its
  numbers. It takes part in whether two runs were on like machines, as
  what the device reports of itself does. The options are a list as the
  kernel prints them, in its order: two mounts are alike where the lists
  are equal, and nothing sorts them or reads a value in one. The cost is
  that a series whose kernel lists another option for the same mount is
  on no machine like its base's.
- A `device` keeps fields of its SMART log, as `smart`, read before the
  run started: a drive at a critical warning, hot, or near the end of
  its spare blocks explains a number that nothing else does. The log
  takes no part in whether two runs were on like machines, as `queue`
  takes none: its counts move with every run, and no two runs would be
  alike. It is a map of names to integers as `nvme` is, and the producer
  picks the fields. An integer has no bound. NVMe counts data units and
  commands in 128 bits, and a bound of 2^53 or 2^64 would refuse what a
  drive may report. JSON and Python hold such a count exactly. A reader
  in JavaScript, or one that reads a number as a double, rounds one past
  2^53, which is 4.6 ZB of data units and beyond what a drive writes.
- A benchmark's record is named for the model of its device, as a slug.
  A kernel's name, `nvme0n1`, moves between boots, and a link of
  `/dev/disk/by-id` holds the serial number and made a path of several
  directories. The cost is that two devices of one model in one machine
  share a record, and nothing in it tells their samples apart.
  `krecord sample` refuses an `--output` whose directory is not the slug
  of its `--device`; `validate` does not hold a record to it.
- A record's name may name the compiler, filled from the `.config`.
  `W=1e` keeps the runs of two compilers apart, and a producer that
  named neither would write its line once per compiler.
- A command that takes one end of the range by itself names that commit
  whole, as the range names both. `scripts/check-uapi.sh` reads the base
  apart from the tip, and `{base}` fills the range's first commit.
- A skip holds whether its producer expected it, as `expected`, and the
  list it was judged by stays the producer's. A test skipped on a series
  and on its base read as nothing, so a skip that should not happen went
  unseen. Which skips a machine makes, as a guest with no RDMA device
  does, only its producer knows. The list matches a skip by where it ran
  and its test, as its record's path names them, since a reason can name
  `/dev/nvme0n2`, which another boot names otherwise. Without a list a
  skip has no `expected`: false would call every skip of a producer that
  keeps none a regression. A list's lines copy the reason as `check`
  printed it, and `krecord blktests --list-skips` prints them from a run.
- A blktests group's whole run is a record of its own, filed once
  `check` exits, with the shape of the machine it ran on. So is the run
  of a version of pynfs, `pynfs/nfsVERSION.json`. A producer runs
  a series' base only where the records lack such a run, and it can tell
  that before it builds the base's kernel or boots its machine. The shape
  is a hash of the files that make the machine, which the producer has
  before the machine starts: its facts, as `cpu` and `memory`, are known
  only after. The same run is one of the same commit, `.config` hash,
  blktests build, QEMU build and version, and shape, which ran to the
  end: these decide what the base's tests did, and a run cut off holds
  some tests alone. The configuration's name is no part of it, since two
  names that make one `.config` build one kernel. A tree with changes
  not committed is never the same, since its name holds no hash of the
  changes. A run that a crash cut and a later run resumed is one run, and
  its tests come from the records rather than the results, since the
  guest's output of the first part is gone by then. The two parts match
  by the producer's name, the lab and the machine, and not by the
  producer's version or the run's name: a producer updated between the
  parts would otherwise drop the first, crash and all, and the run would
  read as a pass. The group's record is for producers alone. A page and a
  report leave it out, since its tests' own records show what it holds,
  and set against the base's it would count every changed test twice.
- An invocation keeps the kinds of warning its kernel log held, and a
  series' run that regressed keeps the log itself. A whole log of each
  test of each run would make the records as large as the consoles, and
  a run that did not regress is read by no one. The kinds are what a
  base's run must keep to tell a new warning from an old one, since its
  log is not kept. They lie in the invocation, as `seconds` do: in the
  entry they would make a run filed with its console and without it two
  runs. A run regressed by the rules a page reads it by, against the
  base's entry `stand_in()` in `format/record.py` picks, as the page
  does: a pass gone to a fail, or a crash where the base did not fail, a
  run time slower by `run_times()` and `apart()` there, which the page
  uses too, or a kind of warning new to the base. A fail where the base
  skipped is no regression: the base never ran the test there. A log is
  kept of a run alone. A skip writes no marker, and two tests that start
  in one second share the marker's date, so neither takes a log that may
  be the other's. Judged once as the series is filed, nothing
  needs both consoles at once, so the base and the series may run on two
  machines or in two jobs.
- A record of any tool says by itself whether a producer can reuse it:
  `krecord find` reads the record a command would write and matches the
  `.config` hash, the tools by build and no other tool, and the command
  and environment where given. sparse and smatch read the objects of a
  build, so a base whose runs are all found needs no build at all. The
  tools are matched by build alone, since the build names the version,
  and a tool the caller leaves out must be absent: sparse under another
  compiler reports otherwise. A run that ended in an `error` stands for
  none, since nothing says what it would have found.

## Open questions

1. A configuration that fails. A `make tinyconfig` that fails writes no
   `.config`, and an entry that names a build needs one for its hash and
   its `ARCH`, so the failure cannot be filed. A producer leaves no
   record of it.
2. A `-dirty` directory against its commit. `validate` holds a directory
   named by a hash to `subject.commit`, and does not read the hash in a
   name that ends in `-dirty`.
3. Which compiler `krecord` names. The format says `clang` when `LLVM` is
   set. `krecord` reads `CONFIG_CC_IS_CLANG` of the `.config`, which also
   holds for a build made with `CC=clang`.
4. `krecord` and `commands.json`. `krecord` files any `--output` it is
   given, and only `validate` refuses a record the list lacks. It also
   applies the path rules to the output alone, and leaves `command` and
   `env` as given.
5. Parallel builds of one commit. Every build of a commit writes to the
   same records, as `make/all.json`, so in a matrix of jobs that each
   build one, as GitHub's runners do, all but one push is refused. Under
   the rule for a refused push (Decisions), n jobs that push together make
   up to n(n-1)/2 refusals. The ways out:
   - One job collects the records of the matrix from the jobs' uploads
     and commits them once. It costs a job and the uploads, and a run
     whose collector fails files nothing. GitHub Pages' soft limit of 10
     builds an hour needs one commit for each matrix anyway.
   - The rule as it stands. It works and costs nothing to write, but the
     retries grow as above.
   - A merge driver, set in `.gitattributes` for the records, that
     merges two versions of a record by uniting their entries and
     invocations, the merge each conflict resolves to (Decisions). A
     refused job then pulls and pushes with Git alone, though the
     retries grow as before. It costs a program each clone installs and
     names in its own Git configuration, since Git runs no driver a
     fetched tree names. A merge where no driver runs, as GitHub's web
     merge, still conflicts.
