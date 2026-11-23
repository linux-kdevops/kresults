# SPDX-License-Identifier: copyleft-next-0.3.1
"""Test files: what a series changes that a check of a file or the tree reads."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "format"))

import files
import series

CONFIG = "#\n# Linux/x86 7.3.0 Kernel Configuration\n#\nCONFIG_X86_64=y\n"
# The series' files: a C file, a header a build compiles, those of another
# architecture and of the tools, a page of a book and one of none.
FILES = (
    "block/example.c",
    "block/example.h",
    "arch/x86/include/asm/example.h",
    "arch/arm64/include/asm/example.h",
    "tools/example.h",
    "Documentation/block/example.rst",
    "Documentation/example.rst",
    "include/uapi/linux/example.h",
    "block/Kconfig.example",
)


class FilesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.tree = self.root / "linux"
        self.records = self.root / "records"
        gitconfig = self.root / "gitconfig"
        gitconfig.write_text(
            "[user]\n\tname = User\n\temail = user@example.org\n"
            "[init]\n\tdefaultBranch = main\n"
        )
        environ = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(self.root),
            "GIT_COMMITTER_DATE": "2026-11-15T12:00:00Z",
        }
        self.enterContext(mock.patch.dict(os.environ, environ, clear=True))
        self.tree.mkdir()
        self.records.mkdir()
        self.git("init", "--quiet")
        base = {".gitignore": "build/\n", "Documentation/block/index.rst": ""}
        self.commit("init: example", base | {"MAINTAINERS": "", "rust/gone.rs": ""})
        self.git("tag", "v1.2")
        (self.tree / "build").mkdir()
        (self.tree / "build" / ".config").write_text(CONFIG)

    def git(self, *command: str) -> str:
        done = subprocess.run(  # noqa: S603
            ["git", "-C", str(self.tree), *command],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()

    def commit(self, message: str, written: dict[str, str]) -> None:
        for name, text in written.items():
            (self.tree / name).parent.mkdir(parents=True, exist_ok=True)
            (self.tree / name).write_text(text)
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", message)

    def lists(self, *, status: int = 0, named: bool = True) -> tuple[str, str]:
        """Run files in the tree, after series if named, and return what it said."""
        with contextlib.chdir(self.tree), contextlib.redirect_stderr(io.StringIO()):
            given = [f"--records={self.records}", "--range=v1.2.."]
            self.assertEqual(series.main(given) if named else 0, 0)
        with (
            contextlib.chdir(self.tree),
            contextlib.redirect_stdout(io.StringIO()) as facts,
            contextlib.redirect_stderr(io.StringIO()) as said,
        ):
            given = [f"--records={self.records}", "--config=build/.config"]
            self.assertEqual(files.main(given), status)
        return facts.getvalue(), said.getvalue()

    def test_the_lists_of_a_series(self) -> None:
        self.commit("block: add files", dict.fromkeys(FILES, ""))
        sources = sorted(file for file in FILES if file.endswith((".c", ".h")))
        wanted = "".join(f"source={file}\n" for file in sources) + "sources=6\n"
        wanted += "header=arch/x86/include/asm/example.h\nheader=block/example.h\n"
        wanted += "header=include/uapi/linux/example.h\nheaders=3\n"
        wanted += "sphinxdir=block\nsphinxdirs=1\n"
        wanted += "uapi=yes\nkconfig=yes\nmaintainers=no\ndocumentation=yes\n"
        wanted += "doctools=no\nrust=no\n"
        self.assertEqual(self.lists(), (wanted, ""))

    def test_a_file_the_series_deletes_is_of_its_part(self) -> None:
        self.git("rm", "--quiet", "rust/gone.rs")
        self.commit("rust: remove a file", {"MAINTAINERS": "changed\n"})
        wanted = "sources=0\nheaders=0\nsphinxdirs=0\n"
        wanted += "uapi=no\nkconfig=no\nmaintainers=yes\ndocumentation=no\n"
        wanted += "doctools=no\nrust="
        self.assertEqual(self.lists()[0], wanted + "no\n")
        # A build compiles the Rust a series changes only with the option.
        (self.tree / "build" / ".config").write_text(CONFIG + "CONFIG_RUST=y\n")
        self.assertEqual(self.lists()[0], wanted + "yes\n")

    def test_a_commit_without_a_series_has_no_list(self) -> None:
        self.commit("block: add files", dict.fromkeys(FILES, ""))
        facts, said = self.lists(status=1, named=False)
        self.assertEqual(facts, "")
        self.assertIn("krecord series writes it", said)


if __name__ == "__main__":
    unittest.main()
