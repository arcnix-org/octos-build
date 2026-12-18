# Octos packages for Arcnix

This repository builds the Octos runtime that [Arcnix](https://github.com/arcnix-org/arcnix)
downloads the first time someone opens the copilot. It holds only build files and
contains no changes to [Octos](https://github.com/octos-org/octos): each package is
built from the commit pinned in `pins.json`, unmodified. It follows the model of
[arcnix-org/pgadmin4](https://github.com/arcnix-org/pgadmin4), which builds Arcnix's
pgAdmin component.

A package is a zip with:

- `bin/octos` (`bin/octos.exe` on Windows), built with
  `cargo build --locked --release -p octos-cli --no-default-features --features api`;
- `component.json`, naming the Octos version, commit, build number, platform and
  executable;
- Octos's `LICENSE`, and `THIRD-PARTY-LICENSES.txt` with the licence files of every
  crate the executable links. Some crates ship no licence file; for those the
  file names the licence their manifest declares;
- Octos's `NOTICE`, when the pinned commit has one (the current pin has none).

`component.json` has exactly the fields Arcnix's `software/octos.rs` reads. Arcnix
refuses any other field, and any version, commit, build or platform it does not
pin. Octos's `model_catalog.json` is not packed: the pinned commit compiles it into
the executable.

The platforms are those Arcnix releases for: `macos-arm64`, `macos-x64`,
`windows-x64`, `linux-x64` and `linux-arm64`. Arcnix enables the copilot on a
platform only after validating it there, whether or not a package exists.

## Publishing a build

Publishing is the owner's step. The release job runs only when **publish** is on,
only from `main`, and only after the `octos-release` environment's required
reviewer approves it. Create that environment once (Settings → Environments)
with the owner as required reviewer.

Run **Actions → Build Octos package** with:

- **build**: `1` for a new Octos commit. Increase it to rebuild the same commit,
  for example after a Rust update in `pins.json`.
- **platforms**: the platforms to build, separated by spaces. The default is
  `macos-arm64`, the only platform validated so far. Add another only once its
  build has been checked.
- **publish**: off by default. Off, the packages are built, checked and kept as
  workflow artifacts. Run once with it off, check the result, then run again with
  it on. A build number is published only once: the job refuses an existing
  release.
- **macos_arm64_runner**: the runner image for `macos-arm64` only, `macos-15`
  (the default) or `macos-26`, for example when the default's queue is long.
  Other platforms keep their images. The image's Xcode decides the executable's
  bytes, so the dry run and the publish run use the same image, and the release
  notes name it. Either image gives macOS 11.0 as the minimum (the pinned Rust
  target's), and the build checks that it is within Arcnix's 13.0.

Before the release, each package is checked on its own platform:

- the executable reports the pinned version and commit;
- it starts the way Arcnix starts it: `serve --stdio` with the scoped `_main`
  profile from `templates/`, a cleared environment, a private home and a fake
  key;
- it offers `runtime.host_scoped_profile.v1` and loads the template's route;
- it exits when its input closes;
- the key appears in no file and not in its error output;
- the packed zip is checked as Arcnix installs it: its manifest, no path outside
  the package, and an executable that runs from it.

Arcnix's own contract tests check the rest of the protocol. Then the release
`octos-<version>-<build>` is published with:

- the zips;
- `SHA256SUMS`;
- `arcnix-pin.txt`, the lines Arcnix's `software/octos.rs` pins (the release URL,
  and each zip's platform, file name, size and SHA-256), written by `pin.py`.

A release is used only after an Arcnix change that pins it, so publishing one
changes nothing for people until then.

## Reproducible builds

Two builds of one commit, with the toolchain in `pins.json`, for the same target,
with the same system linker and SDK (on macOS, the same Xcode; in Actions, the
same runner image), give the same executable and the same zip:

- Octos's build script puts the build date in its version. `build.py` supplies the
  pinned commit's date, not the day of the build. On Windows the stand-in cannot
  be used (Rust runs only `date.exe`), so the version carries a date only if the
  runner has one on its path; Windows reproducibility is checked with its
  validation (Arcnix R-3).
- Octos compiles its own source folder into the executable, so the source is
  always built at `/tmp/octos-build/<commit>` (`C:/octos-build/<commit>` on
  Windows). A clean checkout there is reused; one with local changes is refused.
- The Cargo and rustup folders are remapped to fixed names, and the zip's entries
  have fixed dates, order and permissions.

To check a release, rebuild it with the same runner image (or Xcode) and compare
its SHA-256 with `SHA256SUMS`. A different linker version gives a different
executable without any change to Octos.

## A new Octos commit

Change `commit` and `version` in `pins.json`. If Octos changed the profile
format, update `templates/` together with Arcnix's profile writer. Arcnix's
design requires the M0 contract checks to pass again for every new pin.

## Building locally

```sh
python3 -I build.py --build 1 --platform macos-arm64
```

Needs Python 3.9 or later, Git, rustup with the toolchain named in `pins.json`,
and network access to GitHub and crates.io. `--source` uses an existing checkout
of the pinned commit; outside the fixed folder, the result is not byte-identical
to a release. `--binary` packs an executable already built from it, to check the
packaging without building; releases always build.

To install a local package in a development build of Arcnix, set
`ARCNIX_OCTOS_PACKAGE` to the zip and open the copilot. Arcnix's contract tests
take it from `ARCNIX_TEST_OCTOS_PACKAGE`.

## Tests

`python3 -I -m unittest discover -s tests` checks the version and checkout checks,
reproducibility, the package's layout and manifest, and `pin.py`, without a
toolchain or network. It runs on every pull request, and on
each platform before its build.

## Licences

Octos is released under the Apache License 2.0, and each package includes its
licence and those of the crates it links. The build files in this repository are
under the Apache License 2.0, like Arcnix.
