<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/opendh-dark.svg">
  <img src="docs/img/opendh.svg" alt="OpenDH" width="300">
</picture>

# OpenDH DevKit (developer preview)

Build native apps for the 9.2-inch touch head unit of the 2015-2016 Hyundai Genesis (DH) and
test them on your Linux computer, in an emulator that boots the original factory system.

- **An emulator.** QEMU runs the factory kernel and user interface from *your own* firmware
  images. The vehicle side (buttons, knob, power states) is simulated.
- **A compiler.** One command downloads a pinned, checksum-verified toolchain that produces
  programs the head unit's old system can load.
- **A small app kit.** Window, buttons, lifecycle and drawing code, a working sample and a
  template.
- **Tests.** Automated checks that start your app in the factory system and press its buttons.

This repository contains no firmware and cannot supply any. It works only with the emulator:
nothing here connects to a vehicle or installs anything on one.

> **Preview, no license yet.** No license has been granted for this code. Ask the maintainers
> before you copy or redistribute it. See [NOTICE.md](NOTICE.md).

## Start without firmware

On Fedora:

```sh
sudo dnf install python3 make gcc qemu-system-x86-core qemu-img qemu-ui-gtk util-linux e2fsprogs
./genesisctl doctor                 # what is ready, what is missing, how to fix it
python3 tests/run.py                # host tests, about 20 seconds
./genesisctl sdk setup              # the compiler: 42 MB download, 115 MB installed
python3 tests/run.py --sdk          # builds the sample and checks that it fits the head unit
./genesisctl app new my-app         # your own app, in opendh_apps/my-app
```

## Then with your firmware images

```sh
export OPENDH_QEMU_ASSETS=/path/to/your/images      # see docs/firmware.md
./genesisctl profile check                          # are they the images this DevKit knows?
./genesisctl emulator prepare                       # builds a disk from copies; your files stay as they are
./genesisctl emulator start --wait 300              # the factory system boots in a window
./genesisctl emulator run hello                     # build, install and start the sample
./genesisctl emulator test --app hello              # check it automatically
./genesisctl emulator stop
```

Edit `opendh_apps/hello/src/main.c` and repeat `emulator run hello`: the guest keeps running.

## Documentation

| | |
|---|---|
| [Getting started](docs/getting-started.md) | both paths above, step by step |
| [Firmware images](docs/firmware.md) | which files you need, how they are checked, other regions |
| [Your first app](docs/first-app.md) | change the sample, make your own, test it |
| [Emulator](docs/emulator.md) | every command, keys, scenarios, snapshots, reset |
| [Test suites for your own product](docs/suites.md) | run your repository's checks here; the simulated phone adapter |
| [App kit](opendh_kit/README.md) | the rules an app follows and the code that does it for you |
| [Compiler](docs/sdk.md) | what is downloaded, and use from another build system |
| [What works and what does not](docs/support.md) | tested versions, simulated parts, limits |
| [Regions](docs/regions.md) | what has been tried on each region, how to add yours |
| [Troubleshooting](docs/troubleshooting.md) | |

OpenDH is not affiliated with or endorsed by Hyundai, Genesis or LG.
