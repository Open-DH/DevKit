# Your first app

You need the [SDK](sdk.md) and a running emulator at the factory HOME screen
([getting started](getting-started.md)).

## Run the sample

```sh
./genesisctl emulator run hello
```

This compiles `opendh_apps/hello`, copies it into the guest, starts it and waits for its window.
Turn the knob (`]` and `[` in the window, or `emulator key cwx3`): the number changes. Push the
knob or touch the screen: the app leaves. HOME (`h`) goes to the factory HOME screen.

## Change it

In `opendh_apps/hello/src/main.c`, in `draw()`, change

```c
    snprintf(line, sizeof(line), "%s  -  %d", "Hello", a->count);
```

to say something else, or make a step count for more in `on_key()`:

```c
        a->count += 10 * step;
```

and run the same command again. The guest does not restart; the old copy is stopped and the new
one takes its place in a few seconds.

## Make your own

```sh
./genesisctl app new my-app --name "My App"
./genesisctl emulator run my-app
```

| File | Purpose |
|---|---|
| `src/main.c` | the program: change `draw()` and `on_key()` |
| `Makefile` | builds `out/my-app` |
| `conformance.ini` | how to start it, and what the tests should expect of it |
| `app.manifest` | name and icon for a launcher (no launcher is included) |

An app outside this repository works too: `app new my-app --dir ~/src/my-app`, then pass the path
of its `conformance.ini` to `run` and `test`.

## Test it

```sh
./genesisctl emulator test --app hello                   # health of the guest, then the app
./genesisctl emulator test --suite conformance --app my-app
```

The app is started, turned, touched, sent to HOME, covered by a factory screen and by a stand-in
for the camera window, started twice, killed, and installed again. A report with the reason for
every skip is written under `~/.local/share/opendh-qemu/<profile>/tests/`.

If your app uses the knob, touch or push differently from the sample, say so in the `[qemu]`
section of its `conformance.ini`:

| Key | Values |
|---|---|
| `knob` | `direction` (left undoes right), `screen` (the picture changes), `alive`, `leaves` |
| `touch` | `leaves`, `screen`, `alive`, `none` |
| `push` | `leaves`, `alive` |
| `gl` | `factory` or `soft` (below) |

## Graphics

The sample draws with OpenGL ES on hardware that has it. The emulator has no such graphics chip,
so by default the sample falls back to plain X11 drawing. To run the OpenGL ES code, set
`gl = soft` in the `[qemu]` section: a software renderer draws it, correctly but at a few frames
per second. `run --gl-scale 2` draws at half size and is faster. Neither says anything about speed
on the real chip.

## The kit's self-test

```sh
eval "$(./genesisctl sdk env)"
make -C opendh_kit
./genesisctl emulator deploy opendh_kit/build/hu_selftest:/tmp/hu_selftest --mode 0755
./genesisctl emulator shell -c 'su meego -c "DISPLAY=:0 XAUTHORITY=/home/meego/.Xauthority /tmp/hu_selftest"'
```

It opens test windows over the factory screen for a moment and ends with `ODH_SELFTEST PASS`.
