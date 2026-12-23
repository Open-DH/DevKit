# Firmware images

The emulator boots the head unit's own software, which this project does not distribute and
cannot give you. You need three files from a compatible head unit's software:

| File | What it is |
|---|---|
| `boot.raw` | an image of the `/boot` partition (ext3) |
| `rootfs.raw` | an image of the read-only root partition (ext4) |
| `vmlinuz` | the kernel file that `/boot` starts by default |

They are raw partition images: no partition table, not compressed, not encrypted. A vendor
update package is not in this form. This DevKit has no tool to unpack one, and does not
include instructions for it.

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
