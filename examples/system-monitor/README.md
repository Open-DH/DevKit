<!-- SPDX-FileCopyrightText: 2026 OpenDH Contributors -->
<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# System Monitor, a larger example

A read-only C app for the 1280x720 panel. Tap a tab or turn the knob to change view; push or tap Back to leave. It shows CPU, memory and storage readings of the unit's own Linux system, keeps the last 60 samples in memory and writes no history.

From this folder, with `genesisctl` on PATH:

```sh
make test                  # the parser, on your computer
genesisctl app build       # compile with the SDK and check the head unit's ABI
genesisctl app test        # in the emulator; needs your firmware images
genesisctl app package     # a development bundle, see docs/external-apps.md
```

It has run in the emulator only. It has not run on a car, and the thermal and timing readings there are unknown.

## What the readings mean

- CPU use is the difference of the first eight `/proc/stat` fields every two seconds; idle and I/O wait count as idle.
- Memory use is total minus `MemAvailable`. The unit's kernel has no `MemAvailable`, so it is estimated as free plus buffers plus cache without shared memory, and labelled as an estimate.
- Storage comes from `statvfs` of `/` and `/home/meego`. The temperature is the first readable thermal zone, which need not be the processor's.
