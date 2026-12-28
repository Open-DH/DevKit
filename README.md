<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/opendh-dark.svg">
  <img src="docs/img/opendh.svg" alt="OpenDH" width="300">
</picture>

# OpenDH DevKit (developer preview)

Build native apps for the 9.2-inch touch head unit of the 2015-2016 Hyundai Genesis (DH) and
test them on your computer, in an emulator that boots the original factory system.

- **An emulator.** QEMU runs the factory kernel and user interface from *your own* firmware
  images. The vehicle side (buttons, knob, power states) is simulated.
- **A compiler.** One command downloads a pinned, checksum-verified toolchain that produces
  programs the head unit's old system can load.
- **A small app kit.** Window, buttons, lifecycle and drawing code, a working sample and a
  template.
- **Tests.** Automated checks that start your app in the factory system and press its buttons.

This repository contains no firmware and cannot supply any. It works only with the emulator:
nothing here connects to a vehicle or installs anything on one.

> **Developer preview.** The code is open source: see [license and names](#license-and-names).

See [External applications](docs/external-apps.md) for the standalone project workflow.

## Start without firmware

The DevKit runs on Linux. On Windows it runs in WSL 2, on a Mac in a Linux virtual machine:
[set up your computer](docs/getting-started.md#1-set-up-your-computer) has the steps for each. On Ubuntu
24.04 or newer, and in WSL:

```sh
sudo apt install git python3 make gcc libc6-dev qemu-system-x86 qemu-system-gui qemu-utils fdisk e2fsprogs
./genesisctl doctor                 # what is ready, what is missing, how to fix it
python3 tests/run.py                # host tests, about 20 seconds
./genesisctl sdk setup              # the compiler: 42 MB download, 115 MB installed
python3 tests/run.py --sdk          # builds the sample and checks that it fits the head unit
./genesisctl app new my-app         # your own app, in opendh_apps/my-app
```

## Then with your firmware images

```sh
./genesisctl firmware check /path/to/the/update      # the right download, and complete? see docs/import.md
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
| [Getting started](docs/getting-started.md) | Ubuntu, Debian, Fedora, Windows and Mac, then both paths above, step by step |
| [From an official update to the emulator](docs/import.md) | download the update for your region, check that it is complete, get the images |
| [Firmware images](docs/firmware.md) | which files you need, how they are checked, other regions |
| [Your first app](docs/first-app.md) | change the sample, make your own, test it |
| [Emulator](docs/emulator.md) | every command, keys, scenarios, snapshots, reset |
| [Test suites for your own product](docs/suites.md) | run your repository's checks here; the simulated phone adapter |
| [App kit](opendh_kit/README.md) | the rules an app follows and the code that does it for you |
| [Compiler](docs/sdk.md) | what is downloaded, and use from another build system |
| [What works and what does not](docs/support.md) | tested versions, simulated parts, limits |
| [Regions](docs/regions.md) | what has been tried on each region, how to add yours |
| [Troubleshooting](docs/troubleshooting.md) | |

## License and names

Copyright 2026 OpenDH Contributors.

| Part | License |
|---|---|
| DevKit tools, emulator, tests: every file not listed below | [Apache-2.0](LICENSE) |
| App Kit code that is built into your app (`opendh_kit/hu/`) | [Apache-2.0](LICENSE) or [MIT](LICENSES/MIT.txt), your choice |
| Examples (`opendh_apps/hello/`, `examples/`) | [MIT](LICENSES/MIT.txt) |
| App template (`opendh_kit/templates/`), project starter (`devkit/starter/`) and what `genesisctl app new` or `app create` makes from them | [MIT-0](LICENSES/MIT-0.txt): your app is yours, no notice needed |
| Documentation | [CC BY 4.0](LICENSES/CC-BY-4.0.txt); code samples inside it are Apache-2.0 |
| OpenDH name and logo | Not licensed: [names and logos](TRADEMARKS.md) |

These licenses cover this repository only. They give no right to any firmware, factory program or
image you use with it. Material from others: [third-party notices](THIRD_PARTY_NOTICES.md).

OpenDH is not affiliated with or endorsed by Hyundai, Genesis or LG.

Created and maintained by [Adnan Oudeh](https://github.com/add99o).
