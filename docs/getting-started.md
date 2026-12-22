# Getting started

Tested on Fedora 44 with QEMU 10.2.2 and Python 3.14. Other Linux distributions should work
with the same programs installed, but are untested. The compiler and fast emulation need an
x86-64 processor.

## 1. Prerequisites

```sh
sudo dnf install python3 make gcc qemu-system-x86-core qemu-img qemu-ui-gtk util-linux e2fsprogs
./genesisctl doctor
```

`doctor` prints one line per requirement and a fix for each one that is missing. It ends with
three answers: can you run the host tests, build apps, run the emulator. Its exit code is 0 only
when all three are ready; until you have firmware images it is 3.

The emulator also wants:

- **KVM** (`/dev/kvm` readable and writable). Without it QEMU emulates every instruction. That is
  untested and very slow.
- About **12 GB of free disk space** and **2 GB of free memory** (`emulator start --memory 1024`
  also works).

`gcc` is needed by one host test only. `qemu-ui-gtk` is needed for the window; without it use
`emulator start --headless`.

## 2. Without firmware

```sh
python3 tests/run.py              # add --strict to make a skipped test a failure
./genesisctl profile list
./genesisctl profile show usa-sop-10.031
./genesisctl sdk setup            # see docs/sdk.md
python3 tests/run.py --sdk
./genesisctl app new my-app
```

`tests/run.py` prints every test, the counts, the reason for each skip, and what it did not run.

You can write and compile an app at this point, but not run it: apps need the factory's libraries
and window manager.

## 3. With firmware images

Put the images in place as [firmware.md](firmware.md) describes, then:

```sh
export OPENDH_QEMU_ASSETS=/path/to/your/images
./genesisctl profile check            # reads and hashes the three files
./genesisctl emulator prepare         # about a minute
./genesisctl emulator start --wait 300
```

The first boot shows the factory's safety notice, which takes no input for the first half minute
or so. Click **Confirm** in the window when it does, or let this do it:

```sh
./genesisctl emulator home
```

You are now on the factory HOME screen. Try it with the mouse, or:

```sh
./genesisctl emulator key cwx3 ccw push home     # knob right three times, left once, push, HOME
./genesisctl emulator screenshot home.png
```

Continue with [your first app](first-app.md).

## 4. Stop, start again, start over

```sh
./genesisctl emulator stop            # keeps what the guest wrote
./genesisctl emulator start --wait 300
./genesisctl emulator stop
./genesisctl emulator reset           # forget everything the guest ever wrote
```

Your images are only read. Everything the DevKit makes is in `~/.local/share/opendh-qemu/`
(or `$OPENDH_QEMU_STATE`) and `~/.local/share/opendh-sdk/` (or `$OPENDH_SDK`). To uninstall,
stop the emulator and delete those two directories.
