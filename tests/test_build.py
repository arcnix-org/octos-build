"""Checks for build.py that need no Rust toolchain, Octos checkout or network."""
import importlib.util
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("build", HERE.parent / "build.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

PIN = build.PINS["octos"]
COMMIT = PIN["commit"]
VERSION = PIN["version"]


def other_commit():
    """A commit that shares no leading digit with the pinned one."""
    return "".join("0" if digit != "0" else "1" for digit in COMMIT)


class ReportedVersion(unittest.TestCase):
    """`octos --version` names the commit as `git rev-parse --short HEAD` abbreviates it."""

    def test_accepts_every_abbreviation_of_the_pinned_commit(self):
        for length in (7, 8, 12, 40):
            for date in ("", " 2026-12-17"):
                reported = f"octos {VERSION} ({COMMIT[:length]}{date})"
                self.assertTrue(build.reports_pin(reported), reported)

    def test_refuses_another_commit(self):
        for commit in (
            other_commit()[:7],
            other_commit(),
            COMMIT[:7].upper(),
            COMMIT[:6],  # too short for git to print
            COMMIT[:7] + "0" * 34,  # longer than a commit
            COMMIT[:7] + ("0" if COMMIT[7] != "0" else "1"),  # same first 7, then another digit
        ):
            reported = f"octos {VERSION} ({commit} 2026-12-17)"
            self.assertFalse(build.reports_pin(reported), reported)

    def test_refuses_another_version_or_form(self):
        major, minor, patch = VERSION.split(".")
        for reported in (
            f"octos {major}.{minor}.{int(patch) + 1} ({COMMIT[:7]} 2026-12-17)",
            f"octos {major}.{minor} ({COMMIT[:7]} 2026-12-17)",
            f"octos {major}{minor}{patch} ({COMMIT[:7]})",
            f"octos {VERSION}-dev ({COMMIT[:7]})",
            f"octos {VERSION} ({COMMIT[:7]} 2026-12-17) extra",
            f"octos {VERSION} {COMMIT[:7]}",
            f"octos-cli {VERSION} ({COMMIT[:7]})",
            "",
        ):
            self.assertFalse(build.reports_pin(reported), reported)

    @unittest.skipIf(build.WINDOWS, "the stand-in executable is a shell script")
    def test_check_version_runs_the_executable(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "octos"

            def reporting(text):
                binary.write_text(f"#!/bin/sh\necho '{text}'\n", encoding="utf-8")
                binary.chmod(binary.stat().st_mode | stat.S_IXUSR)

            reporting(f"octos {VERSION} ({COMMIT[:7]} 2026-12-17)")
            build.check_version(binary)
            reporting(f"octos {VERSION} ({other_commit()[:7]} 2026-12-17)")
            with self.assertRaises(SystemExit):
                build.check_version(binary)


class PinnedCheckout(unittest.TestCase):
    """The source is checked against the full pinned commit, whatever the executable reports."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.source = Path(self.folder.name) / "octos"
        self.source.mkdir()
        self.git("init", "-q")
        (self.source / "README").write_text("one\n", encoding="utf-8")
        self.git("add", "README")
        self.git("commit", "-q", "-m", "one")
        self.saved = dict(PIN)
        PIN["commit"] = self.head()

    def tearDown(self):
        PIN.clear()
        PIN.update(self.saved)
        self.folder.cleanup()

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgsign=false", "-C", self.source, *args],
                       check=True, capture_output=True, env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull})

    def head(self):
        return build.output(["git", "-C", self.source, "rev-parse", "HEAD"])

    def test_accepts_the_pinned_commit(self):
        self.assertEqual(build.checkout(self.source, Path(self.folder.name)), self.source)

    def test_refuses_another_commit_even_with_the_same_abbreviation_length(self):
        (self.source / "README").write_text("two\n", encoding="utf-8")
        self.git("commit", "-q", "-am", "two")
        self.assertNotEqual(self.head(), PIN["commit"])
        with self.assertRaises(SystemExit):
            build.checkout(self.source, Path(self.folder.name))

    def test_refuses_local_changes(self):
        (self.source / "README").write_text("changed\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            build.checkout(self.source, Path(self.folder.name))


if __name__ == "__main__":
    unittest.main()
