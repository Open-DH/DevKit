# Suites for your own product

An app's `conformance.ini` covers the usual checks ([first-app.md](first-app.md)). For more, write
a suite file. It can live in your own repository, and needs nothing from this one but its path:

```sh
./genesisctl emulator test --suite-file /path/to/suite.py --build /path/to/built/files
```

It gets the emulator's isolation, report, evidence on failure and exit codes: 0 if every check
passed, 1 if not. `--suite` and `--app` may be added; alone, only the file runs.

```python
NAME = "my-product"      # the suite's name in the report
INTERFACE = 1            # the version of what is described below

def run(ctx):            # the guest shows factory HOME, from a fresh snapshot
    ctx.push([(ctx.build_dir + "/my-product", "/home/meego/my-product", 0o755)])
    ctx.run("su meego -c 'DISPLAY=:0 /home/meego/my-product >/tmp/my.log 2>&1 &'")
    window, seconds = ctx.wait(lambda: ctx.window("My Product"), 20)
    ctx.check("its window appears", bool(window), {"seconds": seconds, "log": ctx.out("tail /tmp/my.log")})
```

A complete example is [examples/adapter-suite](../examples/adapter-suite/suite.py). It needs no
product: `./genesisctl emulator test --suite-file examples/adapter-suite/suite.py`.

## ctx

| | |
|---|---|
| `check(name, ok, detail=None, expected=False)` | one judged result; `expected=True` marks a known defect, and the run then fails when it passes |
| `skip(name, reason)`, `observe(name, detail)`, `measure(name, value)` | recorded, not judged |
| `label` | what the results are evidence of; set it if yours simulate more |
| `result_dir(name="")`, `screenshot(name)`, `log(text)` | files and lines for the report |
| `build_dir` | `--build`, or `None` |
| `push([(host path, guest path, mode)])` | install files; returns `{guest path: sha256}` |
| `run(cmd, timeout=30)`, `out(cmd, timeout=30)` | root shell in the guest: `(exit code, text)`, or the text |
| `wait(fn, timeout, step=0.3)` | `(first true value, seconds)`, or `(None, seconds)` |
| `pids(program)`, `window(name)`, `front()`, `on_home()` | processes, a window or `None`, the name of the window in front |
| `frame()`, `digest(frame, (x, y, w, h))` | the panel's pixels; equal digests mean equal pixels |
| `tap(x, y)`, `key(name)` | input |
| `cover(name, seconds)` | a stand-in factory window over everything, such as `AppCamera` |
| `restore()`, `ensure_home()` | the fresh snapshot again; HOME in front |
| `install_media_shims()` | below; returns the directory to put first on the program's `PATH` |
| `adapter` | below |

An exception in `run` is a failed check. The adapter is unplugged when the suite ends.

## The simulated phone

For apps that talk to a CarlinKit CPC200-CCPA adapter over USB. The guest's kernel and libusb see a
USB 2.0 device; behind it are a scripted adapter and phone that send a moving test picture and a
tone, and record what the app sends. **It is not a phone.** A pass says nothing about a real phone,
authentication, wireless links or the real adapter's timing.

It needs QEMU's USB redirection and an `ffmpeg` that encodes H.264. `doctor` says whether they are
there:

```sh
sudo apt install ffmpeg                                             # Ubuntu, Debian, WSL
sudo dnf install qemu-device-usb-redirect ffmpeg-free openh264      # Fedora
```

| `ctx.adapter` | `genesisctl emulator adapter` | |
|---|---|---|
| `attach(fps=15, audio=True, idr_delay=0.0)` | `sim --fps 15 --idr-delay 0.5` | plug it in; the phone connects when the app opens a session |
| `detach()` | `detach` | pull the adapter |
| `unplug()`, `plug()` | `unplug`, `plug` | the phone leaves, or returns, while the adapter stays |
| `host_ui()` | `host-ui` | the phone asks for the factory screen |
| `mic(on)` | `mic-on`, `mic-off` | the phone asks for the microphone, as its assistant does |
| `voice("nav", on)`, `voice("voice", on)` | `nav-on`, `voice-on`, ... | a second audio stream: 48 kHz stereo prompt, or 16 kHz mono speech |
| `duck(on)` | `duck`, `unduck` | the adapter asks for low music (0.1) under a prompt, or for the normal level |
| `status()` | `status` | `attached`, `streaming`, `clip`, `mic`, `voices`, and `counts` of what the app sent |
| `events()` | | everything recorded since `attach`: one dict each, with `event`, `msg` and its fields |

The end of a touch switches between two pictures, so a screenshot shows that touch arrived.

Give the guest its default 2 GB for video: with `--memory 1024` a run can stall.

`install_media_shims()` puts two stand-ins in the guest for hardware that QEMU does not have:

- `gst-launch-0.10`, which runs a pipeline written for the hardware video decoder and overlay with
  the factory's software decoder and a plain window;
- `~meego/.asoundrc`, which puts the shared PCMs `carplay` and `default` on the simulated card.

## The simulated vehicle controller

`devkit.micom.Micom(ctx)` reads what the simulated MICOM did and sends requests the way factory apps do:

| | |
|---|---|
| `audio(cmd, a, b)` | a factory audio request over D-Bus: `audio(274, 2, 1)` opens mixing channel 2, `audio(272, 0x41, 0)` selects a source |
| `mark()`, `frames(mark, "from-guest", "0112")` | frames since a mark, as `(time, command, payload)` |
| `answered(mark, "8112", "0201")` | wait for one answer |
| `state()` | open channels, `mic_open`, `main_muted`, `source`, registers |
| `control("fault 8112 drop 1")` | lose, `delay` or `truncate` the next answers; `control("reset")` starts it again |

[tests/suites/micom_suite.py](../tests/suites/micom_suite.py) is a complete example.
