# Regions

What has been tried on each region's software, and how to add yours. Everything here is
**emulator only**: no result on this page comes from a vehicle, and a pass here does not say that a
program works in one.

## What has been tried

| | North America | Korea | Middle East |
|---|---|---|---|
| Profile | `usa-sop-10.031` | `kr-sop-10.065` | `gcc-sop-014` |
| Software | `DH.USA.SOP.10.031` | `DH.KOR.SOP.10.065` | `DH.MES.SOP.10.014` |
| Kernel build | 7.65 | 7.66 | 7.63 |
| Country code | 1 | 0 | 4 |
| Status | tested | boots | boots |
| Reaches the home screen | yes | yes, 60 s | yes, 45 s |
| Factory checks (`smoke`) | pass | 11 of 11 | 10 of 11, see below |
| Knob, buttons and keys (`input`) | pass | 8 of 8 | 8 of 8 |
| Sample app (`conformance --app hello`) | pass | 17 of 17 | 17 of 17 |
| Sound paths (`audio`) | pass | 6 of 6 | 6 of 6 |

- *tested* means the DevKit is developed on it. *boots* means that it starts and that the checks in
  the table ran on it, once. `UNVERIFIED` is any profile you made yourself.
- The sample app was one compiled file, not a build for each region. It needs 20 libraries: all of them
  are in the three systems, byte for byte the same.
- Middle East: the failed check tapped a spot that is empty on that home screen, which shows four
  tiles. Tapping three of the tiles opened them. The profile now names a tile (`home_tap`), and the
  check has not been repeated yet.
- The Korean and Middle Eastern kernels handle the knob and keys as the American one does. The Middle
  Eastern kernel has different code for choosing a USB device's role and configuration, so do not
  expect USB devices to behave the same without trying.
- Start-up times are from one computer.

Software for Europe, Russia, Canada and China has not been tried. The Middle Eastern system's
`/etc/version.txt` also names `DH.EUR.SOP.10.014` and `DH.RUS.SOP.10.014`, so those systems may be
close to it. Nobody has compared them.

## Add a region

You need the three raw images of one complete version: see [firmware images](firmware.md). The
DevKit cannot make them from an update package. Example for a system called `eur-sop-014`, with
the files in `IMG/eur-sop-014/`:

**1. Make the profile**, with the country code of your region:

```sh
export OPENDH_QEMU_ASSETS=IMG
./genesisctl profile new eur-sop-014 --boot IMG/eur-sop-014/boot.raw \
    --rootfs IMG/eur-sop-014/rootfs.raw --kernel IMG/eur-sop-014/vmlinuz --country 5 \
    -o eur-sop-014.json
```

Take `vmlinuz` from the boot image: the one its `extlinux` configuration starts by default.

The simulated vehicle controller answers with the same code, so this is the only place to set it.

| Code | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|---|
| Region | Korea | North America | China | general | Middle East | Europe | Canada | Russia |

The names come from the factory interface. Only 0, 1 and 4 have been used here.

**2. Compare the partitions.** The list in the profile must cover what the system mounts:

```sh
debugfs -R "cat /etc/fstab" IMG/eur-sop-014/rootfs.raw
```

It is the same on the three systems above.

**3. Start it.**

```sh
./genesisctl emulator --profile eur-sop-014.json prepare
./genesisctl emulator --profile eur-sop-014.json start --wait 300
./genesisctl emulator --profile eur-sop-014.json home
./genesisctl emulator --profile eur-sop-014.json screenshot home.png
```

`prepare` stops with a message if a file it must adapt is different. If the start does not finish,
look at `emulator logs` first, then compare the process and window names of the home screen.

**4. Test it.** This needs [the compiler](sdk.md).

```sh
./genesisctl emulator --profile eur-sop-014.json test --suite smoke
./genesisctl emulator --profile eur-sop-014.json test --suite input
./genesisctl emulator --profile eur-sop-014.json test --suite conformance --app hello
```

If only "a tap on HOME changes the factory screen" fails, look at the screenshot. When there is no
tile at (937, 255), add the middle of one to the profile: `"home_tap": [1067, 400]`.

**5. Share the profile.** Open a pull request with `qemu/profiles/eur-sop-014.json` and a column for the
table above. Give the counts that `test` printed, including failures, and name your computer's system
and QEMU version. Set `status` to `boots` when it reaches the home screen, and say in
`description` which version it is. Never attach images, files from them, screenshots of the factory
interface or diagnostic bundles.
