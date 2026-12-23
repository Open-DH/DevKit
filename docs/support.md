# What works and what does not

## What you need

| | |
|---|---|
| Head unit software | `DH.USA.SOP.10.031` (North America, 9.2-inch) is the one the DevKit is developed on. [Regions](regions.md) lists the others that start, and how to add yours. The 8-inch unit is a different product and is not supported |
| System | Linux with Python 3.9, QEMU 8 and e2fsprogs 1.47 or newer; Windows through WSL 2; macOS through a Linux virtual machine. [Set-up](getting-started.md) |
| Computer | x86-64 with KVM for full speed. Without KVM, and on ARM, the emulator uses slower software emulation |
| Languages | C. C++ is not available |

## Real, simulated and absent

| Part | In the emulator |
|---|---|
| Kernel, window manager, factory interface and its libraries | the real programs from your images |
| Touch, knob, buttons | real drivers' names and codes, fed from your mouse, keyboard or commands |
| Vehicle controller | **simulated**: the replies, audio channels and microphone gate of the North American 2015 firmware, and scenarios for ignition, reverse, driving and shutdown. Read from firmware; only a few values were seen in a car |
| OpenGL ES | **simulated** by a slow software renderer, only when asked for |
| Sound | **simulated** card: silent, to your speakers, or to a file. A recording can stand in for the microphone. The host's microphone is used only with `--audio host-mic` |
| Phone-projection adapter | **simulated**, only when asked for: a scripted CPC200-CCPA with a test picture, tones and touch. Video is decoded in software |
| Network, Bluetooth, radio, navigation data, amplifier, camera, other USB devices, disc drive | absent |

The factory interface shows errors or empty screens for the parts that are absent. That is
expected.

## What a passing test does not tell you

A test run here shows how a program behaves in the factory's software environment. It cannot
certify:

- speed, smoothness or correctness on the real graphics chip, or video overlays;
- sound through the vehicle's amplifier, or the microphone;
- the reverse camera (the tests use a stand-in window with the same name);
- live CarPlay or any other phone connection: the simulated phone is a script, not a phone;
- timing of the vehicle's controller, start-up time, heat or long-term stability;
- that a program is safe or compatible with any vehicle.

A result also belongs to one region's software. Korea and the Middle East start and run the sample
app too: [regions](regions.md) has what was tried on each.

## Not included

Tools that connect to or install on a vehicle, a phone-projection app, media apps, games, a launcher and
an installer.

## Changes to your images

None. The DevKit makes a disk from copies and changes the copy so that the system can start in
QEMU: a serial console, a generic display driver, names for the serial ports, an input helper, a
start-up order fix, and a helper that receives files. `emulator prepare --compat list` lists them;
the code is in `qemu/prepare.py` and `qemu/guest/`.
