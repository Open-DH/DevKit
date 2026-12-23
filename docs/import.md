# From an official update to the emulator

The software for your region is in the navigation update that the manufacturer offers to owners. This
page goes from that download to files the [emulator](emulator.md) can use:

1. [download the update](#1-download-the-update) for the 9.2-inch unit of the 2015-2016 Genesis;
2. [bring it into Linux](#2-bring-it-into-linux);
3. [check it](#3-check-it) with `genesisctl firmware check`;
4. [get the images](#4-get-the-images) and check those too.

Set up the DevKit first: [Ubuntu, Windows or macOS](getting-started.md#1-set-up-your-computer). Keep
40 GB free for the download: the packages for the regions in [the list](regions.md) are 11 to 27 GB.

The update is the manufacturer's property. Use it under the terms you accepted when you downloaded
it, keep it to yourself, and never put it or a part of it in an issue or a pull request.

## 1. Download the update

Choose the **2015 Genesis with the 9.2-inch touch screen**. The 8-inch unit is a different product, and
its update does not work here. Take the full update, not a map-only one.

### With the manufacturer's program (Windows, macOS)

Go to the update site of your region, for example
[update.hyundai.com](https://update.hyundai.com/US/EN/) for the United States, find your car and
install the Navigation Updater it offers. Save the update in a folder on your computer. The site's
[user guide](https://update.hyundai.com/US/EN/updateGuide/wZZR9v) shows each screen.

### With nudl (Linux, Windows, macOS)

[nudl](https://github.com/chenxiaolong/nudl) is an independent open-source program that downloads the
same public packages. It is not part of OpenDH. Get it from
[its releases page](https://github.com/chenxiaolong/nudl/releases), then list the models and download
yours; `-r` chooses the region, such as `US`, `KR` or `ME`:

```sh
nudl list -b hyundai -r US
nudl download -b hyundai -r US -m MODEL -o genesis-update
```

`MODEL` is the model ID from the list; if the car is not there, try `-b genesis`. nudl's README has the
other options. An interrupted download
continues when you run the command again.

## 2. Bring it into Linux

| Your computer | What to do |
|---|---|
| Ubuntu and other Linux | Nothing. A USB stick or SD card appears under `/media` or `/run/media` |
| Windows with WSL 2 | A folder on `C:` is under `/mnt/c`, for example `/mnt/c/Users/you/Downloads/genesis-update`. For a USB stick or SD card at `E:`, run `sudo mkdir -p /mnt/e && sudo mount -t drvfs E: /mnt/e` |
| macOS with a Linux virtual machine | [Share the folder](https://docs.getutm.app/guest-support/linux/) with the machine in UTM, or download with nudl inside the machine |

If you copy the package, copy the hidden files too. The names `.lge.upgrade.xml` and
`.lge.upgrade_enc.xml` start with a dot, and some file managers leave them out.

## 3. Check it

```sh
./genesisctl firmware check /path/to/genesis-update
./genesisctl firmware check --full /path/to/genesis-update
```

Give the folder of the package or one above it. The program only reads. The package has a table with
the size and CRC-32 of each of its files: the first command compares the sizes, and `--full` compares
the contents too, which takes from half a minute to some minutes. The output looks like this:

```text
folder    /path/to/genesis-update/2015_Genesis_9_2_in_touch_USA
version   DH.USA.SOP.10.031, built 2023-07-12
region    North America (country code 1)
profile   usa-sop-10.031
files     683 in the package's table, compared by size and CRC-32
The package is complete and undamaged.
```

| It says | Meaning |
|---|---|
| `profile   NAME` | The DevKit has a [profile](regions.md) for this version |
| `profile   none yet` | Nobody has tried this version here. [Add it](regions.md#add-a-region) with the country code shown |
| `PROBLEM   FILE: missing`, `size` or `damaged` | Download or copy that file again |
| `no .lge.upgrade.xml` | It is an update for another unit, or the hidden files are missing |
| `no .ver table` | The package cannot be compared. Download it again |

The exit code is 0 only for a complete package. `--json` prints the same report for a script.

## 4. Get the images

The emulator needs three files from the package: `boot.raw`, `rootfs.raw` and `vmlinuz`. In the package
they are packed and encrypted, and the DevKit does not unpack them. A separate project does:
[OpenDH firmware unpacker](https://github.com/Open-DH/firmware-unpacker).

Put the three files where [firmware images](firmware.md#layout) says, in a directory with the name of the
profile, and check them:

```sh
export OPENDH_QEMU_ASSETS=/path/to/your/images
./genesisctl profile check usa-sop-10.031
```

If all three are `ok`, continue with
[starting the emulator](getting-started.md#3-with-firmware-images). When there is no profile for your
version, [make one](regions.md#add-a-region).
