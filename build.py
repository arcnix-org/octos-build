"""Build Arcnix's Octos runtime package from a pinned Octos commit.

Fetches octos-org/octos at the commit in `pins.json`, builds the `octos`
executable with `--no-default-features --features api`, checks that it reports
the pinned version and commit and that it serves Arcnix's scoped `_main`
profile, then packs it with its licences and a `component.json` manifest.
Uses only the standard library; run with `python3 -I build.py ...`.

`--source` uses an existing checkout of the pinned commit instead of fetching
one. `--binary` packs an executable already built from that checkout, for
checking the packaging locally; releases always build.

Builds are reproducible: the date Octos embeds in its version is the pinned
commit's date, not the day of the build, the source is always built in the
same folder (`/tmp/octos-build/<commit>`, `C:/octos-build/<commit>` on
Windows), and other paths of the build machine are replaced by fixed names.
Two builds of one commit with the same toolchain, target and system linker give
the same executable and the same zip. A build there reuses an existing clean checkout
of the pinned commit, and refuses one with local changes.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

HERE = Path(__file__).resolve().parent
PINS = json.loads((HERE / "pins.json").read_text(encoding="utf-8"))
MANIFEST = "component.json"
EPOCH = (1980, 1, 1, 0, 0, 0)
WINDOWS = os.name == "nt"
EXE = "octos.exe" if WINDOWS else "octos"
FEATURES = ["--no-default-features", "--features", "api"]
LICENCE_FILES = ("LICENSE", "LICENCE", "COPYING", "NOTICE", "UNLICENSE")
# Octos's own notices, packed beside its LICENSE when the pinned commit has them.
NOTICE_FILES = ("NOTICE", "NOTICE.md", "NOTICE.txt")
# Never a real key: the check refuses to finish if this text lands in a file.
FAKE_KEY = "fake-key-octos-build-check"
PROFILE = "_main"
# What Arcnix needs from the runtime; Arcnix's own contract tests check the rest.
REQUIRED_FEATURE = "runtime.host_scoped_profile.v1"
REQUIRED_METHODS = ("session/open", "session/tool_list/set", "turn/start", "profile/llm/list")


def run(command, **kwargs):
    print("+", " ".join(str(part) for part in command), flush=True)
    return subprocess.run(command, check=True, **kwargs)


def output(command, **kwargs):
    return subprocess.run(command, check=True, capture_output=True, text=True, **kwargs).stdout.strip()


def build_source():
    """Where the pinned commit is checked out and built. Octos compiles its own source folder into
    the executable (`env!("CARGO_MANIFEST_DIR")` in a skill's fallback path), which no path remap
    reaches, so builds are byte-identical only when the source sits at the same absolute path. The
    folder is named after the commit, so pins never share one."""
    root = Path("C:/octos-build") if WINDOWS else Path("/tmp/octos-build")
    return root / PINS["octos"]["commit"][:12]


def checkout(source, work):
    """The pinned commit, fetched or checked, with no local changes."""
    pin = PINS["octos"]
    if source is None:
        source = build_source()
    if not source.exists():
        source.mkdir(parents=True)
        run(["git", "init", "-q", source])
        run(["git", "-C", source, "fetch", "-q", "--depth", "1", pin["repository"], pin["commit"]])
        run(["git", "-C", source, "checkout", "-q", "--detach", "FETCH_HEAD"])
    head = output(["git", "-C", source, "rev-parse", "HEAD"])
    if head != pin["commit"]:
        sys.exit(f"{source} is at {head}, not the pinned {pin['commit']}")
    if output(["git", "-C", source, "status", "--porcelain", "--untracked-files=no"]):
        sys.exit(f"{source} has local changes")
    return source


def commit_date(source):
    """The pinned commit's date, `YYYY-MM-DD`, from its committer time in UTC."""
    epoch = int(output(["git", "-C", source, "show", "-s", "--format=%ct", "HEAD"]))
    return time.strftime("%Y-%m-%d", time.gmtime(epoch)), epoch


def date_shim(folder, day):
    """A `date` that prints `day`, put first on PATH for the build. Octos's build script runs
    `date +%Y-%m-%d` for the date in its version, so the date comes from the commit and every
    build of it reports the same version. Not on Windows, where Rust runs only `date.exe`: there
    the version has a date only if the runner has such an executable."""
    shim = folder / "date"
    shim.write_text(f"#!/bin/sh\nprintf '%s\\n' '{day}'\n", encoding="utf-8")
    shim.chmod(0o755)
    return folder


def rust_flags(source):
    """Flags that keep the build machine's paths out of the executable, as `\\x1f`-separated
    CARGO_ENCODED_RUSTFLAGS (paths may contain spaces)."""
    cargo_home = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo").resolve()
    rustup_home = Path(os.environ.get("RUSTUP_HOME") or Path.home() / ".rustup").resolve()
    prefixes = [(Path(source).resolve(), "/octos"), (cargo_home, "/cargo"), (rustup_home, "/rustup")]
    return "\x1f".join(f"--remap-path-prefix={path}={name}" for path, name in prefixes)


def build_env(source, shims):
    day, epoch = commit_date(source)
    env = dict(os.environ, CARGO_PROFILE_RELEASE_DEBUG="0", CARGO_PROFILE_RELEASE_STRIP="symbols",
               CARGO_ENCODED_RUSTFLAGS=rust_flags(source), SOURCE_DATE_EPOCH=str(epoch))
    env.pop("RUSTFLAGS", None)
    if not WINDOWS:
        env["PATH"] = os.pathsep.join([str(date_shim(shims, day)), env.get("PATH", "")])
    return env


def build(source, target, shims):
    toolchain = PINS["rust"]
    run(["cargo", f"+{toolchain}", "build", "--locked", "--release", "-p", "octos-cli",
         *FEATURES, "--target", target], cwd=source, env=build_env(source, shims))
    return source / "target" / target / "release" / EXE


def check_version(binary):
    """`octos <version> (<commit> <build date>)`, the date being optional."""
    reported = output([binary, "--version"])
    if not reports_pin(reported):
        pin = PINS["octos"]
        sys.exit(f"The executable reports {reported!r}, not version {pin['version']} at {pin['commit'][:8]}")


def reports_pin(reported):
    """Whether `octos --version` names the pinned version and commit. Octos takes the commit from
    `git rev-parse --short HEAD`, whose length git chooses: at least 7 hex digits, more when the
    checkout needs them to stay unique, so any such prefix of the pinned commit is accepted."""
    pin = PINS["octos"]
    match = re.fullmatch(
        rf"octos {re.escape(pin['version'])} \((?P<commit>[0-9a-f]{{7,40}})( \d{{4}}-\d{{2}}-\d{{2}})?\)",
        reported)
    return bool(match) and pin["commit"].startswith(match["commit"])


def child_env(root):
    """A cleared environment, as Arcnix gives the runtime: a private home and nothing inherited."""
    home = root / "home"
    env = {
        "HOME": str(home), "USERPROFILE": str(home), "LANG": "C.UTF-8", "NO_COLOR": "1",
        "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"), "XDG_CACHE_HOME": str(home / ".cache"),
        "APPDATA": str(home / "AppData" / "Roaming"), "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "TMPDIR": str(home / "tmp"), "TEMP": str(home / "tmp"), "TMP": str(home / "tmp"),
        "OCTOS_CONFIG_DIR": str(root / "config"), "OCTOS_NO_MODEL_DOWNLOAD": "1",
        "OCTOS_OMIT_WORKSPACE_HINT": "1", "ARCNIX_PROVIDER_KEY": FAKE_KEY,
    }
    if WINDOWS:
        system = os.environ.get("SystemRoot", r"C:\Windows")
        env.update(SystemRoot=system, ComSpec=os.path.join(system, "System32", "cmd.exe"),
                   PATH=os.path.join(system, "System32"))
    else:
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        # A short private folder, so the control socket's path fits.
        runtime = Path(tempfile.mkdtemp(prefix="ob-"))
        runtime.chmod(0o700)
        env["XDG_RUNTIME_DIR"] = str(runtime)
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "APPDATA",
                 "LOCALAPPDATA", "TMPDIR"):
        Path(env[name]).mkdir(parents=True, exist_ok=True)
    return env


class Runtime:
    """The runtime on stdio, with one reader thread so every wait has a deadline."""

    def __init__(self, binary, root):
        # Arcnix passes canonical paths, which on Windows carry the `\\?\` prefix Octos compares.
        state, instance, workspace = (
            Path("\\\\?\\" + str(root / name)) if WINDOWS else root / name
            for name in ("state", "instance", "workspace"))
        self.env = child_env(root)
        self.process = subprocess.Popen(
            [binary, "serve", "--stdio", "--host-scoped-profile", PROFILE, "--data-dir", state,
             "--instance-data-dir", instance, "--cwd", workspace, "--no-network"],
            cwd=workspace, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE)
        self.lines = queue.Queue()
        self.stderr = []
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=lambda: self.stderr.extend(self.process.stderr), daemon=True).start()
        self.next_id = 1

    def _read(self):
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def call(self, method, params, timeout=60):
        request_id = f"b{self.next_id}"
        self.next_id += 1
        line = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        self.process.stdin.write(line.encode() + b"\n")
        self.process.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise RuntimeError(f"{method}: no answer in {timeout} s")
            line = self.lines.get(timeout=left)
            if line is None:
                raise RuntimeError(f"{method}: the runtime exited:\n{self.stderr_text()}")
            message = json.loads(line)
            if message.get("id") != request_id:
                continue  # a notification
            if "error" in message:
                raise RuntimeError(f"{method}: {message['error']}")
            return message["result"]

    def stop(self, grace=15):
        self.process.stdin.close()
        try:
            return self.process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise RuntimeError("The runtime did not exit when its input closed")

    def stderr_text(self):
        return b"".join(self.stderr).decode("utf-8", "replace")


def check_runtime(binary):
    """Starts the runtime the way Arcnix does and checks it serves the scoped `_main` profile."""
    with tempfile.TemporaryDirectory(prefix="octos-check-") as temp:
        root = Path(temp).resolve()
        for name in ("state/profiles", "config", f"instance/profiles/{PROFILE}/data", "home", "workspace"):
            (root / name).mkdir(parents=True)
        shutil.copyfile(HERE / "templates" / "_main.json", root / "state" / "profiles" / f"{PROFILE}.json")
        shutil.copyfile(HERE / "templates" / "config.json", root / "config" / "config.json")
        runtime = Runtime(binary, root)
        try:
            runtime.call("client_hello", {"transport": "stdio",
                                          "client": {"name": "octos-build", "version": "1"},
                                          "supported_features": []})
            capabilities = runtime.call("config/capabilities/list", {})["capabilities"]
            if REQUIRED_FEATURE not in capabilities.get("supported_features", []):
                raise RuntimeError(f"{REQUIRED_FEATURE} is not offered")
            missing = [name for name in REQUIRED_METHODS
                       if name not in capabilities.get("supported_methods", [])]
            if missing:
                raise RuntimeError(f"Missing methods: {missing}")
            primary = runtime.call("profile/llm/list", {"profile_id": PROFILE})["primary"]
            if (primary.get("family_id"), primary.get("model_id")) != ("custom", "build-check-model"):
                raise RuntimeError(f"The runtime did not load the template profile: {primary}")
        finally:
            code = runtime.stop()
        if code != 0:
            raise RuntimeError(f"The runtime exited with {code}:\n{runtime.stderr_text()}")
        leaks = [path for path in root.rglob("*") if path.is_file() and FAKE_KEY.encode() in path.read_bytes()]
        if FAKE_KEY in runtime.stderr_text() or leaks:
            raise RuntimeError(f"The key was written out: {leaks}")
        if not WINDOWS:
            shutil.rmtree(runtime.env["XDG_RUNTIME_DIR"], ignore_errors=True)


def third_party_licences(source, target):
    """The licence files of every crate the executable links, from Cargo's own sources."""
    metadata = json.loads(output(
        ["cargo", f"+{PINS['rust']}", "metadata", "--format-version", "1", "--locked",
         "--filter-platform", target, "--manifest-path", source / "Cargo.toml"]))
    packages = {package["id"]: package for package in metadata["packages"]}
    members = set(metadata["workspace_members"])
    nodes = {node["id"]: node for node in metadata["resolve"]["nodes"]}
    start = next(id_ for id_ in members if packages[id_]["name"] == "octos-cli")
    seen, pending = set(), [start]
    while pending:
        node = nodes[pending.pop()]
        for dependency in node["deps"]:
            normal = any(kind["kind"] is None for kind in dependency["dep_kinds"])
            if normal and dependency["pkg"] not in seen:
                seen.add(dependency["pkg"])
                pending.append(dependency["pkg"])
    sections = []
    for package in sorted((packages[id_] for id_ in seen - members),
                          key=lambda package: (package["name"], package["version"])):
        folder = Path(package["manifest_path"]).parent
        texts = [path for path in sorted(folder.iterdir())
                 if path.is_file() and path.name.upper().startswith(LICENCE_FILES)]
        heading = f"{package['name']} {package['version']}: {package.get('license') or 'see below'}"
        body = "\n\n".join(f"--- {path.name}\n{path.read_text(encoding='utf-8', errors='replace').strip()}"
                           for path in texts) or "(no licence file in the crate)"
        sections.append(f"{'=' * 78}\n{heading}\n{'=' * 78}\n{body}\n")
    return ("Third-party crates linked into the Octos executable, with their licence files.\n\n"
            + "\n".join(sections))


def manifest(platform, build_number):
    """`component.json`: exactly the fields Arcnix's `software/octos.rs` reads, which refuses any
    other (`deny_unknown_fields`) and any version, commit or build it does not pin."""
    pin = PINS["octos"]
    return {"version": pin["version"], "commit": pin["commit"], "build": build_number,
            "platform": platform, "octos": f"bin/{EXE}"}


def pack(out, platform, build_number, binary, source, licences):
    pin = PINS["octos"]
    name = f"octos-{pin['version']}-{build_number}-{platform}.zip"
    entries = [
        (MANIFEST, (json.dumps(manifest(platform, build_number), indent=2) + "\n").encode(), 0o644),
        ("LICENSE", (source / "LICENSE").read_bytes(), 0o644),
        ("THIRD-PARTY-LICENSES.txt", licences.encode(), 0o644),
        (f"bin/{EXE}", Path(binary).read_bytes(), 0o755),
    ]
    entries += [(notice, (source / notice).read_bytes(), 0o644)
                for notice in NOTICE_FILES if (source / notice).is_file()]
    out.mkdir(parents=True, exist_ok=True)
    path = out / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for entry, data, mode in sorted(entries):
            info = zipfile.ZipInfo(entry, EPOCH)
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    print(f"{digest}  {path.stat().st_size}  {path}")
    return path


def verify_package(path, platform, build_number):
    """The zip as Arcnix installs it: the manifest Arcnix expects, nothing outside the package,
    and an executable that, unpacked, runs and reports the pinned version."""
    with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory(prefix="octos-verify-") as temp:
        names = archive.namelist()
        for name in names:
            parts = Path(name).parts
            if name.startswith("/") or ".." in parts or "\\" in name:
                raise RuntimeError(f"Unsafe path in the package: {name}")
        if json.loads(archive.read(MANIFEST)) != manifest(platform, build_number):
            raise RuntimeError("component.json is not what Arcnix expects")
        archive.extractall(temp)
        executable = Path(temp) / "bin" / EXE
        if not WINDOWS:
            mode = (archive.getinfo(f"bin/{EXE}").external_attr >> 16) & 0o777
            executable.chmod(mode)
        check_version(executable)

def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--build", type=int, required=True, help="build number, from 1")
    parser.add_argument("--platform", required=True, choices=sorted(PINS["platforms"]))
    parser.add_argument("--out", type=Path, default=HERE / "dist")
    parser.add_argument("--source", type=Path, help="an existing checkout of the pinned commit")
    parser.add_argument("--binary", type=Path, help="pack this executable instead of building (local checks only)")
    args = parser.parse_args()
    if args.build < 1:
        sys.exit("The build number starts at 1")
    target = PINS["platforms"][args.platform]
    if args.source and args.source.resolve() != build_source().resolve():
        print(f"Building outside {build_source()}: the executable embeds another source path, so it "
              "is not byte-identical to a release build", file=sys.stderr)
    with tempfile.TemporaryDirectory(prefix="octos-build-") as work:
        work = Path(work)
        source = checkout(args.source.resolve() if args.source else None, work)
        shims = work / "shims"
        shims.mkdir()
        binary = args.binary.resolve() if args.binary else build(source, target, shims)
        check_version(binary)
        check_runtime(binary)
        path = pack(args.out.resolve(), args.platform, args.build, binary, source,
                    third_party_licences(source, target))
        verify_package(path, args.platform, args.build)


if __name__ == "__main__":
    main()
