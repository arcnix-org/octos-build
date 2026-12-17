"""Build Arcnix's Octos runtime package from a pinned Octos commit.

Fetches octos-org/octos at the commit in `pins.json`, builds the `octos`
executable with `--no-default-features --features api`, checks that it reports
the pinned version and commit and that it serves Arcnix's scoped `_main`
profile, then packs it with its licences and a `component.json` manifest.
Uses only the standard library; run with `python3 -I build.py ...`.

`--source` uses an existing checkout of the pinned commit instead of fetching
one. `--binary` packs an executable already built from that checkout, for
checking the packaging locally; releases always build.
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


def checkout(source, work):
    """The pinned commit, fetched or checked, with no local changes."""
    pin = PINS["octos"]
    if source is None:
        source = work / "octos"
        source.mkdir()
        run(["git", "init", "-q", source])
        run(["git", "-C", source, "fetch", "-q", "--depth", "1", pin["repository"], pin["commit"]])
        run(["git", "-C", source, "checkout", "-q", "--detach", "FETCH_HEAD"])
    head = output(["git", "-C", source, "rev-parse", "HEAD"])
    if head != pin["commit"]:
        sys.exit(f"{source} is at {head}, not the pinned {pin['commit']}")
    if output(["git", "-C", source, "status", "--porcelain", "--untracked-files=no"]):
        sys.exit(f"{source} has local changes")
    return source


def build(source, target):
    toolchain = PINS["rust"]
    env = dict(os.environ, CARGO_PROFILE_RELEASE_DEBUG="0", CARGO_PROFILE_RELEASE_STRIP="symbols")
    run(["cargo", f"+{toolchain}", "build", "--locked", "--release", "-p", "octos-cli",
         *FEATURES, "--target", target], cwd=source, env=env)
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


def pack(out, platform, build_number, binary, source, licences):
    pin = PINS["octos"]
    name = f"octos-{pin['version']}-{build_number}-{platform}.zip"
    manifest = {"version": pin["version"], "commit": pin["commit"], "build": build_number,
                "platform": platform, "octos": f"bin/{EXE}"}
    entries = [
        (MANIFEST, (json.dumps(manifest, indent=2) + "\n").encode(), 0o644),
        ("LICENSE", (source / "LICENSE").read_bytes(), 0o644),
        ("THIRD-PARTY-LICENSES.txt", licences.encode(), 0o644),
        (f"bin/{EXE}", Path(binary).read_bytes(), 0o755),
    ]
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
    with tempfile.TemporaryDirectory(prefix="octos-build-") as work:
        source = checkout(args.source.resolve() if args.source else None, Path(work))
        binary = args.binary.resolve() if args.binary else build(source, target)
        check_version(binary)
        check_runtime(binary)
        pack(args.out.resolve(), args.platform, args.build, binary, source,
             third_party_licences(source, target))


if __name__ == "__main__":
    main()
