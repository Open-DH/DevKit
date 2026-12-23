# Firmware images

The emulator boots the head unit's own software, which this project does not distribute and
cannot give you. You need three files from a compatible head unit's software:

| File | What it is |
|---|---|
| `boot.raw` | an image of the `/boot` partition (ext3) |
| `rootfs.raw` | an image of the read-only root partition (ext4) |
| `vmlinuz` | the kernel file that `/boot` starts by default |

They are raw partition images: no partition table, not compressed, not encrypted.

## Where they come from

- **An official update.** The software for your region is in the manufacturer's navigation update.
  `genesisctl firmware check` says whether a download is the right one and complete. Its `boot` and
  `rootfs` images are encrypted and packed, so they do not work here as they are, and the DevKit does
  not unpack them. [From an official update to the emulator](import.md) has every step.
- **Your own head unit.** Images of its two partitions have the right form. Their hashes differ
  from the vendor's, because the unit has mounted them: [make a profile](regions.md#add-a-region)
  for them.

Use images that you have the right to use. Please do not ask for images, or offer them, in issues
and pull requests.

You do not need any for the [first part](getting-started.md#2-without-firmware) of the guide: the
host tests, the compiler and building an app work without firmware.

## The kernel file

`vmlinuz` is inside `boot.raw`, which holds several. See which one starts by default, then copy it
out. For `usa-sop-10.031`:

```sh
debugfs -R "cat /extlinux/extlinux.conf" boot.raw | grep -A1 "menu default"
debugfs -R "dump /vmlinuz-2.6.37.6.10.8.DHAVN.7.65-1.1 vmlinuz" boot.raw
```

`debugfs` only reads the image, so its hash stays the same. On Debian it is `/sbin/debugfs`.

## Layout

```text
/path/to/your/images/          <- OPENDH_QEMU_ASSETS, or --asset-root
  usa-sop-10.031/
    boot.raw
    rootfs.raw
    vmlinuz
```

The files may be read-only; the DevKit never writes to this directory. Keep it outside the
repository.

## Checking

```sh
./genesisctl profile check
```

A *profile* (`qemu/profiles/*.json`) names the three files and pins their SHA-256. `profile check`
reports each file as `ok`, `missing` or `mismatch`. `emulator prepare` makes the same check and
builds nothing unless all three match, so you always know which software you are testing on.

`genesisctl profile list` shows the profiles that come with the DevKit. `usa-sop-10.031` is the
default; for another one, name it in both places:

```sh
./genesisctl profile check gcc-sop-014
./genesisctl emulator --profile gcc-sop-014 prepare
```

The hashes are those of the partition images as the vendor ships them. [Regions](regions.md) says
what has been tried on each.

Mounting an image, even once, changes its hash although every file inside stays the same: the
file system notes the time and counts the mount. Read images with `debugfs`, or work on a copy.
An image read back from a used unit will not match for the same reason, even with the same
version. If a profile lists such a copy under `also_sha256`, it is accepted too.

## Other regions and versions

Do not mix files from different versions or regions. If your software is not in
[the list](regions.md), make a profile for it: [add a region](regions.md#add-a-region).

A profile contains only file names, hashes, sizes and settings, so you can share it. The images
you cannot.
