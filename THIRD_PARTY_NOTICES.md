# Third-party notices

The license of the DevKit itself is in the [README](README.md#license-and-names). Names and logos:
[TRADEMARKS.md](TRADEMARKS.md).

**Not included.** No firmware, factory program, factory library, font, picture or proprietary
header or source file is part of this repository. The emulator needs firmware images that you supply and are
responsible for having the right to use. Do not post them, disk images made from them, memory
snapshots or raw diagnostic bundles in issues or pull requests.

**Downloaded by you, not distributed here.** `genesisctl sdk setup` downloads unmodified
Ubuntu 12.04 packages from Ubuntu's servers to your computer: GCC, GNU Binutils, the GNU C
Library, Linux headers, Mesa, X.Org libraries, FreeType, fontconfig, ALSA and others. Each has
its own license; the texts are installed with it, in
`~/.local/share/opendh-sdk/*/*/usr/share/doc/*/copyright`. The list is `sdk/sdk.lock.json`.
If you pass a copy of the unpacked SDK to someone else, you become its distributor, with the
duties of those licenses, such as providing source. QEMU and FFmpeg are installed by you and run
as separate programs.

**Logo.** Its terms are in [TRADEMARKS.md](TRADEMARKS.md). The letters of the logo's tagline are
outlines drawn from Noto Sans (SIL Open Font License 1.1). No font file is included.

**Simulated adapter.** `qemu/stubs/cpc200_sim.py` imitates a CarlinKit CPC200-CCPA adapter so
that phone-projection apps can be tested without one. It contains no firmware or code of that
product. The descriptors were measured on one adapter; message numbers and field layouts were
partly taken from the community documentation in `lvalen91/CPC200-CCPA_resources`, published
under this license:

    MIT License

    Copyright (c) 2025 lvalen91

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.

The clips and tones it plays are test patterns generated on your computer by FFmpeg and the
simulator. CarPlay is a trademark of Apple Inc.; no Apple software or specification is included.

**Interface information.** This project was made by studying the software installed on a head
unit, and is not a clean-room design. `qemu/stubs/micom_rules.json`, `qemu/stubs/micom_stub.py` and
the scenarios contain command numbers, reply lengths and framing learned that way, so that the
factory software can start without the vehicle's controller. Process and window names, device
names, key codes, screen measurements and the files that `qemu/prepare.py` adapts have the same
origin. The controller descriptions in `qemu/stubs/micom/` also give the
address where a fact was read in the controller firmware, reply sizes, default reply values and
answer times; a few entries were compared with one car's bus traffic. There is no factory program
code and no recording from a vehicle.
