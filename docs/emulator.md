# Emulator reference

`./genesisctl emulator COMMAND --help` has every option. `--json` before or after the command
gives structured output. `--profile`, `--asset-root` and `--state-dir` go before the command.

| Command | |
|---|---|
| `prepare` | check the images and build the disk; `--rebuild` starts over |
| `start --wait 300` | boot and wait for HOME. `--headless`, `--memory 1024`, `--smp 2`, `--audio host`, `--scenario NAME` |
| `home` | confirm the start-up notice if it is there, then factory HOME |
| `status` | is it running and healthy |
| `run APP` | build, install and start an app: an id from `apps`, or the path of a `conformance.ini` |
| `test` | automated checks, below |
| `tap X Y`, `tap X Y --to X2 Y2` | touch or drag, in panel pixels (1280x720) |
| `key NAME[xN] ...` | buttons and knob, below |
| `screenshot FILE.png` | |
| `play FILE` | repeat a sequence: one `key`, `tap`, `drag`, `wait`, `window`, `gone`, `shot`, `inject` or `sh` per line |
| `deploy LOCAL:/guest/path` | install any file; `--mode 0755`, `--launch /guest/path` |
| `launch /guest/path` | start an installed program on the display |
| `shell`, `shell -c 'ps axw'` | root shell in the guest (Ctrl-] leaves) |
| `logs NAME -n 40 --grep TEXT` | `uish` (factory interface), `messages`, `xorg`, `xsession`, `serial`, `qemu`, `micom` |
| `diag` | everything about the current state in one file; keep it private |
| `snapshot save TAG`, `load TAG`, `list`, `delete TAG` | the whole machine, in seconds |
| `scenario list`, `apply NAME`, `clear` | simulated ignition, reverse, driving, shutdown and others |
| `inject CMD [PAYLOAD]` | one simulated controller message, in hex |
| `audio mic FILE.wav`, `stop`, `status` | play a recording into the simulated microphone |
| `adapter sim`, `detach`, `status`, ... | a simulated phone-projection adapter and phone, [suites.md](suites.md) |
| `bench` | speed on your computer |
| `stop` | shut down, keeping the guest's changes |
| `reset` | forget the guest's changes and snapshots |

## Keys

The same keys work in the window.

| Name | Window | Name | Window |
|---|---|---|---|
| `home` | h | `media` | m |
| `cw`, `ccw` (turn) | ] , [ | `radio` | r |
| `push` | Enter | `map` | n |
| `long-push` | Backspace | `menu` | u |
| `up` `down` `left` `right` (nudge) | arrows | `voice`, `mute` | v , 0 |
| `next`, `prev` | . , | `vol-up`, `vol-down` | = , - |

## Tests

`emulator test --suite NAME,...`; the default is `smoke,conformance`.

| Suite | |
|---|---|
| `smoke` | the guest is healthy, HOME answers a button, a touch navigates |
| `input` | the knob in both directions, several steps, push and long push |
| `audio` | a generated tone reaches the simulated sound card, a generated recording the microphone |
| `conformance` | each app: start, window, buttons, factory screens, a stand-in camera window, second copy, crash, reinstall |
| `lifecycle` | `conformance` without the button tests |
| `all` | all of the above |

`--suite-file tests/suites/micom_suite.py` checks the simulated vehicle controller through the factory's
own D-Bus service.

`--suite-file PATH.py` runs a suite kept in another repository ([suites.md](suites.md)).

It starts a headless guest if none is running, and returns 0 only if nothing failed. Checks that
were skipped are listed with their reason.

## The simulated vehicle controller

The head unit's factory software talks to a microcontroller, the MICOM, for power, sound and the
microphone. `qemu/stubs/micom_model.py` plays it. It keeps state, so a request changes what later
requests see:

- **Mixing channels.** Only one voice channel is active at a time. A phone call takes the place of
  voice recognition, and nobody tells the one who lost it.
- **The microphone gate, the two mutes and the selected source** follow from the channels.
- **A queue with times.** Answers come after the delays read from the firmware. A channel the
  firmware does not support gets no answer.

What a firmware does is data, in `qemu/stubs/micom/NAME.json`, and each entry says where it comes
from: `na-2015`, `kor-2015` and `mes-2015`. The profile's country picks one; a country without its own
gets only the fixed replies. To choose yourself, change `"model"` in a copy of
`qemu/stubs/micom_rules.json` and start with `--rules FILE`. `"model": "none"` leaves only the fixed
replies.

`logs micom` shows each request, each answer, and why a request got none. Two scenarios spoil the
audio answers: `audio-ack-missing` and `audio-ack-late`.

**Everything here is simulated.** `mic_open` means that this firmware would open the gate, not that a
microphone works. The tuner, volume steps, power management and vehicle signals are not modelled.
Some reply values are placeholders and some answer times are estimates; the data files mark them.

## What it is made of

The guest has no network device. QEMU, the simulated controller and the command line talk through
Unix sockets in the state directory, `~/.local/share/opendh-qemu/<profile>/`:

- `base.raw`: a disk made from your images; `compat.raw`: a copy with the changes QEMU needs;
- `run.qcow2`: the only file a running guest writes. `reset` replaces it;
- `xfer.raw`: how `deploy` hands files to the guest; plus logs, sockets, `shots/` and `tests/`.

These files contain factory software. Do not share them.
