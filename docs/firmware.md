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

The one tested profile is `usa-sop-10.031`: software `DH.USA.SOP.10.031` for the North American
9.2-inch unit. Its hashes are those of the partition images as the vendor ships them.

Mounting an image, even once, changes its hash although every file inside stays the same: the
file system notes the time and counts the mount. Read images with `debugfs`, or work on a copy.
An image read back from a used unit will not match for the same reason, even with the same
version. If a profile lists such a copy under `also_sha256`, it is accepted too.

## Other regions and versions

Other software may work, but nobody has tried it with this DevKit. Do not mix files from
different versions or regions. Make a profile for a complete set:

```sh
./genesisctl profile new my-profile --boot IMG/my/boot.raw --rootfs IMG/my/rootfs.raw \
    --kernel IMG/my/vmlinuz --asset-root IMG -o my-profile.json
./genesisctl emulator --profile my-profile.json --asset-root IMG prepare
./genesisctl emulator --profile my-profile.json --asset-root IMG start --wait 300
```

The profile is marked UNVERIFIED, and its disk is kept apart from other profiles' disks by name.
What may need changing, in the order worth checking:

1. `partitions`: compare with `/etc/fstab` in your root image
   (`debugfs -R "cat /etc/fstab" rootfs.raw`).
2. `prepare` stops with a message if a file it must adapt is different, for example the X
   configuration. Nothing in your image is changed.
3. `micom_params.country`: the region code the vehicle controller would report. 1 is North
   America and 0 is the kernel's default (Korea). Other codes are unknown to us. The simulated
   controller also answers with country 1 (`qemu/stubs/micom_rules.json`, command `0204`);
   change both, with `emulator start --rules MY_RULES.json`.
4. The home screen's process and window names, which `--wait` and the tests look for.

A profile contains only file names, hashes, sizes and settings, so you can share it. The images
you cannot.
