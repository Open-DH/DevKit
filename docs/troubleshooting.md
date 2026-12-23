# Troubleshooting

Start with `./genesisctl doctor`.

| Message or symptom | What to do |
|---|---|
| `emulator_not_running` (exit code 7) | `./genesisctl emulator start --wait 300`. The DevKit never tries another device instead. |
| `profile check` says `mismatch` | These are not the images the profile describes. [firmware.md](firmware.md) explains the hashes and how to make a profile for others. |
| `Could not access KVM kernel module` or a very slow guest | Set up [KVM](getting-started.md#kvm). In a virtual machine on a Mac there is none: use `start --wait 1800`. |
| QEMU says `gtk` is not available | Install `qemu-system-gui` (Ubuntu, Debian) or `qemu-ui-gtk` (Fedora), or use `emulator start --headless`. |
| No window opens in WSL | In PowerShell: `wsl --update`, then `wsl --shutdown`, and open Ubuntu again. |
| `genesisctl runs on Linux` | You started it in PowerShell or the macOS Terminal. Start it inside [WSL or the virtual machine](getting-started.md). |
| `Cannot allocate memory` | Close something, or `emulator start --memory 1024`. |
| The guest never becomes ready | `emulator stop`, then `start` again. It was seen once in testing, on a computer that had run out of memory. If it repeats: `emulator logs serial -n 60`, `emulator logs uish -n 60`. |
| A black screen after a shutdown scenario | Expected: the factory system went to sleep. `emulator stop`, then `start`. |
| The app compiles but does not start | `emulator shell -c 'tail -30 /tmp/odh-test/hello.log'` with your app's name, and `sdk check` on the binary. |
| `OPENDH_CC is not set` from `make` | `eval "$(./genesisctl sdk env)"`, or let `emulator run` build it. |
| `sdk setup` cannot download | Try again later: finished packages are kept. Or use `--from DIR`. |
| `sdk setup` reports a wrong SHA-256 | The file was damaged or changed on the way, and was not used. Do not work around this. |
| The guest is in a strange state | `emulator snapshot load TAG` if you saved one; otherwise `emulator stop`, `emulator reset`. |
| Something is still wrong after `reset` | `emulator prepare --rebuild` makes the disk again from your images. |

## Asking for help

`./genesisctl emulator diag` collects logs, the process and window lists and a screenshot in one
file. It replaces your home directory and computer name, but it holds text and a picture from the
factory software, so keep the file to yourself. Quote the lines that matter and use the feedback
template.
