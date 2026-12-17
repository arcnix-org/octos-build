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
  file names the licence their manifest declares.

The platforms are those Arcnix releases for: `macos-arm64`, `macos-x64`,
`windows-x64`, `linux-x64` and `linux-arm64`. Arcnix enables the copilot on a
platform only after validating it there, whether or not a package exists.

## Publishing a build

Run **Actions → Build Octos package** with:

- **build**: `1` for a new Octos commit. Increase it to rebuild the same commit,
  for example after a Rust update in `pins.json`.
- **platforms**: the platforms to build, separated by spaces. The default is
  `macos-arm64`, the only platform validated so far. Add another only once its
  build has been checked.

Before the release, each package is checked on its own platform:

- the executable reports the pinned version and commit;
- it starts the way Arcnix starts it: `serve --stdio` with the scoped `_main`
  profile from `templates/`, a cleared environment, a private home and a fake
  key;
- it offers `runtime.host_scoped_profile.v1` and loads the template's route;
- it exits when its input closes;
- the key appears in no file and not in its error output.

Arcnix's own contract tests check the rest of the protocol. Then the release
`octos-<version>-<build>` is published with the zips and `SHA256SUMS`. Arcnix pins
each zip's URL, size and SHA-256 in `software/octos.rs`, so a release is used only
after an Arcnix change that names it.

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
of the pinned commit. `--binary` packs an executable already built from it, to
check the packaging without building; releases always build.

## Tests

`python3 -I -m unittest discover -s tests` checks the version and checkout
checks without a toolchain or network. It runs on every pull request, and on
each platform before its build.

## Licences

Octos is released under the Apache License 2.0, and each package includes its
licence and those of the crates it links. The build files in this repository are
under the Apache License 2.0, like Arcnix.
