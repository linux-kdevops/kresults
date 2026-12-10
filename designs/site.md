<!-- SPDX-License-Identifier: copyleft-next-0.3.1 -->

# Site decisions

`format/render.py` turns a tree of records into a static site. These are
the decisions behind it, each with what forced it. A change to the
renderer is reviewed against them.

## Prior art

Two projects show a patch series with what tools found in it. [bodnuti]
keeps its state as files, one report per series, and writes plain HTML
with no script. [sashiko] is a single-page application over an API and a
database, and has the listing a reviewer already knows.

The site takes its storage from the first and its look from the second.
It reads files and no producer's database, so any producer's records
render and a site can be rebuilt from the tree alone. Its index, status
bar, colours and mailing-list tags are sashiko's. The GitHub mark on
About is Octicons', under MIT.

## Decisions

### Record reading

- The format is the authority. The renderer reads every field of a
  version, and shows a file of a version it does not know as unreadable.
- A record that cannot be read shows as unreadable on its page. One bad
  file, or a `.config` kept as a symbolic link, neither stops the site
  nor reaches a page.
- A build's pages are those of the entries that name it, at
  `<project>/<commit>/<configuration>/<arch>/<compiler>/`, and the
  entries that name none make the page of no build. A build shows the
  `.config` of its latest run that the commit keeps, and the objects of
  the latest `.config` that has them. A file that cannot be read
  names no build and shows on the page of no build. An entry that cannot
  be read, of a build that can, shows its record unreadable on that
  build's page. A build no address can hold, as an `ARCH` of `..`, is
  unreadable.
- A build's Recorded is the last commit of the records that changed a
  file it was read from. Git names the files a commit changed and not the
  entries, so a run of one build that adds to a record another build
  shares dates both.
- Every recorded string is escaped, and every link goes through
  `quote()` under a content security policy that allows no inline
  script. A directory named `javascript:...` once came out as a live
  link.
- A link writes the `+` of a configuration or a Message-ID as `%2B`,
  which a file server reads back as `+`. Only form decoding reads a `+`
  as a space. Python's file server and GitHub Pages serve a file whose
  path holds a `+` at `+` and at `%2B` alike: Pages served Homebrew's
  `gtk+3.json` either way, and nothing with `%20` for the `+`.
- Output is split on newlines only. `splitlines()` broke a tool's
  verbatim output at a carriage return. A control character shows as its
  control picture, and matching keeps it raw.
- Of a tool's terminal escapes only the SGR colours are drawn, and a
  colour ends with its line, so each line of a diff reads alone. b4 marks
  a good signature in green and a bad one in red.
- Records are loaded into frozen, typed values. Black, Ruff with every
  rule and strict Pyright report nothing, and the tests import the
  renderer, so a call with the wrong type fails the lint.

### Comparison of a series with its base

- A commit whose `series.json` lists commits is a series, and each of
  its builds is set against the same build of its base. Any other commit
  is a base, and its pages show every output whole.
- A series record shows only where it differs from its base's: the
  lines added and removed, with three of context. The analyzer printed
  551 lines for one object file of a series whose base printed the same.
- Lines are matched as the format says two outputs are equal, and with
  positions dropped as well: the `:LINE:COL` after a file name, "line N"
  in a note, and a store path's hash. The second rule is the site's
  alone, since a series moves code and a record of one commit does not.
  Without it a kernel-doc warning that moved from line 3615 to 3616 read
  as two new lines, and checkstack as +72 -72 where one function grew
  from 640 to 656 bytes.
- A compiler's diagnostics are compared by finding. A patch that moves
  code reroutes the path of notes under a finding, and every rerouted
  line counted as new: one object file with the base's 4 findings and no
  other showed 198 new lines. The output decides, not the tool: a record
  that prints `file:line: error` is compared by finding, matched by the
  finding's first line, and any other line by line.
- A finding is drawn by its path, without the notes that name a macro.
  One new finding of 217 lines, 37 of its 70 notes on macros, never
  reached its last step within the lines a page shows. It draws as 36.
- A check of the series itself, as checkpatch on its patches, counts by
  its verdict, since what it prints is a report. A check of a file the
  series adds is set against a base that passed and printed nothing.
  Before this each read as a base left unchecked.
- A series whose `.config` differs from its base's says so and shows
  the two files' diff. One base had been configured from older fragments
  and was compared all the same.
- A test whose runs on one kernel both passed and failed is unstable,
  neither fixed nor introduced, and shows no verdict of its own. Each
  side counts the invocations of what the series' last entry ran, under
  the `.config` of the entry compared, and a skip or an error is neither
  a pass nor a fail. Where the base ran something else, the series' runs
  alone decide. One blktests test passed 3 times and failed twice on a
  series, and passed 4 times and failed once on its base. Set last run
  against last run, it read as fixed.
- A test introduced or fixed that ran more than once on either kernel
  shows both sides' counts, as an unstable one does: `introduced: series
  12 fail; base 12 pass` says what a run again confirmed, where
  `introduced, +3 -0` said no more than one run did.
- Where the two sides' counts are too far apart for one rate of failure
  to give them by chance, at most 1 in 100 by Fisher's exact test, the
  test is introduced or fixed all the same, with both sides' counts. A
  series failed nvme/045 11 times of 12 and its base passed it 12 times;
  one pass made it unstable, beside tests that fail half the time on
  both. At 1 in 20, a series' 40 confirmed tests would give two such
  labels by chance alone, and the base's flaky tests gave them.
- A skip whose record says it was not expected, `expected` false, is a
  regression of its own, `skips, not expected`, coloured, opened, counted
  and reported as a failure, whatever the base did. The producer's list
  judged it; set against a base that skipped too, it read as `skip`, the
  verdict of a test left as the base had it. A build set against nothing
  shows it the same way, in its badge and its Failing count, and the
  stats count it among the skips. A skip expected, or with no
  `expected`, compares as any skip.
- A record opens, and comes first, only where the series failed: a
  failure its base did not have, new findings of a checker in one it had,
  an error, or a failure with no base record. A test that fails on both
  is the base's failure whatever its lines, and shows their counts in the
  colour of a test left as it was: block/011 timed out on both, and the
  process IDs its message names read as one new line and one gone. What is open is what to read first. A fix
  or an unstable test is a label to note, and stays closed whatever its
  diff. A blktests test a series fixed, nvme/035, opened beside its
  failures because its output differed.
- An entry's head has one badge where the comparison's words give the
  series' verdict, as `fixed` and `fails, skips on the base` do. The
  record's own badge shows beside it only where they do not: no base
  record, an unreadable base record, an error on the base, or a record
  of the series' own that neither failed nor erred. A record the series
  left as its base had it reads `pass`, `skip` or `fails on base and
  series`. The build page of an NVMe series had 340 entries, 328 of them
  with two badges that gave the same verdict, and the series changed 29.
- No head gives the exit status, a base's included; the run's line
  does. Of the 1,338 verdicts in the heads of every page, each pass read
  `exit 0` and each failure `exit 1`.
- A comparison's badge is coloured by what the series changed, grey
  where it changed nothing. An error keeps its own colour, and a
  record's own badge its verdict's. Coloured by verdict, that page had
  11 entries in red, and 4 of them failed as their base did.
- A head gives the base's time after the series' where the two lie
  apart, as `141 s, base 81 s`. Both times are medians of the runs set
  against each other, since the latest run is one sample. With three
  runs a side or more, apart is where the ranges do not overlap, and the
  table under the entry's run gives both sides' runs as a row. With
  fewer on either side, it is where the medians differ by at least 5 s
  and 20% of the base's, or by at least 60 s; no row repeats the head.
  A head with no base time gives the latest run's, as the run's line
  does. Run times are whole seconds: given wherever the medians
  differed, a base time showed in 69 heads of 340 on that page, 51 of
  them 1 s apart or less, and 4 remain. A long test can lie minutes
  apart under 20%: on another series, nvme0n1/block/011 ran 1051 s
  against 1231 s, 14.6% apart.
- Times are set against each other only between runs of one verdict,
  the one both sides came to or a pass where either is unstable, on
  machines alike in CPU, CPU count and memory. The runs are those an
  unstable test counts. A skip ends at once and a failure may stop
  early: tests that failed on the series and skipped on its base read
  6 s against 0 s. A comparison that says ran or configured differently
  has no base time, nor has one with no base record or an unreadable
  one. Nor has `make/all`: one series ran it in 225 s, then in 2 or 3 s
  each time over a tree already built. A comparison whose tools differ
  keeps its base time.
- Where a head gives its base's time, both times are yellow where the
  series is slower and green where it is faster, with a title that says
  which. In grey the 4 base times of that page read alike, though the
  series is faster in 3. With three runs a side or more, a `slower` or
  `faster` badge stands beside the comparison's, and the run-time row
  carries the same badge: a time is neither better nor worse, and the
  row had said `worse` in red beside a yellow `slower`. The badge gives
  no verdict, and the rule of one badge only keeps a verdict from being
  said twice. Of the 261 blktests records that passed on both sides of
  that series, 19 ran three times or more a side, and in none did the
  ranges come apart, so neither badge shows there.

### Pages

- A page reads the same with no script. Scripts only search and keep
  settings; the search box stays hidden until its script runs.
- The search reads text each row carries. A browser refuses a fetch from
  a page opened over `file://`, so an index to fetch would break a site
  read from disk.
- An output on a page stops at 50 lines, with the whole one link away.
  Four hundred lines pushed the next record several screens down.
- A series shows the cover letter its `series.json` holds: its date and
  change-id in the header, and its text in one block above the patches,
  closed when it is longer than an output may be. One with a Message-ID
  links its thread as well; no thread holds the letter of a series not
  yet sent. Without a letter there, the page shows what the series' own
  `series.json`, under its Message-ID, says of the message it was posted
  as, and its text. A date is shown in UTC, as both files keep it.
- The versions of a series are those that share b4's change-id, or
  without one the subject and the author, shown as pills in the order of
  their revisions. A series with no Message-ID was not posted: it is a
  draft of its revision, a state of a `b4 prep` branch that a producer
  ran, and its pill says so, `v2 draft`. Only a series posted at the
  revision of another message posted before it is a resend. Three states
  of one branch, none sent, read as `v2`, `v2 resend`, `v2 resend`, and
  two commits that one message became as `v6`, `v6 resend`. Those keep
  one label, and their titles name the commits.
- The drafts of a revision come before what was posted at it, since b4
  raises a branch's revision once it sends it: a state at revision 2 is
  work towards v2 and never a change made after it. Several are numbered,
  `v2 draft 1`, in the order their first runs started, and a pill's title
  names the commit and that time. The cover's date tells none apart: it
  is the cover commit's, which every state of the branch keeps. A new
  state runs last, so it takes the next number and the others keep
  theirs.
- A series is an RFC where its cover's `prefixes` hold `RFC`, or its
  subject's brackets do. b4 keeps a branch's prefixes in its tracking
  block and a letter's subject is kept without them, so by the subject
  alone the draft of an RFC read as `v1 draft`; it reads `RFC draft`,
  and `RFC v2 draft 1` among several. A series' own `series.json` keeps
  the subject whole, and one posted reads by it.
- A series' page keeps its address, `<project>/<message-id>/`, and a
  commit's `<project>/<describe>/`, whatever directories the records
  keep them in. The day, the release and the series a commit lies in
  are the tree's own levels: a page's address names what a viewer
  follows, a project and a series or a commit.
- A series no commit came from shows no mailing lists. A list is told
  from a person by the base's `MAINTAINERS`, and it has no base yet.
- An entry names its tools in a `Tools` row, one tool per line where
  there are several: each by name, the version it prints, and its build
  in parentheses, a link on a page where the tool has a `url`. Four Nix
  store paths on one comma-separated line wrapped into a dense block. A
  series' entry alone has the row, as it alone has the command. A `url`
  is no part of what an entry ran, so an entry with one still matches a
  base's without.
- A series' entry set beside a base's entry of other tools has the badge
  "tools differ" and a line, "Tools that differ from the base:", with
  each tool by the base's build and the series' build, and by both
  versions where they differ, or with the side that alone names it. The
  two are compared in full, times and samples too, and the reader
  decides whether the comparison holds (`designs/format.md`). "ran
  differently" is for a base that ran another command or environment
  alone. A section whose entries all have the same line has it once,
  under its line of tools, and each entry keeps the badge.
- A section of a build's page whose records all show the same line of
  tools has it once, under its heading, and none under an entry; a
  section of one record does too. Where two records differ, in a `url`
  as well, each keeps the line under its command and the heading has
  none. A section of blktests has a hundred entries, and the same line
  under each says nothing after the first. The report and the page of a series that does not apply name the tools
  under each command: a section there is one entry.
- A build's page has a section per tool, in the order the tools first
  ran: each is placed by the earliest start of any invocation of its
  records there, the series' where it has any and else the base's. Two
  that started together come by name, and a tool with no record that
  could be read comes last. The page then reads as the work went:
  configure, build, checks, tests. By name, the configure comes after
  the tests that ran on its kernel, and a list of tools in the code
  needs a line for each new one. The findings line and the report keep
  the same order.
- A series' output and its base's open in place, by checkboxes that the
  stylesheet reads. Reading either used to mean leaving the diff.
- The index lists each series once, newest first by the cover letter's
  date, 50 to a page, with a findings line per build. Bases have a page
  of their own, and one page holds every row for the search. Every row
  on every page had made a page 173 KB.
- Every listing is of one project: its series, its bases, its search
  page and its stats, with the counts, the pager and the lists of that
  project alone. A record's path names one project and a viewer follows
  one, and a page of every project's rows shows an empty Series table
  where only another project, or only bases, have rows.
- The root pages are the default project's: `linux` where it has rows,
  else the first by name. Any other project's are the same names after
  its own and a hyphen, as `qemu-bases.html`, at the root too, so every
  link on a listing stays relative to the root. No project may be named
  as one of these files.
- The project select is the first control, before the list select, and
  holds the projects that have rows. A choice opens the same view of the
  project chosen: Series stays Series, Bases stays Bases. It is no field
  of the search, so an address carries no project. It needs the page's
  script; with none, the pages of the project shown still read whole.
- A project with bases and no series says so in one line that links its
  Bases, where the Series table would be. An empty table read as a site
  with nothing in it.
- A link out of the site is the project's own: the trees its tags are
  on, the tree a `path:LINE` shows in, the form of a commit's address. A
  QEMU base named `v11.1.0` is no release of the kernel's stable tree.
- The page of no build is named by its configure's target list where it
  has one: of the `configure --target-list=LIST` that passed last, or
  with none passed that ran last. QEMU's make did build, so "no build" is
  wrong for it; a kernel commit's checkpatch keeps it. Only the name
  changes, and the page's path stays `-`.
- A build shows its configuration, arch and compiler apart: a column each
  in a table of builds, a row each in its page's header, and the profiles
  of a configuration separated by commas. A title names it in words, as
  `tinyconfig for x86_64 with clang`. Joined as its address joins them, a
  build of four profiles read as one path of 56 characters,
  `blktests+block-layer+guest+nvm-express-driver/x86_64/gcc`. Addresses
  and the report, in plain text, keep that path. The page of no build has
  none of the three: its name spans the columns, and its header keeps a
  Build row.
- A build's `.config` links from its Configuration row, not from a second
  row of that name.
- A recipient is a mailing list when its series' `series.json` lists
  it. Taking every address without a display name listed maintainers as
  lists (`designs/format.md`).
- A series no commit came from has its row and its page, with how far
  it got where an applied one has its findings: `fetched` where its only
  record is the fetch, `cannot apply` where the tool that applies
  refused it. A producer that watches a mailing list files more series
  than it builds, and a row was the only way to learn that one waits.
  Its page's Thread is the Message-ID a task takes.
- The index leaves out a series fetched only, and a line above its table
  counts them and links the search filtered to them; the search keeps
  every row. Rows with no findings took index pages from the series
  built.
- An entry whose runs measured numbers has a table under its run, a row
  for each metric: the base's samples and the series', each as their
  median, their range and their count, and how far the series' median
  lies from the base's, in percent of the base's with its sign and one
  decimal: `+8.9%`, `-50.0%`. A ratio, `0.500` or `1.50`, left the
  reader to subtract. After the percent comes the 95% confidence
  interval of the shift between the two sides, as
  `+8.9% (+6.1% to +11.4%)`. Its ends are two of the differences of each
  sample of the series from each of the base, sorted: as far in from
  either end as the Mann-Whitney statistic's distribution allows where
  the sides do not differ, with at most 2.5% beyond each. That is the
  interval of the ranks about the Hodges-Lehmann estimate, which assumes
  no normal distribution, and it is closed, which keeps it as sure where
  samples tie. The rankings are counted, so it is exact, up to 50
  samples a side; past that the depth is the normal approximation's,
  rounded down. The ends are differences and not ratios: a ratio has no
  value where a base's sample is 0, as a count of merges is. They are
  given in percent of the base's median, which takes that median as
  known. A base's median of 0 has no percent, and the cell gives the
  difference of the medians and the interval's ends as they are, in the
  metric's unit and with the sign, as
  `+2469600 (+2430036 to +2565612)`. The cell said `n/a` there, and hid
  by how much a count that is 0 on every run of the base rose. The note
  under the table says a cell without `%` is such a difference. No
  bootstrap draws the interval, since a page rendered twice is the same
  bytes. A metric's row says `better` or `worse` only where the
  interval excludes zero, and else `no difference`: ranges that do not
  overlap said nothing of how large a change is or how sure, and three
  samples a side that lie apart do so by chance one time in ten. A
  metric the same in every run of each side has an interval of no
  width, which is a change where the two differ. With a base's median
  of 0 the row is judged as any other is. With fewer than five
  samples on either side the row says `too few samples` and has no
  interval: with four a side the only interval that sure spans every
  difference, which is the rule of the ranges again. Both are badges in
  the grey of a record its series left as it was, as every word of that
  column is a badge: as plain text and as nothing, the two read as rows
  not yet judged. The base's samples are those of its entry that ran the
  same job on a machine of the same `shape`, or of none where the
  series' has none. Both sides' samples are of machines like the one of
  the series' latest run, as run times are, and here like is narrower:
  the same arch, CPU, CPU count, memory to a GiB, `virtual`,
  distribution and kernel command line, and device by its model,
  firmware, transport, size and `nvme` fields and by the type and the
  mount options of its file system. A run that names one of these is
  unlike a run that names none. A base's page takes the machine of its
  own latest run. Runs on any other machine are left out, and the note
  counts them: an NVMe drive and a guest's emulated one are not one
  spread. Memory is to a GiB since two kernels leave a guest different
  totals. The device's `queue` takes no part, since the kernel under
  test makes it and a series may change it. Nor does its `smart` log,
  which every run changes. No verdict comes of a number: a record's
  status says its benchmark ran, and the counts of a page are of
  statuses. Metrics in `B`, `ns` and `K` scale to binary byte units,
  time units and Celsius beside Kelvin, with the recorded number in the
  cell's title, and a single sample reads `81 (1)` rather than `81
  (81..81, 1)`. A note under the table says what a cell holds and what
  the interval is and when a row is judged.
- An entry's run and machine facts sit in a definition list of `Run`,
  `Machine`, `Caches`, `GPU`, `Device` and `Filesystem` rows, aligned
  with `Tools`, each item separated by a middle dot. The exit status
  ends the `Run` row, and the distribution ends the `Machine` row, as
  `debian 13`. `Device` gives the model, firmware, transport, size and
  whether the machine is virtual, and `Filesystem` gives the file system
  type and mount options. On one comma-separated line, a host with four
  cache levels, a GPU and an OS read as a paragraph, and a CPU name with
  a comma blended into the fields after it. The kernel command line lies
  beneath the list, closed, as the full command line does beneath the
  command.
- A device's `queue` attributes, `nvme` Identify fields and `smart` log
  each lie in their own closed block beneath the run's resources. Putting
  all three inside one block buried the SMART log beneath 49 queue
  attributes. Where the series' latest run and that of the base's entry
  it is set against differ in a `queue` attribute, the queue block opens
  with the base's value beside the series' in every row and marks the
  rows that differ, and a line gives each differing attribute. The SMART
  log has no base's column: its counts are the drive's whole life, and
  the difference of two says nothing of the series. Its summary line
  names the temperature, wear, spare and media errors, flagging non-zero
  warnings or media errors, and its table formats known NVMe fields with
  units and byte equivalents. Where the latest run also recorded
  `smart_*` metrics, a `Run` column stands beside `Before` and the write
  and read deltas follow on the summary line.
- An entry's run gives what it took, its `resources`, under the run and
  closed, as its device is: on a line under the run they were 17 figures
  in a paragraph. The line that opens them gives the CPU time, the
  memory peak and the bytes written, those the run recorded, or the
  first three figures it has where it recorded none of them. Inside is
  a table with a row for each figure in the schema's order, named with
  its group, since `stalled` is of three. Where the base's entry that
  ran the same recorded any, its value stands beside the series', and a
  figure one side lacks reads `none` on it. A benchmark's entry of
  several runs gives each figure as a metric's samples are given: the
  median of the runs that are its samples, their range and their count,
  with a note under the table of what a cell holds. The line says of
  how many runs the medians are. The latest run's figures alone read as
  those of every run. A test's entry gives its latest run's, as its time
  is. No row is marked, as better, as worse or as unlike the base's: a
  figure of the cgroup has no better way. For that they are no rows of
  the metrics' table either, where a row is judged. A run that recorded
  its `server` has a second such table under the first, opened by
  "Server's resource usage": the two units are two tables, since a
  reader asks which of them took the memory.
- A record with more than one entry whose runs measured numbers shows
  each on its own, the first to start first: its run, its device and
  its table, set against the base's entry that ran the same, shape
  included. With the latest entry alone, a job run on machines of two
  shapes showed one shape's table, and the other's was on no page. An
  entry of other tools is shown as well, with its own line of tools,
  and where the base has no entry that ran the same it says `ran
  differently` and has no base samples, as a test does: a number
  measured is not dropped because a later run used a newer fio. The
  record is still one in the page's counts, and its id stands before
  the first entry; each entry's id adds the short hash of its shape, and
  after the first entry of a shape its place among them, as `-2`: entries
  of other tools share a shape, and two elements of one id left a link
  to the second at the first. A head names that hash, the first 12
  digits, and the device's `queue`
  attributes the entries differ in with this entry's value, as
  `atomic_write_boundary_bytes 32768`: of the attributes that split the
  entries the same way, the first by name alone, since one setting of a
  drive moved nine attributes together and nine in a head hide the
  verdict. A line under the device gives them all. A head also names
  each tool the entries did not all run the same, by its version where
  they differ in it and by the start of its build otherwise, as
  `vllm rp5sang73s36`: two entries of one name with nothing between
  them read as one run listed twice. The output, its diff
  and the kernel log stay with the latest entry: the text files beside
  the page are that entry's.
- Entries of one record that ran the same command, environment, job and
  shape under one `.config`, and so differ in their tools alone, are set
  against one of them, the reference, each in a second table. A
  benchmark run alone and beside a monitor makes such entries, and one
  under another they left the reader to subtract what the monitor costs.
  The table is the one a series has against its base, from the same
  functions: the reference's samples where the base's samples are, the
  same interval, five samples a side, and on both sides the samples of
  machines like the entry's latest run. The reference is the entry whose
  tools every other of them ran too, the run without the monitor. Where
  none is, as between two builds of one tool, it is the first of them on
  the page, the one that started first: a later entry then changes what
  the others are set against only where every other ran its tools too.
  Entries of the same tools differ in what they printed and are not set
  against each other; the first of them is the reference where their
  tools make it one. Each column of samples is headed by its side's
  tools that the two differ in, as chips: `monitor none` and
  `monitor 0.3`. A line over the table names the reference the same way
  and links its entry, since of three entries those tools can name two:
  a head has every tool the three differ in, and `monitor none` is in
  the head of each entry without the monitor. Where the reference has no
  runs on a machine like the entry's latest run, the note alone shows
  without repeating the metrics beside a column of `none`. Two entries
  that no tool names apart, as two builds of one name in an entry leave
  them, have no table. Neither column is headed Base or Series: on a series' page both
  sides are the series' runs, and the table against the base stands
  before this one. The reference has no second table, and a second table
  has no row of run time, which a series has against its base. Two
  entries of kvcache-bench that the build of vLLM alone set apart had
  one run each, and every row reads `too few samples`.
- An entry whose runs counted histograms has them under its tables of
  metrics, closed, as its device and its resources are: a monitor
  beside one benchmark counts some 30, a latency and a size for each
  class of command and an alignment for each size, and open they are
  several screens before the output. The line that opens them says how
  many they are and of how many runs. Each histogram inside is closed
  too, under its name, its unit and its total, with a row for each
  bucket: its values, its count, its share of the total in percent and a
  bar. They are not grouped: a name is the producer's, and a prefix
  read out of it would follow one producer's own. The counts are added
  over the runs on machines like the latest run's, the runs a metric's
  samples are of, and the note counts those left out. Buckets of two
  runs are one where both bounds are the same; a run that counted by
  other bounds keeps its buckets, in their place by where they start. A
  median of each bucket would give counts that add up to no run's total.
  A bucket of one value reads as the value, and any other as
  `[4 KiB, 8 KiB)`, which says that the end is not counted. Bytes are in
  the largest binary unit that holds a bound whole, so none is rounded,
  and nanoseconds in the largest unit they fill, to three digits: a
  log2 bound, 1048576 ns, is a round number in no unit, and the cell's
  title keeps it as recorded. A share under 0.05% reads `<0.1%`, since
  12 of 70 million read as `0.0%`, a bucket that counted nothing. A bar
  is as long as its count is to the largest count of its histogram, as
  bpftrace draws one: against the total, the bars of a histogram spread
  over twenty buckets are all short. The content security policy
  allows no `style` attribute, so a bar is the `rect` of an SVG, as the
  charts' marks are. Nothing sets the histograms of a series against
  its base's, or an entry's against its reference's: a distribution has
  no better way (`designs/format.md`), and each entry shows its own.
- The head of an entry whose runs measured numbers gives how many ran
  and their time together, `10 runs, 300 s total`, where they are more
  than one, and the run's line says `latest of 10 runs` before that
  run's own start and time. A test's head gives the latest run's time,
  and counts its runs in the badge only where they decide the verdict;
  a benchmark's runs are each a sample of its table, and `pass 30 s`
  read as one run of 30 s where ten had run. The time is in seconds as
  every other is. Both sides' medians still follow where they lie
  apart.
- A whole row is a link. Safari positions no table row, so the link's
  box is each cell and not the row.
- The series table has a fixed layout with one set of column widths. A
  long row on one page otherwise moved every column on the next.
- The bases table is one page, and sizes its columns by what they hold,
  the commit kept on one line. At a fixed 170 pixels the Producer column
  held about 19 characters and broke `kdevops-ng 571cb7d-dirty` in two,
  five producers into ten lines, beside a Builds column left mostly
  empty. Each build there has a line of its own, since commas separate
  a build's profiles.
- A page's parts stack in block flow. WebKit does not always lay a
  grid's rows out again when a `details` element in one changes height,
  and drew one section over another.
- The charts are SVG, each mark a link to the series behind it. Build
  times are coloured by machine, since minutes compare only between like
  machines.
- About and Settings open as pop-ups by the `popover` attribute, which
  needs no script, and remain as pages for a browser without it.

### Report

- Each series gets its report as a plain-text reply to its cover
  letter, linked from its page. A series goes to a mailing list, so its
  results must be able to go back there. Nothing here mails it.
- The report's counts come from the function that fills the page's row,
  so the two cannot disagree. Two renders of the same tree are the same
  bytes.
- A finding where the series failed has a section: introduced, failing
  on both with new findings, failing where the base skips, or a skip not
  expected. Every other finding is named by its key under its group, a
  build at a time, and links to its record where the site has an address.
  One report counted 12 unstable tests, 7 failing where the base skips
  and 9 skipped, and named none of the 28.
- The report says how to get its findings again: the commit tested,
  fetched from the public tree its `series.json` names, with the base
  beside it, or else the series applied again; then each section's
  command. Run by hand without them, a warning came back on another line
  of another commit. A series applied again has other hashes: git
  commits its tip with the identity and the date of the machine that
  applies it, and no producer fixes either.
- The report names no environment for the tools. kdevops-ng runs on a
  distribution's packages as well as in its own Nix shell, and the
  reader chooses. Each section gives the versions its record ran.
- Where kdevops-ng alone ran a series' records, the report gives its
  checkout at the revision the records name, or lists the revisions they
  name, and its tasks that apply the series, configure and build each
  build, and run each section's command. A blktests section showed
  `check nvme/006`, which no one can run as it stands: it runs as root
  in a guest that boots the build. A build's `.config` comes from the
  site, since another revision of the producer may make another. Any
  other producer's records show their commands alone.

### Rendering

- Rendering again into the same `--output` replaces a site whole, once
  the new one is written beside it. A site is marked by a `.render` file,
  and any other directory that is not empty is refused and left alone.
- The renderer renders once and exits. What keeps a site current and
  serves it is three systemd user units: a path unit on the tree starts
  the render, and Python's own file server serves what it wrote. Nothing
  of the renderer's runs for a while, scans the tree or polls it.
- The units serve the one tree `krecord` writes by default,
  `~/.local/state/krecords`. Named for a tree by its escaped path, they
  put `systemd-escape` in every command for a second tree that no one
  kept. Another tree is a drop-in.
- `--list` prints a project's series as lines of text and writes no
  site, from the functions that fill the index: its order, a row's title
  and its state, which for an applied series is its findings lines'
  counts summed over its builds and their groups, then those it
  introduced and those unstable. Each group in its own words made one
  state 83 characters, and every line as wide. A second program would
  read the tree its own way, and the two would disagree. It prints
  columns to a terminal and tabs to a pipe, and pages nothing: `less`
  does. Nothing shows as running, since a run is recorded when it ends.
- A string of a record reaches a terminal without its control and format
  characters. A record is not trusted, and a subject with an escape
  sequence would otherwise retitle the window or hide a line.
- A path unit sees a change in the directory it watches and none below
  it, and records lie several levels down. Whatever writes a record
  touches the top of the tree afterwards, as `krecord` does. The page
  also shows each record's last commit, and commits come after the
  writes, so the unit waits for the reflog of HEAD too: any committer,
  a producer or a person, renders the page without knowing of it.

## Open questions

1. `commands.json`. The renderer takes the build each entry names, and
   does not read the list: an entry of make that names no build shows on
   the page of no build.
2. One producer's ways. The task of kdevops-ng that reruns each record
   is a table in the renderer, and a producer's version links to its
   commit only for that name. The table stays there
   until a record names the task that made it. The other way is an
   optional field of each invocation that the producer writes: its own
   command that ran the entry, which the report shows as it is. The
   renderer then knows no producer, and the format gains a field.
3. Where a line of code is shown. A `path:LINE` links to one published
   tree for each project, fixed in the renderer.
4. The older tests' records. Most of their trees predate fields the
   format now requires, and only one class of tests runs `validate` on
   what it renders.
5. Whether `slower` is a finding. The counts, the findings line and the
   report leave it out, as they leave out a benchmark's `worse`.
   Counted, a series that slows a test on every run would reach its
   thread.

[bodnuti]: https://github.com/moto-timo/bodnuti
[sashiko]: https://github.com/sashiko-dev/sashiko
