"""Checks for build.py that need no Rust toolchain, Octos checkout or network."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
import zipfile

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


class Reproducible(unittest.TestCase):
    """Two builds of one commit report the same version and keep the build machine's paths out."""

    def test_the_build_date_is_the_commit_date(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "octos"
            source.mkdir()
            env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull,
                   "GIT_COMMITTER_DATE": "2026-12-15T23:30:00+00:00",
                   "GIT_AUTHOR_DATE": "2026-12-15T23:30:00+00:00"}
            git = ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                   "-c", "commit.gpgsign=false", "-C", source]
            subprocess.run([*git, "init", "-q"], check=True, env=env)
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "one"], check=True, env=env)
            day, epoch = build.commit_date(source)
            self.assertEqual(day, "2026-12-15")
            self.assertEqual(epoch, 1797377400)

    @unittest.skipIf(build.WINDOWS, "Windows has no date executable to stand in for")
    def test_the_date_shim_prints_the_commit_date_whatever_it_is_asked(self):
        with tempfile.TemporaryDirectory() as folder:
            shims = build.date_shim(Path(folder), "2026-12-15")
            for args in (["+%Y-%m-%d"], []):
                printed = subprocess.run([shims / "date", *args], check=True, capture_output=True,
                                         text=True).stdout
                self.assertEqual(printed, "2026-12-15\n")

    def test_the_source_is_built_in_one_folder_per_commit(self):
        folder = build.build_source()
        self.assertTrue(folder.is_absolute())
        self.assertEqual(folder.name, COMMIT[:12])
        self.assertEqual(folder, build.build_source())

    def test_machine_paths_are_remapped(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "a folder with spaces"
            source.mkdir()
            flags = build.rust_flags(source).split("\x1f")
            self.assertIn(f"--remap-path-prefix={source.resolve()}=/octos", flags)
            self.assertTrue(any(flag.endswith("=/cargo") for flag in flags))
            self.assertTrue(any(flag.endswith("=/rustup") for flag in flags))


class Package(unittest.TestCase):
    """The zip is what Arcnix installs: its manifest fields, the same bytes every time."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "LICENSE").write_text("Apache License 2.0\n", encoding="utf-8")
        self.binary = self.root / build.EXE
        self.binary.write_text(f"#!/bin/sh\necho 'octos {VERSION} ({COMMIT[:7]} 2026-12-15)'\n",
                               encoding="utf-8")
        self.binary.chmod(0o755)

    def tearDown(self):
        self.folder.cleanup()

    def pack(self, out):
        return build.pack(self.root / out, "macos-arm64", 1, self.binary, self.source, "licences\n")

    def test_the_manifest_has_exactly_the_fields_arcnix_reads(self):
        self.assertEqual(build.manifest("macos-arm64", 2), {
            "version": VERSION, "commit": COMMIT, "build": 2, "platform": "macos-arm64",
            "octos": f"bin/{build.EXE}"})

    def test_packing_twice_gives_the_same_bytes(self):
        first, second = self.pack("a"), self.pack("b")
        self.assertEqual(first.name, f"octos-{VERSION}-1-macos-arm64.zip")
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with zipfile.ZipFile(first) as archive:
            self.assertEqual(sorted(archive.namelist()), [
                "LICENSE", "THIRD-PARTY-LICENSES.txt", f"bin/{build.EXE}", "component.json"])
            mode = (archive.getinfo(f"bin/{build.EXE}").external_attr >> 16) & 0o777
            self.assertEqual(mode, 0o755)

    def test_octos_notices_are_packed_when_the_commit_has_them(self):
        (self.source / "NOTICE").write_text("Octos notice\n", encoding="utf-8")
        with zipfile.ZipFile(self.pack("a")) as archive:
            self.assertEqual(archive.read("NOTICE"), b"Octos notice\n")

    @unittest.skipIf(build.WINDOWS, "the stand-in executable is a shell script")
    def test_the_packed_zip_is_verified_as_arcnix_installs_it(self):
        path = self.pack("a")
        build.verify_package(path, "macos-arm64", 1)
        with self.assertRaises(RuntimeError):
            build.verify_package(path, "macos-arm64", 2)  # not the build it claims

    def test_an_unsafe_path_in_the_zip_is_refused(self):
        path = self.root / "unsafe.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("../escape", b"x")
            archive.writestr("component.json", json.dumps(build.manifest("macos-arm64", 1)))
        with self.assertRaises(RuntimeError):
            build.verify_package(path, "macos-arm64", 1)



spec = importlib.util.spec_from_file_location("pin", HERE.parent / "pin.py")
pin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pin)


class ArcnixPin(unittest.TestCase):
    """The lines Arcnix pins name each package's URL, size and SHA-256, in Arcnix's order."""

    def test_lines_for_two_platforms(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for platform, data in (("linux-x64", b"linux"), ("macos-arm64", b"mac")):
                path = Path(folder) / f"octos-{VERSION}-3-{platform}.zip"
                path.write_bytes(data)
                paths.append(path)
            text = pin.lines(3, paths)
        mac = hashlib.sha256(b"mac").hexdigest()
        linux = hashlib.sha256(b"linux").hexdigest()
        self.assertEqual(text.splitlines(), [
            f'const PACKAGES: &str = "https://github.com/arcnix-org/octos-build/releases/download/octos-{VERSION}-3";',
            "const PLATFORMS: &[PlatformPackage] = &[",
            f'    ("macos", "aarch64", "macos-arm64", "octos-{VERSION}-3-macos-arm64.zip", 3, "{mac}"),',
            f'    ("linux", "x86_64", "linux-x64", "octos-{VERSION}-3-linux-x64.zip", 5, "{linux}"),',
            "];",
        ])

    def test_refuses_another_build_or_an_unknown_file(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in (f"octos-{VERSION}-2-macos-arm64.zip", f"octos-{VERSION}-3-solaris.zip",
                         "SHA256SUMS"):
                path = Path(folder) / name
                path.write_bytes(b"x")
                with self.assertRaises(ValueError):
                    pin.lines(3, [path])

    def test_names_the_platforms_build_py_builds(self):
        self.assertEqual(set(pin.PLATFORMS), set(build.PINS["platforms"]))


if __name__ == "__main__":
    unittest.main()
