"""The lines Arcnix's `crates/arcnix-core/src/software/octos.rs` pins for a release.

    python3 -I pin.py --build 1 dist/*.zip

prints the release URL and one `PLATFORMS` entry per package: OS, architecture, platform,
file, size and SHA-256, in Arcnix's platform order. The release workflow attaches its output to
each release as `arcnix-pin.txt`, so the Arcnix change that adopts a release copies it as is.
Uses only the standard library.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
PINS = json.loads((HERE / "pins.json").read_text(encoding="utf-8"))
REPOSITORY = "https://github.com/arcnix-org/octos-build"
# (OS, architecture) as Rust names them in std::env::consts, per package platform, in the
# order Arcnix lists them.
PLATFORMS = {
    "macos-arm64": ("macos", "aarch64"),
    "macos-x64": ("macos", "x86_64"),
    "windows-x64": ("windows", "x86_64"),
    "linux-x64": ("linux", "x86_64"),
    "linux-arm64": ("linux", "aarch64"),
}


def tag(build_number):
    return f"octos-{PINS['octos']['version']}-{build_number}"


def lines(build_number, paths):
    """The release URL constant and the `PLATFORMS` entries for `paths`."""
    if set(PLATFORMS) != set(PINS["platforms"]):
        raise ValueError("pin.py and pins.json name different platforms")
    release = tag(build_number)
    found = {}
    for path in map(Path, paths):
        match = re.fullmatch(rf"{re.escape(release)}-(?P<platform>[a-z0-9-]+)\.zip", path.name)
        if not match or match["platform"] not in PLATFORMS:
            raise ValueError(f"{path.name} is not a package of {release}")
        if match["platform"] in found:
            raise ValueError(f"Two packages for {match['platform']}")
        found[match["platform"]] = path
    if not found:
        raise ValueError("No package")
    out = [f'const PACKAGES: &str = "{REPOSITORY}/releases/download/{release}";',
           "const PLATFORMS: &[PlatformPackage] = &["]
    for platform, (os_name, arch) in PLATFORMS.items():
        if platform in found:
            path = found[platform]
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            out.append(f'    ("{os_name}", "{arch}", "{platform}", "{path.name}", '
                       f'{path.stat().st_size}, "{digest}"),')
    out.append("];")
    return "\n".join(out) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--build", type=int, required=True)
    parser.add_argument("packages", nargs="+")
    args = parser.parse_args()
    try:
        sys.stdout.write(lines(args.build, args.packages))
    except ValueError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
