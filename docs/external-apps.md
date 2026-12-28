# Your first external OpenDH app

This Linux developer preview builds a standalone native app. It runs only in the local emulator. A project contains its own source, version, build recipe, app manifest and tests. You can move it, commit it to your own repository and rebuild with the same DevKit and SDK.

## One-time setup

Use the preview DevKit directory containing `genesisctl`. The regular [host setup](getting-started.md) covers Linux and WSL. On Ubuntu, install the compiler tools, QEMU and the Python cryptography package. A hardware-accelerated guest needs KVM access. Use a short path without spaces for the DevKit and emulator state. Project directories may contain spaces.

```sh
sudo apt install python3 python3-cryptography git make gcc libc6-dev qemu-system-x86 qemu-system-gui qemu-utils fdisk e2fsprogs
export PATH="$PWD/DevKit:$PATH"
genesisctl sdk setup
```

For offline setup use `genesisctl sdk setup --from /path/to/packages` with the 86 pinned packages described in [the SDK guide](sdk.md). The tool verifies their checksums. The default SDK location is under your home directory.

Only running and testing need [your firmware images](firmware.md). Use a dedicated disposable state directory. The standard conformance suite resets guest app files and restores snapshots. Do not use a guest containing data you need to keep.

```sh
export OPENDH_QEMU_ASSETS=/path/to/images
export OPENDH_QEMU_STATE=$(mktemp -d)
genesisctl profile check
genesisctl emulator prepare
genesisctl emulator start --headless --wait 300
```

Omit `--headless` for an interactive window. The only target in this prototype is USA SOP 10.031.

## Create a project and run it

```sh
genesisctl app create road-units --name "OpenDH Road Units"
cd road-units
genesisctl app doctor
genesisctl app build
genesisctl sdk check out/road-units --rootfs "$OPENDH_QEMU_ASSETS/usa-sop-10.031/rootfs.raw"
genesisctl app run
genesisctl app test --results "$PWD/out/results"
genesisctl app package
genesisctl emulator stop
```

The optional rootfs check resolves symbols. Choose a new results directory on each explicit run or omit the flag to get a timestamped report. Turn with `[` and `]`, tap the tabs, push to leave or use HOME. For headless inspection, `genesisctl emulator screenshot panel.png` captures the panel. Wait for the previous emulator command to finish before sending another. Test can boot a prepared headless machine automatically. Run expects a running guest.

## Project files

| File | What you change |
|---|---|
| src/main.c | Edit the three conversion tables, labels, drawing and navigation. Keep the lifecycle and guard calls. |
| Makefile | Extend sources and link flags. The CLI supplies KIT and OPENDH_CC. |
| app.manifest | v2 name, subtitle and icon. The prototype supports one executable and keeps Home disabled. |
| project.ini | Three-part package version and pinned SDK ID. Existing v2 projects without this file default to 0.1.0 and the installed DevKit pin. |
| conformance.ini | Guest window, executable, stage and input expectations. Use a stable region for direction tests. |
| tests/ui.py | Optional [suite interface v1](suites.md) checks selected tab, distinct page contents, reverse navigation, touch and dismissal. Change the coordinates and stable body region with the UI. |
| local.ini | Copy local.ini.example for machine paths. Git ignores this and out/. |

The ID uses 1–31 lowercase letters, digits or hyphens, starting with a letter or digit. For a new identity create a fresh project. Keep IDs, executable paths and window names consistent. The older `app new` still creates the original counter sample in the DevKit tree by default.

## What needs no firmware

`app create`, `app build` and `app package` need only the SDK. `app doctor` lists the missing images and exits with a nonzero code; the checks marked for `sdk` and `package` are the ones that matter without them. `app run` and `app test` need your images.

## Examples, from smallest

1. `opendh_apps/hello`: a counter turned by the knob.
2. The project `app create` writes: a unit converter with three tabs, touch and knob input and a UI suite.
3. [`examples/system-monitor`](../examples/system-monitor/README.md): a read-only monitor with timed sampling, charts and host tests of its parser.

## Troubleshooting

Run `genesisctl app doctor --json` from the project. A nonzero exit can indicate missing emulator assets even when build and package work. Inspect the group in each check. Doctor checks image presence. Profile check verifies content. Run only trusted project source, Makefiles and Python suites.

- SDK order is `--sdk DIR`, OPENDH_SDK, local.ini sdk, the SDK associated with OPENDH_CC (bin/opendh-cc), then the normal SDK default. The compiler probe checks the locked wrapper and output architecture. Install a matching SDK in a fresh directory on a mismatch.
- App commands resolve `--asset-root`, OPENDH_QEMU_ASSETS, then local.ini assets. The exact profile state directory uses `--state-dir`, OPENDH_APP_STATE, then local.ini state. Otherwise the existing emulator uses the profile subdirectory under OPENDH_QEMU_STATE or its default. Local paths are relative to the project. Top-level emulator commands use their own options, so prefer the common environment variables during setup.
- A missing dependency in the package group means the Python interpreter running genesisctl needs cryptography. Unknown target libraries need explicit review. There is no automatic bundling of host libraries.

## Development archives

Package rebuilds and checks the ELF, then writes out/dev/ with a gdh-bundle/1 archive, dev.pub, bundle.json and validation.json. With your image directory set, the bundle carries one compatibility profile for DH.USA.SOP.10.031, read from your own `rootfs.raw` and marked unproven. `gdh` accepts an unproven profile only with `--allow-unproven` on a fake root, a folder tree used for testing. On any real root, a car or the emulator guest included, it refuses, so this bundle cannot be installed there. Without images the bundle has no profile, and every installer refuses to install it; you can still inspect and verify it. Only the executable and manifest are signed for absent destinations. No dashboard registration, boot hooks or overlays are created. The manifest defaults to the Unix epoch and accepts SOURCE_DATE_EPOCH in seconds. Identical builds with the same version and epoch produce identical manifests. Every invocation creates a new in-memory development key, so signatures and archive hashes change. A self-check verifies the signature and contents. Installer policy, discovery and compatibility are separate checks. Never enroll the key on a vehicle.
