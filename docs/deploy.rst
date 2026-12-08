.. SPDX-License-Identifier: copyleft-next-0.3.1

==========
Deployment
==========

The three programs are scripts under :src:`format`, each run from a clone
or under its name on ``PATH``: ``krecord`` writes records, ``validate``
checks them and ``krender`` reads them. They need `Python`_ 3.13 or later
and `Git`_, and ``validate`` also needs `jsonschema`_
(``python3-jsonschema``).

.. code-block:: console

   $ git clone https://github.com/linux-kdevops/kresults.git
   $ cd kresults
   $ ln --symbolic --verbose "$PWD/format/krecord.py" ~/.local/bin/krecord
   $ ln --symbolic --verbose "$PWD/format/render.py" ~/.local/bin/krender

With `Nix`_, the flake installs all three and the units:

.. code-block:: console

   $ nix profile add .#kresults

Write records
=============

Name your :term:`lab <Lab>` once, in lowercase letters, digits and ``-``:

.. code-block:: console

   $ git config --global kresults.origin my-lab

``krecord`` writes each kind of file by a subcommand: ``run``, ``series``,
``objects``, ``blktests``, ``lore`` and ``sample``. ``files`` and
``find`` print what they read and write none. Options with no
subcommand are those of ``run``.
``changed`` lists the directories a filing changed and ``commit`` commits
one of them: ``krecord changed --help`` and ``krecord commit --help`` say
how.

``krecord`` files a :term:`record <Record>` of one run of a command. Run
the command as a transient `systemd`_ user unit, in the tree, and name
``krecord`` as the unit's ``ExecStopPost=``:

.. code-block:: text

   $ systemd-run --user --unit=make-build --wait --collect --verbose \
       --setenv=PATH \
       --working-directory="$PWD" \
       --property=StateDirectory=krecords \
       --property=StandardError=append:"$PWD/build/make.stderr" \
       --property=ExecStopPost='-env krecord --command make
           --config build/.config --configuration tinyconfig
           --output-file build/make.stderr
           --producer by-hand --producer-version 1' \
       make O=build

systemd runs ``krecord`` when the command exits, pass or fail, with its
exit status. The record's output is the lines of each ``--output-file``,
in the order given: a path from the working directory, or an absolute
one. Here that is make's standard error, so the journal has make's
progress and the record does not. A tool that reports on standard output,
as ``checkpatch.pl`` does, has a ``StandardOutput=append:`` file too,
named first. A file that does not exist holds no line. A run whose
output holds a line that ``--skip REGEX`` matches is filed as a ``skip``
whatever its exit status, with the first such line alone as its output:
the producer gives the line its tool prints where it did none of its
work, as kbuild's of a checker it could not use. ``krecord`` reads
the rest from the unit: the resource usage of the run from its cgroup, its
start time from :cmd:`systemctl`, and the commit, the ``.config`` and the tools'
builds from the tree and the host.

The files take what ``krecord`` itself prints, which is in no record, and
stay when the unit ends: remove them before the unit runs again, or
``append:`` adds the next run's lines to them. ``truncate:`` empties a
file again before ``ExecStopPost=`` runs, and leaves ``krecord`` nothing to
read.

A producer can file a run later, once the unit is gone, with
``--unit FILE``. The unit's own ``ExecStopPost=`` then prints to ``FILE``
what ``krecord`` would read of the unit, each line after ``unit:`` and a
space:

- a line of a file of the unit's cgroup, as ``cpu.stat:usage_usec 1500000``;
- the machine, as ``machine.arch:x86_64``, ``machine.cpus:16``,
  ``machine.cpuinfo:`` with the ``model name`` line of ``/proc/cpuinfo``,
  ``machine.meminfo:`` with its ``MemTotal`` line, and ``machine.lscpu:``
  with each line that ``lscpu`` prints;
- ``ExecStart``, ``Environment``, ``ExecMainStartTimestamp`` and the two
  ``ExecMain...TimestampMonotonic`` properties, as
  ``systemctl show --timestamp=unix`` prints them;
- ``EXIT_CODE`` and ``EXIT_STATUS``, as systemd gives them to
  ``ExecStopPost=``.

``krecord`` takes the run's times, command line, variables, exit status,
resource usage and machine from those lines, so it may run on another
machine than the unit did. The marked lines are left out of the record's
output where ``FILE`` is an ``--output-file`` too. So is each line that
Bash traced of the unit's command, which starts with ``$`` and a space:
a trace names the tree's path, and two runs of one tool would differ by
it alone.

Records go to ``~/.local/state/krecords`` unless ``--records`` names
another tree, and the run is ``manual`` unless ``--run`` names it. The
record's name comes from the line of :src:`format/commands.json` whose
``argv`` the command matches, and ``--output`` names one no line matches.
The tools are the command's own, the compiler the ``.config`` names, and
any ``--tool``. The variables recorded are those the list names for the
command's tool, and any ``--env``. A producer whose settings are a file,
as a drop-in is, names its version by ``--producer-tree``, a directory
whose Git tree describes the producer.
``--configuration-file`` names a file another command left in the build,
and ``{configuration}`` in ``--output`` and ``--command`` stands for what
it holds. So do ``--range`` or ``--range-file``, whose ``{range}`` and
``{base}`` name the commits a tool read; ``--file`` takes the name of what
the command worked on, and ``{file}`` stands for it; ``{compiler}``, in
``--output`` alone, names the build's compiler. ``--arguments-file`` names
a file that holds the arguments that change from one run to the next, one
a line, and the record's
command is ``--command`` with each after it, quoted where a shell needs
it. ``--message-id-file`` names a file that holds the Message-ID
of the series a tool took, and the record lies under the Message-ID,
not the tree's commit, in the day the series was posted. ``--mbox`` then
names the thread the tool saved, as ``b4 mbox`` does, and ``krecord``
writes the series' own ``series.json`` from the message of that
Message-ID in it: the subject, the author, the date, which names the
day. An mbox without the message leaves that file alone. A later run
finds the day where the first one filed the series.

A run the format cannot file leaves no record: ``krecord`` says why in one
line and exits 0. That is a run with no lab named, outside a Git work
tree, whose ``--config`` file is missing, that a signal ended, or of a
series by its Message-ID that no mbox and no run before it dates.

``krecord series`` writes the ``series.json`` of a range of commits. Run it at
the top of the tree with their range, ``BASE..TIP``, or ``BASE..`` for the
tree's ``HEAD``:

.. code-block:: console

   $ krecord series --range v7.3..xfs-fix

It names the base, the commits the base lacks and the files they change
in the tip's directory, which lies in the directory of the series the
commits came from, under the day of its first message. For a series that
came from no message, the tip's directory lies directly under the day of
its commit. What ``krecord run`` filed of the tip before moves there, and
the ``series.json`` it left is replaced. It takes ``--project`` and
``--records`` as ``krecord run`` does, and exits 1 with the reason when
the range names no such commits.

For commits applied from a mailing list, ``--mbox`` names the thread
they were posted as, an mbox that ``b4 mbox`` wrote:

.. code-block:: console

   $ krecord series --range v7.3.. --mbox cover.mbx

The series takes its Message-ID from the thread's first message, the one
that answers no other, and its cover letter when that message is one. A
file that does not exist names no message, so a producer may pass the
option on every run. Neither does a thread left from another series,
which ``krecord series`` names on standard error: each commit's subject must be
that of a patch of the thread, at the revision of its first message.
``krecord series`` exits 1 on a file it cannot read, or whose Message-ID holds a
``/``.

A range whose tip is its base names the base alone. ``krecord series`` writes
its ``series.json`` under its release, with the trees that hold the base now,
and replaces the one ``krecord run`` left. It exits 1 with ``--mbox``, or for a
commit filed as the tip of a series:

.. code-block:: console

   $ krecord series --range 7e1392a42ea2..7e1392a42ea2

``krecord objects`` writes the objects one build compiles from a series. Run it
at the top of the tree once the build is done and ``krecord series`` has named
the series, with the ``.config``:

.. code-block:: console

   $ krecord objects --config build/.config

It lists the objects the build compiles from the series' C files, and the
C files it does not compile, in ``objects/`` of the commit's directory,
named by the hash of the ``.config``. It takes ``--project`` and
``--records`` as ``krecord run`` does, and ignores ``--configuration`` and
``--configuration-file``. It exits 1 with the reason when the commit has
no series or the build is not finished.

``krecord files`` prints the other files of a series that a check reads, and
writes nothing. Run it as ``krecord objects``, built or not:

.. code-block:: console

   $ krecord files --config build/.config
   source=block/bio.c
   source=include/linux/bio.h
   sources=2
   header=include/linux/bio.h
   headers=1
   sphinxdirs=0
   uapi=no
   kconfig=no
   maintainers=no
   documentation=no
   doctools=no
   rust=no

``source=`` is each C file and header the series changes, ``header=``
each header a build of the ``.config``'s architecture can compile, and
``sphinxdir=`` each directory of ``Documentation`` with an ``index.rst``
that it changes, each list with its length. The last six say whether a
path the series changes, adds or deletes lies in that part of the tree:
the UAPI headers, a ``Kconfig`` file, ``MAINTAINERS``, ``Documentation``,
the documentation's tools and the Rust code. ``rust`` is ``yes`` only
where the ``.config`` has ``CONFIG_RUST`` too.

``krecord blktests`` files the results of a `blktests`_ run, one record for
each test. Run it at the top of the tree of the kernel that ran, with
the directory the run wrote and the build as ``krecord run`` takes it:

.. code-block:: console

   $ krecord blktests --results results --config build/.config \
       --configuration defconfig --producer NAME --producer-version 1

The directory holds ``machine/``, the facts of the machine under test,
and what ``check`` printed for each group asked for, as ``NAME.stdout``:
a test that did not run is a skip with the reason printed there, and
a test that ran on a device takes the device's name from there. Either
leaves no record without its line. A ``machine/url`` the run copies there
is the ``url`` of blktests, where its source can be read. A
``machine/tools`` the run copies there lists the tools the machine had
as the run started, as :doc:`format` gives the file, and each is a tool
of every entry, after blktests. A ``machine/devices`` lists the machine's
device links, as
``find /dev/disk/by-id /dev/mapper -mindepth 1 -maxdepth 1`` prints them,
and a test's ``TEST_DEVS`` is the link with the name ``check`` printed,
else ``/dev/`` and that name. ``--qemu FILE``
names the QEMU of the machine as the last tool. A result filed already
is left as it is, and one that ``check`` was writing when it stopped, with
no status or no date, leaves no record.

``--console FILE`` names the guest's console text during the run, as its
serial console printed it, each line maybe after a prefix such as the
journal's. blktests writes ``run blktests TEST at DATE`` to the kernel log
as each test starts. A test whose line there is followed by a panic, an
oops, a ``BUG`` or a hang, before the next such line or the next boot, and
that has no result of that date, is a ``fail``. Its output is the console
from that line, at most 20 lines above the first sign of the crash and 200
from it on, and it ran on the device ``check`` printed as it started it. A
test stopped without a crash, as by a reboot of the host, leaves no record.
Each test the machine crashed in is a line of standard output:
``crashed=TEST`` where it is filed, now or before the run resumed, and
``crashed_unfiled=TEST`` where nothing kept the device it ran on.
Each test's lines there, from its line to the next test's, give the kinds
of warning it printed, which its invocation keeps. Of a run that timed
out, and of a series' run that regressed against its base, the lines are
kept as ``kmsg/HEX.log`` under the commit, and its page shows them:
:doc:`format` says when a run regressed. File the results of the base
before the results of the series. Of a series' run,
``introduced=TEST DEVICE`` names a test that failed where the base's run
of it passed, or crashed the machine where that run did not fail, and
``fixed=TEST DEVICE`` one that passed where the base's run failed, on standard
output. ``DEVICE`` is the directory of the test's record, as
``nodev_tr_tcp``: a test may turn one way on one device and the other way
on another. A run is set against the base's run whatever tools each
named. Where they differ a line ``tools_differ=`` follows, with each tool
by the base's build and the series' build, as
``fio (debian:fio 3.39-1 -> debian:fio 3.41-1)``, or with the side that
alone names it, as ``nvme 2.13 (debian:nvme-cli 2.13-2) in the series
only``. ``krecord fstests`` and ``krecord pynfs`` print the same line.

``--turned GROUP`` prints those two facts again from the records, for
each test of a group that a run on the tree's ``HEAD``, under a
``.config`` of the same SHA-256, turned against the base's run, and files
nothing. It reads no results, so it also names a test that a filing
before a crash turned:

.. code-block:: console

   $ krecord blktests --turned nvme --config build/.config
   fixed=nvme/062 nodev_tr_tcp
   introduced=nvme/045 nodev_tr_loop

``--shape HEX`` names the machine under test by the SHA-256 of what makes
it. With it, each group whose ``GROUP.done`` the directory holds, which
the machine writes once ``check`` exits, is filed as a run of its own,
``blktests/GROUP.json``. ``--find GROUP`` then says whether a run of the
tree's ``HEAD`` would repeat one filed before, and files nothing:

.. code-block:: console

   $ krecord blktests --find block --shape HEX --config build/.config \
       --blktests v2026.10.01-3-g0123456789ab \
       --qemu ~/.local/bin/qemu-system-x86_64
   found=yes
   record=/home/user/.local/state/krecords/linux/v7.4/v7.4-rc2-470-g7e1392a42ea2/blktests/block.json
   run=1042
   started=2026-11-17T18:02:52Z
   status=pass
   tests=51

A run is the same when the commit, the SHA-256 of the ``.config``, the
build of blktests as ``machine/version`` gives it, the QEMU and the shape
all match, whatever tools ``machine/tools`` named, and its group ran to
the end. Without one it prints
``found=no``. A single run reused says nothing of a test that passes and
fails by turns: running the base again adds the runs that show it.

``krecord pynfs`` files the results of `pynfs`_ runs, one record for
each test. Run it in the tree of the kernel under test, with the
directory the run copied its results to: ``machine/`` as above, and for
each minor version it tested, as ``4.1``, the file ``testserver.py``
wrote with ``--json``, what it printed, and what the service manager
shows of the unit that ran it:

.. code-block:: console

   $ krecord pynfs --results results --config build/.config \
       --configuration-file build/.config.name --producer kdevops-ng \
       --producer-version v0.1

A test's verdict is the word ``testserver.py`` printed of it between its
two rows of stars: ``PASS`` is a pass, ``FAILURE`` a fail, ``WARNING`` a
pass that keeps the warning as its output, and ``UNSUPPORTED`` and
``OMIT`` a skip with what pynfs printed under it. ``OMIT`` is a test
left out since one it depends on did not pass, which ``testserver.py``
prints with ``--showomit``. The JSON alone tells a failure from the
rest. pynfs dates no test and exits for the whole run, so each record
has the time its run started and the exit status of ``testserver.py``,
as the manager stamped them, with the test's own seconds. A test that
was not asked for leaves no record, nor does a version whose run did
not end.

``--shape HEX`` files the whole run of a version as well, as
``pynfs/nfs4.1.json``, with the flags ``testserver.py`` took, its exit
status, how long it took and how many tests it filed. ``--find`` then
says whether a run on the tree's ``HEAD`` would repeat one, as it does
for a blktests group, and ``--turned`` names each test a series' commit
turned against its base:

.. code-block:: console

   $ krecord pynfs --find nfs4.1 --shape HEX --config build/.config \
       --pynfs pynfs-0.5-4-ge315fb8 --qemu ~/.local/bin/qemu-system-x86_64
   found=no
   $ krecord pynfs --turned nfs4.1 --config build/.config
   introduced=EID4

``krecord fstests`` files `fstests`_' reports the same way, one record
for each test of a ``result.xml`` that ``check -R xunit`` wrote, as
``fstests/SECTION/generic/001.json``. The directory holds ``machine/``,
and for each run a directory of its name with a report a section,
``auto/nfs_v42/result.xml``, and ``auto.done``, what the service manager
shows of the unit that ran ``check``. A skip keeps its reason and a
failure its message and the difference from the expected output. The
report dates the run and no test, so a record has the time its run
started. ``--shape``, ``--find`` with ``--group`` and ``--turned`` work as
for ``krecord pynfs``, for a section:

.. code-block:: console

   $ krecord fstests --find nfs_v42 --group auto --shape HEX \
       --config build/.config --fstests v2026.11.01-3-g0123456789ab \
       --qemu ~/.local/bin/qemu-system-x86_64
   found=no

A run whose name ends in ``.requirements`` stopped each test after what
it requires of the system, and leaves no record.

``krecord find`` says whether the records hold a run of any command that
a run on the tree's ``HEAD`` would repeat, and files nothing. Run it at
the top of the tree, with the record's path under the commit, the
``.config`` and each tool the entry names:

.. code-block:: console

   $ krecord find --record sparse/init/main.o.json --config build/.config \
       --tool sparse --tool gcc --command 'make -s C=2 init/main.o' \
       --env ARCH=x86_64
   found=yes
   record=/home/user/.local/state/krecords/linux/v7.4/v7.4-rc2-470-g7e1392a42ea2/sparse/init/main.o.json
   run=1042
   started=2026-11-17T18:02:52Z
   status=fail
   exit=2

``--tool NAME`` takes the build of the ``NAME`` on ``PATH``, as
``krecord run`` names it, and ``--tool NAME=BUILD`` the build given. The
run must have named those tools and no other, under a ``.config`` of the
same SHA-256, and ended with a verdict. ``--command`` and ``--env``, when
given, must match as well, every variable of the environment. Without
such a run it prints ``found=no``, and it exits 1 with the reason where
it cannot search.

A producer that files its run with ``krecord run`` asks with the same
options instead, ``--output`` in place of ``--record``:

.. code-block:: console

   $ krecord find --command 'make C=2 CF=-Wsparse-error {file}' \
       --file init/main.o --config build/.config \
       --configuration-file build/.config.name \
       --output 'sparse/{file}.json' --tool sparse

The tools are then those ``krecord run`` would name, the build's compiler
among them, each of the build on ``PATH``, and the environment the
variables set that ``commands.json`` lists for the command. ``--range``
names the commits a check read, whose record lies under the last of
them.

``krecord lore`` files the :term:`series <Series>` of a maildir that
lorefetch fills, each under its Message-ID in the day it was posted. Run it
once lorefetch has added the threads that match a query, with the maildir
and that query:

.. code-block:: console

   $ krecord lore --maildir lore --query 's:PATCH AND d:3.days.ago..' \
       --producer NAME --producer-version 1

:doc:`format` says which threads are series. ``--lorefetch DIR`` names
the directory an install of lorefetch left, with ``version``, the
``git describe`` of its source, and ``url``, where that source can be
read. Without it lorefetch is the one on ``PATH``, named by its store path
or its package. ``--tools FILE`` names a file of the tools the fetch
captured as it started, in the form of ``machine/tools``: its line of
lorefetch names the tool, and neither ``--lorefetch`` nor ``PATH`` is
read. Beside the record of the fetch it writes the series' own
``series.json``, and none of the mail. A series filed already is left as it
is, and one that lacks its ``series.json`` gets it.

``krecord sample`` files one run that a machine under test made earlier,
as a benchmark run is. Run it at the top of the tree of the kernel that
ran, with the build as ``krecord run`` takes it and what ``krecord run``
reads of its unit given by options. It exits 1 for a run it could not
file, and 0 for one filed already. One run of `fio`_ on a guest:

.. code-block:: console

   $ krecord sample --command 'fio atomic-merge.fio' \
       --output fio/qemu-nvme-ctrl/atomic-merge.json \
       --exit 0 --started 2026-11-18T12:00:00Z --seconds 60 \
       --machine results/machine --install results/machine \
       --qemu ~/.local/bin/qemu-system-x86_64 --shape HEX \
       --device results/device.json \
       --metrics results/atomic-merge.metrics --job atomic-merge.fio \
       --histograms results/atomic-merge.histograms \
       --resources results/atomic-merge.cgroup \
       --output-file results/atomic-merge.stderr \
       --config build/.config --configuration defconfig \
       --producer NAME --producer-version 1 --run 1042

``--machine`` names the directory with the facts of the machine under
test, ``arch``, ``cpuinfo`` and ``meminfo``, and ``--install`` the one
with the ``version`` and the ``url`` of the command's tool, both as
``krecord blktests`` reads them from ``machine/``. An ``os-release`` and a
``cmdline`` in the directory of ``--machine``, copies of ``/etc/os-release``
and of ``/proc/cmdline``, name the distribution and the kernel command line,
as :doc:`format` gives a ``machine``'s. A ``tools`` file in the
directory of ``--machine`` names the tools instead, the command's tool on
its first line, and ``--install`` is then not read. Without the file
``--install`` is required. ``--started`` is in UTC. ``--output``,
``--output-file`` and ``--env`` are the options of ``krecord run``, and
``--qemu`` and ``--shape`` those of ``krecord blktests``. The machine is
recorded as virtual with ``--qemu``, and as not virtual without.
``--device`` names a JSON file of the device the command ran on, as
:doc:`format` gives an invocation's ``device``, and ``--output`` then
names the record's directory for the device's model. A run on real
hardware takes neither ``--qemu`` nor ``--shape``.

``--metrics`` names a file of the numbers the run measured, one a line:
the name, the value, the unit and ``higher`` or ``lower``, the way the
value improves, with a tab between them. A count has an empty unit:

.. code-block:: text
   :caption: results/atomic-merge.metrics

   iops	12000	1/s	higher
   write_merges	3		higher
   clat_p99	850000	ns	lower

``--histograms`` names a file of the distributions the run counted, one
bucket a line: the name of its histogram, the unit of its bounds, where it
starts, where it ends, and its count, with a tab between them. A bucket of
one value has an empty end. The lines of one name make one histogram, in
any order, and a line with a count of 0 is left out of the record:

.. code-block:: text
   :caption: results/atomic-merge.histograms

   nvme_write_size	B	4096		70479594
   nvme_write_size	B	65536	131072	12
   nvme_write_latency	ns	8192	16384	0
   nvme_write_latency	ns	16384	32768	70479606

``--resources`` names a directory with a copy of the files of the cgroup
the command's unit ran in, made on the machine under test as the unit
ended: ``cpu.stat``, ``cpu.pressure``, ``memory.peak``,
``memory.swap.peak``, ``memory.pressure``, ``memory.events``,
``memory.stat``, ``io.pressure``, ``io.stat`` and ``pids.peak``. The
invocation keeps what they count as its ``resources``, and a file the
copy lacks leaves its figures out. ``--server`` names such a directory
for the unit of a server the command ran against, copied as the command
ended, and the invocation keeps it as its ``server``.

``--job`` names the job file the command ran, which the entry names by
its hash. Each further run is one more invocation of the same entry, and
a run filed already, by its producer, run and start, adds nothing. A
line of the file that is not as above leaves no record, with the reason.

Commit records
==============

A tree of records kept in Git takes one commit for each series, with
the base staged beside it, if any, or for one commit with no series.
``krecord message`` prints the message of that commit, from what the
index of ``--records`` stages. In the tree of records:

.. code-block:: console

   $ git add linux/2026/11/15/20261114-nvme-v1-0-0123456789ab@example.org \
       linux/v7.4/v7.4-rc2-470-g7e1392a42ea2
   $ krecord message --records .
   linux: 2026/11/15/20261114-nvme-v1-0-0123456789ab

   [PATCH 0/2] nvme: a topic
   <20261114-nvme-v1-0-0123456789ab@example.org>

   Applied as v7.4-rc2-472-gc05380122469 on v7.4-rc2-470-g7e1392a42ea2.
   $ krecord message --records . | git commit --signoff --file -

The subject is the project and the series' directory under it, without
the domain of the Message-ID, and at most 72 characters. With no series
staged it names the commit's directory, as
``linux: v7.4/v7.4-rc2-470-g7e1392a42ea2``. The body gives what the paths
do not: the subject the series was posted with, its Message-ID and the
base each of its commits was applied on, or else the commit's base. The
message has no trailer: ``--signoff`` adds the committer's.
``krecord message`` exits 1 with the reason when nothing is staged, when
the paths staged span two series, or two commits and no series, or when
one lies outside the days and releases of a project.

Validate records
================

.. code-block:: console

   $ format/validate.py --records ~/.local/state/krecords
   $ nix run .#validate -- --records ~/.local/state/krecords

``validate`` prints each file that breaks the format, and why, and exits 1
if any does. It refuses a version it does not know. A
:term:`producer <Producer>` complies with a version of the format when
``validate`` accepts every file it writes.

Render records
==============

``krender`` writes a tree of records as a static site, plain HTML and CSS
that reads the same with no script:

.. code-block:: console

   $ krender --records ~/.local/state/krecords --output public

Rendering again into the same ``--output`` replaces the site. Its About
page says how to read it.

Where the runs of an entry measured numbers, its page has a table of them, and
the note under a table says what its cells hold. An entry of a series is set
against the entry of the base that ran the same. Entries of one record that
ran the same job and differ in their tools alone, as a benchmark alone and
beside a monitor, are set against one of them in a second table: the entry
whose tools every other ran too, or else the first that started.

Where the runs counted histograms, the entry has them under its tables, closed:
each with the counts of the runs added, and a row for each bucket with its
count, its share of the histogram and a bar.

``--list`` in place of ``--output`` prints the :term:`series <Series>` of
one project instead, a line each and the newest first, and writes nothing:

.. code-block:: console

   $ krender --records ~/.local/state/krecords --list
   STATE                    DATE        PATCHES  MESSAGE-ID     SUBJECT
   fetched                  2026-11-18  1        a@example.org  [PATCH] nvme: a
   cannot apply             2026-11-17  5        b@example.org  [PATCH v2 0/5] b
   9 records, 2 findings    2026-11-15  2        c@example.org  nvme: c

The state is the one the search page shows: ``fetched`` for a series
nothing has applied, which the index leaves out, ``cannot apply``, or how many records an applied series has and
how many findings the index counts in them against its
:term:`base <Base>`, with how many of those it introduced and how many are
unstable: tests whose runs on one kernel both passed and failed, by counts
chance could give. The date is
that of the first message, in UTC. A run is recorded when it ends, so the
listing has no series that is still running. ``--project NAME`` lists another
project than the one the site's root pages are of.

On a terminal the fields stand in columns. Into a pipe they are apart by
tabs, under the same header, so a pager shows them ragged unless
:cmd:`column` lines them up first:

.. code-block:: console

   $ krender --records ~/.local/state/krecords --list \
       | column --table --separator "$(printf '\t')" \
       | less --chop-long-lines

Serve a site
============

Three user units under :src:`units/user` keep a site of
``~/.local/state/krecords`` current and serve it on 127.0.0.1, port 8002:

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Unit
     - Description
   * - ``kresults-serve.service``
     - Serves the site. Starting it starts the other two.
   * - ``kresults-render.path``
     - Watches the top of the records tree.
   * - ``kresults-render.service``
     - Runs ``krender`` once, into ``~/.cache/kresults/site``.

Link the units once, then enable the one that serves:

.. code-block:: console

   $ systemctl --user link "$PWD"/units/user/kresults-*
   $ systemctl --user enable --now kresults-serve.service

Installed with Nix, the units to link are
``~/.nix-profile/lib/systemd/user/kresults-*``.

The path unit watches the top of the tree, since `inotify`_ reports
nothing from below a directory. ``krecord`` touches it after it writes, and
a producer that writes records itself does the same. It also watches
``.git/logs/HEAD``, which each commit of the records appends to, so a
commit made after the records renders the page again.

A drop-in (:cmd:`systemd.unit`) changes a setting, such as the port:

.. code-block:: console

   $ mkdir --parents --verbose ~/.config/systemd/user/kresults-serve.service.d

.. code-block:: ini
   :caption: ~/.config/systemd/user/kresults-serve.service.d/port.conf

   [Service]
   Environment=PORT=8080

.. code-block:: console

   $ systemctl --user daemon-reload

Another records tree takes a drop-in on each of the two render units, for
the two ``PathChanged=`` and ``ExecStart=``. An empty ``PathChanged=``
first clears the two the unit has.

:cmd:`journalctl` ``--user-unit kresults-render`` has each render, and why
one failed.

Stale site
==========

Records are filed and the page does not change: the unit that watches
the tree has stopped. It watches through `inotify`_, of which a user
has a fixed number of instances, 128 by default. A host with many
units running reaches it, and the path unit then fails with ``Too many
open files``:

.. code-block:: console

   $ systemctl --user status kresults-render.path
   × kresults-render.path - kresults Records Watch
        Active: failed (Result: resources)

Start the watch again and render once, then load the page again:

.. code-block:: console

   $ systemctl --user restart kresults-render.path
   $ systemctl --user start kresults-render.service

Raise the limit so it does not come back, now and at each boot. Both
lines need root:

.. code-block:: console

   $ sudo sysctl fs.inotify.max_user_instances=1024
   $ echo 'fs.inotify.max_user_instances=1024' |
       sudo tee /etc/sysctl.d/90-inotify.conf

.. _fstests: https://git.kernel.org/pub/scm/fs/xfs/xfstests-dev.git/about/
.. _pynfs: https://github.com/linux-nfs/pynfs
.. _blktests: https://github.com/linux-blktests/blktests
.. _fio: https://github.com/axboe/fio
.. _Git: https://git-scm.com
.. _inotify: https://man7.org/linux/man-pages/man7/inotify.7.html
.. _jsonschema: https://python-jsonschema.readthedocs.io/
.. _Nix: https://nixos.org
.. _Python: https://www.python.org
.. _systemd: https://systemd.io
