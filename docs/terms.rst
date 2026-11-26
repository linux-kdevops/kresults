.. SPDX-License-Identifier: copyleft-next-0.3.1

===========
Terminology
===========

Each term has one meaning across the format, the programs, the commits and
these pages, and :doc:`format` gives it in full. The words under *Avoid* are
not used for it.

Records
=======

.. glossary::

   Record
      A JSON file of what tools reported on one :term:`subject <Subject>`,
      with one :term:`entry <Entry>` for each distinct run.

      Avoid: *report*, *result*, *artifact*.

   Subject
      What a record is about: a commit of a project, narrowed to a file,
      an object or a test in it, or a :term:`series <Series>` by its
      Message-ID.

   Entry
      One distinct run in a record: the tools and their builds, the
      command, its environment and ``.config``, the :term:`build <Build>`
      it ran in, and what the run reported. A run that differs in any of
      these is another entry.

   Invocation
      One execution of an entry's command: the :term:`producer <Producer>`,
      the :term:`lab <Lab>`, the run, the start time, the duration, the
      machine and the resource usage.

   Verdict
      The outcome of a run: ``pass``, ``fail``, ``skip`` or ``error``. The
      format calls it ``status``.

   Producer
      A program that runs tools and writes records, such as `kdevops-ng`_.

      Avoid: *engine*, *reporter*.

   Lab
      The name of the place records are made, in lowercase letters, digits
      and ``-``. A record carries it, and names no host. The format calls
      it ``origin``.

      Avoid: *site*, *hostname*.

Builds and series
=================

.. glossary::

   Build
      A :term:`configuration <Configuration>`, the machine the kernel
      built for, and a compiler, as a page's address names them:
      ``tinyconfig/x86_64/clang``. An entry names the build its command
      ran in.

      Avoid: *build dir*, *output*, *objects*.

   Configuration
      The source of a build's ``.config``: a make target, as ``tinyconfig``, or
      the :term:`profiles <Profile>` merged into it, joined by ``+``, as
      ``block-layer+nvm-express-driver``.

      Avoid: *config*, and *defconfig* for a target of another name.

   Profile
      Configuration fragments named after the ``MAINTAINERS`` entry whose
      code they configure, as ``block-layer``.

   Series
      Patches posted together, named by the Message-ID of the first
      message. Its records are set against the records of its
      :term:`base <Base>`.

   Base
      The commit a series starts from.

.. _kdevops-ng: https://github.com/linux-kdevops/kdevops-ng
