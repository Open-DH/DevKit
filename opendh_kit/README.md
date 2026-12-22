# OpenDH App Kit 0.2

C code that makes a program a well-behaved guest on the head unit. Compile the files you need into
your app; there is no shared library to install. The template does all of this already.

| File | Job |
|---|---|
| `hu/odh_app` | one copy at a time, stop requests, exit codes, state file |
| `hu/odh_guard` | notices the reverse camera and factory screens |
| `hu/odh_input` | the next button, wherever it comes from |
| `hu/odh_gl`, `hu/odh_ui.h` | OpenGL ES drawing and text, colours, layout, frame pacing |
| `hu/odh_hardkeys.h` | what each button code means |
| `hu/odh_keysock.h` | for a program that shares its buttons with others |
| `hu/odh_platform.h` | screen size, key codes, paths |
| `tests/hu_selftest.c` | checks the kit in the guest ([how](../docs/first-app.md#the-kits-self-test)) |

## The rules an app follows

**Window.** One override-redirect window on the root, 1280x720 at 0,0, without a WM_CLASS. The X
root is 1280x1440; the front panel is its upper half. The factory draws a status strip over the
top 93 pixels. Call `XInitThreads()` first and use X from one thread.

**Leaving.** The app leaves by itself, at once, when:

| Reason | Exit code |
|---|---|
| HOME or another factory button | 20 |
| the reverse camera window `AppCamera` appears, anywhere | 20 |
| a factory window above covers the area below the status strip | 20 |
| its window was taken away | 20 |
| its own Back, a stop request, an idle limit | 0 |
| an error | 1 |

Code 20 tells whoever started the app to stay away from the screen, because a factory screen is now
on it. The app also logs one line, `[odh] leave reason=<reason> code=<n>`. Never raise the window
over the camera: call `XRaiseWindow` only after `odh_guard_check()` returned `ODH_GUARD_OK`.

An app that shows hardware-decoded video stops the decoder before it unmaps its window:
the picture is on an overlay that outlives the window.

**Buttons.** Factory buttons work underneath your window, so nothing on the screen changes until the
app gets out of the way. `odh_app_key()` does that. The knob and the steering-wheel media keys are
yours. Never grab an input device.

**Files in `/tmp/opendh/`.**

| Path | |
|---|---|
| `<id>.lock` | held while the app runs |
| `<id>.stop` | create it to ask the app to leave; `SIGTERM` does the same |
| `<id>.state` | `id=`, `pid=`, `state=`, `reason=`, `code=` |
| `foreground` | id of the app the knob belongs to |
| `keys` | the key-event socket, when some program provides it |

**Key events.** A program that must own the button devices can share them: it binds the datagram
socket `/tmp/opendh/keys`, a client sends `SUB 1 <its own socket>` every 3 seconds, and each event is

```text
ODHK1 <sequence> <milliseconds> <keys|dial|wheel> <code> <value> <knob|wheel|nav|home>
```

`odh_input` uses this socket when it exists and the button devices otherwise. A reader ignores extra
fields and refuses another magic word.
