# Getting started

The DevKit is a set of Linux programs. On Linux it runs directly, on Windows inside WSL 2 and on a
Mac inside a Linux virtual machine. After step 1 every command is the same everywhere.

## 1. Set up your computer

| Your computer | Go to |
|---|---|
| Ubuntu 24.04 or newer, Debian 13 | [Ubuntu and Debian](#ubuntu-and-debian) |
| Fedora or another Linux | [Fedora and others](#fedora-and-others) |
| Windows 11 or 10 | [Windows](#windows) |
| Mac, Apple silicon or Intel | [macOS](#macos) |

Plan for about **12 GB of free disk space** and **2 GB of free memory** for the emulator.

### Ubuntu and Debian

```sh
sudo apt update
sudo apt install git python3 make gcc libc6-dev qemu-system-x86 qemu-system-gui qemu-utils fdisk e2fsprogs
```

Then set up [KVM](#kvm) and [get the DevKit](#get-the-devkit).

### Fedora and others

```sh
sudo dnf install git python3 make gcc qemu-system-x86-core qemu-img qemu-ui-gtk util-linux e2fsprogs
```

On another distribution, install the packages that have `qemu-system-i386` with its GTK window,
`qemu-img`, `sfdisk`, `mkswap`, `mkfs.ext4`, `debugfs`, `make` and `gcc`. You need QEMU 8, Python 3.9
and e2fsprogs 1.47 or newer.

Then set up [KVM](#kvm) and [get the DevKit](#get-the-devkit).

### Windows

Use [WSL 2](https://learn.microsoft.com/windows/wsl/install), which runs Ubuntu inside Windows.

1. Open PowerShell as administrator, install it and restart the computer:

   ```powershell
   wsl --install
   ```

   If you already have WSL, run `wsl --update` and `wsl --install -d Ubuntu` instead. `wsl -l -v` must
   show version 2.
2. Open **Ubuntu** from the Start menu and choose a user name and password. Everything from here on
   happens in this window.
3. Follow [Ubuntu and Debian](#ubuntu-and-debian).

Keep the DevKit and your firmware images in the Linux home directory (`~`), not under `/mnt/c`,
which is much slower. To copy files in, run `explorer.exe .` in the Ubuntu window: it opens the
current directory in File Explorer.

The emulator's window opens on the Windows desktop like any other. KVM inside WSL needs Windows 11;
on Windows 10 the emulator uses [software emulation](#without-kvm).

### macOS

Use a Linux virtual machine with a desktop. These steps use [UTM](https://mac.getutm.app), which is
free, and Debian.

1. Install UTM from its website, or with `brew install --cask utm`.
2. Download the small Debian installer from
   [debian.org](https://www.debian.org/distrib/netinst): **arm64** for Apple silicon (M1 and later),
   **amd64** for an Intel Mac.
3. In UTM choose **+**, **Virtualize**, **Linux**, and select the installer as the boot image. Give the
   machine 6 GB of memory or more, 4 processor cores and 40 GB of disk space.
4. Install Debian. Leave the **root password empty**, so that your own user may use `sudo`, and keep a
   desktop environment selected. Remove the installer image from the machine before it restarts.
5. Log in to Debian and open its terminal. Everything from here on happens there. Follow
   [Ubuntu and Debian](#ubuntu-and-debian), without the KVM part.
6. On **Apple silicon**, also install [x86-64 emulation](#apple-silicon) for the compiler.

UTM can [share a folder](https://docs.getutm.app/guest-support/linux/) with macOS, which is the easy
way to bring your firmware images in. Copy them to the machine's own disk before you use them. The
emulator uses [software emulation](#without-kvm) here.

#### Apple silicon

The compiler for the head unit is an x86-64 program. Let Debian run such programs:

```sh
sudo dpkg --add-architecture amd64
sudo apt update
sudo apt install qemu-user qemu-user-binfmt libc6:amd64
```

### KVM

KVM lets the emulator run at full speed on an x86-64 computer. It needs virtualization (Intel VT-x or
AMD-V) turned on in the computer's firmware setup, and access for your user:

```sh
sudo usermod -aG kvm "$USER"
```

Log out and in again. In WSL, run `wsl --shutdown` in PowerShell and open Ubuntu again.

#### Without KVM

QEMU then translates every instruction, which is many times slower. Allow much more time wherever
this guide says `--wait 300`:

```sh
./genesisctl emulator start --wait 1800
```

Checks that measure time can fail at that speed.

### Get the DevKit

The repository is private, so sign in to GitHub first: install the package `gh` with `apt` or `dnf`,
run `gh auth login` and let it set up Git.

```sh
git clone https://github.com/Open-DH/DevKit.git
cd DevKit
./genesisctl doctor
```

`doctor` prints one line per requirement and a fix for each one that is missing. It ends with
three answers: can you run the host tests, build apps, run the emulator. Its exit code is 0 only
when all three are ready; until you have firmware images it is 3.

`gcc` is needed by one host test only. The GTK package is needed for the emulator's window; without
it use `emulator start --headless`.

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
